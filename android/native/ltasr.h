// Qwen3-ASR in llama.cpp, in this process: a few C functions over libllama and libmtmd, so the
// Rust side needs no bindings to llama.cpp's structures, which change often.
//
// Does what llama-server does for one /v1/chat/completions request with an input_audio part
// (see desktop/core/src/llama.rs): the model's chat template with the audio in the user message,
// an optional assistant prefix such as "language English<asr_text>", then greedy decoding.
//
// None of these functions lets a C++ exception out; errors come back in `error`.

#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define LT_ASR_API __attribute__((visibility("default")))

typedef struct lt_asr lt_asr;

// What llama.cpp can run on here, as JSON. On Android this first loads the backend modules that
// were built (libggml-cpu.so, libggml-hexagon.so, libggml-opencl.so, libggml-vulkan.so, next to
// this library); elsewhere the backends are built in. For example:
//   {"modules": {"cpu": "loaded", "hexagon": "absent", "opencl": "dlopen failed: library
//    \"libOpenCL.so\" not found", "vulkan": "loaded"},
//    "devices": [{"name": "Vulkan0", "description": "Adreno (TM) 750", "backend": "Vulkan",
//                 "kind": "gpu", "memory": 8123456789}, {"name": "CPU", ..., "kind": "cpu"}],
//    "htp": "v79"}
// "kind" is npu (Hexagon), gpu or cpu; "htp" is the NPU's version, when FastRPC told it. The
// string stays valid until the same thread calls again.
LT_ASR_API const char * lt_asr_devices(void);

// Loads the model and its audio encoder on one device, by its name in lt_asr_devices (such as
// "HTP0", "GPUOpenCL" or "Vulkan0"), all of the model's layers and the encoder; NULL, "" or "CPU"
// for the processor only. Operations the device lacks run on the processor. Returns NULL and
// fills `error` on failure, including when the device cannot start.
LT_ASR_API lt_asr * lt_asr_load_on(const char * model_path, const char * mmproj_path, int32_t n_threads,
                                   const char * device, char * error, size_t error_len);

// As lt_asr_load_on, with n_gpu_layers 0 for the processor and otherwise llama.cpp's own choice
// of device. Kept for older callers.
LT_ASR_API lt_asr * lt_asr_load(const char * model_path, const char * mmproj_path, int32_t n_threads,
                                int32_t n_gpu_layers, char * error, size_t error_len);

// Transcribes 16 kHz mono samples. Returns the model's reply after `assistant_prefix` (which may be
// NULL or empty), to be freed with lt_asr_free_string, or NULL with `error` filled.
LT_ASR_API char * lt_asr_transcribe(lt_asr * asr, const float * samples, size_t n_samples,
                                    const char * assistant_prefix, int32_t max_tokens, char * error,
                                    size_t error_len);

LT_ASR_API void lt_asr_free_string(char * text);
LT_ASR_API void lt_asr_free(lt_asr * asr);

// Which backends and processor features llama.cpp was built with, for the log.
LT_ASR_API const char * lt_asr_system_info(void);

#ifdef __cplusplus
}
#endif
