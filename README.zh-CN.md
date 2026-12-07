# LiveTrans

[English](README.md) | 简体中文

适用于 Mac、iPhone、Windows 和安卓的实时字幕和翻译。LiveTrans 听麦克风或设备正在播放的声音，用 [Qwen3-ASR](https://huggingface.co/Qwen/Qwen3-ASR-1.7B) 在设备上边说边识别，再用 Claude、任何 OpenAI 兼容接口或离线模型逐句翻译。字幕像聊天 app 的对话一样按会话保存，看视频或开会时还能浮在其他 app 上面。

音频不会离开设备。只有识别出的文字会发送出去，而且只发给你选择的翻译服务。

<p align="center">
  <img src="docs/screenshots/mac.png" width="100%" alt="全屏的 Mac 版 LiveTrans，上面浮着悬浮字幕">
</p>
<p align="center">
  <img src="docs/screenshots/windows.png" width="66%" alt="Windows 版">
  &nbsp;
  <img src="docs/screenshots/android.png" width="26%" alt="安卓版">
</p>

| | Mac | iPhone | Windows | 安卓 |
|---|---|---|---|---|
| 实现 | SwiftUI | SwiftUI | Rust + Tauri | Kotlin + Rust |
| 识别 | GPU（MLX）或神经网络引擎 | 神经网络引擎 | GPU（llama.cpp，Vulkan）或 CPU | 骁龙 NPU、GPU 或 CPU（llama.cpp） |
| 能听 | 麦克风、其他 app（全部或选定的）、或两者 | 麦克风 | 麦克风、电脑声音、或两者 | 麦克风、其他 app 的声音、或两者 |
| 离线翻译 | macOS 自带翻译（macOS 26） | iOS 自带翻译（iOS 26） | Qwen3.5 2B / 4B，或任意 GGUF 模型 | ML Kit |
| 悬浮字幕 | 浮在全屏视频上方的面板 | 画中画 | 置顶窗口 | 浮在其他 app 上方 |
| 系统要求 | macOS 15，Apple 芯片 | iOS 18 | Windows 10/11，64 位 | Android 10 |

## 安装

在 [Releases](../../releases) 页面下载对应系统的版本。安装包里都不含语音模型和 API Key：第一次开始听时下载模型，Key 在设置里填写。

- **Mac：** 打开磁盘映像，把 LiveTrans 拖进“应用程序”。这个 app 没有付费的苹果签名，第一次打开会被拦下：到“系统设置 > 隐私与安全性”里点“仍要打开”。LiveTrans 会请求麦克风权限，听其他 app 时还会请求“录屏与系统录音”权限。
- **Windows：** 运行 `LiveTrans-x.y.z-windows-x64-setup.exe`。同样没有签名，SmartScreen 弹出警告时，点“更多信息”>“仍要运行”。另外也提供免安装的 zip。
- **安卓：** 在手机上打开 APK，并允许从该来源安装。LiveTrans 会请求麦克风、通知（在后台听时用）、显示在其他应用上层（悬浮字幕）权限；听其他 app 时还会请求录制屏幕，但只用其中的声音。
- **iPhone：** `.ipa` 没有签名，需要用 [AltStore](https://altstore.io)、[SideStore](https://sidestore.io) 或 [Sideloadly](https://sideloadly.io) 这类侧载工具安装，它会用你自己的 Apple ID 签名。免费 Apple ID 的签名只有 7 天，所以每周要续签一次：AltStore 在同一 Wi-Fi 下的电脑上运行着 AltServer 时会自动续签；SideStore 做过一次设置后，只在手机上就能续签。一个免费 Apple ID 最多同时侧载 3 个 app。也可以用 Mac 自己编译，见[编译](#编译)。

## 使用

点**开始听**。第一次会提示下载语音模型；之后说话时就会出现字幕，原文小字在上，译文大字在下。没说完的那句会不断更新，说完后定下来。

- **会话：** 每个会话保存自己的字幕，也是独立的翻译上下文，翻译时能参考前面说过的内容。换话题时开个新会话，想接着之前的继续，就打开旧会话。
- **翻译开关：** “开始听”旁边的按钮可以打开或关闭翻译，听的过程中也能切换。关掉后只显示原文。
- **悬浮字幕：** 工具栏上的按钮会把最新几行字幕浮在其他 app 上面。右键可以调声音来源、模型、语言、外观等（安卓上在 app 里调）。
- **设置：** 说话语言和翻译语言、听什么、识别模型、翻译服务和 Key，以及悬浮字幕的样式。

### 语音模型

| | 模型 | 下载大小 |
|---|---|---|
| Mac，GPU | Qwen3-ASR 0.6B（4-bit）或 1.7B（8-bit），MLX | 约 0.7 / 2.5 GB |
| Mac 和 iPhone，神经网络引擎 | [Qwen3-ASR 0.6B](https://huggingface.co/xpchu/Qwen3-ASR-0.6B-CoreML-ANE) 或 [1.7B](https://huggingface.co/xpchu/Qwen3-ASR-1.7B-CoreML-ANE)，Core ML | 约 1.1 / 2.7 GB |
| Windows 和安卓 | Qwen3-ASR 0.6B 或 1.7B，GGUF Q8 | 约 1 / 2.5 GB |

0.6B 大约快一倍，1.7B 更准。Mac 上 GPU 更快，神经网络引擎耗电约为 GPU 的三分之一。模型从 Hugging Face 下载；打开相应设置时走 hf-mirror.com 镜像，在中国大陆默认打开。

### 翻译

- **Claude**（默认）或任何 **OpenAI 兼容接口**，比如 OpenAI、DeepSeek，或者 Ollama、LM Studio 这样的本地服务。在设置里填 Key、接口地址和模型，点“测试”会试翻一小句。想让字幕快，思考强度选关闭或最低档。
- **离线：** Mac 和 iPhone 用系统自带的翻译，安卓用谷歌的 ML Kit，Windows 用 llama.cpp 跑本地模型：Qwen3.5 2B（约需 2 GB 显存）或 4B（约需 3.5 GB），也可以用你自己的 GGUF 文件。离线翻译逐句进行，不如大模型自然。

API Key 由系统保存：Mac 和 iPhone 存在钥匙串，Windows 存在凭据管理器，安卓用 Keystore 里的密钥加密。

## 编译

### Mac 和 iPhone

两个 app 都在 `ios/` 里，Xcode 项目由 `ios/project.yml` 通过 [XcodeGen](https://github.com/yonaskolb/XcodeGen) 生成。

1. 安装 Xcode 和 XcodeGen（`brew install xcodegen`），然后在 `ios/` 里运行 `xcodegen`。
2. 打开 `ios/LiveTrans.xcodeproj`，在每个 target 的 Signing & Capabilities 里选你的 Apple ID 作为 Team。免费 Apple ID 就可以；装在 iPhone 上的话，7 天后要重新安装才能打开。如果 Xcode 提示包标识已被占用，改一个即可。
3. Mac 选 `LiveTransMac` scheme；iPhone 选 `LiveTrans` 并连上手机（打开开发者模式，并在“设置 > 通用 > VPN 与设备管理”里信任你的开发者描述文件），然后点 Run。

也可以用命令行编译 Mac 版：`xcodebuild -project ios/LiveTrans.xcodeproj -scheme LiveTransMac -configuration Release -destination 'platform=macOS,arch=arm64' -allowProvisioningUpdates ARCHS=arm64 build`。不需要设备的测试在 `ios/LiveTransCore` 里运行 `swift test`。

### Windows

见 [desktop/README.md](desktop/README.md)：一个 Rust 工作区，包含与平台无关的核心和 Tauri app。需要 Rust、Node.js 和 Visual Studio 的 C++ 编译工具，用 `npx @tauri-apps/cli build` 生成安装包。

### 安卓

见 [android/README.md](android/README.md)：用 JDK 21 和 Android NDK 通过 Gradle 编译；`build-native.sh` 编译 llama.cpp，加 `--snapdragon` 时会在高通的 Docker 镜像里编译 NPU 和 GPU 后端。

## 仓库结构

| 目录 | 内容 |
|---|---|
| `ios/` | Mac 和 iPhone app（SwiftUI）、共用的 `LiveTransCore` 包，以及把 Qwen3-ASR 转换给神经网络引擎用的 `tools/` |
| `desktop/` | Windows app：Rust 核心、人声检测、Tauri app |
| `android/` | 安卓 app，使用 `desktop/` 里的 Rust 核心 |

最早的 Python 版（Mac 和 Windows）保留在标签 [`python-final`](../../tree/python-final) 里。

## 许可证

代码采用 [MIT 许可证](LICENSE)。语音模型是阿里云通义千问团队的 Qwen3-ASR，采用 Apache-2.0；转换后的神经网络引擎模型也是 Apache-2.0。app 用到的各个库保留各自的许可证，包括 llama.cpp、MLX、speech-swift、Tauri 和 Silero VAD。
