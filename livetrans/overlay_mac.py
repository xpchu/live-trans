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
    NSAlert,
    NSApplicationActivationPolicyRegular,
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
    NSTerminateCancel,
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
    NSWorkspace,
)
from Foundation import (
    NSAttributedString,
    NSMakeRange,
    NSMakeRect,
    NSMakeSize,
    NSMutableAttributedString,
    NSObject,
    NSTimer,
    NSURL,
)

from .i18n import tr
from .settings import SETTINGS_PATH
from .settings_mac import SettingsWindow, install_app_menu
from .window_model import (
    CLOSE_BUTTON_RIGHT,
    CLOSE_BUTTON_SIZE,
    CLOSE_BUTTON_TOP,
    CLOSE_FILL_ALPHA,
    CLOSE_FILL_ALPHA_HOVER,
    CLOSE_FILL_GREY,
    CLOSE_MARK_SIZE,
    CLOSE_MARK_WIDTH,
    BOTTOM,
    BOTTOM_MARGIN,
    CORNER_RADIUS,
    CORNER_SIZE,
    DEFAULT_HEIGHT,
    EDGE_THICKNESS,
    ENTRY_SPACING_RATIO,
    FOLLOW_TOLERANCE,
    GRIP_INSET,
    GRIP_WIDTH,
    HANDLE_HEIGHT,
    LEFT,
    MIN_WIDTH,
    PADDING,
    RIGHT,
    SOURCE_SIZE_RATIO,
    TEXT_COLORS,
    TOP,
    PAGE_TRANSLATION,
    Header,
    Separator,
    Status,
    SubtitleController,
    Submenu,
    resized_frame,
)

RESIZE_CURSOR_POSITIONS = {
    LEFT: NSCursorFrameResizePositionLeft,
    RIGHT: NSCursorFrameResizePositionRight,
    BOTTOM: NSCursorFrameResizePositionBottom,
    TOP: NSCursorFrameResizePositionTop,
    BOTTOM | LEFT: NSCursorFrameResizePositionBottomLeft,
    BOTTOM | RIGHT: NSCursorFrameResizePositionBottomRight,
    TOP | LEFT: NSCursorFrameResizePositionTopLeft,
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

    def mouseEntered_(self, _event):
        self.controller.close_button.setHidden_(False)

    def mouseExited_(self, _event):
        self.controller.close_button.setHidden_(True)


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


class CloseButton(NSView):
    """The cross in the top corner, which closes the subtitles but not the app."""

    def mouseDownCanMoveWindow(self):
        return False

    def acceptsFirstMouse_(self, _event):
        return True

    def mouseDown_(self, _event):
        pass  # keeps the press from moving the window

    def mouseUp_(self, event):
        if self.mouse_inRect_(self.convertPoint_fromView_(event.locationInWindow(), None), self.bounds()):
            self.controller.choose_translate(False)

    def mouseEntered_(self, _event):
        self.hovered = True
        self.setNeedsDisplay_(True)

    def mouseExited_(self, _event):
        self.hovered = False
        self.setNeedsDisplay_(True)

    def drawRect_(self, _rect):
        alpha = CLOSE_FILL_ALPHA_HOVER if getattr(self, "hovered", False) else CLOSE_FILL_ALPHA
        NSColor.colorWithCalibratedWhite_alpha_(CLOSE_FILL_GREY, alpha).set()
        NSBezierPath.bezierPathWithOvalInRect_(self.bounds()).fill()
        size = self.bounds().size
        middle_x, middle_y = size.width / 2, size.height / 2
        arm = CLOSE_MARK_SIZE / 2
        cross = NSBezierPath.bezierPath()
        cross.moveToPoint_((middle_x - arm, middle_y - arm))
        cross.lineToPoint_((middle_x + arm, middle_y + arm))
        cross.moveToPoint_((middle_x - arm, middle_y + arm))
        cross.lineToPoint_((middle_x + arm, middle_y - arm))
        cross.setLineWidth_(CLOSE_MARK_WIDTH)
        cross.setLineCapStyle_(NSLineCapStyleRound)
        NSColor.whiteColor().set()
        cross.stroke()


class AppDelegate(NSObject):
    def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
        # Clicking the Dock icon, or opening the app again, brings back closed subtitles,
        # and otherwise shows the settings.
        if self.window.subtitles_closed():
            self.window.choose_translate(True)
        else:
            self.window.open_settings()
        return True

    def applicationShouldTerminate_(self, _app):
        self.window.state.done.set()  # the timer below shuts down in the proper order
        return NSTerminateCancel


class MenuTarget(NSObject):
    @objc.typedSelector(b"v@:@")
    def choose_(self, item):
        self.actions[item.tag()]()


class SubtitleWindow(SubtitleController):
    def __init__(self, state, settings_path=SETTINGS_PATH):
        super().__init__(state, settings_path)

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
        self.close_button = CloseButton.alloc().initWithFrame_(
            NSMakeRect(
                width - CLOSE_BUTTON_RIGHT - CLOSE_BUTTON_SIZE,
                height - CLOSE_BUTTON_TOP - CLOSE_BUTTON_SIZE,
                CLOSE_BUTTON_SIZE,
                CLOSE_BUTTON_SIZE,
            )
        )
        self.close_button.setAutoresizingMask_(NSViewMinXMargin | NSViewMinYMargin)
        self.close_button.setHidden_(True)
        self.close_button.controller = self
        self.background.addSubview_(self.close_button)
        for view in (self.background, self.close_button):
            view.addTrackingArea_(
                NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                    view.bounds(),
                    NSTrackingMouseEnteredAndExited | NSTrackingActiveAlways | NSTrackingInVisibleRect,
                    view,
                    None,
                )
            )
        self.menu_target = MenuTarget.alloc().init()
        self.hovered_handle = None
        self.background.controller = self
        self.text.controller = self
        self.settings_window = None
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
        # No handle in the top right corner, where the close button is.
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
        ]
        for edges, rect, mask in handles:
            handle = ResizeHandle.alloc().initWithFrame_(NSMakeRect(*rect))
            handle.setAutoresizingMask_(mask)
            handle.configure(self, edges)
            self.background.addSubview_(handle)

    def build_menu(self):
        """Built each time it opens, so devices and check marks are always current."""
        self.menu_target.actions = []
        return self._render_menu(self.menu_model())

    def _render_menu(self, items):
        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)
        for item in items:
            if isinstance(item, Header):
                menu.addItem_(NSMenuItem.sectionHeaderWithTitle_(item.title))
            elif isinstance(item, Separator):
                menu.addItem_(NSMenuItem.separatorItem())
            elif isinstance(item, Status):
                status = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(item.title, None, "")
                status.setEnabled_(False)
                menu.addItem_(status)
            elif isinstance(item, Submenu):
                parent = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(item.title, None, "")
                parent.setSubmenu_(self._render_menu(item.actions))
                parent.setEnabled_(item.enabled)
                menu.addItem_(parent)
            else:
                entry = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(item.title, "choose:", "")
                entry.setTarget_(self.menu_target)
                entry.setTag_(len(self.menu_target.actions))
                entry.setState_(NSControlStateValueOn if item.checked else NSControlStateValueOff)
                entry.setEnabled_(item.enabled)
                self.menu_target.actions.append(item.callback)
                menu.addItem_(entry)
        return menu

    def set_window_visible(self, visible):
        if visible:
            self.panel.orderFrontRegardless()
        else:
            self.panel.orderOut_(None)
            self.close_button.setHidden_(True)  # the mouse leaving a closed window goes unreported

    def open_settings(self, page=None):
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self)
        self.settings_window.show(page)

    def install_menu(self):
        self.app_menu_target = install_app_menu(NSApplication.sharedApplication(), self.open_settings)

    def apply_language(self):
        self.install_menu()
        if self.settings_window:
            self.settings_window.apply_language()

    def open_url(self, url):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))

    def copy_text(self, text):
        pasteboard = NSPasteboard.generalPasteboard()
        pasteboard.clearContents()
        pasteboard.setString_forType_(text, NSPasteboardTypeString)

    def apply_appearance(self):
        self._apply_appearance()
        self.resize_from(self.frame_tuple(), 0, 0, 0)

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

        show_source = self.showing_source()
        for source, translation in self.display_rows(entries, self.text.bounds().size.width):
            if show_source:
                add(source, self.source_style)
            add(translation, self.translation_style)
        if show_source:
            add(live_source, self.source_style)
        add(live_translation, self.translation_style)

        self.text.textStorage().setAttributedString_(content)
        self._fit_text(following)


def run_overlay(state, shutdown_timeout, exit_now):
    """Run the window on the main thread until state.done is set or Ctrl+C, then let
    the worker stop (for up to `shutdown_timeout` seconds) and call `exit_now`."""
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)  # stays in the Dock while running
    allow_cursor_changes_in_background()

    window = SubtitleWindow(state)
    window.set_window_visible(not window.subtitles_closed())
    delegate = AppDelegate.alloc().init()
    delegate.window = window
    app.setDelegate_(delegate)
    window.install_menu()
    shown_version = [None]
    closed_at = [None]

    def refresh(_timer):
        if state.done.is_set():
            if closed_at[0] is None:
                closed_at[0] = time.monotonic()
                window.save()
                window.panel.orderOut_(None)
            if state.stopped.is_set() or time.monotonic() - closed_at[0] > shutdown_timeout:
                if state.error:
                    # With no terminal, this may be the only place the reason shows up.
                    alert = NSAlert.alloc().init()
                    alert.setMessageText_(tr("字幕已停止"))
                    alert.setInformativeText_(state.error)
                    app.activateIgnoringOtherApps_(True)
                    alert.runModal()
                exit_now()
            return
        if state.wants_settings:
            state.wants_settings = False
            window.open_settings(PAGE_TRANSLATION)
        entries, live_source, live_translation, version = state.snapshot()
        if version != shown_version[0]:
            shown_version[0] = version
            window.render(entries, live_source, live_translation)
            if window.settings_window:
                window.settings_window.sync()

    # The timer also gives Python regular chances to run the Ctrl+C handler.
    NSTimer.scheduledTimerWithTimeInterval_repeats_block_(0.1, True, refresh)
    signal.signal(signal.SIGINT, lambda *_: state.done.set())
    app.run()
