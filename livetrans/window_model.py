"""What the Mac and Qt windows have in common: settings, the menu, the settings pages, how
subtitles are laid out, resizing rules."""
import os
import sys
import unicodedata
from collections import namedtuple

from .audio import audio_apps, input_devices
from .i18n import set_language, tr
from .key_store import KeyStoreError, load_api_keys, save_api_key
from .translation_providers import default_model, effective_thinking
from .settings import (
    APP_VERSION,
    EFFORT_LEVELS,
    OPENAI_THINKING,
    SERVICE_DEFAULT,
    THINKING_OFF,
    OPTIONS,
    SETTINGS_DIR,
    load_settings,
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
# A round button like the one on a macOS notification, there only while the mouse is on the window.
CLOSE_BUTTON_SIZE = 16
CLOSE_BUTTON_TOP = 4
CLOSE_BUTTON_RIGHT = 8
CLOSE_MARK_SIZE = 6
CLOSE_MARK_WIDTH = 1.4
CLOSE_FILL_GREY = 0.5  # readable over both the dark window and whatever shows through it
CLOSE_FILL_ALPHA = 0.55
CLOSE_FILL_ALPHA_HOVER = 0.85
GRIP_INSET = 4
GRIP_WIDTH = 3
ENTRY_SPACING_RATIO = 0.5  # gap between subtitles, relative to the font size
SOURCE_SIZE_RATIO = 0.55
FOLLOW_TOLERANCE = 24  # within this distance of the end still counts as following
SHORT_LINE_COLUMNS = 40  # short sentences share a line up to this length; a CJK character is 2 columns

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
Slider = namedtuple("Slider", "title options value on_change enabled", defaults=(True,))  # one stop per option
Field = namedtuple("Field", "title value on_change placeholder secret enabled", defaults=("", False, True))
Button = namedtuple("Button", "title label callback enabled", defaults=(True,))

if sys.platform == "win32":
    PRIVACY_LINKS = [("麦克风权限", "ms-settings:privacy-microphone")]
else:
    _PRIVACY = "x-apple.systempreferences:com.apple.preference.security?Privacy_"
    PRIVACY_LINKS = [("麦克风权限", _PRIVACY + "Microphone"), ("录屏与系统录音权限", _PRIVACY + "ScreenCapture")]


NOTICE_SECONDS = 6
EFFORT_LABELS = dict(zip(EFFORT_LEVELS, ("低", "中等", "高", "很高", "最高")))
EFFORT_LABELS.update({SERVICE_DEFAULT: "服务默认", THINKING_OFF: "关闭（推荐）", "minimal": "极低"})
PAGE_TRANSLATION = 1  # the page to open when translating needs something


def _localized_row(row):
    """A row of the menu or a settings page in the interface language."""
    changes = {}
    for field in ("title", "label", "placeholder"):
        if field in row._fields and getattr(row, field):
            changes[field] = tr(getattr(row, field))
    if isinstance(row, Info):
        changes["value"] = tr(row.value)
    if isinstance(row, (Choice, Slider)):
        changes["options"] = [(tr(label), value) for label, value in row.options]
    if isinstance(row, Submenu):
        changes["actions"] = [_localized_row(action) for action in row.actions]
    return row._replace(**changes)


def _localized_page(page):
    groups = [
        group._replace(
            title=tr(group.title) if group.title else "",
            footer=tr(group.footer) if group.footer else "",
            rows=[_localized_row(row) for row in group.rows],
        )
        for group in page.groups
    ]
    return page._replace(title=tr(page.title), groups=groups)


def page_layout(page):
    """Two pages with the same layout can be shown by updating the controls in place."""
    return [
        (group.title, group.footer, [
            (type(row).__name__, row.title, [label for label, _ in getattr(row, "options", [])])
            for row in group.rows
        ])
        for group in page.groups
    ]


def _columns(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _fits(first, second, limit):
    return _columns(first) + 1 + _columns(second) <= limit


def _joined(first, second):
    """Chinese and Japanese run on without a space; other languages need one."""
    return first + ("" if unicodedata.east_asian_width(first[-1]) in "WF" else " ") + second


def _merged_lines(text, limit):
    lines = []
    for line in text.splitlines():
        if lines and _fits(lines[-1], line, limit):
            lines[-1] = _joined(lines[-1], line)
        else:
            lines.append(line)
    return "\n".join(lines)


def merge_short_rows(rows, limit, translating=True, show_source=True):
    """Put short neighbouring sentences of (source, translation) rows on one line, as long as
    what is on screen still fits. While translating, a sentence waits for its translation
    before it joins another, so that the lines do not jump around when it arrives."""
    merged = []
    for source, translation in rows:
        translation = _merged_lines(translation, limit)
        if merged:
            last_source, last_translation = merged[-1]
            sources_fit = not show_source or _fits(last_source, source, limit)
            if translating and last_translation and translation:
                translations_fit = _fits(last_translation.splitlines()[-1], translation.splitlines()[0], limit)
            else:
                translations_fit = not translating
            if sources_fit and translations_fit:
                text = f"{last_translation}\n{translation}".strip()
                merged[-1] = (_joined(last_source, source), _merged_lines(text, limit))
                continue
        merged.append((source, translation))
    return merged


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
    apply_language, open_settings, open_url and set_window_visible."""

    def __init__(self, state, settings_path):
        self.state = state
        self.settings_path = settings_path
        self.settings = load_settings(settings_path)
        self.content = ([], "", "")
        self.api_keys = load_api_keys()
        self.devices = None  # names of the microphones, read when a window needs them
        self.audio_apps = []  # the apps using audio, read when the settings open
        self.paused_by_closing = bool(state.current.get("paused"))  # nothing else pauses at the start

    def status_text(self):
        current = self.state.current
        if current.get("paused"):
            return tr("⏸ 已暂停")
        if not self.state.can_choose_input:
            return tr("● 正在播放音频文件")
        sources = [
            tr(name)
            for name, on in (("麦克风", current.get("mic")), ("电脑声音", current.get("system_audio")))
            if on
        ]
        return tr("● 正在听：{sources}", sources=" + ".join(sources)) if sources else tr("○ 没有在听")

    def menu_model(self):
        current = self.state.current
        can_input = self.state.can_choose_input
        # What to translate with can be chosen while translation is off, ready for turning it on.
        translating = self.state.can_translate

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
        items = [
            Status(self.status_text()),
            Header("听什么"),
            toggle("麦克风", "mic", can_input),
            toggle("电脑声音", "system_audio", can_input),
            choices(
                "麦克风设备", devices, current.get("device"),
                lambda value: self.choose_runtime("device", value), can_input,
            ),
            runtime("识别模型", "asr_size", self.state.can_choose_asr),
            *([runtime("运行在", "asr_engine")] if self.state.can_choose_engine else []),
            Action(
                "继续识别" if current.get("paused") else "暂停识别",
                lambda: self.state.send("paused", not current.get("paused")),
            ),
            Header("翻译"),
            Action("翻译字幕", lambda: self.choose_translate(not current.get("translate")), bool(current.get("translate")), self.state.can_translate),
            toggle("边说边翻译", "live_translate", translating),
            runtime("源语言", "language"),
            runtime("翻译成", "target", translating),
            # Other services are chosen and named on the command line.
            *self._claude_menu(choices, translating and current.get("provider") != "openai"),
            Header("字幕"),
            Action("显示原文", self.toggle_source, self.settings["show_source"]),
            appearance("背景透明度", "opacity"),
            appearance("字号", "font_size"),
            appearance("文字颜色", "color"),
            Action("清空字幕", self.state.clear_entries),
            Action("复制全部字幕", lambda: self.copy_text(self.state.transcript())),
            Action("恢复默认位置和大小", self.reset_frame),
            choices("界面语言", OPTIONS["ui_language"], self.settings["ui_language"], self.choose_ui_language),
            Separator(),
            Action("设置…", self.open_settings),
            Action("退出", self.state.done.set),
        ]
        return [_localized_row(item) for item in items]

    def refresh_devices(self):
        self.devices = input_devices()
        self.refresh_audio_apps()

    def refresh_audio_apps(self):
        if self.state.can_choose_apps:
            self.audio_apps = audio_apps()

    def _apps_group(self, can_input):
        """Which apps the computer's sound is heard from."""
        current = self.state.current
        chosen = current.get("system_audio_apps") or {}
        rows = [Choice(
            "听哪些 app", OPTIONS["system_audio_from"], current.get("system_audio_from"),
            lambda v: self.choose_runtime("system_audio_from", v), can_input, segmented=True,
        )]
        if current.get("system_audio_from") == "chosen":
            # Chosen apps stay listed while closed, so that they can still be unticked.
            apps = {app["bundle"]: app for app in self.audio_apps}
            for bundle, name in chosen.items():
                apps.setdefault(bundle, {"bundle": bundle, "name": name, "playing": False})
            for app in sorted(apps.values(), key=lambda app: app["name"].lower()):
                title = tr("{name}（正在出声）", name=app["name"]) if app["playing"] else app["name"]
                rows.append(Toggle(
                    title, app["bundle"] in chosen,
                    lambda on, app=app: self.choose_app(app["bundle"], app["name"], on), can_input,
                ))
            rows.append(Button("App 列表", "刷新", self.refresh_audio_apps))
        return Group(
            "电脑声音", rows,
            "这里列出正在使用声音的 app。还没打开的 app，等它出声后点“刷新”再勾选。FaceTime 通话的声音算在 FaceTime 里。"
            if current.get("system_audio_from") == "chosen" else "",
        )

    def choose_app(self, bundle, name, on):
        chosen = dict(self.state.current.get("system_audio_apps") or {})
        if on:
            chosen[bundle] = name
        else:
            chosen.pop(bundle, None)
        self.choose_runtime("system_audio_apps", chosen)

    def settings_pages(self):
        current = self.state.current
        can_input = self.state.can_choose_input
        can_translate = self.state.can_translate
        translating = can_translate  # all of this can be chosen before translation is turned on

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
            *([self._apps_group(can_input)] if self.state.can_choose_apps else []),
            Group("语音识别", [
                Choice(
                    "本地模型", OPTIONS["asr_size"], current.get("asr_size"),
                    lambda v: self.choose_runtime("asr_size", v), self.state.can_choose_asr, segmented=True,
                ),
                *([Choice(
                    "运行在", OPTIONS["asr_engine"], current.get("asr_engine"),
                    lambda v: self.choose_runtime("asr_engine", v),
                )] if self.state.can_choose_engine else []),
            ], "都在本机运行。神经网络引擎耗电约为 GPU 的三分之一，适合用电池时。切换时字幕会暂停片刻。"
               if self.state.can_choose_engine else "两种都在本机运行。首次使用某个模型时要下载，切换时字幕会暂停片刻。"),
            Group("系统权限", [
                Button(title, "打开", lambda url=url: self.open_url(url)) for title, url in PRIVACY_LINKS
            ], "没有声音或听不到电脑声音时，到这里确认已经允许本程序。"),
        ]

        provider = current.get("provider") or "claude"
        if provider == "openai":
            offered = [(m["name"], m["id"]) for m in current.get("openai_models") or []]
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
            if offered:
                service_rows.insert(1, Choice(
                    "服务提供的模型", offered, current.get("openai_model"),
                    lambda v: self.choose_service("openai_model", v),
                ))
            service_rows.append(Slider(
                "思考强度", [(tr(EFFORT_LABELS[level]), level) for level in OPENAI_THINKING],
                current.get("openai_thinking") or THINKING_OFF,
                lambda v: self.choose_runtime("openai_thinking", v), translating,
            ))
            service_footer = "字幕要快，推荐关闭思考。接口不会说明每个模型支持哪些档位，如果模型拒绝所选档位，会自动改用服务默认。部分服务可能忽略这项设置。识别在本机进行；识别出的文字会发给所选的翻译服务。API Key 由系统加密保存在这台电脑上。"
        else:
            service_rows = [
                self._key_field("claude", "ANTHROPIC_API_KEY", "sk-ant-…"),
                Choice(
                    "模型", self._claude_model_options(), current.get("claude_model"),
                    lambda v: self.choose_runtime("claude_model", v), translating,
                ),
            ]
            thinking = self._thinking_options()
            if len(thinking) > 1:
                service_rows.append(Slider(
                    "思考强度", thinking, self._current_thinking(),
                    lambda v: self.choose_runtime("thinking", v), translating,
                ))
            service_footer = "字幕要快，推荐关闭思考。有些模型不能关闭思考，这时就不提供这一项。识别在本机进行；识别出的文字会发给所选的翻译服务。API Key 由系统加密保存在这台电脑上。"
        service_rows.append(Button("模型列表", "获取 / 刷新", lambda: self.state.send("refresh_models", None), can_translate))
        service_rows.append(Button("模型测试", "测试", lambda: self.state.send("test_model", None), can_translate))
        if current.get("service_status"):
            service_rows.append(Info("结果", current["service_status"]))
        translation = [
            Group("翻译", [
                Toggle("翻译字幕", bool(current.get("translate")), self.choose_translate, can_translate),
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
            ], service_footer),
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
                Choice("界面语言", OPTIONS["ui_language"], self.settings["ui_language"], self.choose_ui_language),
                Info("版本", APP_VERSION),
                Info("语音识别", current.get("asr") or ""),
                Button("设置和日志", "打开文件夹", lambda: self.open_url(SETTINGS_DIR.as_uri())),
            ], "按住字幕顶部可以移动，拖动四边或四角可以缩放，右键可以打开菜单。"),
        ]
        pages = [
            Page("声音", "waveform", "Blue", sound),
            Page("翻译", "globe", "Indigo", translation),
            Page("字幕", "textformat.size", "Orange", subtitles),
            Page("关于", "info.circle", "Gray", about),
        ]
        return [_localized_page(page) for page in pages]

    def _claude_model_options(self):
        models = self.state.current.get("claude_models") or []
        recommended = default_model(models)
        options = [
            (tr("{name}（推荐）", name=m["name"]) if m["id"] == recommended else m["name"], m["id"])
            for m in models
        ]
        selected = self.state.current.get("claude_model")
        if selected not in [value for _, value in options]:
            options.insert(0, (selected, selected))  # until the service has said what there is
        return options

    def _current_model(self):
        selected = self.state.current.get("claude_model")
        models = self.state.current.get("claude_models") or []
        return next((m for m in models if m["id"] == selected), None)

    def _current_thinking(self):
        return effective_thinking(self._current_model() or {}, self.state.current.get("thinking"))

    def _thinking_options(self):
        """Only what the selected model can do, so nothing on offer fails when chosen."""
        model = self._current_model()
        if not model:
            return []
        efforts = model.get("efforts") or []
        if model.get("thinking_off"):
            options = [(tr("关闭（推荐）"), THINKING_OFF)]
            recommended = None
        else:
            options, recommended = [], efforts[0] if efforts else None
        for level in efforts:
            label = tr(EFFORT_LABELS[level])  # the same words as for other services
            options.append((tr("{name}（推荐）", name=label) if level == recommended else label, level))
        return options

    def _claude_menu(self, choices, enabled):
        items = [
            choices(
                "翻译模型", self._claude_model_options(), self.state.current.get("claude_model"),
                lambda v: self.choose_runtime("claude_model", v), enabled,
            )
        ]
        thinking = self._thinking_options()
        if len(thinking) > 1:
            items.append(choices(
                "思考强度", thinking, self._current_thinking(),
                lambda v: self.choose_runtime("thinking", v), enabled,
            ))
        return items

    def _key_field(self, name, variable, placeholder):
        if os.environ.get(variable):
            placeholder = tr("已从环境变量 {variable} 读取", variable=variable)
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
        try:
            save_api_key(name, key)
        except KeyStoreError as e:
            self.state.set_notice(str(e), seconds=NOTICE_SECONDS)
            self.state.set_current("service_status", str(e))
            return
        self.api_keys[name] = key
        self.state.send("api_key_changed", None)

    def choose_ui_language(self, choice):
        self.settings["ui_language"] = choice
        set_language(choice)
        self.apply_language()
        self.save()

    def choose_runtime(self, key, value):
        self.settings[key] = value
        self.state.send(key, value)
        self.save()

    def choose_appearance(self, key, value):
        self.settings[key] = value
        self.apply_appearance()
        self.save()

    def subtitles_closed(self):
        return self.state.can_translate and not self.settings["translate"]

    def choose_translate(self, on):
        """Translated subtitles are what this window is for, so the switch, the cross on the
        window and the window itself are one thing. Closed, it also stops listening: nobody is
        reading the result."""
        self.choose_runtime("translate", on)
        self.set_window_visible(on)
        if not on and not self.state.current.get("paused"):
            self.paused_by_closing = True
            self.state.send("paused", True)
        elif on and self.paused_by_closing:
            self.paused_by_closing = False
            self.state.send("paused", False)

    def toggle_source(self):
        self.choose_appearance("show_source", not self.settings["show_source"])

    def display_rows(self, entries, text_width):
        """The (source, translation) rows to show for `entries` in text this many points wide."""
        fits_window = int(text_width / (self.settings["font_size"] / 2))
        return merge_short_rows(
            [(entry["source"], entry["translation"]) for entry in entries],
            min(SHORT_LINE_COLUMNS, fits_window),
            bool(self.state.current.get("translate")),
            self.showing_source(),
        )

    def showing_source(self):
        # Without translation, the source is all there is to show.
        return self.settings["show_source"] or not self.state.current.get("translate")

    def save(self):
        # A model that failed to load must not be the one tried at the next start.
        size = self.state.current.get("asr_size") or self.settings["asr_size"]
        # Not one given on the command line, or llama.cpp where there is no choice.
        engine = self.state.current.get("asr_engine") if self.state.can_choose_engine else self.settings["asr_engine"]
        models = self.state.current.get("claude_models") or self.settings["claude_models"]
        save_settings(
            {**self.settings, "asr_size": size, "asr_engine": engine, "claude_models": models, "frame": list(self.frame_tuple())},
            self.settings_path,
        )
