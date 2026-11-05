# live-trans

Mac 上的实时字幕翻译：Silero VAD 切分语句，Qwen3-ASR（MLX 量化版）流式识别，Claude 翻译，结果显示在置顶字幕窗口和终端里。需要 Apple Silicon。

## 安装

```bash
conda create -y -n live-trans python=3.12
conda activate live-trans
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...   # 或：conda env config vars set ANTHROPIC_API_KEY=...
```

首次运行会下载识别模型（约 1.8GB）。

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
- **缩放：** 拖动四边或四角，右下角有弧形标记。高度最小为一行译文。
- **右键菜单：**
  - 听什么：麦克风、电脑声音、麦克风设备、暂停/继续
  - 翻译：翻译开关、边说边翻译、源语言、目标语言、翻译模型
  - 字幕：显示原文、透明度、字号、颜色、清空、复制全部字幕、恢复默认位置和大小

翻译时会把已定稿的字幕作为上下文发给 Claude，累加到 50 句后删掉最旧的 80%，这样可以命中提示词缓存。切换目标语言时会清空这段上下文。

菜单里的选择会自动保存到 `~/Library/Application Support/live-trans/settings.json`，删掉这个文件就恢复默认。命令行参数优先于保存的设置，但不会被保存。

按 Ctrl+C 退出。首次使用麦克风时，需要在“系统设置 > 隐私与安全性 > 麦克风”里允许当前终端。

### 听什么

右键菜单里可以分别打开或关闭**麦克风**和**电脑声音**，也可以用命令行指定：

```bash
python -m livetrans --source system    # 只听电脑声音
python -m livetrans --source both      # 两者都听，会混成一路识别
```

电脑声音通过 ScreenCaptureKit 直接采集，不需要虚拟音频设备，也不影响声音输出。第一次使用时要在“系统设置 > 隐私与安全性 > 录屏与系统录音”里允许当前终端，采集期间菜单栏会显示录制图标。

两者都听时，如果外放的声音被麦克风收进去，同一段话会被识别两遍，这时建议戴耳机。

## 常用选项

| 选项 | 默认值 | 说明 |
|---|---|---|
| `--asr-model` | `mlx-community/Qwen3-ASR-1.7B-5bit` | 识别模型，也可用 `moona3k/mlx-qwen3-asr-1.7b-8bit` |
| `--chunk-seconds` | `1.0` | 识别间隔，越小字幕越快，GPU 占用越高 |
| `--claude-model` | `claude-haiku-5-5` | 翻译模型，也可以在菜单里换 |
| `--glossary` | | 术语表文本文件，每行一条，如 `mantel board = 壁炉台` |
| `--effort` | `low` | Claude effort 等级 |
| `--no-translate` | | 只识别，不调用 Claude |
| `--no-overlay` | | 不显示字幕窗口，只输出到终端 |
| `--file` | | 用音频文件代替麦克风，按实时速度播放，用于测试 |

## 测试

```bash
python -m pytest tests
```
