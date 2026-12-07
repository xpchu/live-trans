# live-trans

[English](README.md) | 简体中文

实时字幕翻译，支持 Mac 和 Windows：语音活动检测切分语句，Qwen3-ASR 量化版（0.6B 或 1.7B）流式识别，再由 Claude 或任何 OpenAI 兼容接口翻译，结果显示在置顶字幕窗口和终端里。

| | Mac（Apple 芯片） | Windows |
|---|---|---|
| 语音识别 | MLX 5-bit，本地运行 | llama.cpp Q8，本地运行 |
| 电脑声音 | Core Audio 进程音频截取（macOS 14.2 起，更早的系统用 ScreenCaptureKit） | WASAPI loopback |
| 字幕窗口 | 原生窗口 | Qt |

## 安装包

不想配 Python 环境的话，可以直接用打包好的程序。安装包里没有识别模型和 API Key：模型在首次使用时下载（见“识别模型”），Key 在设置窗口里填写。

**Mac：** 打开 `LiveTrans.dmg`，把 LiveTrans 拖进“应用程序”。本程序没有 Apple 开发者签名，在其他 Mac 上第一次打开会被拦截，需要到“系统设置 > 隐私与安全性”里点“仍要打开”。第一次使用时还要允许麦克风和录屏与系统录音权限，这两项权限属于 LiveTrans。重新构建后可能要再允许一次。

**Windows：** 运行 `LiveTrans-Setup.exe`。程序同样没有签名，SmartScreen 提示时选“更多信息 > 仍要运行”。

### 自己构建

先创建一个干净的环境并安装依赖，然后运行构建脚本。Windows 版只能在 Windows 上构建。

```bash
pip install -r requirements.txt -r requirements-build.txt
sh packaging/build_mac.sh          # Mac：生成 dist/LiveTrans.app 和 dist/LiveTrans.dmg
packaging\build_windows.bat        # Windows：生成 dist\LiveTrans\，装了 Inno Setup 6 时还会生成安装程序
```

Windows 的构建脚本会下载 llama.cpp 的 Vulkan 版一起打包。图标由 `packaging/make_icon.py` 生成。

## iPhone

`ios/` 里是一个独立的 Swift 版 iPhone App。它听麦克风，用 Core ML 在神经网络引擎上运行 Qwen3-ASR 0.6B，在手机本地识别，并在 App 内显示翻译字幕。字幕像 AI 客户端一样按会话保存在手机上，每个会话有自己的翻译上下文。换话题时可以边听边开新会话，也可以打开旧会话接着听。悬浮字幕通过画中画浮在其他 App 上面，开着悬浮字幕时切到后台也会继续听。翻译可以用 Claude、OpenAI 兼容接口，或 iPhone 自带的离线翻译（iOS 26 起）。需要 iOS 18 或更高版本。其他 App 的声音只能外放后由麦克风听到。

iPhone 版没有安装包，需要用 Mac 编译：

1. 从 App Store 安装 Xcode，并打开一次。
2. 打开 `ios/LiveTrans.xcodeproj`。
3. 在 Signing & Capabilities 里选择你的 Apple ID 作为 Team。免费 Apple ID 就可以，但 7 天后 App 会打不开，需要重新安装。如果 Xcode 提示包标识已被占用，改一个即可。
4. 连接 iPhone，在“设置 > 隐私与安全性”里打开开发者模式，然后点 Run。第一次还要在“设置 > 通用 > VPN 与设备管理”里信任你的开发者描述文件。

首次使用会下载约 1 GB。可以通过 hf-mirror.com 访问 Hugging Face，在中国大陆默认开启这个设置。Xcode 项目由 `project.yml` 通过 [XcodeGen](https://github.com/yonaskolb/XcodeGen) 生成。不需要手机的测试可以在 `ios/LiveTransCore` 里运行 `swift test`。

## 从源码运行

### Mac

```bash
conda create -y -n live-trans python=3.12
conda activate live-trans
pip install -r requirements.txt
conda env config vars set ANTHROPIC_API_KEY=...
conda deactivate; conda activate live-trans
```

首次运行会下载识别模型（约 1.7GB）。

### Windows

需要 64 位 Windows 和 [Miniconda](https://docs.conda.io/projects/miniconda/)。在 **Anaconda Prompt** 里运行：

```bat
winget install llama.cpp
conda create -y -n live-trans python=3.12
conda activate live-trans
pip install -r requirements.txt
conda env config vars set ANTHROPIC_API_KEY=...
conda deactivate
conda activate live-trans
```

装完 llama.cpp 后要重新打开 Anaconda Prompt，这样才能找到 `llama-server`。之后在 Anaconda Prompt 里双击或运行项目里的 `livetrans.bat` 即可启动。

首次运行会下载识别模型（约 2.5GB）。模型由程序自动启动的 `llama-server` 运行，日志在临时目录的 `live-trans-llama-server.log`，可以从中确认是否用上了显卡。如果字幕明显跟不上，多半是没有用上显卡，或者这台电脑跑这个模型太吃力。

## 运行

```bash
python -m livetrans                       # 首次运行：听麦克风，自动检测语言，翻译成简体中文
python -m livetrans --language en         # 指定源语言
python -m livetrans --target English      # 指定目标语言
python -m livetrans --list-devices        # 列出音频设备
python -m livetrans --device "设备名或序号"  # 指定麦克风
```

说话过程中，字幕会先显示未说完部分的译文并不断更新，一句结束后再定稿，所以字幕内容会变动。终端只输出定稿的译文。

字幕窗口保留历史记录（最近 500 条），可以用触控板或滚轮往回翻；翻回底部后恢复跟随最新字幕。

字幕窗口的操作：

- **移动：** 拖动顶部带短横线的那一条。
- **缩放：** 拖动四边或四角（右上角除外，那里是 ×），右下角有弧形标记。高度最小为一行译文。
- **关闭：** 鼠标移到字幕上时右上角会出现 ×，点它等于关掉“翻译字幕”，字幕窗口会关闭，识别也会暂停，但程序不退出。要重新打开，在设置窗口里打开这个开关，或在 Mac 上点 Dock 图标、在 Windows 上点托盘图标，识别会自动继续。如果退出时字幕是关着的，下次启动会先打开设置窗口。
- **设置窗口：** 右键菜单里的“设置…”；在 Mac 上点 Dock 图标也可以。声音、翻译、字幕的选项都在这里，API Key 和翻译服务也在这里填写。
- **右键菜单：**
  - 听什么：麦克风、电脑声音、麦克风设备、识别模型、暂停/继续
  - 翻译：翻译开关、边说边翻译、源语言、目标语言、翻译模型、思考强度
  - 字幕：显示原文、透明度、字号、颜色、清空、复制全部字幕、恢复默认位置和大小
  - 界面语言：默认简体中文，也可以选 English 或跟随系统，切换后立即生效（终端里的部分输出仍是中文）

相邻的短句会合并到一行显示，前提是合并后不超过约 20 个汉字或 40 个英文字符，并且放得下。

翻译时会把已定稿的字幕作为上下文发给翻译服务，累加到 50 句后删掉最旧的 80%，这样可以命中提示词缓存。切换目标语言时会清空这段上下文。

菜单和设置窗口里的选择会自动保存到 `settings.json`，删掉这个文件就恢复默认。在设置窗口里填写的 API Key 由系统加密保存（Mac 用钥匙串，Windows 用凭据管理器），优先于环境变量；旧版本留下的明文 `credentials.json` 会自动迁移并删除。如果系统密码库不可用，Key 不会被保存。Mac 上重新构建程序后，系统可能会再询问一次是否允许访问钥匙串。打包后的程序还会把错误信息写到 `live-trans.log`，字幕内容不会写入。这个文件夹在 Mac 上位于 `~/Library/Application Support/live-trans/`，在 Windows 上位于 `%APPDATA%\live-trans\`。命令行参数优先于保存的设置，但不会被保存。

按 Ctrl+C 退出。首次使用麦克风时，需要在“系统设置 > 隐私与安全性 > 麦克风”里允许当前终端。

### 听什么

右键菜单里可以分别打开或关闭**麦克风**和**电脑声音**，也可以用命令行指定：

```bash
python -m livetrans --source system    # 只听电脑声音
python -m livetrans --source both      # 两者都听，会混成一路识别
```

电脑声音不需要虚拟音频设备，也不影响声音输出。在 Mac 上第一次使用时要在“系统设置 > 隐私与安全性 > 录屏与系统录音”里允许当前终端，采集期间菜单栏会显示录制图标。macOS 14.2 起用 Core Audio 的进程音频截取，能听到所有 app 的声音（包括 FaceTime 通话），也不会像录屏那样让系统暂停通知。在“设置 > 声音 > 电脑声音”里可以只听选中的 app。

两者都听时，如果外放的声音被麦克风收进去，同一段话会被识别两遍，这时建议戴耳机。

### 识别模型

可以在设置窗口或右键菜单里随时切换，默认 1.7B。

| 模型 | Mac 下载 | Windows 下载 | 特点 |
|---|---|---|---|
| 0.6B | 约 0.8GB | 约 1GB | 速度约为 1.7B 的两倍，内存占用更少 |
| 1.7B | 约 1.7GB | 约 2.5GB | 更准，电脑够快时推荐 |

### 翻译模型和思考强度

模型列表从接口实时获取，新模型出来后不用更新程序，在设置窗口“翻译”页点“获取 / 刷新”或重新启动就能看到。点“测试”会用所选模型做一次很短的翻译，并显示是否可用、用时和错误原因。

思考强度是设置窗口里的滑块，字幕要快，推荐关闭思考。

- **Claude：** 接口会返回每个模型的能力，所以滑块只显示所选模型支持的档位。不能关闭思考的模型不显示“关闭”，默认用最低档；没有档位可选的模型不显示滑块。选中的模型下线时，会自动换成最新的 Haiku。
- **OpenAI 兼容接口：** 通过 `reasoning_effort` 设置（DeepSeek 关闭思考时用它自己的 `thinking` 参数）。接口不会说明每个模型支持哪些档位，所以显示全部档位；模型拒绝时自动改用服务默认，“测试”的结果也会提示。部分服务可能忽略这项设置。

### 翻译服务

默认用 Claude。也可以换成任何 OpenAI 兼容接口，比如 OpenAI、DeepSeek、Ollama。在设置窗口的“翻译”页里选择服务、填写地址、模型名和 Key，保存后立即生效。也可以用命令行：

```bash
export OPENAI_API_KEY=...       # 本地服务一般不需要
python -m livetrans --provider openai --openai-model 模型名 --openai-base-url https://服务地址/v1
```

命令行选项只对这一次运行有效。右键菜单里的“翻译模型”和“思考强度”只用于 Claude，OpenAI 兼容接口请在设置窗口里选。提示词缓存的效果取决于所用的服务。

## 常用选项

| 选项 | 默认值 | 说明 |
|---|---|---|
| `--asr-backend` | Apple 芯片用 `mlx`，其他用 `llama` | 语音识别方式 |
| `--asr-model` | 菜单里选的模型 | 指定其他识别模型，此时菜单里的“识别模型”不可用 |
| `--llama-server` | 从 PATH 查找 | `llama-server` 的路径 |
| `--ui` | Mac 用 `mac`，其他用 `qt` | 字幕窗口实现 |
| `--provider` | 设置里选的 | 翻译服务，`openai` 表示 OpenAI 兼容接口 |
| `--chunk-seconds` | `1.0` | 识别间隔，越小字幕越快，GPU 占用越高 |
| `--claude-model` | 菜单里选的 | 翻译模型 |
| `--glossary` | | 术语表文本文件，每行一条，如 `mantel board = 壁炉台` |
| `--effort` | 设置里选的 | 思考强度，`off` 表示关闭，也可以是 `low` 到 `max` |
| `--no-translate` | | 只识别，不翻译 |
| `--no-overlay` | | 不显示字幕窗口，只输出到终端 |
| `--file` | | 用音频文件代替麦克风，按实时速度播放，用于测试 |

## 测试

```bash
python -m pytest tests
```
