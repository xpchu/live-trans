#!/bin/sh
# Builds the app's native libraries for each ABI into app/build/native/jniLibs/<abi>/:
#   libltasr.so          native/ltasr.cpp, over llama.cpp (pinned tag) built as shared libraries:
#   libllama.so libmtmd.so libggml.so libggml-base.so libc++_shared.so
#   libggml-cpu.so       the processor backend; each backend is a module ltasr.cpp loads at run time
#   libggml-vulkan.so    GPUs through Vulkan
#   libggml-opencl.so    Adreno GPUs through OpenCL                       (--snapdragon only)
#   libggml-hexagon.so   the Snapdragon NPU through FastRPC                (--snapdragon only)
#   libggml-htp-v*.so    the NPU's own code (Hexagon v73-v85), which the DSP loads from the app
#   liblivetrans.so      the Rust engine (rust/), which wraps desktop/core and desktop/vad
# Gradle runs this before packaging (with --snapdragon when given -Psnapdragon).
#
#   ./build-native.sh [--snapdragon] [abi ...]   default ABI: arm64-v8a; x86_64 for an x86_64 emulator
#
# Without --snapdragon, the NDK on this computer builds the processor and Vulkan backends; it needs
# the NDK, CMake, a C++ compiler for this computer (Vulkan's shader generator runs here), and Rust
# with the Android targets (rustup target add aarch64-linux-android x86_64-linux-android).
# With --snapdragon, llama.cpp for arm64-v8a is built in Qualcomm's toolchain image (Docker; it
# has the Hexagon SDK and the OpenCL headers), and the Rust library still here.
#
#   LIVETRANS_BACKENDS="vulkan"   backends besides the processor, without --snapdragon
#                                 ("" for the processor only; default vulkan)
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}"
ndk="${ANDROID_NDK_HOME:-$sdk/ndk/30.0.16248370}"
api=29
tag=b12143
vulkan_headers=v1.4.335            # Vulkan-Headers, with vulkan.hpp, which the NDK lacks
spirv_headers=vulkan-sdk-1.4.335.0 # SPIRV-Headers
image="ghcr.io/snapdragon-toolchain/arm64-android:v0.8"
out="$here/app/build/native/jniLibs"
work="$here/app/build/native/work"
third="$here/native/third_party"

snapdragon=0
if [ "${1:-}" = "--snapdragon" ]; then
    snapdragon=1
    shift
fi
[ $# -gt 0 ] || set -- arm64-v8a
backends="${LIVETRANS_BACKENDS-vulkan}"
# LIVETRANS_GPU=opencl|vulkan, from before.
case "${LIVETRANS_GPU:-none}" in opencl | vulkan) backends="$backends $LIVETRANS_GPU" ;; esac

case "$(uname -s)" in
    Darwin) host=darwin-x86_64 ;; # the NDK's prebuilt tools run on Apple silicon through this name too
    Linux) host=linux-x86_64 ;;
    *) host=windows-x86_64 ;;
esac
toolchain="$ndk/toolchains/llvm/prebuilt/$host"
[ -d "$toolchain" ] || { echo "No NDK at $ndk (set ANDROID_NDK_HOME)" >&2; exit 1; }
export PATH="$toolchain/bin:$HOME/.cargo/bin:/opt/homebrew/opt/rustup/bin:$PATH"
jobs="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 4)"

fetch() { # url folder: unpacks a GitHub tarball into $third/folder once
    if [ ! -d "$third/$2" ]; then
        mkdir -p "$third"
        curl -L --fail -o "$third/fetch.tar.gz" "$1"
        rm -rf "$third/fetch" && mkdir "$third/fetch"
        tar -xzf "$third/fetch.tar.gz" -C "$third/fetch"
        mv "$third/fetch/"* "$third/$2"
        rm -rf "$third/fetch" "$third/fetch.tar.gz"
    fi
}

# llama.cpp, pinned to the tag the desktop build uses.
fetch "https://github.com/ggml-org/llama.cpp/archive/refs/tags/$tag.tar.gz" "llama.cpp-$tag"
wants_vulkan=0
case " $backends " in *" vulkan "*) wants_vulkan=1 ;; esac
[ $snapdragon = 0 ] || wants_vulkan=1
if [ $wants_vulkan = 1 ]; then
    fetch "https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/tags/$vulkan_headers.tar.gz" "Vulkan-Headers-$vulkan_headers"
    fetch "https://github.com/KhronosGroup/SPIRV-Headers/archive/refs/tags/$spirv_headers.tar.gz" "SPIRV-Headers-$spirv_headers"
fi

# The commands that configure and build libltasr, as a script for sh: run here, or in the
# toolchain image, where the paths are those of the image ($1 is this folder there).
#   cmake_script <android folder> <ndk> <build dir> <abi> <backends> <glslc> <ndk host tag> <generator>
cmake_script() {
    root="$1" ndk_root="$2" build="$3" abi="$4" list="$5" glslc="$6" generator="$8"
    extra=""
    case " $list " in
        *" vulkan "*)
            # SPIRV-Headers is found as a CMake package: install its headers and config files.
            echo "cmake -S \"$root/native/third_party/SPIRV-Headers-$spirv_headers\" -B \"$build/spirv\" -G \"$generator\" -DSPIRV_HEADERS_ENABLE_TESTS=OFF -DCMAKE_INSTALL_PREFIX=\"$build/spirv-install\" >/dev/null"
            echo "cmake --install \"$build/spirv\" >/dev/null"
            extra="-DVulkan_INCLUDE_DIR=\"$root/native/third_party/Vulkan-Headers-$vulkan_headers/include\" -DVulkan_GLSLC_EXECUTABLE=\"$glslc\" -DSPIRV-Headers_DIR=\"$build/spirv-install/share/cmake/SPIRV-Headers\""
            ;;
    esac
    case " $list " in
        *" hexagon "*) extra="$extra -DHEXAGON_SDK_ROOT=\"\$HEXAGON_SDK_ROOT\" -DHEXAGON_TOOLS_ROOT=\"\$HEXAGON_TOOLS_ROOT\"" ;;
    esac
    semicolons="$(echo $list | tr ' ' ';')"
    echo "cmake -S \"$root/native\" -B \"$build/cmake\" -G \"$generator\" -DCMAKE_TOOLCHAIN_FILE=\"$ndk_root/build/cmake/android.toolchain.cmake\" -DANDROID_ABI=$abi -DANDROID_PLATFORM=android-$api -DANDROID_STL=c++_shared -DCMAKE_BUILD_TYPE=Release -DLLAMA_TAG=$tag -DLIVETRANS_BACKENDS=\"$semicolons\" $extra >\"$build/cmake.log\" 2>&1 || { tail -40 \"$build/cmake.log\"; exit 1; }"
    echo "cmake --build \"$build/cmake\" --target ltasr_all -j $jobs >\"$build/build.log\" 2>&1 || { grep -m5 -B2 -A8 -E 'error|Error' \"$build/build.log\" | tail -60; exit 1; }"
    # The C++ library all of them share, from the same NDK.
    echo "rm -f \"$build/cmake/lib/libc++_shared.so\""
    echo "cp \"$ndk_root/toolchains/llvm/prebuilt/$7/sysroot/usr/lib/$(triple_of "$abi")/libc++_shared.so\" \"$build/cmake/lib/\""
}

triple_of() {
    case "$1" in
        arm64-v8a) echo aarch64-linux-android ;;
        x86_64) echo x86_64-linux-android ;;
        *) echo "Unsupported ABI $1" >&2; exit 1 ;;
    esac
}

for abi in "$@"; do
    triple="$(triple_of "$abi")"
    rm -rf "$out/$abi"
    mkdir -p "$out/$abi" "$work/$abi"

    if [ $snapdragon = 1 ] && [ "$abi" = arm64-v8a ]; then
        list="hexagon opencl vulkan"
        build="$work/$abi/snapdragon"
        echo "== libltasr.so and llama.cpp ($abi, in $image: processor, $list)"
        command -v docker >/dev/null || { echo "--snapdragon needs Docker" >&2; exit 1; }
        mkdir -p "$build"
        # The image's own paths: the NDK (r29) and the Hexagon SDK come from its environment.
        # shellcheck disable=SC2016
        jobs=6 # the Linux machine Docker runs in has less memory than this one
        script="$(cmake_script /work '$ANDROID_NDK_ROOT' "/work/app/build/native/work/$abi/snapdragon" "$abi" "$list" '$ANDROID_NDK_ROOT/shader-tools/linux-x86_64/glslc' linux-x86_64 Ninja)"
        docker run --rm --platform linux/amd64 -u "$(id -u):$(id -g)" -e HOME=/tmp \
            -v "$here:/work" -w /work "$image" sh -c "set -e
$script"
    else
        build="$work/$abi/plain"
        generator="Unix Makefiles"
        if command -v ninja >/dev/null; then generator=Ninja; fi
        echo "== libltasr.so and llama.cpp ($abi: processor${backends:+, }$backends)"
        mkdir -p "$build"
        sh -c "set -e
$(cmake_script "$here" "$ndk" "$build" "$abi" "$backends" "$ndk/shader-tools/$host/glslc" "$host" "$generator")"
    fi
    # llama.cpp puts its libraries in bin/, libltasr and the C++ library are in lib/.
    for library in "$build/cmake/bin/"*.so "$build/cmake/lib/"*.so; do
        "$toolchain/bin/llvm-strip" --strip-unneeded -o "$out/$abi/$(basename "$library")" "$library"
    done
    # The NPU's op libraries are Hexagon code, already built without symbols; the DSP loads them
    # from the app's library folder (ltasr.cpp sets ADSP_LIBRARY_PATH).
    for library in "$build/cmake/llama.cpp/ggml/src/ggml-hexagon/"libggml-htp-v*.so; do
        if [ -f "$library" ]; then cp "$library" "$out/$abi/"; fi
    done

    echo "== liblivetrans.so ($abi)"
    upper="$(echo "$triple" | tr 'a-z-' 'A-Z_')"
    clang="$toolchain/bin/${triple}${api}-clang"
    export "CC_$(echo "$triple" | tr '-' '_')=$clang"
    export "AR_$(echo "$triple" | tr '-' '_')=$toolchain/bin/llvm-ar"
    export "CARGO_TARGET_${upper}_LINKER=$clang"
    export ANDROID_NDK_HOME="$ndk" ANDROID_NDK_ROOT="$ndk"
    # Pages of 16 KB, which Android 15 devices may use.
    export "CARGO_TARGET_${upper}_RUSTFLAGS=-C link-arg=-Wl,-z,max-page-size=16384"
    (cd "$here/rust" && CARGO_TARGET_DIR="$work/cargo" cargo build --release --lib --target "$triple")
    cp "$work/cargo/$triple/release/liblivetrans.so" "$out/$abi/liblivetrans.so"
done
ls -l "$out"/*/
