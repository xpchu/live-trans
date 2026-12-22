"""Converts Qwen3-ASR (0.6B or 1.7B) to Core ML models that run entirely on the Neural Engine.

Writes to <out dir>:
  encoder.mlpackage          one 8 s attention window: mel [1,1,128,800] + token_mask -> audio_embeddings [1,104,H]
  decoder_part{i}.mlpackage  the text decoder in PARTS pieces, each with two functions sharing one KV cache:
                             decode (1 position) and prefill (128 positions). The caller passes RoPE tables,
                             the attention mask and a one-hot write mask, so the cache update runs on the
                             Neural Engine too. The last part ends with the LM head.
  embeddings.bin             the token embedding table, float16 [vocab, H], for lookup by the caller
  config.json                sizes the runtime needs
usage: convert_all.py <weights dir> <out dir>    env: MAX_SEQ (default 512), PARTS (default 2 for 0.6B, 4 for 1.7B),
                                                 ONLY (encoder | decoder, default both),
                                                 DOWN_SCALE (default 1 for 0.6B, 256 for 1.7B)
Validated: 0.6B English 4.35%, 1.7B 3.91% on our test set (MLX 5-bit: 4.70%, 3.74%); Chinese 0% for all.
Needs torch 2.7 and coremltools 9. The weights dir is Qwen/Qwen3-ASR-0.6B or -1.7B from Hugging Face.
"""
import sys, os, json, math
import numpy as np, torch, torch.nn as nn, torch.nn.functional as F, coremltools as ct
from safetensors import safe_open

SRC, OUT = (sys.argv[1], sys.argv[2]) if __name__ == "__main__" else (os.environ["SRC"], "/dev/null")
cfg = json.load(open(f"{SRC}/config.json"))["thinker_config"]
TC, AC = cfg["text_config"], cfg["audio_config"]
HIDDEN, HEADS, KV, HEAD_DIM = TC["hidden_size"], TC["num_attention_heads"], TC["num_key_value_heads"], TC["head_dim"]
INTER, LAYERS, VOCAB, THETA = TC["intermediate_size"], TC["num_hidden_layers"], TC["vocab_size"], float(TC["rope_theta"])
Q_DIM, KV_DIM = HEADS * HEAD_DIM, KV * HEAD_DIM
MAX_SEQ = int(os.environ.get("MAX_SEQ", 512))
PARTS = int(os.environ.get("PARTS", 2 if HIDDEN <= 1024 else 4))
ONLY = os.environ.get("ONLY", "")
# The down projection's input is divided by this and its output multiplied back. With int8 weights the Neural
# Engine overflows fp16 (inf) inside the 1.7B's down projection, whose inputs reach ~1.5e4; fp16 weights do not.
DOWN_SCALE = float(os.environ.get("DOWN_SCALE", 1 if HIDDEN <= 1024 else 256))
PREFILL = 128
WINDOW_FRAMES, CHUNK_FRAMES = AC["n_window_infer"], AC["n_window"] * 2  # 800 mel frames per attention window, 100 per conv chunk
CHUNKS = WINDOW_FRAMES // CHUNK_FRAMES
def conv_len(n): return (n - 1) // 2 + 1
TOKENS_PER_CHUNK = conv_len(conv_len(conv_len(CHUNK_FRAMES)))  # 100 -> 50 -> 25 -> 13
WINDOW_TOKENS = CHUNKS * TOKENS_PER_CHUNK

files = {}
index = f"{SRC}/model.safetensors.index.json"
names = json.load(open(index))["weight_map"] if os.path.exists(index) else None
def w(name):
    name = f"thinker.{name}"
    file = names[name] if names else "model.safetensors"
    if file not in files: files[file] = safe_open(f"{SRC}/{file}", "pt")
    return files[file].get_tensor(name).float()

def linear(name, bias=False):
    t = w(name + ".weight"); l = nn.Linear(t.shape[1], t.shape[0], bias=bias); l.weight = nn.Parameter(t)
    if bias: l.bias = nn.Parameter(w(name + ".bias"))
    return l

def layer_norm(name):
    n = nn.LayerNorm(AC["d_model"]); n.weight = nn.Parameter(w(name + ".weight")); n.bias = nn.Parameter(w(name + ".bias")); return n

def quantize(m):
    c = ct.optimize.coreml.OptimizationConfig(global_config=ct.optimize.coreml.OpLinearQuantizerConfig(
        mode="linear_symmetric", dtype="int8", granularity="per_channel"))
    return ct.optimize.coreml.linear_quantize_weights(m, c)

def conv1x1(weight):
    out_c, in_c = weight.shape
    c = nn.Conv2d(in_c, out_c, 1, bias=False)
    c.weight = nn.Parameter(weight.view(out_c, in_c, 1, 1))
    return c

def trace_model(mod, ex):
    if hasattr(torch.jit, "trace"):
        return torch.jit.trace(mod, ex)
    return torch.export.export(mod, ex).run_decompositions({})

# ---------------- decoder ----------------
class RMSNorm(nn.Module):
    # Divides by the row's largest magnitude first: squares stay within fp16 even when hidden states reach
    # ~1e4 (1.7B), and an all-zero row stays finite. The 1e-6 epsilon becomes negligible after the rescale.
    def __init__(self, weight, dim=-1):
        super().__init__()
        self.dim = dim
        self.weight = nn.Parameter(weight.view(1, -1, 1, 1) if dim == 1 else weight)
    def forward(self, x):
        xs = x / x.abs().amax(self.dim, keepdim=True).clamp(min=1e-4)
        return xs * torch.rsqrt(xs.pow(2).mean(self.dim, keepdim=True) + 1e-6) * self.weight

class Layer(nn.Module):
    def __init__(self, i):
        super().__init__(); p = f"model.layers.{i}."
        self.ln1 = RMSNorm(w(p + "input_layernorm.weight"), dim=1)
        self.ln2 = RMSNorm(w(p + "post_attention_layernorm.weight"), dim=1)
        # Channels-first 1x1 Conv2d + horizontally fused QKV & GateUp keeps every linear projection
        # in Apple Neural Engine's native NCHW layout and cuts 7 linear ops/layer down to 4.
        self.qkv = conv1x1(torch.cat([w(p + f"self_attn.{n}_proj.weight") for n in "qkv"], dim=0))
        self.o = conv1x1(w(p + "self_attn.o_proj.weight"))
        self.qn, self.kn = RMSNorm(w(p + "self_attn.q_norm.weight")), RMSNorm(w(p + "self_attn.k_norm.weight"))
        self.gate_up = conv1x1(torch.cat([w(p + "mlp.gate_proj.weight"), w(p + "mlp.up_proj.weight")], dim=0))
        self.down = conv1x1(w(p + "mlp.down_proj.weight"))

def rotate(x, cos, sin):
    a, b = x[..., : HEAD_DIM // 2], x[..., HEAD_DIM // 2 :]
    return x * cos + torch.cat((-b, a), -1) * sin

class Part(nn.Module):
    def __init__(self, first, last, head):
        super().__init__()
        self.layers = nn.ModuleList(Layer(i) for i in range(first, last))
        for j in range(len(self.layers)):
            self.register_buffer(f"k_cache_{j}", torch.zeros(1, KV, MAX_SEQ, HEAD_DIM, dtype=torch.float16))
            self.register_buffer(f"v_cache_{j}", torch.zeros(1, KV, MAX_SEQ, HEAD_DIM, dtype=torch.float16))
        self.head = head
        if head:
            self.norm = RMSNorm(w("model.norm.weight"), dim=1)
            self.lm_head = conv1x1(w("lm_head.weight"))

    def forward(self, input_embeds, rope_cos, rope_sin, attention_mask, write_mask):
        # write_mask [1,1,MAX,T]: column t is one-hot at the cache slot for input t (all zero for padding).
        # Drop-in [1, T, H] I/O is converted once per part to ANE-native [1, H, 1, T] NCHW.
        T = self.T
        keep = 1 - write_mask.sum(-1, keepdim=True)
        mask = attention_mask.repeat(1, 1, HEADS // KV, 1)  # rows for the query heads sharing each KV head
        x = input_embeds.transpose(1, 2).unsqueeze(2)  # [1, H, 1, T]
        for j, L in enumerate(self.layers):
            h = L.ln1(x)
            q, k, v = torch.split(L.qkv(h), [Q_DIM, KV_DIM, KV_DIM], dim=1)
            q = L.qn(q.squeeze(2).transpose(1, 2).reshape(1, T, HEADS, HEAD_DIM)).transpose(1, 2)
            k = L.kn(k.squeeze(2).transpose(1, 2).reshape(1, T, KV, HEAD_DIM)).transpose(1, 2)
            v = v.squeeze(2).transpose(1, 2).reshape(1, T, KV, HEAD_DIM).transpose(1, 2)
            q, k = rotate(q, rope_cos, rope_sin), rotate(k, rope_cos, rope_sin)
            # Single-pass state copy halves Core ML read_state/write_state ops vs separate mul_ + add_.
            kc, vc = getattr(self, f"k_cache_{j}"), getattr(self, f"v_cache_{j}")
            kc_new = kc * keep + write_mask @ k
            vc_new = vc * keep + write_mask @ v
            kc.copy_(kc_new)
            vc.copy_(vc_new)
            q = q.reshape(1, KV, (HEADS // KV) * T, HEAD_DIM)
            scores = q @ kc_new.float().transpose(2, 3) / math.sqrt(HEAD_DIM) + mask
            a = (scores.softmax(-1) @ vc_new.float()).reshape(1, HEADS, T, HEAD_DIM).transpose(1, 2).reshape(1, T, Q_DIM)
            x = x + L.o(a.transpose(1, 2).unsqueeze(2))
            h = L.ln2(x)
            g, u = torch.split(L.gate_up(h), [INTER, INTER], dim=1)
            gu = F.silu(g) * u
            x = x + (L.down(gu * (1 / DOWN_SCALE)) * DOWN_SCALE if DOWN_SCALE != 1 else L.down(gu))
        if not self.head:
            return x.squeeze(2).transpose(1, 2)
        return self.lm_head(self.norm(x[:, :, :, -1:])).squeeze(2).transpose(1, 2)

def convert_part(part, T, name, nlayers):
    part.eval(); part.T = T
    ex = (torch.zeros(1, T, HIDDEN), torch.zeros(1, 1, T, HEAD_DIM), torch.zeros(1, 1, T, HEAD_DIM),
          torch.zeros(1, 1, T, MAX_SEQ), torch.zeros(1, 1, MAX_SEQ, T))
    with torch.no_grad():
        traced = trace_model(part, ex)
    states = [ct.StateType(wrapped_type=ct.TensorType(shape=(1, KV, MAX_SEQ, HEAD_DIM), dtype=np.float16), name=f"{c}_cache_{j}")
              for j in range(nlayers) for c in "kv"]
    m = ct.convert(traced,
        inputs=[ct.TensorType("input_embeds", (1, T, HIDDEN), dtype=np.float16),
                ct.TensorType("rope_cos", (1, 1, T, HEAD_DIM), dtype=np.float16),
                ct.TensorType("rope_sin", (1, 1, T, HEAD_DIM), dtype=np.float16),
                ct.TensorType("attention_mask", (1, 1, T, MAX_SEQ), dtype=np.float16),
                ct.TensorType("write_mask", (1, 1, MAX_SEQ, T), dtype=np.float16)],
        outputs=[ct.TensorType("logits" if part.head else "hidden_state", dtype=np.float16)],
        states=states, minimum_deployment_target=ct.target.iOS18, compute_precision=ct.precision.FLOAT16,
        skip_model_load=True)
    path = f"{OUT}/tmp_{name}_{T}.mlpackage"; quantize(m).save(path); return path

# ---------------- encoder ----------------
def gelu(y):
    # The Neural Engine's own gelu, exact or tanh mode, is off by ~3% (relative); this tanh form is within 0.1%.
    # y·(1 + 0.044715·y²) rather than y + 0.044715·y³, whose cube overflows fp16 past y ≈ 40.
    return 0.5 * y * (1 + torch.tanh(0.7978845608 * y * (1 + 0.044715 * y * y)))

class EncoderLayer(nn.Module):
    def __init__(self, i):
        super().__init__(); p = f"audio_tower.layers.{i}."
        self.ln1, self.ln2 = layer_norm(p + "self_attn_layer_norm"), layer_norm(p + "final_layer_norm")
        self.q, self.k, self.v, self.o = (linear(p + f"self_attn.{n}", bias=True) for n in ("q_proj", "k_proj", "v_proj", "out_proj"))
        self.fc1, self.fc2 = linear(p + "fc1", bias=True), linear(p + "fc2", bias=True)

class Encoder(nn.Module):
    def __init__(self):
        super().__init__()
        dhs = AC["downsample_hidden_size"]
        def conv(n, cin):
            c = nn.Conv2d(cin, dhs, 3, stride=2, padding=1)
            c.weight = nn.Parameter(w(f"audio_tower.{n}.weight")); c.bias = nn.Parameter(w(f"audio_tower.{n}.bias")); return c
        self.c1, self.c2, self.c3 = conv("conv2d1", 1), conv("conv2d2", dhs), conv("conv2d3", dhs)
        self.conv_out = linear("audio_tower.conv_out")
        self.layers = nn.ModuleList(EncoderLayer(i) for i in range(AC["encoder_layers"]))
        self.ln_post = layer_norm("audio_tower.ln_post")
        self.proj1, self.proj2 = linear("audio_tower.proj1", bias=True), linear("audio_tower.proj2", bias=True)
        half = AC["d_model"] // 2
        inv = torch.exp(-math.log(10000.0) / (half - 1) * torch.arange(half).float())
        t = torch.arange(TOKENS_PER_CHUNK).float()[:, None] * inv[None]
        # Each 100-frame chunk restarts its positions at 0.
        self.register_buffer("pe", torch.cat((t.sin(), t.cos()), -1).repeat(CHUNKS, 1)[None], persistent=False)

    def forward(self, mel, token_mask):
        # mel [1,1,128,800]: one attention window, zero-padded; token_mask [1,1,1,104]: 0 valid, -1e4 padding
        x = mel.reshape(128, CHUNKS, CHUNK_FRAMES).permute(1, 0, 2)[:, None]  # [8,1,128,100]
        x = gelu(self.c3(gelu(self.c2(gelu(self.c1(x))))))  # [8,dhs,16,13]
        c, f, t = AC["downsample_hidden_size"], 128 // 8, TOKENS_PER_CHUNK  # constants: traced shapes do not convert
        x = x.permute(0, 3, 1, 2).reshape(1, CHUNKS * t, c * f)
        x = self.conv_out(x) + self.pe
        H = AC["encoder_attention_heads"]; D = AC["d_model"] // H; N = WINDOW_TOKENS
        for L in self.layers:
            h = L.ln1(x)
            q, k, v = (m(h).view(1, N, H, D).transpose(1, 2) for m in (L.q, L.k, L.v))
            a = ((q @ k.transpose(2, 3)) / math.sqrt(D) + token_mask).softmax(-1) @ v
            x = x + L.o(a.transpose(1, 2).reshape(1, N, H * D))
            x = x + L.fc2(gelu(L.fc1(L.ln2(x))))
            x = x.clamp(-64000, 64000)  # as upstream does in fp16
        return self.proj2(gelu(self.proj1(self.ln_post(x))))

def main():
    os.makedirs(OUT, exist_ok=True)
    if ONLY in ("", "encoder"):
        with torch.no_grad():
            enc = Encoder().eval()
            traced = trace_model(enc, (torch.zeros(1, 1, 128, WINDOW_FRAMES), torch.zeros(1, 1, 1, WINDOW_TOKENS)))
        m = ct.convert(traced,
            inputs=[ct.TensorType("mel", (1, 1, 128, WINDOW_FRAMES), dtype=np.float16),
                    ct.TensorType("token_mask", (1, 1, 1, WINDOW_TOKENS), dtype=np.float16)],
            outputs=[ct.TensorType("audio_embeddings", dtype=np.float16)],
            minimum_deployment_target=ct.target.iOS18, compute_precision=ct.precision.FLOAT16, skip_model_load=True)
        quantize(m).save(f"{OUT}/encoder.mlpackage"); del enc, traced, m
        print("saved encoder", flush=True)

    if ONLY in ("", "decoder"):
        w("model.embed_tokens.weight").half().numpy().tofile(f"{OUT}/embeddings.bin")
        bounds = [round(i * LAYERS / PARTS) for i in range(PARTS + 1)]
        for i in range(PARTS):
            part = Part(bounds[i], bounds[i + 1], head=i == PARTS - 1)
            name = f"decoder_part{i + 1}"
            paths = {T: convert_part(part, T, name, bounds[i + 1] - bounds[i]) for T in (1, PREFILL)}
            desc = ct.utils.MultiFunctionDescriptor()
            desc.add_function(paths[1], src_function_name="main", target_function_name="decode")
            desc.add_function(paths[PREFILL], src_function_name="main", target_function_name="prefill")
            desc.default_function_name = "decode"
            ct.utils.save_multifunction(desc, f"{OUT}/{name}.mlpackage")
            for p in paths.values(): os.system(f"rm -rf '{p}'")
            del part
            print("saved", name, flush=True)

    json.dump(dict(hidden_size=HIDDEN, vocab_size=VOCAB, num_layers=LAYERS, head_dim=HEAD_DIM, rope_theta=THETA, max_seq=MAX_SEQ,
                   prefill=PREFILL, parts=PARTS, window_frames=WINDOW_FRAMES, chunk_frames=CHUNK_FRAMES, window_tokens=WINDOW_TOKENS,
                   tokens_per_chunk=TOKENS_PER_CHUNK, down_scale=DOWN_SCALE, source=SRC.rstrip("/").split("/")[-1]), open(f"{OUT}/config.json", "w"), indent=1)
    print("done")

if __name__ == "__main__":
    main()
