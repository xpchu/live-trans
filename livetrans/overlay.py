"""Always-on-top subtitle window with scrollable history, visible over full-screen apps.

Drag the top strip to move it, drag an edge or corner to resize it, and right-click
for appearance settings. Position, size and appearance are remembered between runs.
"""
import ctypes
import signal
import time

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered,
    NSBezierPath,
    NSBox,
    NSBoxCustom,
    NSColor,
    NSControlStateValueOff,
    NSControlStateValueOn,
    NSCursor,
    NSCursorFrameResizeDirectionsAll,
    NSCursorFrameResizePositionBottom,
    NSCursorFrameResizePositionBottomLeft,
    NSCursorFrameResizePositionBottomRight,
    NSCursorFrameResizePositionLeft,
    NSCursorFrameResizePositionRight,
    NSCursorFrameResizePositionTop,
    NSCursorFrameResizePositionTopLeft,
    NSCursorFrameResizePositionTopRight,
    NSEvent,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSLineCapStyleRound,
    NSMenu,
    NSMenuItem,
    NSMutableParagraphStyle,
    NSPanel,
    NSPasteboard,
    NSPasteboardTypeString,
    NSParagraphStyleAttributeName,
    NSScreen,
    NSScrollerKnobStyleLight,
    NSScrollView,
    NSShadow,
    NSShadowAttributeName,
    NSStatusWindowLevel,
    NSTextAlignmentCenter,
    NSTextView,
    NSTrackingActiveAlways,
    NSTrackingArea,
    NSTrackingInVisibleRect,
    NSTrackingMouseEnteredAndExited,
    NSTrackingMouseMoved,
    NSView,
    NSViewHeightSizable,
    NSViewMaxXMargin,
    NSViewMaxYMargin,
    NSViewMinXMargin,
    NSViewMinYMargin,
    NSViewWidthSizable,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)
from Foundation import (
    NSAttributedString,
    NSMakeRange,
    NSMakeRect,
    NSMakeSize,
    NSMutableAttributedString,
    NSObject,
    NSTimer,
)

from .audio import input_devices
from .settings import OPTIONS, SETTINGS_PATH, load_settings, save_settings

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
RESIZE_CURSOR_POSITIONS = {
    LEFT: NSCursorFrameResizePositionLeft,
    RIGHT: NSCursorFrameResizePositionRight,
    BOTTOM: NSCursorFrameResizePositionBottom,
    TOP: NSCursorFrameResizePositionTop,
    BOTTOM | LEFT: NSCursorFrameResizePositionBottomLeft,
    BOTTOM | RIGHT: NSCursorFrameResizePositionBottomRight,
    TOP | LEFT: NSCursorFrameResizePositionTopLeft,
    TOP | RIGHT: NSCursorFrameResizePositionTopRight,
}


def allow_cursor_changes_in_background():
    """The window never takes focus, so the app stays inactive, and macOS normally ignores
    cursor changes from inactive apps. No public API allows them; this private one does.
    If it ever goes away, the only loss is the cursor not changing."""
    try:
        foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        skylight = ctypes.CDLL("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight")
        foundation.CFStringCreateWithCString.restype = ctypes.c_void_p
        foundation.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        key = foundation.CFStringCreateWithCString(None, b"SetsCursorInBackground", 0x08000100)  # UTF-8
        true = ctypes.c_void_p.in_dll(foundation, "kCFBooleanTrue")
        skylight.SLSSetConnectionProperty.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p
        ]
        connection = skylight.SLSMainConnectionID()
        skylight.SLSSetConnectionProperty(connection, connection, key, true)
    except (OSError, AttributeError, ValueError):
        pass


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


class Background(NSView):
    """Rounded translucent fill, which is also what gives the window its shape."""

    def drawRect_(self, _rect):
        NSColor.colorWithCalibratedWhite_alpha_(0.0, self.opacity).set()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            self.bounds(), CORNER_RADIUS, CORNER_RADIUS
        ).fill()

    def mouseDownCanMoveWindow(self):
        return True

    def menuForEvent_(self, _event):
        return self.controller.build_menu()


class SubtitleTextView(NSTextView):
    def mouseDownCanMoveWindow(self):
        return False

    def menuForEvent_(self, _event):
        return self.controller.build_menu()


class ResizeHandle(NSView):
    """Invisible strip along an edge or corner that resizes the window when dragged."""

    @objc.python_method
    def configure(self, controller, edges):
        self.controller = controller
        self.edges = edges
        self.addTrackingArea_(
            NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(),
                NSTrackingMouseEnteredAndExited
                | NSTrackingMouseMoved
                | NSTrackingActiveAlways
                | NSTrackingInVisibleRect,
                self,
                None,
            )
        )

    def mouseDownCanMoveWindow(self):
        return False

    def mouseEntered_(self, _event):
        self.controller.hovered_handle = self
        self.show_cursor()

    def mouseMoved_(self, _event):
        # The app under the window can change the cursor back, so keep setting it.
        self.show_cursor()

    def mouseExited_(self, _event):
        # Moving between neighbouring handles can report the new one entered first.
        if self.controller.hovered_handle is self:
            self.controller.hovered_handle = None
            NSCursor.arrowCursor().set()

    @objc.python_method
    def show_cursor(self):
        NSCursor.frameResizeCursorFromPosition_inDirections_(
            RESIZE_CURSOR_POSITIONS[self.edges], NSCursorFrameResizeDirectionsAll
        ).set()

    def mouseDown_(self, _event):
        self.start_mouse = NSEvent.mouseLocation()
        self.start_frame = self.controller.frame_tuple()

    def mouseDragged_(self, _event):
        self.show_cursor()
        mouse = NSEvent.mouseLocation()
        self.controller.resize_from(
            self.start_frame,
            mouse.x - self.start_mouse.x,
            mouse.y - self.start_mouse.y,
            self.edges,
        )

    def drawRect_(self, _rect):
        if self.edges != (BOTTOM | RIGHT):
            return
        # An arc that follows the window's rounded corner, like the resize mark on iPadOS.
        size = self.bounds().size
        arc = NSBezierPath.bezierPath()
        arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_(
            (size.width - CORNER_RADIUS, CORNER_RADIUS), CORNER_RADIUS - GRIP_INSET, 270, 360
        )
        arc.setLineWidth_(GRIP_WIDTH)
        arc.setLineCapStyle_(NSLineCapStyleRound)
        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.6).set()
        arc.stroke()


class MenuTarget(NSObject):
    @objc.typedSelector(b"v@:@")
    def choose_(self, item):
        self.actions[item.tag()]()


class SubtitleWindow:
    def __init__(self, state, settings_path=SETTINGS_PATH):
        self.state = state
        self.settings_path = settings_path
        self.settings = load_settings(settings_path)
        self.content = ([], "", "")

        frame = self._initial_frame()
        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(*frame),
            NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
            NSBackingStoreBuffered,
            False,
        )
        self.panel.setLevel_(NSStatusWindowLevel)
        self.panel.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces
            | NSWindowCollectionBehaviorFullScreenAuxiliary
            | NSWindowCollectionBehaviorStationary
        )
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setMovableByWindowBackground_(True)

        _, _, width, height = frame
        self.background = Background.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
        self.panel.setContentView_(self.background)

        grip = NSBox.alloc().initWithFrame_(NSMakeRect(width / 2 - 24, height - 11, 48, 4))
        grip.setBoxType_(NSBoxCustom)
        grip.setBorderWidth_(0)
        grip.setCornerRadius_(2)
        grip.setFillColor_(NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.35))
        grip.setAutoresizingMask_(NSViewMinXMargin | NSViewMaxXMargin | NSViewMinYMargin)
        self.background.addSubview_(grip)

        inner = width - 2 * PADDING
        text_height = height - HANDLE_HEIGHT - BOTTOM_MARGIN
        self.text = SubtitleTextView.alloc().initWithFrame_(NSMakeRect(0, 0, inner, text_height))
        self.text.setEditable_(False)
        self.text.setSelectable_(False)
        self.text.setDrawsBackground_(False)
        self.text.setVerticallyResizable_(True)
        self.text.setHorizontallyResizable_(False)
        self.text.setAutoresizingMask_(NSViewWidthSizable)
        self.text.setMinSize_(NSMakeSize(0, 0))
        self.text.setMaxSize_(NSMakeSize(1e7, 1e7))
        self.text.setTextContainerInset_(NSMakeSize(0, 0))
        self.text.textContainer().setWidthTracksTextView_(True)
        self.text.textContainer().setLineFragmentPadding_(0)

        self.scroll = NSScrollView.alloc().initWithFrame_(
            NSMakeRect(PADDING, BOTTOM_MARGIN, inner, text_height)
        )
        self.scroll.setDrawsBackground_(False)
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setAutohidesScrollers_(True)
        self.scroll.setScrollerKnobStyle_(NSScrollerKnobStyleLight)
        self.scroll.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.scroll.setDocumentView_(self.text)
        self.background.addSubview_(self.scroll)

        self._add_resize_handles(width, height)
        self.menu_target = MenuTarget.alloc().init()
        self.hovered_handle = None
        self.background.controller = self
        self.text.controller = self
        self._apply_appearance()
        self.resize_from(self.frame_tuple(), 0, 0, 0)  # enforce the minimum for the saved font

    def _initial_frame(self):
        saved = self.settings["frame"]
        if saved:
            x, y, width, height = saved
            # Ignore a position left over from a display that is no longer connected.
            for screen in NSScreen.screens():
                area = screen.visibleFrame()
                if (
                    x < area.origin.x + area.size.width - 40
                    and x + width > area.origin.x + 40
                    and y < area.origin.y + area.size.height - 40
                    and y + height > area.origin.y
                ):
                    return tuple(saved)
        return self._default_frame()

    def _default_frame(self):
        screen = NSScreen.mainScreen().visibleFrame()
        width = screen.size.width * 0.7
        return (screen.origin.x + (screen.size.width - width) / 2, screen.origin.y + 60, width, DEFAULT_HEIGHT)

    def _add_resize_handles(self, width, height):
        edge, corner = EDGE_THICKNESS, CORNER_SIZE
        fix_left, fix_right = NSViewMaxXMargin, NSViewMinXMargin
        fix_bottom, fix_top = NSViewMaxYMargin, NSViewMinYMargin
        long_x, long_y = width - 2 * corner, height - 2 * corner
        handles = [
            (BOTTOM, (corner, 0, long_x, edge), NSViewWidthSizable | fix_bottom),
            (TOP, (corner, height - edge, long_x, edge), NSViewWidthSizable | fix_top),
            (LEFT, (0, corner, edge, long_y), NSViewHeightSizable | fix_left),
            (RIGHT, (width - edge, corner, edge, long_y), NSViewHeightSizable | fix_right),
            (BOTTOM | LEFT, (0, 0, corner, corner), fix_left | fix_bottom),
            (BOTTOM | RIGHT, (width - corner, 0, corner, corner), fix_right | fix_bottom),
            (TOP | LEFT, (0, height - corner, corner, corner), fix_left | fix_top),
            (TOP | RIGHT, (width - corner, height - corner, corner, corner), fix_right | fix_top),
        ]
        for edges, rect, mask in handles:
            handle = ResizeHandle.alloc().initWithFrame_(NSMakeRect(*rect))
            handle.setAutoresizingMask_(mask)
            handle.configure(self, edges)
            self.background.addSubview_(handle)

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

    def build_menu(self):
        """Built each time it opens, so devices and check marks are always current."""
        self.menu_target.actions = []
        current = self.state.current
        can_input = self.state.can_choose_input
        translating = self.state.can_translate and current.get("translate")
        menu = self._new_menu()

        status = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(self.status_text(), None, "")
        status.setEnabled_(False)
        menu.addItem_(status)

        menu.addItem_(NSMenuItem.sectionHeaderWithTitle_("听什么"))
        self._add_toggle(menu, "麦克风", "mic", enabled=can_input)
        self._add_toggle(menu, "电脑声音", "system_audio", enabled=can_input)
        self._add_submenu(
            menu, "麦克风设备", [("系统默认", None)] + [(name, name) for name in input_devices()],
            current.get("device"), lambda value: self.choose_runtime("device", value),
            enabled=can_input,
        )
        self._add_item(
            menu, "继续识别" if current.get("paused") else "暂停识别",
            lambda: self.state.send("paused", not current.get("paused")),
        )

        menu.addItem_(NSMenuItem.sectionHeaderWithTitle_("翻译"))
        self._add_toggle(menu, "翻译字幕", "translate", enabled=self.state.can_translate)
        self._add_toggle(menu, "边说边翻译", "live_translate", enabled=translating)
        self._add_submenu(
            menu, "源语言", OPTIONS["language"], current.get("language"),
            lambda value: self.choose_runtime("language", value),
        )
        for title, key in (("翻译成", "target"), ("翻译模型", "claude_model")):
            self._add_submenu(
                menu, title, OPTIONS[key], current.get(key),
                lambda value, key=key: self.choose_runtime(key, value),
                enabled=translating,
            )

        menu.addItem_(NSMenuItem.sectionHeaderWithTitle_("字幕"))
        self._add_item(menu, "显示原文", self.toggle_source, checked=self.settings["show_source"])
        for title, key in (("背景透明度", "opacity"), ("字号", "font_size"), ("文字颜色", "color")):
            self._add_submenu(
                menu, title, OPTIONS[key], self.settings[key],
                lambda value, key=key: self.choose_appearance(key, value),
            )
        self._add_item(menu, "清空字幕", self.state.clear_entries)
        self._add_item(menu, "复制全部字幕", self.copy_transcript)
        self._add_item(menu, "恢复默认位置和大小", self.reset_frame)
        menu.addItem_(NSMenuItem.separatorItem())

        self._add_item(menu, "退出", self.state.done.set)
        return menu

    def _add_toggle(self, menu, title, key, enabled=True):
        on = bool(self.state.current.get(key))
        self._add_item(
            menu, title, lambda: self.choose_runtime(key, not on), checked=on, enabled=enabled
        )

    def _new_menu(self):
        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)
        return menu

    def _add_item(self, menu, title, action, checked=False, enabled=True):
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "choose:", "")
        item.setTarget_(self.menu_target)
        item.setTag_(len(self.menu_target.actions))
        item.setState_(NSControlStateValueOn if checked else NSControlStateValueOff)
        item.setEnabled_(enabled)
        self.menu_target.actions.append(action)
        menu.addItem_(item)

    def _add_submenu(self, menu, title, options, selected, on_choose, enabled=True):
        submenu = self._new_menu()
        for label, value in options:
            self._add_item(
                submenu, label, lambda value=value: on_choose(value), checked=value == selected
            )
        parent = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        parent.setSubmenu_(submenu)
        parent.setEnabled_(enabled)
        menu.addItem_(parent)

    def copy_transcript(self):
        pasteboard = NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_(self.state.transcript(), NSPasteboardTypeString)

    def choose_runtime(self, key, value):
        self.settings[key] = value
        self.state.send(key, value)
        self.save()

    def choose_appearance(self, key, value):
        self.settings[key] = value
        self._apply_appearance()
        self.resize_from(self.frame_tuple(), 0, 0, 0)
        self.save()

    def toggle_source(self):
        self.choose_appearance("show_source", not self.settings["show_source"])

    def reset_frame(self):
        self.resize_from(self._default_frame(), 0, 0, 0)
        self.save()

    def _apply_appearance(self):
        size = self.settings["font_size"]
        red, green, blue = TEXT_COLORS[self.settings["color"]]
        centered = NSMutableParagraphStyle.alloc().init()
        centered.setAlignment_(NSTextAlignmentCenter)
        spaced = NSMutableParagraphStyle.alloc().init()
        spaced.setAlignment_(NSTextAlignmentCenter)
        spaced.setParagraphSpacingBefore_(size * ENTRY_SPACING_RATIO)
        # Keeps the text readable when the background is nearly transparent.
        shadow = NSShadow.alloc().init()
        shadow.setShadowOffset_(NSMakeSize(0, -1))
        shadow.setShadowBlurRadius_(3)
        shadow.setShadowColor_(NSColor.colorWithCalibratedWhite_alpha_(0.0, 0.9))

        self.translation_font = NSFont.systemFontOfSize_(size)
        self.translation_style = {
            NSFontAttributeName: self.translation_font,
            NSForegroundColorAttributeName: NSColor.colorWithCalibratedRed_green_blue_alpha_(red, green, blue, 1.0),
            # The gap between subtitles belongs to the source line, when there is one.
            NSParagraphStyleAttributeName: centered if self.settings["show_source"] else spaced,
            NSShadowAttributeName: shadow,
        }
        self.source_style = {
            NSFontAttributeName: NSFont.systemFontOfSize_(round(size * SOURCE_SIZE_RATIO)),
            NSForegroundColorAttributeName: NSColor.colorWithCalibratedWhite_alpha_(0.8, 1.0),
            NSParagraphStyleAttributeName: spaced,
            NSShadowAttributeName: shadow,
        }
        self.background.opacity = self.settings["opacity"]
        self.background.setNeedsDisplay_(True)
        self.render(*self.content)

    def min_height(self):
        """One line of translation plus the window's margins."""
        line = self.text.layoutManager().defaultLineHeightForFont_(self.translation_font)
        return HANDLE_HEIGHT + BOTTOM_MARGIN + line

    def frame_tuple(self):
        frame = self.panel.frame()
        return frame.origin.x, frame.origin.y, frame.size.width, frame.size.height

    def resize_from(self, start, dx, dy, edges):
        following = self.is_following()
        frame = resized_frame(start, dx, dy, edges, MIN_WIDTH, self.min_height())
        self.panel.setFrame_display_(NSMakeRect(*frame), True)
        self.panel.invalidateShadow()
        self._fit_text(following)

    def save(self):
        save_settings({**self.settings, "frame": list(self.frame_tuple())}, self.settings_path)

    def is_following(self):
        """Whether the view is at the end, rather than scrolled back by the user."""
        visible = self.scroll.contentView().documentVisibleRect()
        end = self.text.frame().size.height
        return visible.origin.y + visible.size.height >= end - FOLLOW_TOLERANCE

    def _fit_text(self, following):
        self.text.layoutManager().ensureLayoutForTextContainer_(self.text.textContainer())
        self.text.sizeToFit()
        if following:
            self.text.scrollRangeToVisible_(NSMakeRange(self.text.textStorage().length(), 0))

    def render(self, entries, live_source, live_translation):
        self.content = (entries, live_source, live_translation)
        following = self.is_following()
        content = NSMutableAttributedString.alloc().init()

        def add(text, style):
            if text:
                piece = text if content.length() == 0 else "\n" + text
                content.appendAttributedString_(
                    NSAttributedString.alloc().initWithString_attributes_(piece, style)
                )

        # With translation off, the source is all there is to show.
        show_source = self.settings["show_source"] or not self.state.current.get("translate")
        for entry in entries:
            if show_source:
                add(entry["source"], self.source_style)
            add(entry["translation"], self.translation_style)
        if show_source:
            add(live_source, self.source_style)
        add(live_translation, self.translation_style)

        self.text.textStorage().setAttributedString_(content)
        self._fit_text(following)


def run_overlay(state, shutdown_timeout, exit_now):
    """Run the window on the main thread until state.done is set or Ctrl+C, then let
    the worker stop (for up to `shutdown_timeout` seconds) and call `exit_now`."""
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # no Dock icon
    allow_cursor_changes_in_background()

    window = SubtitleWindow(state)
    window.panel.orderFrontRegardless()
    shown_version = [None]
    closed_at = [None]

    def refresh(_timer):
        if state.done.is_set():
            if closed_at[0] is None:
                closed_at[0] = time.monotonic()
                window.save()
                window.panel.orderOut_(None)
            if state.stopped.is_set() or time.monotonic() - closed_at[0] > shutdown_timeout:
                exit_now()
            return
        entries, live_source, live_translation, version = state.snapshot()
        if version != shown_version[0]:
            shown_version[0] = version
            window.render(entries, live_source, live_translation)

    # The timer also gives Python regular chances to run the Ctrl+C handler.
    NSTimer.scheduledTimerWithTimeInterval_repeats_block_(0.1, True, refresh)
    signal.signal(signal.SIGINT, lambda *_: state.done.set())
    app.run()
