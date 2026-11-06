"""What the Mac and Qt windows have in common: settings, the menu, the settings pages,
resizing rules."""
import os
import sys
from collections import namedtuple

from .audio import input_devices
from .settings import (
    APP_VERSION,
    CREDENTIALS_PATH,
    OPTIONS,
    SETTINGS_DIR,
    load_api_keys,
    load_settings,
    save_api_key,
    save_settings,
)

DEFAULT_HEIGHT = 230
HANDLE_HEIGHT = 18  # the strip above the text is where the window can be dragged
BOTTOM_MARGIN = 8
PADDING = 16
CORNER_RADIUS = 14
MIN_WIDTH = 320
EDGE_THICKNESS = 6
CORNER_SIZE = 24
GRIP_INSET = 4
GRIP_WIDTH = 3
ENTRY_SPACING_RATIO = 0.5  # gap between subtitles, relative to the font size
SOURCE_SIZE_RATIO = 0.55
FOLLOW_TOLERANCE = 24  # within this distance of the end still counts as following

TEXT_COLORS = {
    "white": (1.0, 1.0, 1.0),
    "yellow": (1.0, 0.86, 0.3),
    "cyan": (0.45, 0.9, 1.0),
    "green": (0.55, 0.95, 0.55),
}

LEFT, RIGHT, BOTTOM, TOP = 1, 2, 4, 8

# The menu as plain data, which each window turns into its own native menu.
Status = namedtuple("Status", "title")
Header = namedtuple("Header", "title")
Separator = namedtuple("Separator", "")
Action = namedtuple("Action", "title callback checked enabled", defaults=(False, True))
Submenu = namedtuple("Submenu", "title actions enabled", defaults=(True,))

# The settings window as plain data, rebuilt whenever it might have changed.
Page = namedtuple("Page", "title symbol color groups")  # symbol: an SF Symbols name
Group = namedtuple("Group", "title rows footer", defaults=("",))
Info = namedtuple("Info", "title value")
Toggle = namedtuple("Toggle", "title value on_change enabled", defaults=(True,))
Choice = namedtuple("Choice", "title options value on_change enabled segmented", defaults=(True, False))
Field = namedtuple("Field", "title value on_change placeholder secret enabled", defaults=("", False, True))
Button = namedtuple("Button", "title label callback enabled", defaults=(True,))

if sys.platform == "win32":
    PRIVACY_LINKS = [("麦克风权限", "ms-settings:privacy-microphone")]
else:
    _PRIVACY = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
    PRIVACY_LINKS = [("麦克风权限", _PRIVACY + "Microphone"), ("录屏与系统录音权限", _PRIVACY + "ScreenCapture")]


def page_layout(page):
    """Two pages with the same layout can be shown by updating the controls in place."""
    return [
        (group.title, group.footer, [
            (type(row).__name__, row.title, [label for label, _ in getattr(row, "options", [])])
            for row in group.rows
        ])
        for group in page.groups
    ]


def resized_frame(frame, dx, dy, edges, min_width, min_height):
    """Frame (x, y, width, height) after dragging `edges` by (dx, dy), keeping the
    opposite edges fixed. y points up, as in AppKit."""
    x, y, width, height = frame
    if edges & RIGHT:
        width = max(min_width, width + dx)
    elif edges & LEFT:
        new_width = max(min_width, width - dx)
        x += width - new_width
        width = new_width
    if edges & TOP:
        height = max(min_height, height + dy)
    elif edges & BOTTOM:
        new_height = max(min_height, height - dy)
        y += height - new_height
        height = new_height
    return x, y, width, height


class SubtitleController:
    """A window implements frame_tuple, copy_text, reset_frame, apply_appearance,
    open_settings and open_url."""

    def __init__(self, state, settings_path):
        self.state = state
        self.settings_path = settings_path
        self.settings = load_settings(settings_path)
        self.content = ([], "", "")
        self.api_keys = load_api_keys(self.credentials_path())
        self.devices = None  # names of the microphones, read when a window needs them

    def credentials_path(self):
        # Beside the settings, so that tests with their own settings stay self-contained.
        return self.settings_path.parent / CREDENTIALS_PATH.name

    def status_text(self):
        current = self.state.current
        if current.get("paused"):
            return "⏸ 已暂停"
        if not self.state.can_choose_input:
            return "● 正在播放音频文件"
        sources = [
            name
            for name, on in (("麦克风", current.get("mic")), ("电脑声音", current.get("system_audio")))
            if on
        ]
        return f"● 正在听：{' + '.join(sources)}" if sources else "○ 没有在听"

    def menu_model(self):
        current = self.state.current
        can_input = self.state.can_choose_input
        translating = bool(self.state.can_translate and current.get("translate"))

        def toggle(title, key, enabled=True):
            on = bool(current.get(key))
            return Action(title, lambda: self.choose_runtime(key, not on), on, enabled)

        def choices(title, options, selected, on_choose, enabled=True):
            actions = [
                Action(label, lambda value=value: on_choose(value), value == selected)
                for label, value in options
            ]
            return Submenu(title, actions, enabled)

        def runtime(title, key, enabled=True):
            return choices(
                title, OPTIONS[key], current.get(key),
                lambda value: self.choose_runtime(key, value), enabled,
            )

        def appearance(title, key):
            return choices(
                title, OPTIONS[key], self.settings[key],
                lambda value: self.choose_appearance(key, value),
            )

        devices = [("系统默认", None)] + [(name, name) for name in input_devices()]
        return [
            Status(self.status_text()),
            Header("听什么"),
            toggle("麦克风", "mic", can_input),
            toggle("电脑声音", "system_audio", can_input),
            choices(
                "麦克风设备", devices, current.get("device"),
                lambda value: self.choose_runtime("device", value), can_input,
            ),
            runtime("识别模型", "asr_size", self.state.can_choose_asr),
            Action(
                "继续识别" if current.get("paused") else "暂停识别",
                lambda: self.state.send("paused", not current.get("paused")),
            ),
            Header("翻译"),
            toggle("翻译字幕", "translate", self.state.can_translate),
            toggle("边说边翻译", "live_translate", translating),
            runtime("源语言", "language"),
            runtime("翻译成", "target", translating),
            # Other services are chosen and named on the command line.
            runtime("翻译模型", "claude_model", translating and current.get("provider") != "openai"),
            Header("字幕"),
            Action("显示原文", self.toggle_source, self.settings["show_source"]),
            appearance("背景透明度", "opacity"),
            appearance("字号", "font_size"),
            appearance("文字颜色", "color"),
            Action("清空字幕", self.state.clear_entries),
            Action("复制全部字幕", lambda: self.copy_text(self.state.transcript())),
            Action("恢复默认位置和大小", self.reset_frame),
            Separator(),
            Action("设置…", self.open_settings),
            Action("退出", self.state.done.set),
        ]

    def refresh_devices(self):
        self.devices = input_devices()

    def settings_pages(self):
        current = self.state.current
        can_input = self.state.can_choose_input
        can_translate = self.state.can_translate
        translating = bool(can_translate and current.get("translate"))

        def toggle(title, key, enabled=True):
            return Toggle(title, bool(current.get(key)), lambda on: self.choose_runtime(key, on), enabled)

        def runtime(title, key, enabled=True):
            return Choice(title, OPTIONS[key], current.get(key), lambda v: self.choose_runtime(key, v), enabled)

        def appearance(title, key, segmented=False):
            return Choice(
                title, OPTIONS[key], self.settings[key],
                lambda v: self.choose_appearance(key, v), segmented=segmented,
            )

        devices = [("系统默认", None)] + [(name, name) for name in self.devices or []]
        sound = [
            Group("听什么", [
                Info("状态", self.status_text()),
                toggle("麦克风", "mic", can_input),
                toggle("电脑声音", "system_audio", can_input),
                Choice(
                    "麦克风设备", devices, current.get("device"),
                    lambda v: self.choose_runtime("device", v), can_input,
                ),
                Toggle("暂停识别", bool(current.get("paused")), lambda on: self.state.send("paused", on)),
            ], "两者都听时，外放的声音可能被麦克风收进去，同一段话会识别两遍，建议戴耳机。"),
            Group("语音识别", [
                Choice(
                    "本地模型", OPTIONS["asr_size"], current.get("asr_size"),
                    lambda v: self.choose_runtime("asr_size", v), self.state.can_choose_asr, segmented=True,
                ),
            ], "两种都在本机运行。首次使用某个模型时要下载，切换时字幕会暂停片刻。"),
            Group("系统权限", [
                Button(title, "打开", lambda url=url: self.open_url(url)) for title, url in PRIVACY_LINKS
            ], "没有声音或听不到电脑声音时，到这里确认已经允许本程序。"),
        ]

        provider = current.get("provider") or "claude"
        if provider == "openai":
            service_rows = [
                Field(
                    "接口地址", current.get("openai_base_url") or "",
                    lambda v: self.choose_service("openai_base_url", v), "https://服务地址/v1",
                ),
                Field(
                    "模型名", current.get("openai_model") or "",
                    lambda v: self.choose_service("openai_model", v), "服务里的模型名称",
                ),
                self._key_field("openai", "OPENAI_API_KEY", "本地服务一般不需要"),
            ]
        else:
            service_rows = [
                self._key_field("claude", "ANTHROPIC_API_KEY", "sk-ant-…"),
                runtime("模型", "claude_model", translating),
            ]
        translation = [
            Group("翻译", [
                toggle("翻译字幕", "translate", can_translate),
                toggle("边说边翻译", "live_translate", translating),
                runtime("源语言", "language"),
                runtime("翻译成", "target", translating),
            ], "边说边翻译会让字幕更快出现，但会多发一些请求。"),
            Group("翻译服务", [
                Choice(
                    "服务", OPTIONS["provider"], provider,
                    lambda v: self.choose_service("provider", v), can_translate, segmented=True,
                ),
                *service_rows,
            ], "识别在本机进行；识别出的文字会发给所选的翻译服务。API Key 只保存在这台电脑上。"),
        ]

        subtitles = [
            Group("外观", [
                appearance("字号", "font_size", segmented=True),
                appearance("文字颜色", "color", segmented=True),
                appearance("背景透明度", "opacity"),
                Toggle("显示原文", self.settings["show_source"], lambda _on: self.toggle_source()),
            ]),
            Group("内容和位置", [
                Button("历史字幕", "复制全部", lambda: self.copy_text(self.state.transcript())),
                Button("屏幕上的字幕", "清空", self.state.clear_entries),
                Button("字幕窗口", "恢复默认位置和大小", self.reset_frame),
            ]),
        ]

        about = [
            Group("", [
                Info("版本", APP_VERSION),
                Info("语音识别", current.get("asr") or ""),
                Button("设置和日志", "打开文件夹", lambda: self.open_url(SETTINGS_DIR.as_uri())),
            ], "按住字幕顶部可以移动，拖动四边或四角可以缩放，右键可以打开菜单。"),
        ]
        return [
            Page("声音", "waveform", "Blue", sound),
            Page("翻译", "globe", "Indigo", translation),
            Page("字幕", "textformat.size", "Orange", subtitles),
            Page("关于", "info.circle", "Gray", about),
        ]

    def _key_field(self, name, variable, placeholder):
        if os.environ.get(variable):
            placeholder = f"已从环境变量 {variable} 读取"
        return Field(
            "API Key", self.api_keys.get(name, ""),
            lambda v: self.choose_api_key(name, v), placeholder, secret=True,
            enabled=self.state.can_translate,
        )

    def choose_service(self, key, value):
        if self.state.current.get(key) == value:
            return
        self.settings[key] = value
        self.state.send("service", {key: value})
        self.save()

    def choose_api_key(self, name, key):
        key = key.strip()
        if self.api_keys.get(name, "") == key:
            return
        self.api_keys[name] = key
        save_api_key(name, key, self.credentials_path())
        self.state.send("service", {})

    def choose_runtime(self, key, value):
        self.settings[key] = value
        self.state.send(key, value)
        self.save()

    def choose_appearance(self, key, value):
        self.settings[key] = value
        self.apply_appearance()
        self.save()

    def toggle_source(self):
        self.choose_appearance("show_source", not self.settings["show_source"])

    def showing_source(self):
        # With translation off, the source is all there is to show.
        return self.settings["show_source"] or not self.state.current.get("translate")

    def save(self):
        # A model that failed to load must not be the one tried at the next start.
        size = self.state.current.get("asr_size") or self.settings["asr_size"]
        save_settings({**self.settings, "asr_size": size, "frame": list(self.frame_tuple())}, self.settings_path)
