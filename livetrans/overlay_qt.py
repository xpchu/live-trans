"""Always-on-top subtitle window built with Qt, for Windows.

The same window as overlay_mac: drag the top strip to move it, drag an edge or corner to
resize it, scroll back through the history, and right-click for the menu.
"""
import signal
import time

from PySide6.QtCore import QRect, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QMenu,
    QMessageBox,
    QTextEdit,
    QWidget,
)

from .i18n import tr
from .settings import SETTINGS_PATH
from .settings_qt import SettingsWindow
from .window_model import (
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

RESIZE_CURSORS = {
    LEFT: Qt.SizeHorCursor,
    RIGHT: Qt.SizeHorCursor,
    TOP: Qt.SizeVerCursor,
    BOTTOM: Qt.SizeVerCursor,
    TOP | LEFT: Qt.SizeFDiagCursor,
    BOTTOM | RIGHT: Qt.SizeFDiagCursor,
    TOP | RIGHT: Qt.SizeBDiagCursor,
    BOTTOM | LEFT: Qt.SizeBDiagCursor,
}


TEXT_STYLE = """
QTextEdit { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; }
QScrollBar::handle:vertical { background: rgba(255, 255, 255, 90); border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
"""


class ResizeHandle(QWidget):
    def __init__(self, parent, controller, edges):
        super().__init__(parent)
        self.controller = controller
        self.edges = edges
        self.setCursor(RESIZE_CURSORS[edges])

    def mousePressEvent(self, event):
        self.start_mouse = event.globalPosition()
        self.start_frame = self.controller.frame_tuple()

    def mouseMoveEvent(self, event):
        moved = event.globalPosition() - self.start_mouse
        self.controller.resize_from(self.start_frame, moved.x(), moved.y(), self.edges)


class Surface(QWidget):
    """The window itself: paints the rounded background and handles moving and the menu."""

    def __init__(self, controller):
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus
        super().__init__(None, flags)
        self.controller = controller
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_MacAlwaysShowToolWindow)  # for trying this window on a Mac
        self.setFocusPolicy(Qt.NoFocus)
        self.drag_offset = None

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor.fromRgbF(0, 0, 0, self.controller.settings["opacity"]))
        painter.drawRoundedRect(self.rect(), CORNER_RADIUS, CORNER_RADIUS)

        # Where to drag the window from.
        painter.setBrush(QColor.fromRgbF(1, 1, 1, 0.35))
        painter.drawRoundedRect(self.width() // 2 - 24, 7, 48, 4, 2, 2)

        # An arc that follows the rounded corner, marking where to resize from.
        pen = QPen(QColor.fromRgbF(1, 1, 1, 0.6), GRIP_WIDTH)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        radius = CORNER_RADIUS - GRIP_INSET
        box = QRect(
            self.width() - GRIP_INSET - 2 * radius,
            self.height() - GRIP_INSET - 2 * radius,
            2 * radius,
            2 * radius,
        )
        painter.drawArc(box, 270 * 16, 90 * 16)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_offset = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if self.drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self.drag_offset)

    def mouseReleaseEvent(self, _event):
        self.drag_offset = None

    def contextMenuEvent(self, event):
        self.controller.show_menu(event.globalPos())

    def resizeEvent(self, _event):
        self.controller.layout()


class SubtitleWindow(SubtitleController):
    def __init__(self, state, settings_path=SETTINGS_PATH):
        super().__init__(state, settings_path)
        self.surface = Surface(self)
        self.settings_window = None

        self.text = QTextEdit(self.surface)
        self.text.setReadOnly(True)
        self.text.setTextInteractionFlags(Qt.NoTextInteraction)
        self.text.setFocusPolicy(Qt.NoFocus)
        self.text.setFrameShape(QFrame.NoFrame)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setContextMenuPolicy(Qt.NoContextMenu)  # falls through to the window's menu
        self.text.setStyleSheet(TEXT_STYLE)
        self.text.viewport().setAutoFillBackground(False)
        # Keeps the text readable when the background is nearly transparent.
        shadow = QGraphicsDropShadowEffect(self.text)
        shadow.setBlurRadius(6)
        shadow.setOffset(0, 1)
        shadow.setColor(QColor(0, 0, 0, 230))
        self.text.setGraphicsEffect(shadow)

        self.handles = [
            ResizeHandle(self.surface, self, edges) for edges in RESIZE_CURSORS
        ]
        self.apply_appearance()
        self.surface.setGeometry(*self._initial_frame())
        self.layout()
        self.resize_from(self.frame_tuple(), 0, 0, 0)

    def _initial_frame(self):
        saved = self.settings["frame"]
        if saved:
            frame = QRect(*[int(n) for n in saved])
            # Ignore a position left over from a display that is no longer connected.
            for screen in QGuiApplication.screens():
                overlap = screen.availableGeometry().intersected(frame)
                if overlap.width() > 40 and overlap.height() > 0:
                    return tuple(int(n) for n in saved)
        return self._default_frame()

    def _default_frame(self):
        area = QGuiApplication.primaryScreen().availableGeometry()
        width = int(area.width() * 0.7)
        return (area.x() + (area.width() - width) // 2, area.bottom() - DEFAULT_HEIGHT - 60, width, DEFAULT_HEIGHT)

    def layout(self):
        width, height = self.surface.width(), self.surface.height()
        self.text.setGeometry(
            PADDING, HANDLE_HEIGHT, width - 2 * PADDING, height - HANDLE_HEIGHT - BOTTOM_MARGIN
        )
        edge, corner = EDGE_THICKNESS, CORNER_SIZE
        long_x, long_y = width - 2 * corner, height - 2 * corner
        places = {
            TOP: (corner, 0, long_x, edge),
            BOTTOM: (corner, height - edge, long_x, edge),
            LEFT: (0, corner, edge, long_y),
            RIGHT: (width - edge, corner, edge, long_y),
            TOP | LEFT: (0, 0, corner, corner),
            TOP | RIGHT: (width - corner, 0, corner, corner),
            BOTTOM | LEFT: (0, height - corner, corner, corner),
            BOTTOM | RIGHT: (width - corner, height - corner, corner, corner),
        }
        for handle in self.handles:
            handle.setGeometry(*places[handle.edges])
            handle.raise_()

    def show_menu(self, position):
        self._render_menu(self.menu_model()).exec(position)

    def _render_menu(self, items, parent=None):
        menu = QMenu(parent or self.surface)
        for item in items:
            if isinstance(item, Separator):
                menu.addSeparator()
            elif isinstance(item, (Status, Header)):
                if isinstance(item, Header):
                    menu.addSeparator()
                menu.addAction(item.title).setEnabled(False)
            elif isinstance(item, Submenu):
                submenu = self._render_menu(item.actions, menu)
                submenu.setTitle(item.title)
                submenu.setEnabled(item.enabled)
                menu.addMenu(submenu)
            else:
                action = menu.addAction(item.title)
                action.setCheckable(item.checked)
                action.setChecked(item.checked)
                action.setEnabled(item.enabled)
                action.triggered.connect(lambda _checked=False, run=item.callback: run())
        return menu

    def open_settings(self, page=None):
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self)
        self.settings_window.show_page(page)

    def apply_language(self):
        if self.settings_window:
            self.settings_window.apply_language()

    def open_url(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def copy_text(self, text):
        QGuiApplication.clipboard().setText(text)

    def apply_appearance(self):
        size = self.settings["font_size"]
        self.translation_font = QFont()
        self.translation_font.setPixelSize(size)
        self.source_font = QFont()
        self.source_font.setPixelSize(round(size * SOURCE_SIZE_RATIO))
        self.text_color = QColor.fromRgbF(*TEXT_COLORS[self.settings["color"]])
        self.surface.update()
        self.render(*self.content)
        if self.surface.width():
            self.resize_from(self.frame_tuple(), 0, 0, 0)

    def reset_frame(self):
        self.resize_from(self._default_frame(), 0, 0, 0)
        self.save()

    def min_height(self):
        """One line of translation plus the window's margins."""
        return HANDLE_HEIGHT + BOTTOM_MARGIN + QFontMetrics(self.translation_font).lineSpacing()

    def frame_tuple(self):
        frame = self.surface.geometry()
        return frame.x(), frame.y(), frame.width(), frame.height()

    def resize_from(self, start, dx, dy, edges):
        following = self.is_following()
        # resized_frame's y points up, Qt's points down.
        x, y, width, height = start
        x, up, width, height = resized_frame(
            (x, -(y + height), width, height), dx, -dy, edges, MIN_WIDTH, self.min_height()
        )
        self.surface.setGeometry(int(x), int(-(up + height)), int(width), int(height))
        if following:
            self._scroll_to_end()

    def is_following(self):
        """Whether the view is at the end, rather than scrolled back by the user."""
        bar = self.text.verticalScrollBar()
        return bar.value() >= bar.maximum() - FOLLOW_TOLERANCE

    def _scroll_to_end(self):
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.maximum())

    def render(self, entries, live_source, live_translation):
        self.content = (entries, live_source, live_translation)
        following = self.is_following()
        bar = self.text.verticalScrollBar()
        position = bar.value()

        document = self.text.document()
        document.clear()
        cursor = QTextCursor(document)
        first = [True]

        def add(text, font, color, gap):
            if not text:
                return
            block = QTextBlockFormat()
            block.setAlignment(Qt.AlignHCenter)
            if not first[0]:
                block.setTopMargin(gap)
            character = QTextCharFormat()
            character.setFont(font)
            character.setForeground(color)
            if first[0]:
                cursor.setBlockFormat(block)
            else:
                cursor.insertBlock(block)
            first[0] = False
            cursor.insertText(text, character)

        gap = self.settings["font_size"] * ENTRY_SPACING_RATIO
        grey = QColor.fromRgbF(0.8, 0.8, 0.8)
        show_source = self.showing_source()
        for source, translation in [(e["source"], e["translation"]) for e in entries] + [
            (live_source, live_translation)
        ]:
            if show_source:
                add(source, self.source_font, grey, gap)
            add(translation, self.translation_font, self.text_color, 0 if show_source else gap)

        if following:
            self._scroll_to_end()
        else:
            bar.setValue(position)


def run_overlay(state, shutdown_timeout, exit_now):
    """Run the window on the main thread until state.done is set or Ctrl+C, then let
    the worker stop (for up to `shutdown_timeout` seconds) and call `exit_now`."""
    app = QApplication([])
    # Closing the settings must not end the app while the subtitles are still up.
    app.setQuitOnLastWindowClosed(False)
    window = SubtitleWindow(state)
    window.surface.show()
    shown_version = [None]
    closed_at = [None]

    def refresh():
        if state.done.is_set():
            if closed_at[0] is None:
                closed_at[0] = time.monotonic()
                window.save()
                window.surface.hide()
            if state.stopped.is_set() or time.monotonic() - closed_at[0] > shutdown_timeout:
                timer.stop()  # the message box below keeps events running
                if state.error:
                    # With no terminal, this may be the only place the reason shows up.
                    QMessageBox.critical(None, tr("字幕已停止"), state.error)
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
    timer = QTimer()
    timer.timeout.connect(refresh)
    timer.start(100)
    signal.signal(signal.SIGINT, lambda *_: state.done.set())
    app.exec()
