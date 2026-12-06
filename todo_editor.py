"""Quick capture and keyboard-accessible editing of the local task list."""

import sqlite3

from PySide6.QtCore import QPointF, QRectF, Qt, QSignalBlocker, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
                               QVBoxLayout, QWidget)

from agenda.personal import read_events, write_event
from agenda.recurrence import agenda_items
from agenda.timetable import campus_now
from terminal_errors import code_for, notice


class TaskDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if index.data(Qt.ItemDataRole.CheckStateRole) is None:
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        rect = opt.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, opt, opt.widget)
        checked = opt.checkState == Qt.CheckState.Checked
        box = QRectF(rect).adjusted(1, 1, -1, -1)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#32694f" if checked else "#ffffff"))
        painter.setPen(QPen(QColor("#32694f" if checked else "#849b8d"), 1.4))
        painter.drawRoundedRect(box, 3, 3)
        if checked:
            x, y = box.left(), box.top()
            w, h = box.width(), box.height()
            painter.setPen(QPen(Qt.GlobalColor.white, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPolyline([QPointF(x + w*.21, y + h*.52), QPointF(x + w*.43, y + h*.73),
                                  QPointF(x + w*.80, y + h*.28)])
        painter.restore()


class TodoEditor(QWidget):
    detailsRequested = Signal(object)
    datedChanged = Signal()

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.rows = []
        self.dirty = True
        self.mode = "pending"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        self.entry = QWidget()
        entry_layout = QVBoxLayout(self.entry)
        entry_layout.setContentsMargins(0, 0, 0, 0)
        entry = QHBoxLayout()
        entry_layout.addLayout(entry)
        self.input = QLineEdit()
        self.input.setObjectName("taskEntry")
        self.input.setPlaceholderText("记一件事，按回车添加")
        self.input.setAccessibleName("新事项名称")
        self.input.setMaxLength(100)
        self.input.setClearButtonEnabled(True)
        self.input.returnPressed.connect(self.add)
        entry.addWidget(self.input, 1)
        self.dates = QPushButton("日期与重复…")
        self.dates.clicked.connect(lambda: self.detailsRequested.emit(None))
        entry.addWidget(self.dates)
        add = QPushButton("添加")
        add.setObjectName("primary")
        add.setMinimumHeight(33)
        add.clicked.connect(self.add)
        entry.addWidget(add)
        layout.addWidget(self.entry)

        card = QFrame()
        card.setObjectName("card")
        inner = QVBoxLayout(card)
        inner.setContentsMargins(18, 15, 18, 12)
        inner.setSpacing(11)
        tabs = QHBoxLayout()
        tabs.setSpacing(5)
        self.group = QButtonGroup(self)
        self.filters = {}
        for key, title in (("pending", "未完成"), ("done", "已完成"), ("all", "全部")):
            tab = QPushButton(title)
            tab.setObjectName("taskFilter")
            tab.setCheckable(True)
            self.group.addButton(tab)
            tab.clicked.connect(lambda checked=False, mode=key: self.set_filter(mode))
            tabs.addWidget(tab)
            self.filters[key] = tab
        self.filters[self.mode].setChecked(True)
        tabs.addStretch()
        inner.addLayout(tabs)
        self.list = QListWidget()
        self.list.setObjectName("tasks")
        self.list.setItemDelegate(TaskDelegate(self.list))
        self.list.setAccessibleName("待办列表")
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.list.itemChanged.connect(self.item_changed)
        self.empty = QLabel()
        self.empty.setObjectName("muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.views = QStackedWidget()
        self.views.addWidget(self.list)
        self.views.addWidget(self.empty)
        inner.addWidget(self.views, 1)
        actions = QHBoxLayout()
        hint = QLabel("空格勾选　·　双击修改")
        hint.setObjectName("caption")
        actions.addWidget(hint)
        actions.addStretch()
        self.rename = QPushButton("改名")
        self.rename.clicked.connect(self.edit_selected)
        self.schedule = QPushButton("安排日期…")
        self.schedule.clicked.connect(lambda: self.detailsRequested.emit(self.selected_row()))
        self.list.itemDoubleClicked.connect(self.edit_dated)
        self.delete = QPushButton("删除")
        self.delete.clicked.connect(self.remove)
        for btn in (self.schedule, self.rename, self.delete):
            btn.setObjectName("taskAction")
            actions.addWidget(btn)
        self.list.currentItemChanged.connect(self.selection_changed)
        inner.addLayout(actions)
        layout.addWidget(card, 1)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        entry_layout.addWidget(self.message)
        self.message.hide()
        self.input.textEdited.connect(self.message.hide)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)
        self.display([])

    def set_filter(self, mode):
        self.mode = mode
        self.filters[mode].setChecked(True)
        self.display(self.rows)

    def selection_changed(self, *args):
        row = self.selected_row()
        self.schedule.setVisible(bool(row and "event" not in row))
        self.rename.setText("修改" if row and "event" in row else "改名")
        self.rename.setEnabled(bool(row))
        self.delete.setEnabled(bool(row))

    def selected_row(self):
        item = self.list.currentItem()
        if item is not None:
            return next((r for r in self.rows if r["id"] == item.data(Qt.ItemDataRole.UserRole)), None)

    def edit_dated(self, item):
        row = self.selected_row()
        if row and "event" in row:
            self.detailsRequested.emit(row)

    def edit_selected(self):
        row = self.selected_row()
        if row and "event" in row:
            self.detailsRequested.emit(row)
        elif row:
            self.list.editItem(self.list.currentItem())

    def read_rows(self):
        dated = agenda_items(read_events(self.store.path), campus_now())
        return [{"id": f"event:{item['id']}", "text": item["title"], "done": item["done"], "event": item}
                for item in dated] + self.store.list()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        if not self.isVisible() or self.list.state() == QAbstractItemView.State.EditingState:
            return
        try:
            rows = self.read_rows()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.show_error(exc)
            return
        if self.dirty or rows != self.rows:
            self.display(rows)
        if self.message.property("read_failed"):
            self.message.hide()

    def show_error(self, exc, *, write=False):
        self.message.setText(notice(code_for(exc, "INPUT-001" if isinstance(exc, ValueError) else "STORE-005"), exc))
        self.message.setProperty("read_failed", not write)
        self.message.show()

    def display(self, rows):
        self.rows = rows
        self.dirty = False
        done = sum(row["done"] for row in rows)
        for key, title, count in (("pending", "未完成", len(rows) - done), ("done", "已完成", done),
                                  ("all", "全部", len(rows))):
            self.filters[key].setText(f"{title}  {count}")
        visible = [r for r in rows if self.mode == "all" or r["done"] == (self.mode == "done")]
        current = self.list.currentItem()
        uid = current.data(Qt.ItemDataRole.UserRole) if current else None
        index = self.list.currentRow()
        scrollbar = self.list.verticalScrollBar()
        offset = scrollbar.value()
        with QSignalBlocker(self.list):
            self.list.clear()
            for row in visible:
                event = row.get("event")
                title = row["text"]
                if event:
                    title += "　·　" + event["start"].replace("T", " ")
                item = QListWidgetItem(title)
                item.setToolTip(title)
                flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                item.setFlags(flags if event else flags | Qt.ItemFlag.ItemIsEditable)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                item.setCheckState(Qt.CheckState.Checked if row["done"] else Qt.CheckState.Unchecked)
                if row["done"]:
                    font = item.font()
                    font.setStrikeOut(True)
                    item.setFont(font)
                    item.setForeground(QColor("#66766f"))
                self.list.addItem(item)
                if row["id"] == uid:
                    self.list.setCurrentItem(item)
            if self.list.currentRow() < 0 and index >= 0 and visible:
                self.list.setCurrentRow(min(index, len(visible) - 1))
        scrollbar.setValue(offset)
        self.selection_changed()
        self.empty.setText("还没有已完成的待办" if self.mode == "done" else
                           "待办都完成了" if rows else "还没有待办")
        self.views.setCurrentWidget(self.list if visible else self.empty)

    def change(self, operation, *, from_item=False, **args):
        try:
            uid = args.get("uid")
            if isinstance(uid, str) and uid.startswith("event:"):
                event_id = uid.removeprefix("event:")
                if operation == "remove":
                    write_event(self.store.path, {}, event_id, remove=True)
                else:
                    write_event(self.store.path, {"done": operation == "done"}, event_id, now=campus_now())
                self.datedChanged.emit()
            else:
                self.store.apply(operation, **args)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.show_error(exc, write=True)
            self.dirty = True
            QTimer.singleShot(0, self.refresh)
            return False
        self.message.hide()
        if from_item:
            # Qt still owns the item during this signal, even if its new state hides it.
            self.dirty = True
            QTimer.singleShot(0, self.refresh)
        else:
            self.dirty = True
            self.refresh()
        return True

    def add(self):
        title = self.input.text().strip()
        if title and self.change("add", text=title):
            self.input.clear()
            if not self.isVisible():
                self.message.setText(f"已加入清单 · {title}")
                self.message.setProperty("read_failed", False)
                self.message.show()
            if self.mode == "done":
                self.set_filter("pending")
            self.list.setCurrentRow(self.list.count() - 1)
            self.list.scrollToBottom()
            self.input.setFocus()

    def remove(self):
        item = self.list.currentItem()
        if item is None:
            return
        uid = item.data(Qt.ItemDataRole.UserRole)
        row = self.selected_row()
        event = row.get("event", {})
        if "series_id" in event:
            uid = f"event:{event['series_id']}"
        question = (f"删除「{event['base_title']}」的所有期数和完成记录？" if "series_id" in event
                    else f"删除「{row['text']}」？")
        if QMessageBox.question(self, "删除事项", question,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.change("remove", uid=uid)

    def item_changed(self, item):
        uid = item.data(Qt.ItemDataRole.UserRole)
        row = next((row for row in self.rows if row["id"] == uid), None)
        if row is None:
            self.dirty = True
            QTimer.singleShot(0, self.refresh)
            return
        done = item.checkState() == Qt.CheckState.Checked
        if done != row["done"]:
            self.change("done" if done else "undo", uid=uid, from_item=True)
        elif "event" not in row and item.text() != row["text"]:
            self.change("edit", uid=uid, text=item.text(), from_item=True)
