"""The interface language. The Chinese text in the code doubles as the key to its translation."""
import locale
import sys

ENGLISH = {
    # Status and messages
    "⏸ 已暂停": "⏸ Paused",
    "● 正在播放音频文件": "● Playing an audio file",
    "● 正在听：{sources}": "● Listening to: {sources}",
    "○ 没有在听": "○ Not listening",
    "已暂停": "Paused",
    "没有在听：右键点字幕，选择麦克风或电脑声音": "Not listening: right-click the subtitles and choose Microphone or Computer Audio",
    "麦克风没有声音：请检查系统的麦克风权限和所选设备": "No sound from the microphone: check the system's microphone permission and the selected device",
    "正在加载语音识别模型 {size}（首次使用要下载约 {download}，请稍候）…": "Loading speech recognition model {size} (the first use downloads about {download}, please wait)…",
    "无法加载模型 {size}：{error}": "Could not load model {size}: {error}",
    "字幕已停止": "Subtitles stopped",
    "不翻译": "No translation",
    "[未翻译]": "[Not translated]",
    "翻译出错：{error}": "Translation error: {error}",
    "翻译失败：{error}": "Translation failed: {error}",
    "翻译被模型拒绝": "The model declined to translate this",
    # Audio
    "无法打开麦克风 {device}：{error}": "Could not open microphone {device}: {error}",
    "找不到可以采集声音的显示器": "No display found to capture sound from",
    "无法采集电脑声音：{error}": "Could not capture computer audio: {error}",
    "启动电脑声音采集超时": "Timed out starting computer audio capture",
    "无法采集电脑声音，请在“系统设置 > 隐私与安全性 > 录屏与系统录音”中允许本程序": "Could not capture computer audio. Allow this app in System Settings > Privacy & Security > Screen & System Audio Recording",
    # Speech recognition
    "找不到 llama-server。请先安装 llama.cpp（Windows：winget install llama.cpp），或用 --llama-server 指定路径。": "llama-server not found. Install llama.cpp (on Windows: winget install llama.cpp) or give its path with --llama-server.",
    "llama-server 启动失败，请查看日志：{log}": "llama-server failed to start, see the log: {log}",
    "llama-server 启动超时，请查看日志：{log}": "llama-server timed out starting, see the log: {log}",
    "正在加载语音识别模型 {size}（首次使用要为神经网络引擎编译，约需 1 分钟）…": "Loading speech recognition model {size} (the first use compiles it for the Neural Engine, about a minute)…",
    "找不到神经网络引擎用的模型：{path}": "Neural Engine models not found: {path}",
    "找不到 {path}，请先运行 packaging/build_helpers.sh": "{path} not found. Run packaging/build_helpers.sh first.",
    "识别程序意外退出": "The recognizer quit unexpectedly",
    "神经网络引擎加载模型超时": "Timed out loading the models on the Neural Engine",
    # Translation services
    "Claude API Key 无效，请在设置里检查。": "The Claude API key is invalid. Check it in Settings.",
    "还没有填写 Claude API Key，请在设置里填写。": "No Claude API key yet. Enter it in Settings.",
    "找不到 Claude 模型：{model}": "Claude model not found: {model}",
    "Claude API 请求无效：{error}": "Invalid Claude API request: {error}",
    "还没有填写 API Key 或接口地址，请在设置里填写。": "No API key or service URL yet. Enter them in Settings.",
    "OpenAI 兼容接口的 API Key 无效，请在设置里检查。": "The API key for the OpenAI-compatible service is invalid. Check it in Settings.",
    "找不到模型或接口地址不对：{model}": "Model not found, or the service URL is wrong: {model}",
    "OpenAI 兼容接口请求无效：{error}": "Invalid request to the OpenAI-compatible service: {error}",
    "还没有填写 OpenAI 兼容接口的模型名，请在设置里填写。": "No model name for the OpenAI-compatible service yet. Enter it in Settings.",
    # Choices
    "跟随系统": "Same as system",
    "自动检测": "Auto-detect",
    "{name}（推荐）": "{name} (recommended)",
    "关闭（推荐）": "Off (recommended)",
    "低": "Low",
    "中": "M",
    "中等": "Medium",
    "极低": "Minimal",
    "服务默认": "Service default",
    "高": "High",
    "很高": "Very high",
    "最高": "Max",
    "0.6B（更快）": "0.6B (faster)",
    "1.7B（更准）": "1.7B (more accurate)",
    "OpenAI 兼容接口": "OpenAI-compatible",
    "不透明": "Opaque",
    "小": "XS",
    "较小": "S",
    "大": "L",
    "特大": "XL",
    "白色": "White",
    "黄色": "Yellow",
    "青色": "Cyan",
    "绿色": "Green",
    "系统默认": "System default",
    # Menu and settings
    "听什么": "Listen to",
    "麦克风": "Microphone",
    "电脑声音": "Computer Audio",
    "麦克风设备": "Microphone Device",
    "识别模型": "Recognition Model",
    "运行在": "Run On",
    "GPU（更快）": "GPU (faster)",
    "神经网络引擎（省电）": "Neural Engine (saves power)",
    "继续识别": "Resume",
    "暂停识别": "Pause",
    "翻译": "Translation",
    "翻译字幕": "Translate Subtitles",
    "显示字幕": "Show Subtitles",
    "字幕已关闭，识别已暂停。点这个图标可以重新打开。": "Subtitles are closed and listening is paused. Click this icon to open them again.",
    "边说边翻译": "Translate While Speaking",
    "源语言": "Source Language",
    "翻译成": "Translate To",
    "翻译模型": "Translation Model",
    "字幕": "Subtitles",
    "显示原文": "Show Original Text",
    "背景透明度": "Background Opacity",
    "字号": "Text Size",
    "文字颜色": "Text Color",
    "清空字幕": "Clear Subtitles",
    "复制全部字幕": "Copy All Subtitles",
    "恢复默认位置和大小": "Reset Position and Size",
    "界面语言": "Interface Language",
    "设置…": "Settings…",
    "退出": "Quit",
    "声音": "Sound",
    "关于": "About",
    "状态": "Status",
    "语音识别": "Speech Recognition",
    "本地模型": "Local Model",
    "系统权限": "System Permissions",
    "麦克风权限": "Microphone Permission",
    "录屏与系统录音权限": "Screen & System Audio Recording",
    "打开": "Open",
    "翻译服务": "Translation Service",
    "服务": "Service",
    "接口地址": "Service URL",
    "https://服务地址/v1": "https://example.com/v1",
    "模型名": "Model Name",
    "服务里的模型名称": "The model's name on the service",
    "本地服务一般不需要": "Usually not needed for local services",
    "模型": "Model",
    "思考强度": "Thinking Effort",
    "模型列表": "Model List",
    "获取 / 刷新": "Get / Refresh",
    "模型测试": "Model Test",
    "测试": "Test",
    "结果": "Result",
    "已获取 {count} 个模型": "Got {count} models",
    "（“翻译字幕”还没打开，打开后才会翻译）": " (\"Translate Subtitles\" is still off. Turn it on to translate.)",
    "正在获取模型…": "Getting models…",
    "获取模型失败：{error}": "Could not get models: {error}",
    "正在测试…": "Testing…",
    "不可用：{error}": "Not available: {error}",
    "可用，用时 {seconds} 秒：{reply}": "Available, took {seconds} s: {reply}",
    "（这个模型不接受所选的思考强度，已改用服务默认）": " (this model does not accept the selected thinking effort, so the service default was used)",
    "字幕要快，推荐关闭思考。接口不会说明每个模型支持哪些档位，如果模型拒绝所选档位，会自动改用服务默认。部分服务可能忽略这项设置。识别在本机进行；识别出的文字会发给所选的翻译服务。API Key 由系统加密保存在这台电脑上。": "For fast subtitles, turning thinking off is recommended. The service does not say which levels each model supports, so if a model refuses the selected level, the service default is used instead. Some services may ignore this setting. Recognition runs on this computer; the recognized text is sent to the selected translation service. API keys are stored on this computer, encrypted by the system.",
    "服务提供的模型": "Models on the Service",
    "已从环境变量 {variable} 读取": "Read from the {variable} environment variable",
    "外观": "Appearance",
    "内容和位置": "Content and Position",
    "历史字幕": "Subtitle History",
    "复制全部": "Copy All",
    "屏幕上的字幕": "Subtitles on Screen",
    "清空": "Clear",
    "字幕窗口": "Subtitle Window",
    "版本": "Version",
    "设置和日志": "Settings and Logs",
    "打开文件夹": "Open Folder",
    "听哪些 app": "Hear Apps",
    "所有 app": "All Apps",
    "选中的 app": "Chosen Apps",
    "{name}（正在出声）": "{name} (playing)",
    "App 列表": "App List",
    "刷新": "Refresh",
    "这里列出正在使用声音的 app。还没打开的 app，等它出声后点“刷新”再勾选。FaceTime 通话的声音算在 FaceTime 里。": "These are the apps using audio now. For an app that is not open yet, click Refresh once it plays sound, then tick it. FaceTime call audio counts as FaceTime.",
    "两者都听时，外放的声音可能被麦克风收进去，同一段话会识别两遍，建议戴耳机。": "When listening to both, the microphone may pick up your speakers and the same speech is recognized twice. Headphones are recommended.",
    "两种都在本机运行。首次使用某个模型时要下载，切换时字幕会暂停片刻。": "Both run on this computer. A model is downloaded the first time it is used, and subtitles pause briefly while switching.",
    "都在本机运行。神经网络引擎耗电约为 GPU 的三分之一，适合用电池时。切换时字幕会暂停片刻。": "Everything runs on this computer. The Neural Engine uses about a third of the GPU's energy, which suits running on battery. Subtitles pause briefly while switching.",
    "没有声音或听不到电脑声音时，到这里确认已经允许本程序。": "If there is no sound or computer audio is not heard, check here that this app is allowed.",
    "边说边翻译会让字幕更快出现，但会多发一些请求。": "Translating while speaking makes subtitles appear sooner, but sends more requests.",
    "字幕要快，推荐关闭思考。有些模型不能关闭思考，这时就不提供这一项。识别在本机进行；识别出的文字会发给所选的翻译服务。API Key 由系统加密保存在这台电脑上。": "For fast subtitles, turning thinking off is recommended. Some models cannot turn it off, and then the option is not offered. Recognition runs on this computer; the recognized text is sent to the selected translation service. API keys are stored on this computer, encrypted by the system.",
    "无法加密保存 API Key，这次没有保存：{error}": "Could not store the API key securely, so it was not saved: {error}",
    "按住字幕顶部可以移动，拖动四边或四角可以缩放，右键可以打开菜单。": "Drag the top of the subtitles to move them, drag an edge or corner to resize, and right-click for the menu.",
    # Windows
    "LiveTrans 设置": "LiveTrans Settings",
    # The Mac menu bar
    "隐藏 LiveTrans": "Hide LiveTrans",
    "退出 LiveTrans": "Quit LiveTrans",
    "编辑": "Edit",
    "撤销": "Undo",
    "重做": "Redo",
    "剪切": "Cut",
    "拷贝": "Copy",
    "粘贴": "Paste",
    "全选": "Select All",
    "窗口": "Window",
    "最小化": "Minimize",
    "关闭": "Close",
}

_language = "zh"


def system_language():
    """"zh" if the system's own language is Chinese, otherwise "en"."""
    # Double-clicked apps often have no LANG variable, so ask the system itself.
    if sys.platform == "darwin":
        from Foundation import NSLocale

        preferred = NSLocale.preferredLanguages()
        name = str(preferred[0]) if preferred else ""
    elif sys.platform == "win32":
        import ctypes

        chinese = 0x04  # the primary language in the low bits of a Windows language id
        return "zh" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == chinese else "en"
    else:
        name = locale.getlocale()[0] or ""
    return "zh" if name.lower().startswith("zh") else "en"


def set_language(choice):
    """`choice` is "zh", "en", or "auto" to follow the system."""
    global _language
    _language = system_language() if choice == "auto" else choice


def tr(text, **values):
    """`text` in the interface language, with any {name} in it filled in."""
    translated = ENGLISH.get(text, text) if _language == "en" else text
    return translated.format(**values) if values else translated
