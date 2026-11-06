"""The settings window on a Mac, laid out like System Settings: a sidebar of pages, each
page a column of rounded groups. System colors make it follow light and dark mode."""
import objc
from AppKit import (
    NSApp,
    NSBackingStoreBuffered,
    NSBox,
    NSBoxCustom,
    NSBoxSeparator,
    NSButton,
    NSBezelStyleRounded,
    NSColor,
    NSControlSizeMini,
    NSControlStateValueOff,
    NSControlStateValueOn,
    NSEvent,
    NSEventMaskLeftMouseDown,
    NSFont,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSImage,
    NSImageSymbolConfiguration,
    NSImageView,
    NSLayoutAttributeLeading,
    NSLayoutAttributeWidth,
    NSLayoutConstraint,
    NSMenu,
    NSMenuItem,
    NSPopUpButton,
    NSScrollView,
    NSSecureTextField,
    NSSegmentedControl,
    NSSegmentSwitchTrackingSelectOne,
    NSSlider,
    NSSplitViewController,
    NSSplitViewItem,
    NSStackView,
    NSSwitch,
    NSTableCellView,
    NSTextAlignmentLeft,
    NSTextAlignmentRight,
    NSTextFieldRoundedBezel,
    NSTableColumn,
    NSTableView,
    NSTableViewStyleSourceList,
    NSTextField,
    NSTextView,
    NSToolbar,
    NSUserInterfaceLayoutOrientationVertical,
    NSView,
    NSViewController,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskFullSizeContentView,
    NSWindowStyleMaskMiniaturizable,
    NSWindowStyleMaskResizable,
    NSWindowStyleMaskTitled,
    NSWindowToolbarStyleUnified,
)
from Foundation import NSEdgeInsetsMake, NSIndexSet, NSMakeRect, NSObject, NSPointInRect

from .i18n import tr
from .window_model import Button, Choice, Field, Info, Slider, Toggle, page_layout

WINDOW_SIZE = (760, 560)
SIDEBAR_WIDTH = 200
PAGE_MARGIN = 24
ROW_HEIGHT = 44
ROW_MARGIN = 14
GROUP_RADIUS = 10
FIELD_WIDTH = 300
SLIDER_WIDTH = 180
INFO_WIDTH = 340
ICON_SIZE = 22


class FlippedView(NSView):
    def isFlipped(self):
        return True  # a page starts at the top of the scroll view


class ActionTarget(NSObject):
    @objc.typedSelector(b"v@:@")
    def fire_(self, sender):
        self.callback(sender)


class SidebarSource(NSObject):
    """Rows of the sidebar: a colored icon and a page title."""

    def numberOfRowsInTableView_(self, _table):
        return len(self.pages)

    def tableView_heightOfRow_(self, _table, _row):
        return 34

    def tableView_viewForTableColumn_row_(self, _table, _column, row):
        page = self.pages[row]
        cell = NSTableCellView.alloc().initWithFrame_(NSMakeRect(0, 0, SIDEBAR_WIDTH, 34))

        icon = NSImageView.alloc().init()
        configuration = NSImageSymbolConfiguration.configurationWithPointSize_weight_(13, NSFontWeightMedium)
        icon.setImage_(
            NSImage.imageWithSystemSymbolName_accessibilityDescription_(page.symbol, None)
            .imageWithSymbolConfiguration_(configuration)
        )
        icon.setContentTintColor_(NSColor.whiteColor())

        tile = NSBox.alloc().init()
        tile.setBoxType_(NSBoxCustom)
        tile.setBorderWidth_(0)
        tile.setCornerRadius_(6)
        tile.setFillColor_(getattr(NSColor, f"system{page.color}Color")())

        label = NSTextField.labelWithString_(page.title)
        label.setFont_(NSFont.systemFontOfSize_(13))
        cell.setTextField_(label)

        for view in (tile, icon, label):
            view.setTranslatesAutoresizingMaskIntoConstraints_(False)
            cell.addSubview_(view)
        NSLayoutConstraint.activateConstraints_([
            tile.leadingAnchor().constraintEqualToAnchor_constant_(cell.leadingAnchor(), 4),
            tile.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
            tile.widthAnchor().constraintEqualToConstant_(ICON_SIZE),
            tile.heightAnchor().constraintEqualToConstant_(ICON_SIZE),
            icon.centerXAnchor().constraintEqualToAnchor_(tile.centerXAnchor()),
            icon.centerYAnchor().constraintEqualToAnchor_(tile.centerYAnchor()),
            label.leadingAnchor().constraintEqualToAnchor_constant_(tile.trailingAnchor(), 8),
            label.trailingAnchor().constraintLessThanOrEqualToAnchor_(cell.trailingAnchor()),
            label.centerYAnchor().constraintEqualToAnchor_(cell.centerYAnchor()),
        ])
        return cell

    def tableViewSelectionDidChange_(self, notification):
        row = notification.object().selectedRow()
        if row >= 0:
            self.on_select(row)


class WindowDelegate(NSObject):
    def windowWillClose_(self, notification):
        notification.object().makeFirstResponder_(None)  # commit a field still being edited

    def windowDidResignKey_(self, notification):
        notification.object().makeFirstResponder_(None)  # likewise, when going to another app


def _pin(view, parent, margin=0):
    view.setTranslatesAutoresizingMaskIntoConstraints_(False)
    NSLayoutConstraint.activateConstraints_([
        view.topAnchor().constraintEqualToAnchor_constant_(parent.topAnchor(), margin),
        view.bottomAnchor().constraintEqualToAnchor_constant_(parent.bottomAnchor(), -margin),
        view.leadingAnchor().constraintEqualToAnchor_constant_(parent.leadingAnchor(), margin),
        view.trailingAnchor().constraintEqualToAnchor_constant_(parent.trailingAnchor(), -margin),
    ])


def _caption(text, font):
    label = NSTextField.wrappingLabelWithString_(text)
    label.setFont_(font)
    label.setTextColor_(NSColor.secondaryLabelColor())
    label.setAlignment_(NSTextAlignmentLeft)
    return label


class SettingsWindow:
    def __init__(self, controller):
        self.controller = controller
        self.controls = []  # (row kind, control), in page order, for updating in place
        self.targets = []  # controls hold their targets weakly
        self.layout = None
        self.page_index = 0

        style = (
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
            | NSWindowStyleMaskResizable | NSWindowStyleMaskFullSizeContentView
        )
        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, *WINDOW_SIZE), style, NSBackingStoreBuffered, False
        )
        self.window.setReleasedWhenClosed_(False)
        self.window.setToolbar_(NSToolbar.alloc().initWithIdentifier_("settings"))
        self.window.setToolbarStyle_(NSWindowToolbarStyleUnified)
        self.delegate = WindowDelegate.alloc().init()
        self.window.setDelegate_(self.delegate)
        # Controls like switches and pop-ups do not take the focus from a text field, so
        # clicking one would not finish the editing and what was typed would not be saved.
        self.click_monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            NSEventMaskLeftMouseDown, self._finish_editing_on_click
        )

        self.source = SidebarSource.alloc().init()
        self.source.pages = controller.settings_pages()
        self.source.on_select = self._select

        split = NSSplitViewController.alloc().init()
        sidebar = NSSplitViewItem.sidebarWithViewController_(self._sidebar_controller())
        sidebar.setMinimumThickness_(SIDEBAR_WIDTH)
        sidebar.setMaximumThickness_(SIDEBAR_WIDTH)
        sidebar.setCanCollapse_(False)
        split.addSplitViewItem_(sidebar)
        split.addSplitViewItem_(NSSplitViewItem.splitViewItemWithViewController_(self._content_controller()))
        self.split = split
        self.window.setContentViewController_(split)
        self.window.setContentMinSize_((WINDOW_SIZE[0] - 120, 420))
        self.window.setContentSize_(WINDOW_SIZE)
        self.window.center()

    def _finish_editing_on_click(self, event):
        responder = self.window.firstResponder()
        if responder and responder.isKindOfClass_(NSTextView) and responder.isFieldEditor():
            field = responder.delegate()
            inside = event.window() == self.window and NSPointInRect(
                field.convertPoint_fromView_(event.locationInWindow(), None), field.bounds()
            )
            if not inside:
                self.window.makeFirstResponder_(None)
        return event

    def _sidebar_controller(self):
        self.table = NSTableView.alloc().init()
        self.table.setStyle_(NSTableViewStyleSourceList)
        self.table.setHeaderView_(None)
        self.table.addTableColumn_(NSTableColumn.alloc().initWithIdentifier_("page"))
        self.table.setDataSource_(self.source)
        self.table.setDelegate_(self.source)

        scroll = NSScrollView.alloc().init()
        scroll.setDocumentView_(self.table)
        scroll.setDrawsBackground_(False)
        controller = NSViewController.alloc().init()
        controller.setView_(scroll)
        return controller

    def _content_controller(self):
        self.scroll = NSScrollView.alloc().init()
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setAutohidesScrollers_(True)
        self.scroll.setDrawsBackground_(False)

        document = FlippedView.alloc().init()
        document.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.scroll.setDocumentView_(document)
        clip = self.scroll.contentView()
        NSLayoutConstraint.activateConstraints_([
            document.topAnchor().constraintEqualToAnchor_(clip.topAnchor()),
            document.leadingAnchor().constraintEqualToAnchor_(clip.leadingAnchor()),
            document.widthAnchor().constraintEqualToAnchor_(clip.widthAnchor()),
        ])
        self.stack = NSStackView.alloc().init()
        self.stack.setOrientation_(NSUserInterfaceLayoutOrientationVertical)
        self.stack.setAlignment_(NSLayoutAttributeLeading)
        self.stack.setSpacing_(6)
        self.stack.setEdgeInsets_(NSEdgeInsetsMake(PAGE_MARGIN - 8, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN))
        document.addSubview_(self.stack)
        _pin(self.stack, document)

        controller = NSViewController.alloc().init()
        controller.setView_(self.scroll)
        return controller

    def apply_language(self):
        self.source.pages = self.controller.settings_pages()
        self.table.reloadData()
        self.table.selectRowIndexes_byExtendingSelection_(
            NSIndexSet.indexSetWithIndex_(self.page_index), False
        )
        self.sync()

    def show(self, page_index=None):
        self.controller.refresh_devices()
        pages = self.controller.settings_pages()
        if page_index is not None:
            self.page_index = page_index
        self.table.selectRowIndexes_byExtendingSelection_(
            NSIndexSet.indexSetWithIndex_(self.page_index), False
        )
        self._show_page(pages[self.page_index])
        NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def _select(self, row):
        self.page_index = row
        self._show_page(self.controller.settings_pages()[row])
        # The page starts below the toolbar, which it can scroll under.
        clip = self.scroll.contentView()
        clip.scrollToPoint_((0, -clip.contentInsets().top))
        self.scroll.reflectScrolledClipView_(clip)

    def sync(self):
        """Bring the page up to date, in place if possible so that nothing loses focus."""
        if not self.window.isVisible():
            return
        page = self.controller.settings_pages()[self.page_index]
        if page_layout(page) != self.layout:
            self._show_page(page)
            return
        rows = [row for group in page.groups for row in group.rows]
        for row, control in zip(rows, self.controls):
            self._update(row, control)

    def _show_page(self, page):
        self.window.setTitle_(page.title)
        self.layout = page_layout(page)
        self.controls = []
        self.targets = []
        for view in list(self.stack.arrangedSubviews()):
            self.stack.removeArrangedSubview_(view)
            view.removeFromSuperview()
        for group in page.groups:
            self._add_group(group)

    def _add_group(self, group):
        if group.title:
            title = _caption(group.title, NSFont.systemFontOfSize_weight_(13, NSFontWeightSemibold))
            title.setTextColor_(NSColor.labelColor())
            self._append(self._indented(title, top=14))

        rows = NSStackView.alloc().init()
        rows.setOrientation_(NSUserInterfaceLayoutOrientationVertical)
        rows.setAlignment_(NSLayoutAttributeWidth)
        rows.setSpacing_(0)
        for index, row in enumerate(group.rows):
            if index:
                rows.addArrangedSubview_(self._separator())
            rows.addArrangedSubview_(self._row(row))
        self._append(self._card(rows))

        if group.footer:
            self._append(self._indented(_caption(group.footer, NSFont.systemFontOfSize_(11))))

    def _append(self, view):
        self.stack.addArrangedSubview_(view)
        view.widthAnchor().constraintEqualToAnchor_constant_(
            self.stack.widthAnchor(), -2 * PAGE_MARGIN
        ).setActive_(True)

    def _indented(self, label, top=0):
        holder = NSView.alloc().init()
        label.setTranslatesAutoresizingMaskIntoConstraints_(False)
        holder.addSubview_(label)
        NSLayoutConstraint.activateConstraints_([
            label.topAnchor().constraintEqualToAnchor_constant_(holder.topAnchor(), top),
            label.bottomAnchor().constraintEqualToAnchor_constant_(holder.bottomAnchor(), -2),
            label.leadingAnchor().constraintEqualToAnchor_constant_(holder.leadingAnchor(), ROW_MARGIN),
            label.trailingAnchor().constraintEqualToAnchor_constant_(holder.trailingAnchor(), -ROW_MARGIN),
        ])
        return holder

    def _card(self, content):
        card = NSView.alloc().init()
        background = NSBox.alloc().init()
        background.setBoxType_(NSBoxCustom)
        background.setCornerRadius_(GROUP_RADIUS)
        background.setBorderWidth_(0.5)
        background.setBorderColor_(NSColor.separatorColor())
        background.setFillColor_(NSColor.quaternarySystemFillColor())
        for view in (background, content):
            card.addSubview_(view)
            _pin(view, card)
        return card

    def _separator(self):
        holder = NSView.alloc().init()
        line = NSBox.alloc().init()
        line.setBoxType_(NSBoxSeparator)
        line.setTranslatesAutoresizingMaskIntoConstraints_(False)
        holder.addSubview_(line)
        NSLayoutConstraint.activateConstraints_([
            holder.heightAnchor().constraintEqualToConstant_(1),
            line.centerYAnchor().constraintEqualToAnchor_(holder.centerYAnchor()),
            line.leadingAnchor().constraintEqualToAnchor_constant_(holder.leadingAnchor(), ROW_MARGIN),
            line.trailingAnchor().constraintEqualToAnchor_constant_(holder.trailingAnchor(), -ROW_MARGIN),
        ])
        return holder

    def _row(self, row):
        control = self._make_control(row)
        self.controls.append(control)
        self._update(row, control)

        view = NSView.alloc().init()
        title = NSTextField.labelWithString_(row.title)
        title.setFont_(NSFont.systemFontOfSize_(13))
        for piece in (title, control):
            piece.setTranslatesAutoresizingMaskIntoConstraints_(False)
            view.addSubview_(piece)
        title.setContentCompressionResistancePriority_forOrientation_(750, 0)
        control.setContentCompressionResistancePriority_forOrientation_(250, 0)
        constraints = [
            view.heightAnchor().constraintGreaterThanOrEqualToConstant_(ROW_HEIGHT),
            view.heightAnchor().constraintGreaterThanOrEqualToAnchor_constant_(control.heightAnchor(), 16),
            title.leadingAnchor().constraintEqualToAnchor_constant_(view.leadingAnchor(), ROW_MARGIN),
            title.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
            control.trailingAnchor().constraintEqualToAnchor_constant_(view.trailingAnchor(), -ROW_MARGIN),
            control.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
            control.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(title.trailingAnchor(), 16),
        ]
        if isinstance(row, Field):
            constraints.append(control.widthAnchor().constraintEqualToConstant_(FIELD_WIDTH))
        NSLayoutConstraint.activateConstraints_(constraints)
        return view

    def _target(self, callback):
        target = ActionTarget.alloc().init()

        def fire(sender):
            callback(sender)
            self.sync()

        target.callback = fire
        self.targets.append(target)
        return target

    def _make_control(self, row):
        if isinstance(row, Slider):
            return self._make_slider(row)
        if isinstance(row, Toggle):
            control = NSSwitch.alloc().init()
            control.setControlSize_(NSControlSizeMini)
            # Rows are rebuilt when the page changes, so look up the current callback then.
            target = self._target(lambda sender, on_change=row.on_change: on_change(sender.state() == NSControlStateValueOn))
        elif isinstance(row, Choice):
            values = [value for _, value in row.options]
            on_change = row.on_change
            if row.segmented:
                target = self._target(lambda sender: on_change(values[sender.selectedSegment()]))
                labels = [label for label, _ in row.options]
                control = NSSegmentedControl.segmentedControlWithLabels_trackingMode_target_action_(
                    labels, NSSegmentSwitchTrackingSelectOne, target, "fire:"
                )
            else:
                control = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, 180, 26), False)
                menu = control.menu()
                for label, _ in row.options:
                    menu.addItemWithTitle_action_keyEquivalent_(label, None, "")
                target = self._target(lambda sender: on_change(values[sender.indexOfSelectedItem()]))
        elif isinstance(row, Field):
            control = (NSSecureTextField if row.secret else NSTextField).alloc().init()
            control.setPlaceholderString_(row.placeholder)
            control.setBezeled_(True)
            control.setBezelStyle_(NSTextFieldRoundedBezel)
            control.cell().setSendsActionOnEndEditing_(True)
            control.cell().setUsesSingleLineMode_(True)
            control.cell().setScrollable_(True)
            on_change = row.on_change
            target = self._target(lambda sender: on_change(str(sender.stringValue())))
        elif isinstance(row, Button):
            control = NSButton.alloc().init()
            control.setTitle_(row.label)
            control.setBezelStyle_(NSBezelStyleRounded)
            callback = row.callback
            target = self._target(lambda _sender: callback())
        else:
            # A result can be a long error message, worth being able to read and copy.
            control = NSTextField.wrappingLabelWithString_("")
            control.setTextColor_(NSColor.secondaryLabelColor())
            control.setAlignment_(NSTextAlignmentRight)
            control.setSelectable_(True)
            control.setPreferredMaxLayoutWidth_(INFO_WIDTH)
            control.widthAnchor().constraintLessThanOrEqualToConstant_(INFO_WIDTH).setActive_(True)
            return control
        control.setTarget_(target)
        control.setAction_("fire:")
        return control

    def _make_slider(self, row):
        """The name of the current stop, then a slider that can only rest on a stop."""
        values = [value for _, value in row.options]
        labels = [label for label, _ in row.options]
        on_change = row.on_change
        slider = NSSlider.alloc().init()
        slider.setMinValue_(0)
        slider.setMaxValue_(len(values) - 1)
        slider.setNumberOfTickMarks_(len(values))
        slider.setAllowsTickMarkValuesOnly_(True)
        label = NSTextField.labelWithString_("")
        label.setTextColor_(NSColor.secondaryLabelColor())
        label.setAlignment_(NSTextAlignmentRight)

        def moved(sender):
            index = sender.integerValue()
            label.setStringValue_(labels[index])
            on_change(values[index])

        target = self._target(moved)
        slider.setTarget_(target)
        slider.setAction_("fire:")
        holder = NSStackView.alloc().init()
        holder.setSpacing_(10)
        holder.addArrangedSubview_(label)
        holder.addArrangedSubview_(slider)
        slider.widthAnchor().constraintEqualToConstant_(SLIDER_WIDTH).setActive_(True)
        return holder

    def _update(self, row, control):
        if isinstance(row, Info):
            control.setStringValue_(row.value)
            return
        if isinstance(row, Slider):
            label, slider = control.arrangedSubviews()
            index = [value for _, value in row.options].index(row.value)
            slider.setEnabled_(row.enabled)
            if slider.integerValue() != index:
                slider.setIntegerValue_(index)
            label.setStringValue_(row.options[index][0])
            return
        control.setEnabled_(row.enabled)
        if isinstance(row, Toggle):
            control.setState_(NSControlStateValueOn if row.value else NSControlStateValueOff)
        elif isinstance(row, Field):
            if control.currentEditor() is None:  # never overwrite what is being typed
                control.setStringValue_(row.value)
        elif isinstance(row, Choice):
            values = [value for _, value in row.options]
            index = values.index(row.value) if row.value in values else -1
            if row.segmented:
                control.setSelectedSegment_(index)
            else:
                control.selectItemAtIndex_(index)


def install_app_menu(app, open_settings):
    """The menu bar. Without an Edit menu, pasting an API key with Command-V would not work."""

    def submenu(title, items):
        title = tr(title)
        menu = NSMenu.alloc().initWithTitle_(title)
        for label, action, key in items:
            if label is None:
                menu.addItem_(NSMenuItem.separatorItem())
            else:
                menu.addItemWithTitle_action_keyEquivalent_(tr(label), action, key)
        parent = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, None, "")
        parent.setSubmenu_(menu)
        return parent, menu

    target = ActionTarget.alloc().init()
    target.callback = lambda _sender: open_settings()
    bar = NSMenu.alloc().init()
    for parent, menu in (
        submenu("LiveTrans", [
            ("设置…", "fire:", ","),
            (None, None, None),
            ("隐藏 LiveTrans", "hide:", "h"),
            (None, None, None),
            ("退出 LiveTrans", "terminate:", "q"),
        ]),
        submenu("编辑", [
            ("撤销", "undo:", "z"),
            ("重做", "redo:", "Z"),
            (None, None, None),
            ("剪切", "cut:", "x"),
            ("拷贝", "copy:", "c"),
            ("粘贴", "paste:", "v"),
            ("全选", "selectAll:", "a"),
        ]),
        submenu("窗口", [
            ("最小化", "performMiniaturize:", "m"),
            ("关闭", "performClose:", "w"),
        ]),
    ):
        bar.addItem_(parent)
        menu.setAutoenablesItems_(True)
    bar.itemAtIndex_(0).submenu().itemAtIndex_(0).setTarget_(target)
    app.setMainMenu_(bar)
    return target  # menu items hold their targets weakly
