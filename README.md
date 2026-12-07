# LiveTrans

English | [简体中文](README.zh-CN.md)

Live subtitles and translation for Mac, iPhone, Windows and Android. LiveTrans listens to the microphone or to the sound your device is playing, recognizes speech on the device with [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) as it is spoken, and translates each sentence with Claude, any OpenAI-compatible service, or an offline model. Subtitles are kept in sessions, like the conversations of a chat app, and can float above other apps while you watch a video or join a call.

Audio never leaves the device. Only the recognized text is sent, and only to the translation service you choose.

<p align="center">
  <img src="docs/screenshots/mac.png" width="100%" alt="LiveTrans on a Mac in full screen, with floating subtitles over it">
</p>
<p align="center">
  <img src="docs/screenshots/windows.png" width="66%" alt="The Windows app">
  &nbsp;
  <img src="docs/screenshots/android.png" width="26%" alt="The Android app">
</p>

| | Mac | iPhone | Windows | Android |
|---|---|---|---|---|
| App | SwiftUI | SwiftUI | Rust + Tauri | Kotlin + Rust |
| Recognition | GPU (MLX) or Neural Engine | Neural Engine | GPU (llama.cpp, Vulkan) or CPU | Snapdragon NPU, GPU or CPU (llama.cpp) |
| Listens to | Microphone, other apps (all or chosen ones), or both | Microphone | Microphone, computer sound, or both | Microphone, other apps' sound, or both |
| Offline translation | macOS translation (macOS 26) | iOS translation (iOS 26) | Qwen3.5 2B / 4B, or any GGUF model | ML Kit |
| Floating subtitles | Panel above full-screen videos | Picture in Picture | Always-on-top window | Overlay above other apps |
| Requires | macOS 15, Apple silicon | iOS 18 | Windows 10/11, 64-bit | Android 10 |

## Install

Download the app for your system from the [Releases](../../releases) page. None of them include a speech model or an API key: the model is downloaded the first time you start listening, and a key is entered in Settings.

- **Mac:** Open the disk image and drag LiveTrans to Applications. The app has no paid Apple signature, so the first launch is blocked: open System Settings > Privacy & Security and click "Open Anyway". LiveTrans asks for the microphone, and for Screen & System Audio Recording when it listens to other apps.
- **Windows:** Run `LiveTrans-x.y.z-windows-x64-setup.exe`. It is not signed either, so when SmartScreen warns you, choose "More info" > "Run anyway". A portable zip is also provided.
- **Android:** Open the APK on the phone and allow installing from that source. LiveTrans asks for the microphone, for notifications (while it listens in the background), for displaying over other apps (floating subtitles) and, to hear other apps, for recording the screen; only the sound is used.
- **iPhone:** The `.ipa` is unsigned. Install it with a sideloading tool such as [AltStore](https://altstore.io), [SideStore](https://sidestore.io) or [Sideloadly](https://sideloadly.io), which signs it with your own Apple ID. With a free Apple ID the signature lasts 7 days, so the app has to be refreshed weekly: AltStore does this by itself while AltServer runs on a computer on the same Wi-Fi, and SideStore does it on the phone alone after a one-time setup. A free Apple ID can sideload up to 3 apps. Or build it with a Mac as described under [Building](#building).

## Using it

Press **Start Listening**. The first time, LiveTrans offers to download the speech model; afterwards subtitles appear as people speak, the original text small and the translation large below it. The unfinished sentence keeps updating and is settled when the sentence ends.

- **Sessions:** Each session keeps its subtitles and is its own translation context, so the translator knows what was said before. Start a new one when the topic changes; open an old one to carry on.
- **Translation switch:** The button beside Start Listening turns translation on and off, also while listening, for subtitles in the original language only.
- **Floating subtitles:** The toolbar button shows the latest lines above other apps. Right-click (on Android, use the app) for the source, model, languages, appearance and more.
- **Settings:** Speech and target languages, what to listen to, the recognition model, the translation service and its key, and the floating subtitles' look.

### Speech models

| | Model | Download |
|---|---|---|
| Mac, GPU | Qwen3-ASR 0.6B (4-bit) or 1.7B (8-bit), MLX | about 0.7 / 2.5 GB |
| Mac and iPhone, Neural Engine | [Qwen3-ASR 0.6B](https://huggingface.co/xpchu/Qwen3-ASR-0.6B-CoreML-ANE) or [1.7B](https://huggingface.co/xpchu/Qwen3-ASR-1.7B-CoreML-ANE), Core ML | about 1.1 / 2.7 GB |
| Windows and Android | Qwen3-ASR 0.6B or 1.7B, GGUF Q8 | about 1 / 2.5 GB |

The 0.6B model is about twice as fast; 1.7B is more accurate. On a Mac the GPU is faster and the Neural Engine uses about a third of the energy. Models come from Hugging Face, through hf-mirror.com when that setting is on (the default in mainland China).

### Translation

- **Claude** (default) or any **OpenAI-compatible** service, such as OpenAI, DeepSeek, or a local server like Ollama or LM Studio. Enter the key, URL and model in Settings; "Test" tries one short translation. For quick subtitles, keep thinking off or at its lowest level.
- **Offline:** the system's own translation on Mac and iPhone, Google ML Kit on Android, and on Windows a local model run by llama.cpp: Qwen3.5 2B (about 2 GB of graphics memory) or 4B (about 3.5 GB), or your own GGUF file. Offline translation works sentence by sentence and reads less naturally than a large model.

API keys are stored by the system: Keychain on Mac and iPhone, Credential Manager on Windows, an Android Keystore key on Android.

## Building

### Mac and iPhone

Both apps are in `ios/`; the Xcode project is generated from `ios/project.yml` with [XcodeGen](https://github.com/yonaskolb/XcodeGen).

1. Install Xcode and XcodeGen (`brew install xcodegen`), then run `xcodegen` in `ios/`.
2. Open `ios/LiveTrans.xcodeproj` and, under Signing & Capabilities, choose your Apple ID as the team for each target. A free Apple ID works; on an iPhone the app then stops opening after 7 days until it is installed again. Change the bundle identifiers if Xcode says they are taken.
3. Choose the `LiveTransMac` scheme for the Mac, or `LiveTrans` with your iPhone connected (Developer Mode on, and your developer profile trusted in Settings > General > VPN & Device Management), and press Run.

From the command line, the Mac app builds with `xcodebuild -project ios/LiveTrans.xcodeproj -scheme LiveTransMac -configuration Release -destination 'platform=macOS,arch=arm64' -allowProvisioningUpdates ARCHS=arm64 build`. The tests that need no device run with `swift test` in `ios/LiveTransCore`.

### Windows

See [desktop/README.md](desktop/README.md): a Rust workspace with a platform-independent core and the Tauri app. It needs Rust, Node.js and the Visual Studio C++ build tools, and builds an installer with `npx @tauri-apps/cli build`.

### Android

See [android/README.md](android/README.md): Gradle with JDK 21 and the Android NDK; `build-native.sh` builds llama.cpp, and with `--snapdragon` the NPU and GPU backends in Qualcomm's Docker image.

## Repository

| Folder | What it is |
|---|---|
| `ios/` | The Mac and iPhone apps (SwiftUI), the shared `LiveTransCore` package, and `tools/` to convert Qwen3-ASR for the Neural Engine |
| `desktop/` | The Windows app: Rust core, voice detection, Tauri app |
| `android/` | The Android app, using the Rust core from `desktop/` |

The first version, a Python app for Mac and Windows, is kept at the tag [`python-final`](../../tree/python-final).

## License

The code is under the [MIT License](LICENSE). The speech models are Qwen3-ASR by the Qwen team at Alibaba Cloud, under Apache-2.0, as are the converted Neural Engine models. Libraries used by the apps keep their own licenses, among them llama.cpp, MLX, speech-swift, Tauri and Silero VAD.
