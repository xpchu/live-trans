"""The settings window with Qt, for Windows: the same pages as on a Mac, a sidebar and
rounded groups, in colors that follow the system's light or dark mode."""
from PySide6.QtCore import QPropertyAnimation, QRectF, QSize, Qt, Property
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .i18n import tr
from .window_model import Button, Choice, Field, Info, Slider, Toggle, page_layout

LIGHT = dict(window="#f3f3f3", side="#ebebeb", card="#ffffff", border="#e0e0e0", text="#1b1b1b", muted="#6b6b6b", accent="#0a84ff", control="#fbfbfb", hover="#dcdcdc")
DARK = dict(window="#202020", side="#2a2a2a", card="#2d2d2d", border="#3c3c3c", text="#f2f2f2", muted="#a8a8a8", accent="#0a84ff", control="#383838", hover="#3a3a3a")

STYLE = """
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"; font-size: 14px; color: {text}; }}
#Settings, #Page, QScrollArea {{ background: {window}; border: none; }}
#Sidebar {{ background: {side}; border: none; outline: none; padding: 8px; }}
#Sidebar::item {{ padding: 8px 10px; border-radius: 6px; }}
#Sidebar::item:hover {{ background: {hover}; }}
#Sidebar::item:selected {{ background: {accent}; color: white; }}
#PageTitle {{ font-size: 24px; font-weight: 600; }}
#GroupTitle {{ font-weight: 600; }}
#Footer, #InfoValue {{ color: {muted}; }}
#Footer {{ font-size: 12px; }}
#Card {{ background: {card}; border: 1px solid {border}; border-radius: 10px; }}
#Line {{ background: {border}; max-height: 1px; min-height: 1px; border: none; }}
QLineEdit, QComboBox, QPushButton {{
    background: {control}; border: 1px solid {border}; border-radius: 6px; padding: 5px 10px; min-height: 18px;
}}
QLineEdit:focus {{ border-color: {accent}; }}
QPushButton:hover, QComboBox:hover {{ background: {hover}; }}
QPushButton[segment="true"] {{ border-radius: 0; padding: 5px 12px; }}
QPushButton[segment="true"]:checked {{ background: {accent}; color: white; border-color: {accent}; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView {{ background: {card}; border: 1px solid {border}; selection-background-color: {accent}; }}
*:disabled {{ color: {muted}; }}
"""


class Switch(QAbstractButton):
    """An on/off switch with a sliding knob."""

    def __init__(self, accent):
        super().__init__()
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.ClickFocus)  # so that a field being edited gets saved
        self.accent = QColor(accent)
        self._position = 0.0
        self.animation = QPropertyAnimation(self, b"position", self)
        self.animation.setDuration(120)
        self.toggled.connect(self._slide)

    def sizeHint(self):
        return QSize(40, 22)

    def _slide(self, on):
        self.animation.stop()
        self.animation.setEndValue(1.0 if on else 0.0)
        self.animation.start()

    def get_position(self):
        return self._position

    def set_position(self, value):
        self._position = value
        self.update()

    position = Property(float, get_position, set_position)

    def set_on(self, on):
        """Reflect a value without animating or reporting a change."""
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        self._position = 1.0 if on else 0.0
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        off = QColor(140, 140, 140)
        color = QColor(
            *(int(a + (b - a) * self._position) for a, b in zip(off.getRgb()[:3], self.accent.getRgb()[:3]))
        )
        painter.setOpacity(1.0 if self.isEnabled() else 0.4)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        height = self.height()
        painter.drawRoundedRect(QRectF(0, 0, self.width(), height), height / 2, height / 2)
        painter.setBrush(QColor("white"))
        knob = height - 4
        painter.drawEllipse(QRectF(2 + (self.width() - height) * self._position, 2, knob, knob))


class Segments(QWidget):
    """A row of buttons of which one is selected."""

    def __init__(self, labels, on_choose):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for index, label in enumerate(labels):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setProperty("segment", True)
            self.group.addButton(button, index)
            layout.addWidget(button)
        self.group.idClicked.connect(on_choose)

    def select(self, index):
        button = self.group.button(index)
        if button:
            button.setChecked(True)


class StopSlider(QWidget):
    """The name of the current stop, then a slider that can only rest on a stop."""

    def __init__(self, labels, on_choose):
        super().__init__()
        self.labels = labels
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.name = QLabel()
        self.name.setObjectName("InfoValue")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, len(labels) - 1)
        self.slider.setPageStep(1)
        self.slider.setTickPosition(QSlider.TicksBelow)
        self.slider.setTickInterval(1)
        self.slider.setFixedWidth(200)
        layout.addWidget(self.name)
        layout.addWidget(self.slider)
        self.slider.valueChanged.connect(self._moved)
        self.on_choose = on_choose

    def _moved(self, index):
        self.name.setText(self.labels[index])
        self.on_choose(index)

    def select(self, index):
        self.slider.blockSignals(True)
        self.slider.setValue(index)
        self.slider.blockSignals(False)
        self.name.setText(self.labels[index])


class SettingsWindow:
    def __init__(self, controller):
        self.controller = controller
        self.controls = []
        self.layout_seen = None
        self.page_index = 0
        scheme = QGuiApplication.styleHints().colorScheme()
        self.colors = DARK if scheme == Qt.ColorScheme.Dark else LIGHT

        self.window = QWidget()
        self.window.setObjectName("Settings")
        self.window.setWindowTitle(tr("LiveTrans 设置"))
        self.window.setStyleSheet(STYLE.format(**self.colors))
        self.window.resize(780, 580)
        self.window.setMinimumSize(640, 420)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(180)
        for page in controller.settings_pages():
            QListWidgetItem(page.title, self.sidebar)
        self.sidebar.currentRowChanged.connect(self._select)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        layout = QHBoxLayout(self.window)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar)
        layout.addWidget(self.scroll, 1)

    def apply_language(self):
        self.window.setWindowTitle(tr("LiveTrans 设置"))
        for index, page in enumerate(self.controller.settings_pages()):
            self.sidebar.item(index).setText(page.title)
        self.sync()

    def show_page(self, page_index=None):
        self.controller.refresh_devices()
        pages = self.controller.settings_pages()
        if page_index is not None:
            self.page_index = page_index
        self.sidebar.blockSignals(True)
        self.sidebar.setCurrentRow(self.page_index)
        self.sidebar.blockSignals(False)
        self._build(pages[self.page_index])
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def _select(self, row):
        if row >= 0:
            self.page_index = row
            self._build(self.controller.settings_pages()[row])

    def sync(self):
        """Bring the page up to date, in place if possible so that nothing loses focus."""
        if not self.window.isVisible():
            return
        page = self.controller.settings_pages()[self.page_index]
        if page_layout(page) != self.layout_seen:
            self._build(page)
            return
        rows = [row for group in page.groups for row in group.rows]
        for row, control in zip(rows, self.controls):
            self._update(row, control)

    def _build(self, page):
        self.layout_seen = page_layout(page)
        self.controls = []
        body = QWidget()
        body.setObjectName("Page")
        body.setFocusPolicy(Qt.ClickFocus)  # clicking anywhere finishes editing, which saves it
        column = QVBoxLayout(body)
        column.setContentsMargins(28, 22, 28, 28)
        column.setSpacing(6)
        title = QLabel(page.title)
        title.setObjectName("PageTitle")
        column.addWidget(title)
        for group in page.groups:
            column.addSpacing(14)
            if group.title:
                heading = QLabel(group.title)
                heading.setObjectName("GroupTitle")
                column.addWidget(heading)
            column.addWidget(self._card(group))
            if group.footer:
                footer = QLabel(group.footer)
                footer.setObjectName("Footer")
                footer.setWordWrap(True)
                column.addWidget(footer)
        column.addStretch(1)
        self.scroll.setWidget(body)

    def _card(self, group):
        card = QFrame()
        card.setObjectName("Card")
        rows = QVBoxLayout(card)
        rows.setContentsMargins(14, 4, 14, 4)
        rows.setSpacing(0)
        for index, row in enumerate(group.rows):
            if index:
                line = QFrame()
                line.setObjectName("Line")
                rows.addWidget(line)
            rows.addWidget(self._row(row))
        return card

    def _row(self, row):
        control = self._make_control(row)
        self.controls.append(control)
        self._update(row, control)
        holder = QWidget()
        holder.setMinimumHeight(44)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(QLabel(row.title))
        line.addStretch(1)
        line.addWidget(control)
        return holder

    def _after(self, callback):
        def run(*args):
            callback(*args)
            self.sync()

        return run

    def _make_control(self, row):
        if isinstance(row, Toggle):
            control = Switch(self.colors["accent"])
            control.toggled.connect(self._after(row.on_change))
        elif isinstance(row, (Choice, Slider)):
            values = [value for _, value in row.options]
            labels = [label for label, _ in row.options]
            choose = self._after(lambda index, on_change=row.on_change: on_change(values[index]))
            if isinstance(row, Slider):
                control = StopSlider(labels, choose)
            elif row.segmented:
                control = Segments(labels, choose)
            else:
                control = QComboBox()
                control.addItems(labels)
                control.setMinimumWidth(180)
                control.activated.connect(choose)
        elif isinstance(row, Field):
            control = QLineEdit()
            control.setPlaceholderText(row.placeholder)
            control.setFixedWidth(320)
            if row.secret:
                control.setEchoMode(QLineEdit.Password)
            control.editingFinished.connect(
                self._after(lambda c=control, on_change=row.on_change: on_change(c.text()))
            )
        elif isinstance(row, Button):
            control = QPushButton(row.label)
            control.clicked.connect(self._after(lambda _checked=False, run=row.callback: run()))
        else:
            # A result can be a long error message, worth being able to read and copy.
            control = QLabel()
            control.setObjectName("InfoValue")
            control.setWordWrap(True)
            control.setMaximumWidth(380)
            control.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            control.setTextInteractionFlags(Qt.TextSelectableByMouse)
        return control

    def _update(self, row, control):
        if isinstance(row, Info):
            control.setText(row.value)
            return
        control.setEnabled(row.enabled)
        if isinstance(row, Toggle):
            control.set_on(row.value)
        elif isinstance(row, Field):
            if not control.hasFocus():  # never overwrite what is being typed
                control.setText(row.value)
        elif isinstance(row, (Choice, Slider)):
            values = [value for _, value in row.options]
            index = values.index(row.value) if row.value in values else -1
            if isinstance(row, Slider) or row.segmented:
                control.select(index)
            else:
                control.setCurrentIndex(index)
