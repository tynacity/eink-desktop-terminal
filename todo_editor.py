import sqlite3

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from terminal_errors import code_for, notice


class TodoEditor(QWidget):
    def __init__(self, store):
        super().__init__()
        self.store = store
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setMinimumHeight(135)
        self.list.itemChanged.connect(self.item_changed)
        layout.addWidget(self.list)
        self.input = QLineEdit()
        self.input.setPlaceholderText("输入待办，回车添加")
        self.input.setMaxLength(100)
        self.input.returnPressed.connect(self.add)
        layout.addWidget(self.input)
        bar = QHBoxLayout()
        add = QPushButton("添加")
        add.clicked.connect(self.add)
        remove = QPushButton("删除选中")
        remove.clicked.connect(self.remove)
        bar.addWidget(add)
        bar.addWidget(remove)
        layout.addLayout(bar)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self.message.hide()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        if not self.isVisible() or self.list.state() == QAbstractItemView.State.EditingState:
            return
        try:
            rows = self.store.list()
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.show_error(exc)
            return
        if rows != self.rows:
            self.display(rows)
        if self.message.property("read_failed"):
            self.message.hide()
        self.message.setProperty("read_failed", False)

    def show_error(self, exc, *, write=False):
        self.message.setText(notice(code_for(exc, "INPUT-001" if isinstance(exc, ValueError) else "STORE-005"), exc))
        self.message.setProperty("read_failed", not write)
        self.message.show()

    def display(self, rows):
        if [row["id"] for row in rows] == [row["id"] for row in self.rows]:
            with QSignalBlocker(self.list):
                for index, row in enumerate(rows):
                    item = self.list.item(index)
                    item.setText(row["text"])
                    item.setCheckState(Qt.CheckState.Checked if row["done"] else Qt.CheckState.Unchecked)
            self.rows = rows
            return
        selected = self.list.currentItem()
        selected_id = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.rows = rows
        with QSignalBlocker(self.list):
            self.list.clear()
            for row in rows:
                item = QListWidgetItem(row["text"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                item.setCheckState(Qt.CheckState.Checked if row["done"] else Qt.CheckState.Unchecked)
                self.list.addItem(item)
                if row["id"] == selected_id:
                    self.list.setCurrentItem(item)

    def change(self, operation, *, from_item=False, **args):
        try:
            rows = self.store.apply(operation, **args)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.show_error(exc, write=True)
            self.display(self.rows)
            return False
        self.message.hide()
        if from_item and [r["id"] for r in rows] != [r["id"] for r in self.rows]:
            # A peer added or removed rows. Keep the active Qt delegate alive until its event returns.
            QTimer.singleShot(0, self.refresh)
        else:
            self.display(rows)
        return True

    def add(self):
        if self.input.text().strip() and self.change("add", text=self.input.text()):
            self.input.clear()

    def remove(self):
        item = self.list.currentItem()
        if item:
            self.change("remove", uid=item.data(Qt.ItemDataRole.UserRole))

    def item_changed(self, item):
        uid = item.data(Qt.ItemDataRole.UserRole)
        row = next(row for row in self.rows if row["id"] == uid)
        done = item.checkState() == Qt.CheckState.Checked
        if done != row["done"]:
            self.change("done" if done else "undo", uid=uid, from_item=True)
        elif item.text() != row["text"]:
            self.change("edit", uid=uid, text=item.text(), from_item=True)
