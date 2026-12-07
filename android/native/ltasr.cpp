// See ltasr.h.

#include "ltasr.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <string>
#include <vector>

#include "ggml-backend.h"
#include "llama.h"
#include "mtmd-helper.h"
#include "mtmd.h"

#ifdef __ANDROID__
#include <android/log.h>
#endif
#if defined(GGML_BACKEND_DL)
#include <dlfcn.h>
#include <unistd.h>
#endif

namespace {

// Room for 30 s of audio (Qwen3-ASR makes about 13 tokens a second) and its text. The audio of
// one clip must fit in one batch.
constexpr uint32_t CONTEXT = 2048;
constexpr uint32_t BATCH = 1024;

std::mutex info_lock;
std::string htp_version;  // "v79", from the Hexagon backend's log

bool starts_with(const char * text, const char * prefix) {
    return std::strncmp(text, prefix, std::strlen(prefix)) == 0;
}

void log_callback(ggml_log_level level, const char * text, void *) {
    if (text == nullptr) {
        return;
    }
    if (const char * arch = std::strstr(text, "Hexagon Arch version v")) {
        std::lock_guard<std::mutex> guard(info_lock);
        htp_version.clear();
        for (const char * c = arch + std::strlen("Hexagon Arch version "); *c != '\0' && *c != ',' && *c != '\n' && *c != ' '; c++) {
            htp_version += *c;
        }
    }
    // Warnings and errors, and what the GPU and NPU backends say about themselves and where the
    // layers went: what a report from a phone needs.
    bool wanted = level == GGML_LOG_LEVEL_WARN || level == GGML_LOG_LEVEL_ERROR || starts_with(text, "ggml-hex:") ||
                  starts_with(text, "ggml_opencl:") || starts_with(text, "ggml_vulkan:") ||
                  std::strstr(text, "offloaded") != nullptr || std::strstr(text, "CLIP using") != nullptr ||
                  std::strstr(text, "model buffer size") != nullptr;
    if (!wanted) {
        return;
    }
#ifdef __ANDROID__
    int priority = level == GGML_LOG_LEVEL_ERROR ? ANDROID_LOG_ERROR : level == GGML_LOG_LEVEL_WARN ? ANDROID_LOG_WARN : ANDROID_LOG_INFO;
    __android_log_print(priority, "llama", "%s", text);
#else
    std::fputs(text, stderr);
#endif
}

void log_line(const std::string & text) {
    log_callback(GGML_LOG_LEVEL_WARN, (text + "\n").c_str(), nullptr);
}

void set_error(char * error, size_t error_len, const std::string & message) {
    if (error != nullptr && error_len > 0) {
        std::snprintf(error, error_len, "%s", message.c_str());
    }
}

std::string json_string(const std::string & text) {
    std::string out = "\"";
    for (unsigned char c : text) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            default:
                if (c < 0x20) {
                    char escaped[8];
                    std::snprintf(escaped, sizeof(escaped), "\\u%04x", c);
                    out += escaped;
                } else {
                    out += (char) c;
                }
        }
    }
    return out + "\"";
}

// The backend modules: name and what became of it ("loaded", "absent", or why it could not load).
std::vector<std::pair<std::string, std::string>> modules;
std::once_flag backend_once;

#if defined(GGML_BACKEND_DL)
std::string library_folder() {
    Dl_info info{};
    if (dladdr(reinterpret_cast<void *>(&lt_asr_devices), &info) == 0 || info.dli_fname == nullptr) {
        return ".";
    }
    std::string path = info.dli_fname;
    size_t slash = path.rfind('/');
    return slash == std::string::npos ? "." : path.substr(0, slash);
}
#endif

void init_backends() {
    std::call_once(backend_once, [] {
        llama_log_set(log_callback, nullptr);
        mtmd_helper_log_set(log_callback, nullptr);
#if defined(GGML_BACKEND_DL)
        std::string folder = library_folder();
#ifdef __ANDROID__
        // FastRPC looks for the NPU's op libraries (libggml-htp-v*.so) along this path, from the
        // DSP's side: the app's library folder first, then where phones keep their own.
        std::string dsp_path = folder + ";/vendor/dsp/cdsp;/vendor/lib/rfsa/adsp;/system/lib/rfsa/adsp;/vendor/dsp;/dsp";
        if (const char * old = std::getenv("ADSP_LIBRARY_PATH"); old != nullptr && *old != '\0') {
            dsp_path = folder + ";" + old;
        }
        setenv("ADSP_LIBRARY_PATH", dsp_path.c_str(), 1);
        setenv("DSP_LIBRARY_PATH", dsp_path.c_str(), 1);
#endif
        // The processor first: everything else falls back to it.
        for (const char * name : {"cpu", "hexagon", "opencl", "vulkan"}) {
            std::string path = folder + "/libggml-" + name + ".so";
            if (access(path.c_str(), R_OK) != 0) {
                modules.emplace_back(name, "absent");
                continue;
            }
            // Opened here first to learn why, when it can't be (a missing libOpenCL.so, say).
            void * handle = dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
            if (handle == nullptr) {
                const char * why = dlerror();
                modules.emplace_back(name, why ? why : "dlopen failed");
                log_line(std::string("ltasr: cannot open ") + path + ": " + (why ? why : "?"));
                continue;
            }
            ggml_backend_reg_t reg = nullptr;
            try {
                reg = ggml_backend_load(path.c_str());
            } catch (const std::exception & e) {
                log_line(std::string("ltasr: ") + name + ": " + e.what());
            }
            dlclose(handle);  // ggml_backend_load holds its own reference
            if (reg == nullptr) {
                modules.emplace_back(name, std::string(name) == "hexagon" ? "no FastRPC (libcdsprpc.so) or no NPU" : "did not start");
            } else {
                modules.emplace_back(name, "loaded");
            }
        }
#endif
        llama_backend_init();
    });
}

std::string kind_of(ggml_backend_dev_t dev) {
    std::string reg = ggml_backend_reg_name(ggml_backend_dev_backend_reg(dev));
    if (reg == "HTP") {
        return "npu";
    }
    switch (ggml_backend_dev_type(dev)) {
        case GGML_BACKEND_DEVICE_TYPE_CPU: return "cpu";
        case GGML_BACKEND_DEVICE_TYPE_GPU:
        case GGML_BACKEND_DEVICE_TYPE_IGPU: return "gpu";
        default: return "other";
    }
}

// Per thread, so that two threads asking at once each read their own answer.
thread_local std::string devices_json;

}  // namespace

struct lt_asr {
    llama_model * model = nullptr;
    llama_context * context = nullptr;
    mtmd_context * media = nullptr;
    const llama_vocab * vocab = nullptr;
    std::mutex lock;  // one transcription at a time
};

namespace {
char * transcribe(lt_asr * asr, const float * samples, size_t n_samples, const char * assistant_prefix,
                  int32_t max_tokens, char * error, size_t error_len);
}  // namespace

extern "C" {

const char * lt_asr_devices(void) {
    try {
        init_backends();
        std::string json = "{\"modules\": {";
        for (size_t i = 0; i < modules.size(); i++) {
            json += (i ? ", " : "") + json_string(modules[i].first) + ": " + json_string(modules[i].second);
        }
        json += "}, \"devices\": [";
        for (size_t i = 0; i < ggml_backend_dev_count(); i++) {
            ggml_backend_dev_t dev = ggml_backend_dev_get(i);
            size_t free = 0, total = 0;
            ggml_backend_dev_memory(dev, &free, &total);
            json += (i ? ", " : "") + std::string("{\"name\": ") + json_string(ggml_backend_dev_name(dev)) +
                    ", \"description\": " + json_string(ggml_backend_dev_description(dev)) +
                    ", \"backend\": " + json_string(ggml_backend_reg_name(ggml_backend_dev_backend_reg(dev))) +
                    ", \"kind\": " + json_string(kind_of(dev)) + ", \"memory\": " + std::to_string(total) + "}";
        }
        std::lock_guard<std::mutex> guard(info_lock);
        json += "], \"htp\": " + json_string(htp_version) + "}";
        devices_json = json;
    } catch (const std::exception & e) {
        devices_json = "{\"error\": " + json_string(e.what()) + "}";
    } catch (...) {
        devices_json = "{\"error\": \"unknown\"}";
    }
    return devices_json.c_str();
}

lt_asr * lt_asr_load_on(const char * model_path, const char * mmproj_path, int32_t n_threads, const char * device,
                        char * error, size_t error_len) {
    lt_asr * asr = nullptr;
    try {
        init_backends();
        ggml_backend_dev_t dev = nullptr;
        std::string name = device != nullptr ? device : "";
        if (!name.empty() && name != "CPU") {
            dev = ggml_backend_dev_by_name(name.c_str());
            if (dev == nullptr) {
                set_error(error, error_len, "no device " + name);
                return nullptr;
            }
            // Starting the device first: for the NPU this opens the FastRPC session and loads the
            // op library on the DSP, which is where an unsupported phone says no.
            ggml_backend_t backend = ggml_backend_dev_init(dev, nullptr);
            if (backend == nullptr) {
                set_error(error, error_len, name + " did not start");
                return nullptr;
            }
            ggml_backend_free(backend);
        }
        ggml_backend_dev_t devices[] = {dev, nullptr};

        asr = new lt_asr();
        llama_model_params model_params = llama_model_default_params();
        model_params.devices = devices;  // only this one, or none: the processor
        model_params.n_gpu_layers = dev != nullptr ? 999 : 0;
        model_params.split_mode = LLAMA_SPLIT_MODE_NONE;
        // The processor backend repacks the weights into its own layout; read into memory, the file
        // is not also kept mapped, which on a phone would double the memory the model appears to use.
        model_params.load_mode = LLAMA_LOAD_MODE_NONE;
        asr->model = llama_model_load_from_file(model_path, model_params);
        if (asr->model == nullptr) {
            throw std::runtime_error(std::string("cannot load ") + model_path);
        }
        asr->vocab = llama_model_get_vocab(asr->model);

        llama_context_params context_params = llama_context_default_params();
        context_params.n_ctx = CONTEXT;
        context_params.n_batch = BATCH;
        context_params.n_ubatch = BATCH;
        context_params.n_seq_max = 1;
        context_params.n_threads = n_threads;
        context_params.n_threads_batch = n_threads;
        context_params.no_perf = true;
        asr->context = llama_init_from_model(asr->model, context_params);
        if (asr->context == nullptr) {
            throw std::runtime_error("cannot create the llama.cpp context");
        }

        mtmd_context_params media_params = mtmd_context_params_default();
        media_params.use_gpu = dev != nullptr;  // the audio encoder on the same device
        media_params.device = dev;
        media_params.n_threads = n_threads;
        media_params.print_timings = false;
        media_params.warmup = false;
        asr->media = mtmd_init_from_file(mmproj_path, asr->model, media_params);
        if (asr->media == nullptr) {
            throw std::runtime_error(std::string("cannot load ") + mmproj_path);
        }
        if (!mtmd_support_audio(asr->media)) {
            throw std::runtime_error(std::string(mmproj_path) + " has no audio encoder");
        }
        return asr;
    } catch (const std::exception & e) {
        set_error(error, error_len, e.what());
    } catch (...) {
        set_error(error, error_len, "unknown error");
    }
    lt_asr_free(asr);
    return nullptr;
}

lt_asr * lt_asr_load(const char * model_path, const char * mmproj_path, int32_t n_threads, int32_t n_gpu_layers,
                     char * error, size_t error_len) {
    const char * device = nullptr;
    if (n_gpu_layers != 0) {
        init_backends();
        for (size_t i = 0; i < ggml_backend_dev_count() && device == nullptr; i++) {
            if (kind_of(ggml_backend_dev_get(i)) == "gpu") {
                device = ggml_backend_dev_name(ggml_backend_dev_get(i));
            }
        }
    }
    return lt_asr_load_on(model_path, mmproj_path, n_threads, device, error, error_len);
}

char * lt_asr_transcribe(lt_asr * asr, const float * samples, size_t n_samples, const char * assistant_prefix,
                         int32_t max_tokens, char * error, size_t error_len) {
    if (asr == nullptr || samples == nullptr || n_samples == 0) {
        set_error(error, error_len, "nothing to transcribe");
        return nullptr;
    }
    std::lock_guard<std::mutex> guard(asr->lock);
    try {
        return transcribe(asr, samples, n_samples, assistant_prefix, max_tokens, error, error_len);
    } catch (const std::exception & e) {
        set_error(error, error_len, e.what());
    } catch (...) {
        set_error(error, error_len, "unknown error");
    }
    return nullptr;
}

}  // extern "C"

namespace {

char * transcribe(lt_asr * asr, const float * samples, size_t n_samples, const char * assistant_prefix,
                  int32_t max_tokens, char * error, size_t error_len) {
    llama_memory_clear(llama_get_memory(asr->context), true);

    // The model's chat template, as llama-server applies it: the audio is the user's message, and
    // an assistant message at the end is continued rather than closed.
    std::string prompt = "<|im_start|>user\n";
    prompt += mtmd_default_marker();
    prompt += "<|im_end|>\n<|im_start|>assistant\n";
    if (assistant_prefix != nullptr) {
        prompt += assistant_prefix;
    }

    mtmd_bitmap * audio = mtmd_bitmap_init_from_audio(n_samples, samples);
    mtmd_input_chunks * chunks = mtmd_input_chunks_init();
    mtmd_input_text text = {prompt.c_str(), prompt.size(), /*add_special*/ true, /*parse_special*/ true};
    const mtmd_bitmap * bitmaps[] = {audio};
    int32_t result = mtmd_tokenize(asr->media, chunks, &text, bitmaps, 1);
    mtmd_bitmap_free(audio);
    if (result != 0) {
        mtmd_input_chunks_free(chunks);
        set_error(error, error_len, "cannot prepare the audio (" + std::to_string(result) + ")");
        return nullptr;
    }
    llama_pos n_past = 0;
    result = mtmd_helper_eval_chunks(asr->media, asr->context, chunks, 0, 0, BATCH, true, &n_past);
    mtmd_input_chunks_free(chunks);
    if (result != 0) {
        set_error(error, error_len, "cannot read the audio (" + std::to_string(result) + ")");
        return nullptr;
    }

    llama_sampler * sampler = llama_sampler_init_greedy();
    llama_batch batch = llama_batch_init(1, 0, 1);
    std::string reply;
    char piece[256];
    const int32_t limit = std::min<int32_t>(max_tokens, (int32_t) CONTEXT - n_past);
    for (int32_t i = 0; i < limit; i++) {
        llama_token token = llama_sampler_sample(sampler, asr->context, -1);
        if (llama_vocab_is_eog(asr->vocab, token)) {
            break;
        }
        int32_t length = llama_token_to_piece(asr->vocab, token, piece, sizeof(piece), 0, true);
        if (length > 0) {
            reply.append(piece, (size_t) length);
        }
        batch.n_tokens = 1;
        batch.token[0] = token;
        batch.pos[0] = n_past++;
        batch.n_seq_id[0] = 1;
        batch.seq_id[0][0] = 0;
        batch.logits[0] = 1;
        if (llama_decode(asr->context, batch) != 0) {
            llama_batch_free(batch);
            llama_sampler_free(sampler);
            set_error(error, error_len, "decoding failed");
            return nullptr;
        }
    }
    llama_batch_free(batch);
    llama_sampler_free(sampler);

    char * copy = static_cast<char *>(std::malloc(reply.size() + 1));
    std::memcpy(copy, reply.c_str(), reply.size() + 1);
    return copy;
}

}  // namespace

extern "C" {

void lt_asr_free_string(char * text) {
    std::free(text);
}

void lt_asr_free(lt_asr * asr) {
    if (asr == nullptr) {
        return;
    }
    if (asr->media != nullptr) {
        mtmd_free(asr->media);
    }
    if (asr->context != nullptr) {
        llama_free(asr->context);
    }
    if (asr->model != nullptr) {
        llama_model_free(asr->model);
    }
    delete asr;
}

const char * lt_asr_system_info(void) {
    return llama_print_system_info();
}

}  // extern "C"
