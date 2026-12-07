# libltasr: llama.cpp (libllama, ggml, libmtmd for audio input) and ltasr.cpp, with only the
# lt_asr_* functions exported. Built for Android by ../build-native.sh, and for the Mac to test the
# Rust side against a real model.
#
# On Android, llama.cpp is built as shared libraries with each ggml backend in a module of its
# own (GGML_BACKEND_DL): libggml-cpu.so always, and with -DLIVETRANS_BACKENDS="hexagon;opencl;vulkan"
# (any of them) the Snapdragon NPU, the Adreno GPU and other GPUs. ltasr.cpp loads the modules
# that are there at run time; one that cannot load on a phone (no libOpenCL.so, no FastRPC, an old
# Vulkan driver) is left out rather than stopping the app. See ../README.md.
#
# On other systems (the Mac test build) everything is linked into libltasr, processor only.

cmake_minimum_required(VERSION 3.22)
project(ltasr C CXX)

set(LLAMA_TAG "b12143" CACHE STRING "llama.cpp release tag (the same as the desktop build)")
set(LLAMA_DIR "${CMAKE_CURRENT_SOURCE_DIR}/third_party/llama.cpp-${LLAMA_TAG}")
set(LIVETRANS_BACKENDS "" CACHE STRING "Android only: any of hexagon;opencl;vulkan, besides the processor")
# Before LIVETRANS_BACKENDS: a single GPU backend.
set(LIVETRANS_GPU "none" CACHE STRING "Deprecated: none, opencl or vulkan")
if (LIVETRANS_GPU STREQUAL "opencl" OR LIVETRANS_GPU STREQUAL "vulkan")
    list(APPEND LIVETRANS_BACKENDS ${LIVETRANS_GPU})
endif()

set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_APP OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_MTMD ON CACHE BOOL "" FORCE)
set(LLAMA_OPENSSL OFF CACHE BOOL "" FORCE)
set(LLAMA_SUBPROCESS OFF CACHE BOOL "" FORCE)
set(MTMD_VIDEO OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_METAL OFF CACHE BOOL "" FORCE) # the Mac build is only for tests; keep it like a phone
set(GGML_BLAS OFF CACHE BOOL "" FORCE)
set(GGML_LLAMAFILE ON CACHE BOOL "" FORCE)

if (ANDROID)
    # Every library next to the others in one folder, which build-native.sh copies into the APK.
    set(BUILD_SHARED_LIBS ON CACHE BOOL "" FORCE)
    set(GGML_BACKEND_DL ON CACHE BOOL "" FORCE)
    set(CMAKE_LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib")
    # Pages of 16 KB, which Android 15 devices may use.
    string(APPEND CMAKE_SHARED_LINKER_FLAGS " -Wl,-z,max-page-size=16384")
    string(APPEND CMAKE_MODULE_LINKER_FLAGS " -Wl,-z,max-page-size=16384")
else()
    set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
    set(LIVETRANS_BACKENDS "")
endif()

if (ANDROID AND ANDROID_ABI STREQUAL "arm64-v8a")
    # Dot product instructions: every 64-bit phone core from Cortex-A55/A75 (2017) on. fp16 math too.
    set(GGML_CPU_ARM_ARCH "armv8.2-a+dotprod+fp16" CACHE STRING "" FORCE)
endif()

if ("opencl" IN_LIST LIVETRANS_BACKENDS)
    set(GGML_OPENCL ON CACHE BOOL "" FORCE)
    set(GGML_OPENCL_USE_ADRENO_KERNELS ON CACHE BOOL "" FORCE)
    set(GGML_OPENCL_EMBED_KERNELS ON CACHE BOOL "" FORCE)
endif()
if ("vulkan" IN_LIST LIVETRANS_BACKENDS)
    set(GGML_VULKAN ON CACHE BOOL "" FORCE)
endif()
if ("hexagon" IN_LIST LIVETRANS_BACKENDS)
    # Needs the Hexagon SDK (HEXAGON_SDK_ROOT, HEXAGON_TOOLS_ROOT), as in Qualcomm's toolchain image.
    set(GGML_HEXAGON ON CACHE BOOL "" FORCE)
    set(PREBUILT_LIB_DIR "android_aarch64" CACHE STRING "" FORCE)
endif()
message(STATUS "ltasr: backends besides the processor: ${LIVETRANS_BACKENDS}")

add_subdirectory("${LLAMA_DIR}" llama.cpp EXCLUDE_FROM_ALL)

if (TARGET ggml-vulkan AND DEFINED SPIRV-Headers_DIR)
    # ggml-vulkan expects SPIRV-Headers among the system's headers, as on Linux.
    get_filename_component(spirv_include "${SPIRV-Headers_DIR}/../../../include" ABSOLUTE)
    target_include_directories(ggml-vulkan SYSTEM PRIVATE "${spirv_include}")
endif()

add_library(ltasr SHARED ltasr.cpp)
target_link_libraries(ltasr PRIVATE mtmd llama ggml)
target_compile_features(ltasr PRIVATE cxx_std_17)
set_target_properties(ltasr PROPERTIES CXX_VISIBILITY_PRESET hidden C_VISIBILITY_PRESET hidden)
if (ANDROID)
    target_link_libraries(ltasr PRIVATE log dl)
    target_link_options(ltasr PRIVATE -Wl,--gc-sections)
    # The backend modules are not dependencies of ltasr; nor are the NPU's op libraries, which
    # are Hexagon code that the DSP loads.
    add_custom_target(ltasr_all ALL DEPENDS ltasr ggml-cpu)
    foreach (module ggml-opencl ggml-vulkan ggml-hexagon htp-v73 htp-v75 htp-v79 htp-v81 htp-v85)
        if (TARGET ${module})
            add_dependencies(ltasr_all ${module})
        endif()
    endforeach()
elseif (APPLE)
    target_link_options(ltasr PRIVATE -Wl,-dead_strip)
endif()
