# LiveTrans for Android

Live speech → subtitles → translation on an Android phone (Android 10 and later), with sessions
like the iPhone app, floating subtitles over other apps, and the sound of other apps as a source.

## Layout

```
android/
  app/        Kotlin + Jetpack Compose: screens, microphone and MediaProjection, ML Kit, Keystore
    src/main/java/app/livetrans/
      Native.kt            the JNI boundary (commands in, JSON events out)
      Model.kt             what the screens show, kept up to date from the engine's events
      MainActivity.kt      permissions, MediaProjection consent, debug commands
      MainScreen.kt        sessions drawer, subtitles, Start/Stop with the translation switch
      SettingsScreen.kt    settings
      ListeningService.kt  foreground service: AudioRecord for the microphone and other apps' sound
      Overlay.kt           floating subtitles (SYSTEM_ALERT_WINDOW)
      DeviceTranslator.kt  "本机翻译（离线）" with Google ML Kit
      ApiKeys.kt           API keys encrypted with an Android Keystore AES-GCM key
  rust/       liblivetrans.so: the engine, over desktop/core and desktop/vad (path dependencies)
    src/engine.rs          a port of desktop/app/src/engine.rs: sessions, listening, translation
    src/asr.rs             Qwen3-ASR through libltasr, opened at run time
    src/compute.rs         where it runs: NPU, GPU or processor, and what to try when one fails
    src/device_translation.rs  the core's TranslationService answered by ML Kit in Kotlin
    src/lib.rs             JNI functions
    tests/                 the same code on a Mac with a real model (see below)
  native/     libltasr.so: llama.cpp (libllama + libmtmd) in this process, and ltasr.cpp/h,
              a small C API that does what llama-server does for one transcription, and picks
              the device (Snapdragon NPU, GPU or processor) it runs on
  build-native.sh          builds both libraries for each ABI; Gradle runs it
```

```
 Compose UI ──command(name, json)──▶ liblivetrans (Rust) ──dlopen──▶ libltasr (C++/llama.cpp)
     ▲          pushAudio(float[])        │ desktop/core: VAD decisions, streaming window,
     └──── onEvent(name, json) ◀──────────┘ segmenter, translator, sessions, settings, i18n
                translate(id,…) ──▶ ML Kit ──▶ translationDone(id,…)
```

The provider value `local` means on-device translation here (ML Kit), where on the desktop it is a
local llama.cpp model: the core's settings accept only `claude`, `openai` and `local`.

## Building

Needs the Android SDK with platform `android-36.1` and NDK `30.0.16248370`, CMake, JDK 17–21
(Gradle 9.9 does not run on JDK 25), and Rust with `rustup target add aarch64-linux-android
x86_64-linux-android`.

```
cd android
JAVA_HOME=/opt/homebrew/opt/openjdk@21 ./gradlew assembleDebug      # or assembleRelease
JAVA_HOME=… ./gradlew assembleDebug -PnativeAbis=arm64-v8a,x86_64    # also for x86_64 emulators
```

`build-native.sh` downloads llama.cpp `b12143` (the tag the desktop build uses) into
`native/third_party/`, with Vulkan-Headers and SPIRV-Headers for the Vulkan backend.

### Signing a release

`assembleRelease` signs with the debug key, so a build from this computer installs for testing.
The release workflow (`.github/workflows/release.yml`, on a `v*` tag) signs with the project's
release key instead, and stops if the key is missing; a release is never signed with the debug key.
`app/build.gradle.kts` uses the release key whenever these are in the environment:
`ANDROID_KEYSTORE` (the keystore file), `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` and
`ANDROID_KEY_PASSWORD`.

To set up a key for a fork, once (keep the keystore and its password safe and out of the
repository: every update of the app must be signed with the same key):

```
keytool -genkeypair -v -storetype PKCS12 -keystore livetrans-release.p12 -alias livetrans \
    -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=LiveTrans"
base64 -i livetrans-release.p12 | gh secret set ANDROID_KEYSTORE_BASE64
gh secret set ANDROID_KEYSTORE_PASSWORD   # asks for the password given to keytool
gh variable set ANDROID_KEY_ALIAS --body livetrans   # a variable: as a secret it would be masked in logs
gh secret set ANDROID_KEY_PASSWORD        # the same password (PKCS12 has one for both)
```

`keytool -list -v -keystore livetrans-release.p12` shows the certificate's SHA-256 fingerprint,
which `apksigner verify --print-certs` prints for a signed APK. To sign a release build here:
`ANDROID_KEYSTORE=$PWD/livetrans-release.p12 ANDROID_KEYSTORE_PASSWORD=… ANDROID_KEY_ALIAS=livetrans
ANDROID_KEY_PASSWORD=… ./gradlew assembleRelease`. CI builds of other pushes use the debug key.

## NPU and GPU

Qwen3-ASR can run on the Snapdragon NPU (Hexagon, through FastRPC), on a GPU (OpenCL on Adreno,
Vulkan on others) or on the processor. Settings → 语音识别 → **运行在 / Runs On**: 自动 / Automatic
(the default), NPU, GPU, CPU.

### Building

llama.cpp is built as shared libraries with every ggml backend in a module of its own
(`GGML_BACKEND_DL`), so that a backend that can't load on a phone (no `libOpenCL.so`, no FastRPC,
an old Vulkan driver) is left out instead of stopping the app:

```
JAVA_HOME=… ./gradlew assembleRelease -Psnapdragon   # NPU + OpenCL + Vulkan + CPU (needs Docker)
JAVA_HOME=… ./gradlew assembleRelease                # Vulkan + CPU, with the NDK on this computer
LIVETRANS_BACKENDS= ./gradlew assembleRelease        # CPU only
```

`-Psnapdragon` runs `build-native.sh --snapdragon`, which builds llama.cpp for arm64-v8a inside
Qualcomm's toolchain image `ghcr.io/snapdragon-toolchain/arm64-android:v0.8` (`docker run
--platform linux/amd64`; about 10 GB, under Rosetta on Apple silicon; the first build takes about
ten minutes). The image has the Hexagon SDK 6.7 (which builds the NPU's op libraries
`libggml-htp-v73/v75/v79/v81/v85.so`, Hexagon code the DSP loads), the OpenCL headers and NDK r29.
Without it, the NDK here (r30) builds the processor and Vulkan backends; that needs a C++ compiler
for this computer too, since Vulkan's shader generator runs here. The Rust library is always built
with the NDK here.

Two NDKs in one APK are fine because nothing C++ crosses between them: everything that shares C++
types and exceptions (libltasr, libllama, libmtmd, libggml*, and `libc++_shared.so`, copied from
the same NDK) comes from one NDK, and `liblivetrans.so` (Rust, NDK r30) talks to libltasr only
through its C functions and to the system only through Bionic's C ABI, at API level 29 for both.

What goes into `lib/arm64-v8a/` (sizes compressed in the APK):

| library | what | APK |
| --- | --- | --- |
| libltasr, libllama, libmtmd, libggml, libggml-base, libc++_shared | the model and its audio encoder | 3.1 MB |
| libggml-cpu | processor (ARMv8.2 dot product, fp16) | 0.4 MB |
| libggml-vulkan | GPUs through Vulkan (every shader variant built in) | 6.0 MB |
| libggml-opencl | Adreno through OpenCL (kernels built in, compiled on the phone) | 0.9 MB |
| libggml-hexagon + libggml-htp-v73…v85 | the NPU: the host side, and one op library per Hexagon version | 3.1 MB |
| liblivetrans | the Rust engine | 8.3 MB |

With ML Kit's 7 MB, the arm64 release APK is 32 MB with `-Psnapdragon`, against 21 MB for the
processor only before. Vulkan is the largest part; `LIVETRANS_BACKENDS=` leaves it out of a plain
build, and a Snapdragon build without it would mean removing it from the list in build-native.sh.

### Choosing at run time

`lt_asr_devices` (native/ltasr.cpp) loads the modules that are there from the app's library folder
(`libggml-cpu.so` first, then hexagon, opencl, vulkan), after setting `ADSP_LIBRARY_PATH` to that
folder so FastRPC finds `libggml-htp-v*.so`, and lists the devices: `HTP0` (kind npu),
`GPUOpenCL` and `Vulkan0` (gpu), `CPU`. The app reads them in the background when it starts.
`lt_asr_load_on` loads the model with all its layers on one device and the audio encoder (mtmd) on
the same device; operations a device lacks run on the processor (ggml's scheduler).

`compute.rs` turns the choice into devices to try in turn, always ending with the processor:
Automatic tries the NPU, then GPUs (OpenCL before Vulkan), then the CPU; NPU or GPU tries those,
then the CPU. A device counts only after loading and a first transcription of a second of near
silence whose reply starts as Qwen3-ASR's do (`language …`), so a driver that computes nonsense
fails there and not in the subtitles. What fails is written to `files/compute.json` with why, and
skipped until chosen again in Settings. A driver that aborts the process can't be caught, so: compute.json names the device being tried until it has worked, and
names the device in use while the model is loaded, which the next start checks against
ApplicationExitInfo (`REASON_CRASH_NATIVE`, Android 11+). A transcription error on the NPU or GPU
also leaves that device out from the next start.

Settings shows which choices this phone can make (unavailable ones are greyed with why: not in this
build, not supported on this phone, none found, failed or crashed last time) and the device in
use; the main screen shows it under the controls while listening. `adb logcat -s LiveTrans llama`
shows the devices found, every attempt with its timing, the layers offloaded, and the NPU's
Hexagon version.

### What to test on a Snapdragon phone

None of this has run on a Snapdragon phone yet; the emulator only shows the fallback.

1. **FastRPC and the CDSP from an app.** On stock ROMs an untrusted app may open
   `libcdsprpc.so` only if the vendor lists it in `/vendor/etc/public.libraries.txt` (the manifest
   asks for it with `uses-native-library`), may need SELinux to allow it the `/dev/fastrpc-cdsp`
   (or `-secure`) node, and must be allowed an unsigned protection domain on the DSP (the backend
   asks for `DSPRPC_CONTROL_UNSIGNED_MODULE`; Snapdragon 8 Gen 2 and later normally allow it).
   Look in logcat for `ggml-hex:` lines and for `avc: denied` lines mentioning `fastrpc`, `cdsp`
   or `vendor_dsp`. Also check that the DSP really loads `libggml-htp-vNN.so` from the app's
   library folder (`ADSP_LIBRARY_PATH`); the APK must keep `useLegacyPackaging = true` so the
   libraries are extracted to files.
2. **Which HTP version is picked.** logcat `ggml-hex: Hexagon Arch version vNN`, and the line
   `devices: … NPU Hexagon vNN`: v73 Snapdragon 8 Gen 2, v75 8 Gen 3, v79 8 Elite, v81 8 Elite
   Gen 5. Older chips (v68/v69, Snapdragon 888 / 8 Gen 1) are capped to v73 by the backend and are
   expected to fail, which should fall back.
3. **Speed against the CPU.** Run the same WAV with each choice (`updateSettings` doesn't hold
   this choice; use Settings, or `setCompute` through the debug intent:
   `--es command setCompute --es args '{"preference":"npu"}'`), then `startFile`, and compare the
   `asr: … of audio in … s` lines, and the battery and heat over ten minutes of listening. The
   NPU runs at `GGML_HEXAGON_POWER_MODE` default (burst); a sustained mode may be kinder.
4. **Which of Qwen3-ASR's operations fall back to the CPU.** With `GGML_HEXAGON_VERBOSE=1` (or
   `GGML_HEXAGON_PROFILE=1`) in the environment (for example `setenv` in a debug build before
   the first `lt_asr_devices`), the backend logs each op it runs; anything not there runs on the
   CPU. Expect the audio encoder's convolutions and some norms; check that the Q8_0 matrix
   multiplications of both the decoder and the encoder are on the NPU, and look at `offloaded
   N/N layers` and `CLIP using … backend`.
5. **The results are right**: the same text as on the CPU for `zh.wav`/`en.wav`, on the NPU, on
   OpenCL and on Vulkan (Adreno's Vulkan driver is known to differ from its OpenCL one).
6. **Fallback on a phone that says no**: on a phone without an NPU, or with FastRPC denied, the
   NPU choice is greyed and Automatic goes on to the GPU without a notice; choosing NPU by hand
   then shows a notice and recognizes on the next device.

## Tests

On the Mac, with a llama.cpp build for the Mac and the 0.6B model:

```
cmake -S native -B /tmp/ltasr-mac -DCMAKE_BUILD_TYPE=Release && cmake --build /tmp/ltasr-mac --target ltasr
cd rust
LIVETRANS_LTASR=/tmp/ltasr-mac/libltasr.dylib LIVETRANS_ASR_MODEL=…/Qwen3-ASR-0.6B-Q8_0.gguf \
LIVETRANS_ASR_MMPROJ=…/mmproj-Qwen3-ASR-0.6B-Q8_0.gguf LIVETRANS_WAV=speech.wav \
cargo test --release -- --nocapture --test-threads 1
```

On a device or emulator, debug builds take commands through an intent, for example to play a
16 kHz WAV file into the recognizer exactly as the microphone would be:

```
adb shell "cat /data/local/tmp/zh.wav | run-as app.livetrans sh -c 'cat > files/zh.wav'"
adb shell "am start -n app.livetrans/.MainActivity --es command startFile --es args '{\"path\":\"/data/user/0/app.livetrans/files/zh.wav\"}'"
adb logcat -s LiveTrans     # each recognition step, with its timing
```

Other commands: `updateSettings` (a JSON patch of settings.json), `setTranslate`, `newSession`,
`stop`, `downloadModel`, `play` (plays a file as media, to test "other apps' sound"),
`showSettings`.
