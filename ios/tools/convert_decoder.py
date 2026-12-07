"""Converts the Qwen3-ASR 0.6B text decoder to Core ML with two functions sharing one KV cache:
decode (1 position) and prefill (128 positions). The caller supplies RoPE tables and a one-hot write mask,
so every op, including the cache update, can run on the Neural Engine.
usage: convert_decoder.py <Qwen/Qwen3-ASR-0.6B download dir> <out dir>   (env MAX_SEQ, default 512)
Needs torch 2.7, coremltools 9 and safetensors. Compile the .mlpackage outputs to .mlmodelc for the app."""
import sys, math, os
import numpy as np, torch, torch.nn as nn, coremltools as ct
from safetensors import safe_open

SRC, OUT = sys.argv[1], sys.argv[2]
HIDDEN, HEADS, KV, HEAD_DIM, INTER, LAYERS, VOCAB = 1024, 16, 8, 128, 3072, 28, 151936
MAX_SEQ, THETA, EPS, SPLIT, PREFILL = int(os.environ.get("MAX_SEQ", 512)), 1_000_000.0, 1e-6, 14, 128
weights = safe_open(f"{SRC}/model.safetensors", "pt")
def w(name): return weights.get_tensor(f"thinker.{name}").float()

class RMSNorm(nn.Module):
    # Scaled by 1/32 before squaring so fp16 does not overflow; the result is mathematically unchanged.
    def __init__(self, weight): super().__init__(); self.weight = nn.Parameter(weight)
    def forward(self, x):
        xs = x * (1 / 32)
        return xs * torch.rsqrt(xs.pow(2).mean(-1, keepdim=True) + EPS / 1024) * self.weight

def linear(name):
    t = w(name); l = nn.Linear(t.shape[1], t.shape[0], bias=False); l.weight = nn.Parameter(t); return l

class Layer(nn.Module):
    def __init__(self, i):
        super().__init__(); p = f"model.layers.{i}."
        self.ln1, self.ln2 = RMSNorm(w(p + "input_layernorm.weight")), RMSNorm(w(p + "post_attention_layernorm.weight"))
        self.q, self.k, self.v, self.o = (linear(p + f"self_attn.{n}_proj.weight") for n in "qkvo")
        self.qn, self.kn = RMSNorm(w(p + "self_attn.q_norm.weight")), RMSNorm(w(p + "self_attn.k_norm.weight"))
        self.gate, self.up, self.down = (linear(p + f"mlp.{n}_proj.weight") for n in ("gate", "up", "down"))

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
            self.norm = RMSNorm(w("model.norm.weight")); self.lm_head = linear("lm_head.weight")
        inv = 1.0 / THETA ** (torch.arange(0, HEAD_DIM, 2).float() / HEAD_DIM)
        self.register_buffer("inv_freq", torch.cat((inv, inv)), persistent=False)

    def forward(self, input_embeds, rope_cos, rope_sin, attention_mask, write_mask):
        # write_mask [1,1,MAX,T]: column t is one-hot at the cache slot for input t (all zero for padding).
        T = self.T
        cos, sin = rope_cos, rope_sin
        keep = 1 - write_mask.sum(-1, keepdim=True)  # [1,1,MAX,1]
        mask = attention_mask.repeat(1, 1, HEADS // KV, 1)  # [1,1,2T,MAX]: two query heads per KV head
        x = input_embeds
        for j, L in enumerate(self.layers):
            h = L.ln1(x)
            q = L.qn(L.q(h).view(1, T, HEADS, HEAD_DIM)).transpose(1, 2)
            k = L.kn(L.k(h).view(1, T, KV, HEAD_DIM)).transpose(1, 2)
            v = L.v(h).view(1, T, KV, HEAD_DIM).transpose(1, 2)
            q, k = rotate(q, cos, sin), rotate(k, cos, sin)
            kc, vc = getattr(self, f"k_cache_{j}"), getattr(self, f"v_cache_{j}")
            kc.mul_(keep); kc.add_(write_mask @ k)
            vc.mul_(keep); vc.add_(write_mask @ v)
            q = q.reshape(1, KV, (HEADS // KV) * T, HEAD_DIM)  # heads 2g and 2g+1 share KV head g
            scores = q @ kc.float().transpose(2, 3) / math.sqrt(HEAD_DIM) + mask
            a = (scores.softmax(-1) @ vc.float()).reshape(1, HEADS, T, HEAD_DIM).transpose(1, 2).reshape(1, T, HEADS * HEAD_DIM)
            x = x + L.o(a)
            h = L.ln2(x)
            x = x + L.down(nn.functional.silu(L.gate(h)) * L.up(h))
        if not self.head:
            return x
        return self.lm_head(self.norm(x[:, -1:, :]))

def convert(part, T, name, nlayers, head):
    part.eval(); part.T = T
    ex = (torch.zeros(1, T, HIDDEN), torch.zeros(1, 1, T, HEAD_DIM), torch.zeros(1, 1, T, HEAD_DIM),
          torch.zeros(1, 1, T, MAX_SEQ), torch.zeros(1, 1, MAX_SEQ, T))
    with torch.no_grad():
        traced = torch.jit.trace(part, ex)
    states = [ct.StateType(wrapped_type=ct.TensorType(shape=(1, KV, MAX_SEQ, HEAD_DIM), dtype=np.float16), name=f"{c}_cache_{j}")
              for j in range(nlayers) for c in "kv"]
    m = ct.convert(traced,
        inputs=[ct.TensorType("input_embeds", (1, T, HIDDEN), dtype=np.float16),
                ct.TensorType("rope_cos", (1, 1, T, HEAD_DIM), dtype=np.float16),
                ct.TensorType("rope_sin", (1, 1, T, HEAD_DIM), dtype=np.float16),
                ct.TensorType("attention_mask", (1, 1, T, MAX_SEQ), dtype=np.float16),
                ct.TensorType("write_mask", (1, 1, MAX_SEQ, T), dtype=np.float16)],
        outputs=[ct.TensorType("logits" if head else "hidden_state", dtype=np.float16)],
        states=states, minimum_deployment_target=ct.target.iOS18, compute_precision=ct.precision.FLOAT16,
        skip_model_load=True)
    cfg = ct.optimize.coreml.OptimizationConfig(global_config=ct.optimize.coreml.OpLinearQuantizerConfig(
        mode="linear_symmetric", dtype="int8", granularity="per_channel"))
    m = ct.optimize.coreml.linear_quantize_weights(m, cfg)
    path = f"{OUT}/{name}_{T}.mlpackage"; m.save(path); return path

os.makedirs(OUT, exist_ok=True)
for name, (first, last, head) in {"decoder_part1": (0, SPLIT, False), "decoder_part2": (SPLIT, LAYERS, True)}.items():
    part = Part(first, last, head)
    paths = {T: convert(part, T, name, last - first, head) for T in (1, PREFILL)}
    desc = ct.utils.MultiFunctionDescriptor()
    desc.add_function(paths[1], src_function_name="main", target_function_name="decode")
    desc.add_function(paths[PREFILL], src_function_name="main", target_function_name="prefill")
    desc.default_function_name = "decode"
    ct.utils.save_multifunction(desc, f"{OUT}/{name}.mlpackage")
    print("saved", name, flush=True)
