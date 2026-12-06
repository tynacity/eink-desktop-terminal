import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import QDate, QDateTime, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCalendarWidget, QCheckBox, QComboBox, QDateEdit, QDateTimeEdit, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QSystemTrayIcon, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from agenda.recurrence import agenda_items
from agenda.personal import claim_reminders, event_times, events_on, personal_summary, read_events, write_event
from agenda.timetable import (WEEKDAYS, ImportConflict, campus_now, change_lesson,
                       import_file, parse_date, read_store)
from shared_todos import TodoStore
from todo_editor import TaskDelegate, TodoEditor
from terminal_errors import code_for, notice


COLORS = [
    ("#f4edda", "#8a6a25"), ("#e4efe6", "#366a49"), ("#e3eaf5", "#48688e"),
    ("#f6e6df", "#955e47"), ("#f1eadf", "#8a653a"), ("#eee7f3", "#77578a"),
    ("#e1eeec", "#346e67"),
]
STYLE = """
QMainWindow, QDialog {background: #f7f8f4; color: #263a35;}
QLabel {color: #243a35; background: transparent;}
QPushButton {color: #2b443e; background: #ffffff; border: 1px solid #d5ded6;
             border-radius: 6px; padding: 5px 12px; min-height: 20px;}
QPushButton:hover {background: #eaf1e9; border-color: #94afa1;}
QPushButton:pressed, QPushButton:checked, QPushButton#primary {background: #285c50; color: white; border-color: #285c50;}
QPushButton#primary:hover {background: #346f60;}
QPushButton:focus {border-color: #357468;}
QLabel#title {font: bold 25px "Microsoft YaHei UI"; color: #203c34;}
QLabel#heading {font: bold 21px "Microsoft YaHei UI";}
QLabel#muted {color: #596c62; font-size: 13px;}
QLabel#minor {color: #596c62; font-size: 12px;}
QFrame#banner {background: #254e45; border-radius: 10px;}
QLabel#bannerTitle {font: bold 21px "Microsoft YaHei UI"; color: white;}
QLabel#bannerTag {font-size: 13px; color: #cde2d5;}
QLabel#bannerDetail {font-size: 15px; color: white;}
QLabel#bannerTime {font-size: 15px; font-weight: bold; color: #e3eee5;}
QTableWidget {background: white; color: #445b51; border: 1px solid #d5ded6;
              gridline-color: #e5eae4; selection-background-color: #e7eee8;}
QHeaderView::section {background: #edf2ea; color: #3e554a; border: none;
                      border-bottom: 1px solid #d3ded2; border-right: 1px solid #e0e7df;
                      padding: 3px; font-size: 13px; font-weight: bold;}
QScrollArea {background: white; border: 1px solid #d5ded6;}
QLineEdit, QSpinBox, QDateEdit, QDateTimeEdit, QComboBox {background: white; border: 1px solid #cbd8ce;
                               border-radius: 4px; padding: 4px; color: #243a35;}
QToolTip {color: #203c34; background: #f4f8ed; border: 1px solid #cbd8ce; padding: 4px;}
"""


def label(text="", role=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setObjectName(role)
    return widget


def button(text, action, parent_layout):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    parent_layout.addWidget(widget)
    return widget


def date_text(day):
    return f"{day.month} 月 {day.day} 日  {WEEKDAYS[day.weekday()]}"


def qdate(day):
    return QDate(day.year, day.month, day.day)


class LessonDialog(QDialog):
    def __init__(self, parent, lesson):
        super().__init__(parent)
        self.lesson = lesson
        self.path = parent.path
        table = parent.table
        self.setWindowTitle("本次课程")
        self.setMinimumWidth(350)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label(lesson.course, "heading"))
        original = parse_date(lesson.id.split("/")[0])
        detail = "本次已停课" if lesson.cancelled else "单次安排"
        layout.addWidget(label(f"{detail}　·　原定 {date_text(original)}", "muted"))
        form = QFormLayout()
        self.date_box = QDateEdit(qdate(lesson.date))
        self.date_box.setCalendarPopup(True)
        self.date_box.setDisplayFormat("yyyy-MM-dd")
        self.date_box.setDateRange(qdate(table.start_date), qdate(table.end_date))
        form.addRow("日期", self.date_box)
        self.first_box, self.last_box = QSpinBox(), QSpinBox()
        period_row = QHBoxLayout()
        for value, box in ((lesson.first, self.first_box), (lesson.last, self.last_box)):
            box.setRange(1, len(table.periods))
            box.setValue(value)
            period_row.addWidget(box)
            if box is self.first_box:
                period_row.addWidget(label("至"))
        form.addRow("节次", period_row)
        self.room_box = QLineEdit(lesson.room)
        form.addRow("教室", self.room_box)
        layout.addLayout(form)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        if lesson.changed:
            button("恢复原安排", lambda: self.apply(None), actions)
        if not lesson.cancelled:
            button("本次停课", lambda: self.apply({"cancelled": True}), actions)
        actions.addStretch()
        button("关闭", self.reject, actions)
        if not lesson.cancelled:
            button("保存", self.save, actions).setObjectName("primary")
        for editor in (self.date_box, self.first_box, self.last_box, self.room_box):
            editor.setEnabled(not lesson.cancelled)

    def save(self):
        values = {"date": self.date_box.date().toPython().isoformat(), "first": self.first_box.value(),
                  "last": self.last_box.value(), "room": self.room_box.text().strip()}
        old = self.lesson.record()
        changed = {key: value for key, value in values.items() if value != old[key]}
        if changed:
            self.apply(changed)
        else:
            self.accept()

    def apply(self, updates):
        try:
            change_lesson(self.path, self.lesson.id, updates)
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "无法调整课程", notice(code_for(exc, "AGENDA-004"), exc))
            return
        self.accept()


class EventDialog(QDialog):
    def __init__(self, parent, day, item=None, *, title="", from_todo=None):
        super().__init__(parent)
        self.path, self.item = parent.event_path, item
        self.from_todo = from_todo
        self.series = item is not None and "series_id" in item
        self.setWindowTitle("修改整组安排" if self.series else "修改安排" if item else "日期与重复")
        self.setMinimumWidth(420)
        self.date_format = "yyyy-MM-dd HH:mm"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label(self.windowTitle(), "heading"))
        form = self.form = QFormLayout()
        self.kind = QComboBox()
        self.kind.addItem("定时安排", "event")
        self.kind.addItem("截止事项", "deadline")
        self.repeat = QComboBox()
        for caption, value in (("不重复", "once"), ("每日递进", "progress"), ("每月固定日", "monthly")):
            self.repeat.addItem(caption, value)
        self.steps = QSpinBox()
        self.steps.setRange(1, 9999)
        self.steps.setValue(item["steps"] if self.series and item["steps"] else 20)
        self.remind = QCheckBox("到点在电脑上提醒我")
        self.remind.setChecked(bool(item and item.get("remind")))
        self.rule_note = label("", "muted")
        self.rule_note.setWordWrap(True)
        if self.series:
            self.repeat.setCurrentIndex(self.repeat.findData(item["repeat"]))
        self.title_box = QLineEdit(item.get("base_title", item["title"]) if item else title)
        self.place = QLineEdit(item["place"] if item else "")
        self.place.setPlaceholderText("选填")
        self.start, self.end = QDateTimeEdit(), QDateTimeEdit()
        for editor in (self.start, self.end):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat(self.date_format)
        start = item.get("series_start", item["start"]) if item else datetime.combine(day, campus_now().time()).isoformat(timespec="minutes")
        self.start.setDateTime(QDateTime.fromString(start.replace("T", " "), self.date_format))
        self.end.setDateTime(self.start.dateTime().addSecs(3600))
        self.with_end = QCheckBox("有结束时间")
        end = item.get("series_end", item["end"]) if item else None
        self.with_end.setChecked(bool(end))
        if item:
            self.kind.setCurrentIndex(self.kind.findData(item["kind"]))
            if end:
                self.end.setDateTime(QDateTime.fromString(end.replace("T", " "), self.date_format))
        self.start_label = label("")
        form.addRow("名称", self.title_box)
        form.addRow("类型", self.kind)
        form.addRow("重复", self.repeat)
        form.addRow("总步数", self.steps)
        form.addRow(self.start_label, self.start)
        form.addRow(self.with_end, self.end)
        form.addRow("地点", self.place)
        form.addRow(self.remind)
        form.addRow(self.rule_note)
        layout.addLayout(form)
        row = QHBoxLayout()
        layout.addLayout(row)
        if item:
            button("删除整组" if self.series else "删除", self.remove, row)
            if not self.series:
                button("改回未完成" if item["done"] else "标为完成", lambda: self.save(done=not item["done"]), row)
        row.addStretch()
        button("取消", self.reject, row)
        button("保存整组" if self.series else "保存", self.save, row).setDefault(True)
        self.kind.currentIndexChanged.connect(self.update_fields)
        self.with_end.toggled.connect(self.update_fields)
        self.start.dateTimeChanged.connect(self.align_end)
        self.start.dateTimeChanged.connect(self.update_fields)
        self.repeat.currentIndexChanged.connect(self.update_fields)
        if not item:
            self.repeat.currentIndexChanged.connect(lambda: self.remind.setChecked(self.repeat.currentData() != "once"))
        self.update_fields()
        self.title_box.setFocus()

    def align_end(self, start):
        if self.end.dateTime() <= start:
            self.end.setDateTime(start.addSecs(3600))

    def update_fields(self):
        event = self.kind.currentData() == "event"
        mode = self.repeat.currentData()
        self.form.setRowVisible(self.steps, mode == "progress")
        self.form.setRowVisible(self.rule_note, mode != "once")
        if mode == "progress":
            self.rule_note.setText("勾完当前步骤，下一步排在次日。")
        elif mode == "monthly":
            day = self.start.date().day()
            self.rule_note.setText(f"每月 {day} 日" + ("，遇到短月取月底。" if day > 28 else "。"))
        self.start_label.setText("首次时间" if mode != "once" else "开始时间" if event else "截止时间")
        self.with_end.setVisible(event)
        self.end.setVisible(event)
        self.end.setEnabled(self.with_end.isChecked())

    def save(self, checked=False, *, done=None):
        values = {"title": self.title_box.text().strip(), "kind": self.kind.currentData(),
                  "start": self.start.dateTime().toString("yyyy-MM-ddTHH:mm"), "place": self.place.text().strip(),
                  "end": (self.end.dateTime().toString("yyyy-MM-ddTHH:mm")
                          if self.kind.currentData() == "event" and self.with_end.isChecked() else None)}
        mode = self.repeat.currentData()
        values["repeat"] = mode
        if mode == "progress":
            values["steps"] = self.steps.value()
        values["remind"] = self.remind.isChecked()
        if done is not None:
            values["done"] = done
        old = dict(self.item or {})
        if self.item:
            old.setdefault("repeat", "once")
            old.setdefault("remind", False)
        if self.from_todo:
            old["title"] = self.from_todo["text"]
        if self.series:
            old.update(title=old["base_title"], start=old["series_start"], end=old["series_end"])
        self.persist({k: v for k, v in values.items() if old.get(k) != v})

    def remove(self):
        title = self.item.get("base_title", self.item["title"])
        message = f"删除「{title}」的所有期数和完成记录？" if self.series else f"删除「{title}」？"
        if QMessageBox.question(self, "删除整组日程" if self.series else "删除安排", message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.persist({}, remove=True)

    def persist(self, values, remove=False):
        try:
            if remove or values or self.item is None:
                uid = self.item.get("series_id", self.item["id"]) if self.item else None
                write_event(self.path, values, uid, remove=remove,
                            from_todo=self.from_todo["id"] if self.from_todo else None)
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "无法保存安排", notice(code_for(exc, "AGENDA-008"), exc))
            return
        self.accept()


class AgendaPane(QWidget):
    compactChanged = Signal(bool)
    reminderFailed = Signal(str)

    def __init__(self, path, *, standalone=False):
        super().__init__()
        self.path = path
        self.event_path = path.with_name("events.sqlite3")
        self.events = []
        self.events_error = ""
        self.reminder_shown = False
        self.table = None
        self.selected = campus_now().date()
        self.clock_minute = None
        self.read_error = ""
        self.mode = "week"
        self.setWindowTitle("桌面终端 · 课程与日程")
        self.setStyleSheet(STYLE)
        if standalone:
            self.setMinimumSize(780, 520)
            self.resize(1140, 760)
        views = QVBoxLayout(self)
        views.setContentsMargins(0, 0, 0, 0)
        views.setSpacing(0)
        root = self.full_view = QWidget()
        views.addWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(*((23, 16, 23, 13) if standalone else (0, 0, 0, 0)))
        outer.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(14)
        if standalone:
            head.addWidget(label("个人事项", "title"))
        self.term = label("", "muted")
        head.addWidget(self.term)
        head.addStretch()
        self.clock = label("", "muted")
        if standalone:
            head.addWidget(self.clock)
        else:
            self.clock.hide()
        if standalone:
            button("今日小窗", lambda: self.set_compact(True), head)
        button("导入课表", self.import_dialog, head)
        outer.addLayout(head)

        banner = QFrame()
        banner.setObjectName("banner")
        box = QHBoxLayout(banner)
        box.setContentsMargins(20, 11, 20, 12)
        left, right = QVBoxLayout(), QVBoxLayout()
        left.setSpacing(2)
        right.setSpacing(2)
        self.banner_tag, self.banner_title = label("", "bannerTag"), label("", "bannerTitle")
        self.banner_date, self.banner_place = label("", "bannerTime"), label("", "bannerDetail")
        self.banner_note = label("", "bannerTag")
        left.addWidget(self.banner_tag)
        left.addWidget(self.banner_title)
        left.addWidget(self.banner_note)
        for widget in (self.banner_title, self.banner_note):
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for widget in (self.banner_date, self.banner_place):
            widget.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            widget.setMaximumWidth(300)
            right.addWidget(widget)
        box.addLayout(left, 1)
        box.addLayout(right)
        outer.addWidget(banner)

        nav = QHBoxLayout()
        nav.setSpacing(7)
        self.nav_title = label("", "heading")
        nav.addWidget(self.nav_title)
        self.range_button = button("", self.choose_date, nav)
        self.range_button.setToolTip("选择日期")
        nav.addStretch()
        self.week_button = button("周视图", lambda: self.view("week"), nav)
        self.day_button = button("日视图", lambda: self.view("day"), nav)
        if standalone:
            self.todos_button = button("清单", lambda: self.view("todos"), nav)
            self.todos_button.setCheckable(True)
        for item in (self.week_button, self.day_button):
            item.setCheckable(True)
        nav.addSpacing(7)
        self.previous_button = button("‹", lambda: self.step(-1), nav)
        self.previous_button.setAccessibleName("上一周或上一天")
        self.today_button = button("今天", self.today, nav)
        self.next_button = button("›", lambda: self.step(1), nav)
        self.next_button.setAccessibleName("下一周或下一天")
        outer.addLayout(nav)

        self.pages = QStackedWidget()
        self.week_grid = QTableWidget(0, 8)
        self.week_grid.verticalHeader().hide()
        self.week_grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.week_grid.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.week_grid.setItemDelegate(TaskDelegate(self.week_grid))
        self.week_grid.itemChanged.connect(self.week_item_changed)
        self.week_grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.week_grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.week_grid.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.week_grid.setColumnWidth(0, 105)
        self.week_grid.horizontalHeader().setMinimumHeight(42)
        self.week_grid.horizontalHeader().sectionClicked.connect(self.column_clicked)
        self.week_grid.verticalHeader().setMinimumSectionSize(34)
        self.week_grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.pages.addWidget(self.week_grid)
        self.day_view = QScrollArea()
        self.day_view.setWidgetResizable(True)
        self.pages.addWidget(self.day_view)
        self.jump = QPushButton("查看课表")
        self.jump.clicked.connect(self.jump_to_recorded)
        if standalone:
            self.attach_editor(TodoEditor(TodoStore(path.parent)))
            outer.insertWidget(1, self.todo_editor.entry)
            self.pages.addWidget(self.todo_editor)
        outer.addWidget(self.pages, 1)

        foot = QHBoxLayout()
        self.cover = label("", "minor")
        self.hint = label("", "minor")
        foot.addWidget(self.cover)
        foot.addWidget(self.jump)
        foot.addStretch()
        foot.addWidget(self.hint)
        outer.addLayout(foot)
        self.compact_view = QWidget()
        views.addWidget(self.compact_view)
        self.compact_view.hide()
        compact = QVBoxLayout(self.compact_view)
        compact.setContentsMargins(18, 12, 18, 14)
        compact.setSpacing(5)
        bar = QHBoxLayout()
        self.compact_clock = label("", "muted")
        bar.addWidget(self.compact_clock)
        bar.addStretch()
        self.pin = QCheckBox("置顶")
        self.pin.toggled.connect(self.pin_compact)
        bar.addWidget(self.pin)
        button("周课表", lambda: self.set_compact(False), bar)
        compact.addLayout(bar)
        self.compact_tag = label("", "muted")
        self.compact_title = label("", "title")
        self.compact_when = label()
        self.compact_place = label()
        self.compact_next = label("", "muted")
        self.compact_warning = label("", "minor")
        for item in (self.compact_tag, self.compact_title, self.compact_when, self.compact_place):
            item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            compact.addWidget(item)
        compact.addStretch()
        self.compact_next.setStyleSheet("border-top: 1px solid #d5ded6; padding-top: 6px;")
        for item in (self.compact_next, self.compact_warning):
            item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            compact.addWidget(item)
        self.full_geometry = None
        self.compact_geometry = None
        self.reload(force=True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.reload() if self.isVisible() else None)
        self.timer.start(2000)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "timer"):
            self.reload(force=True)

    def start_reminders(self, tray):
        self.reminder_tray = tray
        self.reminder_error = ""
        self.reminder_timer = QTimer(self)
        self.reminder_timer.timeout.connect(self.check_reminders)
        self.reminder_timer.start(15_000)
        QTimer.singleShot(0, self.check_reminders)

    def check_reminders(self):
        if not (self.reminder_tray.isVisible() and QSystemTrayIcon.isSystemTrayAvailable()
                and QSystemTrayIcon.supportsMessages()):
            return
        try:
            due = claim_reminders(self.event_path, campus_now())
            self.reminder_error = ""
        except (ValueError, OSError, sqlite3.Error) as exc:
            message = notice(code_for(exc, "STORE-005"), exc)
            if message != self.reminder_error:
                self.reminder_error = message
                self.reminderFailed.emit(message)
            return
        if due:
            lines = [f"{item['start'][5:10]}  {item['start'][11:]}　{item['title']}" for item in due[:3]]
            if len(due) > 3:
                lines.append(f"另有 {len(due) - 3} 项")
            self.reminder_shown = True
            self.reminder_date = (campus_now().date() if due[0].get("repeat") == "progress" else
                                  parse_date(due[0]["start"][:10]))
            self.reminder_tray.showMessage("日程提醒", "\n".join(lines))

    def open_reminder(self):
        self.selected = getattr(self, "reminder_date", campus_now().date())
        self.view("day")

    def set_compact(self, enabled):
        if enabled == (not self.compact_view.isHidden()):
            return
        host = self.window()
        shown = host.isVisible()
        if enabled:
            self.full_geometry = host.saveGeometry()
            self.full_minimum = host.minimumSize()
            if host.isMaximized():
                host.showNormal()
            self.full_view.hide()
            self.compact_view.show()
            self.compactChanged.emit(True)
            host.setMinimumSize(340, 200)
            if self.compact_geometry:
                host.restoreGeometry(self.compact_geometry)
            else:
                host.resize(420, 208)
            host.setWindowTitle("今日小窗")
        else:
            self.compact_geometry = host.saveGeometry()
            self.compact_view.hide()
            self.full_view.show()
            self.compactChanged.emit(False)
            host.setMinimumSize(self.full_minimum)
            host.restoreGeometry(self.full_geometry)
            host.setWindowTitle("课程与日程 · 桌面终端")
            self.view("week")
        host.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled and self.pin.isChecked())
        if shown:
            host.show()
        self.reload(force=True)

    def pin_compact(self, checked):
        host = self.window()
        host.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        host.show()

    def fit_compact_text(self):
        for widget in (self.compact_title, self.compact_when, self.compact_place, self.compact_next):
            widget.setText(widget.fontMetrics().elidedText(
                widget.toolTip(), Qt.TextElideMode.ElideRight, widget.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "compact_next") and not self.compact_view.isHidden():
            self.fit_compact_text()

    def reload(self, force=False):
        previous_error = self.read_error
        try:
            new = read_store(self.path)
            self.read_error = ""
        except (ValueError, OSError, sqlite3.Error) as exc:
            new = None
            self.read_error = notice(code_for(exc, "STORE-004"), exc)
        changed = ((new.document if new else None) != (self.table.document if self.table else None)
                   or previous_error != self.read_error)
        try:
            events, error = read_events(self.event_path), ""
        except (ValueError, OSError, sqlite3.Error) as exc:
            events, error = self.events, notice(code_for(exc, "STORE-004"), exc)
        changed |= events != self.events or error != self.events_error
        self.events, self.events_error = events, error
        self.table = new
        now = campus_now()
        minute = now.replace(second=0, microsecond=0)
        if self.clock_minute and now.date() != self.clock_minute.date() and self.selected == self.clock_minute.date():
            self.selected = now.date()
            changed = True
        if changed or force or self.clock_minute != minute:
            self.clock.setText(f"{date_text(now.date())}  ·  {now:%H:%M}")
            self.update_banner(now)
        if changed or force or not self.clock_minute or now.date() != self.clock_minute.date():
            self.render()
        self.clock_minute = minute

    def update_banner(self, now):
        tag, title, when, where = "课程安排", "还没有课表", "", ""
        status = {}
        if self.read_error:
            title = "课表暂时打不开"
        if self.table:
            status = self.table.status(now)
            state = status["state"]
            lesson = status["current"] or status["next"]
            if state == "in_class":
                tag = "正在上课"
                if status["period"] is not None:
                    tag += f"　·　第 {status['period']} 节"
            elif state == "ended":
                tag = "本学期课程"
            elif lesson:
                tag = "下一节课"
            if lesson:
                title = lesson["course"]
                when = f"{date_text(parse_date(lesson['date']))}　 {lesson['start']}–{lesson['end']}"
                where = lesson["room"]
            else:
                title = {"ended": "本学期已结课", "unrecorded": "还没有今天的课表"}.get(state, "接下来没有课")
        personal = personal_summary(status, self.events, now) if not self.events_error else {}
        featured = personal.get("featured_event")
        if featured:
            tag, title = featured["label"], featured["title"]
            when, where = featured["date_text"] + "　" + featured["time_text"], featured["place"]
        note = personal.get("event_note")
        self.banner_note.setVisible(bool(note))
        if note:
            self.banner_note.setText(f"{note['label']}　{note['title']}　{note['date_text']}  {note['time_text']}")
            self.banner_note.setToolTip(self.banner_note.text())
        for widget, value in zip((self.banner_tag, self.banner_title, self.banner_date, self.banner_place),
                                 (tag, title, when, where)):
            widget.setText(value)
            widget.setToolTip(value)
        if not self.compact_view.isHidden():
            self.update_compact(now, status, featured, tag, title, when, where)

    def update_compact(self, now, status, featured, tag, title, when, where):
        self.compact_clock.setText(self.clock.text())
        self.compact_tag.setText(tag)
        upcoming = status.get("next")
        course = status.get("current") or upcoming
        today = now.date().isoformat()
        if featured:
            if featured["start"][:10] == today and (not featured["end"] or featured["end"][:10] == today):
                when = featured["time_text"]
        elif course and course["date"] == today:
            when = f"{course['start']}–{course['end']}"

        following = ""
        stamp = now.strftime("%Y-%m-%dT%H:%M")
        if status.get("current") or (featured and featured["start"] <= stamp):
            future = [item for item in agenda_items(self.events, now) if item["start"] > stamp] if not self.events_error else []
            event = personal_summary({"next": upcoming}, future, now).get("featured_event")
            if event:
                following = f"接下来　{event['date_text']} {event['time_text']}  {event['title']}  {event['place']}"
            elif upcoming:
                day = upcoming["date"][5:].replace("-", "/")
                following = f"接下来　{day} {upcoming['start']}  {upcoming['course']}  {upcoming['room']}"
        for widget, value in ((self.compact_title, title), (self.compact_when, when),
                              (self.compact_place, where), (self.compact_next, following)):
            widget.setToolTip(value.strip())
            widget.setVisible(bool(value))
        problems = []
        if self.read_error and title != "课表暂时打不开":
            problems.append("课表暂时打不开")
        if self.events_error:
            problems.append("个人日程暂时打不开")
        self.compact_warning.setText("　".join(problems))
        self.compact_warning.setVisible(bool(problems))
        self.compact_warning.setToolTip("\n".join(filter(None, (self.read_error, self.events_error))))
        self.compact_tag.setToolTip(self.read_error)
        self.fit_compact_text()

    def render(self):
        table, day = self.table, self.selected
        monday = day - timedelta(days=day.weekday())
        sunday = monday + timedelta(days=6)
        weekly, tasks = self.mode == "week", self.mode == "todos"
        self.week_button.setChecked(weekly)
        self.day_button.setChecked(self.mode == "day")
        if hasattr(self, "todos_button"):
            self.todos_button.setChecked(tasks)
        for control in (self.range_button, self.previous_button, self.today_button, self.next_button):
            control.setVisible(not tasks)
        number = table.week_number(day) if table else None
        self.jump.setVisible(bool(weekly and table and number is None))
        self.term.setText(table.name if table else "")
        self.hint.clear()
        self.cover.clear()
        if tasks:
            self.nav_title.setText("清单")
            self.pages.setCurrentWidget(self.todo_editor)
            return
        self.nav_title.setText((f"第 {number} 周" if number else "本周安排") if weekly else WEEKDAYS[day.weekday()])
        self.range_button.setText(f"{monday:%m.%d} — {sunday:%m.%d}" if weekly else f"{day:%Y.%m.%d}")
        if self.read_error:
            self.cover.setText("课表暂时打不开")
        elif table:
            self.cover.setText(f"课表　第 {table.first_week}–{table.last_week} 周　·　{table.start_date:%Y.%m.%d} — {table.end_date:%Y.%m.%d}")
        if not weekly:
            self.render_day(day)
            self.pages.setCurrentWidget(self.day_view)
        else:
            with QSignalBlocker(self.week_grid):
                self.render_week(monday)
            self.hint.setText("个人安排暂时打不开" if self.events_error else "点击星期查看当天")
            self.hint.setToolTip(self.events_error)
            self.pages.setCurrentWidget(self.week_grid)

    def render_week(self, monday):
        grid = self.week_grid
        grid.clearSpans()
        grid.clearContents()
        school = self.table if self.table and self.table.week_number(self.selected) is not None else None
        days = [monday + timedelta(days=i) for i in range(7)]
        today = campus_now().date()
        personal = [events_on(self.events, day, today=today) for day in days]
        personal_rows = max(0 if school else 1, *(len(items) for items in personal))
        periods = school.periods if school else ()
        grid.setRowCount(personal_rows + len(periods))
        headers = ["时间"] + [f"{name}\n{day:%m.%d}" for name, day in zip(WEEKDAYS, days)]
        grid.setHorizontalHeaderLabels(headers)
        grid.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        if personal_rows:
            cell = QTableWidgetItem("个人安排")
            cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.setItem(0, 0, cell)
            if personal_rows > 1:
                grid.setSpan(0, 0, personal_rows, 1)
        for row in range(personal_rows):
            grid.verticalHeader().setSectionResizeMode(row, QHeaderView.ResizeMode.Fixed)
            grid.setRowHeight(row, 44)
        for col, items in enumerate(personal, 1):
            for row, item in enumerate(items):
                cell = QTableWidgetItem(item["title"])
                cell.setData(Qt.ItemDataRole.UserRole, item["id"])
                cell.setToolTip(f"{item['title']}　{item['start'].replace('T', ' ')}")
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                cell.setCheckState(Qt.CheckState.Checked if item["done"] else Qt.CheckState.Unchecked)
                grid.setItem(row, col, cell)
        for period, (start, end) in enumerate(periods):
            item = QTableWidgetItem(f"第 {period + 1} 节\n{start}–{end}")
            item.setFont(QFont("Microsoft YaHei UI", 8))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setBackground(QColor("#f6f8f3"))
            grid.setItem(personal_rows + period, 0, item)
        for col, day in enumerate(days, 1):
            lessons = school.day(day) if school else ()
            for entry in lessons:
                if entry.cancelled:
                    continue
                row, span = personal_rows + entry.first - 1, entry.last - entry.first + 1
                if span > 1:
                    grid.setSpan(row, col, span, 1)
                grid.setCellWidget(row, col, self.card(entry, span == 1))
            if any(entry.cancelled for entry in lessons):
                grid.horizontalHeaderItem(col).setText(headers[col].replace("\n", " · 有停课\n"))
                grid.horizontalHeaderItem(col).setToolTip("有停课记录，点击星期查看")

    def week_item_changed(self, cell):
        uid = cell.data(Qt.ItemDataRole.UserRole)
        if uid is not None:
            self.check_event(uid, cell.checkState() == Qt.CheckState.Checked)

    def card(self, entry, short=False, daily=False):
        keys = [course["key"] for course in self.table.document["courses"]]
        index = keys.index(entry.id.split("/")[1])
        fill, ink = COLORS[index % len(COLORS)] if not entry.cancelled else ("#edf0eb", "#718078")
        card = QPushButton()
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        card.setAccessibleName(f"{entry.course} {entry.room} {entry.start}–{entry.end}")
        card.setToolTip(f"{entry.course}　{entry.room}\n{entry.start}–{entry.end}　点击查看本次安排")
        minimum = 66 if daily else 0
        card.setStyleSheet(f"QPushButton {{background:{fill}; border:1px solid white; border-left:3px solid {ink};"
                           f"border-radius:5px; padding:0; min-height:{minimum}px;}}"
                           f"QPushButton:hover,QPushButton:focus {{border:2px solid {ink};}}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(7, 2, 5, 2)
        layout.setSpacing(2)
        layout.addStretch()
        title = label(entry.course)
        title.setWordWrap(True)
        title.setStyleSheet("font-size:15px; font-weight:bold; color:#253d33;")
        layout.addWidget(title)
        if not short:
            state = "已停课　" if entry.cancelled else ("已调整　" if entry.changed else "")
            place = label(f"{state}{entry.room}" if not daily else f"{state}{entry.room}　·　第 {entry.first}–{entry.last} 节")
            place.setWordWrap(True)
            place.setStyleSheet(f"font-size:13px; color:{ink};")
            layout.addWidget(place)
        layout.addStretch()
        card.clicked.connect(lambda checked=False: self.edit(entry))
        return card

    def render_day(self, day):
        content = QWidget()
        content.setObjectName("dayContent")
        content.setStyleSheet("QWidget#dayContent {background: white;}")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        entries = self.table.day(day) if self.table else []
        active = sum(not item.cancelled for item in entries)
        layout.addWidget(label(date_text(day), "heading"))
        covered = self.table and self.table.coverage(day) == "covered"
        if self.read_error:
            course_note = "课表暂时打不开"
        elif not self.table:
            course_note = "还没有课表"
        elif covered:
            course_note = f"{active} 门课" if active else "这天没课"
        elif day < self.table.start_date:
            course_note = "还没有这天的课表"
        else:
            course_note = "本学期已结课"
        layout.addWidget(label(course_note, "muted"))
        for entry in entries:
            row = QHBoxLayout()
            time_label = label(f"{entry.start} – {entry.end}")
            time_label.setFixedWidth(120)
            row.addWidget(time_label)
            card = self.card(entry, daily=True)
            row.addWidget(card, 1)
            layout.addLayout(row)
        personal = events_on(self.events, day, today=campus_now().date())
        if personal or self.events_error:
            layout.addWidget(label("个人安排", "heading"))
        if self.events_error:
            layout.addWidget(label("个人日程暂时打不开", "muted"))
        else:
            for item in personal:
                row = QHBoxLayout()
                dates, hours = event_times(item)
                time_label = label(hours if not item["end"] or item["start"][:10] == item["end"][:10]
                                   else dates + "\n" + hours)
                time_label.setFixedWidth(120)
                row.addWidget(time_label)
                check = QCheckBox()
                check.setAccessibleName(item["title"])
                check.setChecked(item["done"])
                check.clicked.connect(lambda done, uid=item["id"]: self.check_event(uid, done))
                row.addWidget(check)
                kind = "截止" if item["kind"] == "deadline" else "日程"
                details = "　·　".join(filter(None, (kind, item["place"], "已完成" if item["done"] else "")))
                card = button(item["title"] + "\n" + details, lambda checked=False, event=item: self.show_item_details({"event": event}), row)
                card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                layout.addLayout(row)
        layout.addStretch()
        self.day_view.setWidget(content)

    def check_event(self, uid, done):
        try:
            write_event(self.event_path, {"done": done}, uid, now=campus_now())
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "无法更新完成状态", notice(code_for(exc, "AGENDA-008"), exc))
        # Let Qt finish delivering the click before replacing its calendar cell.
        QTimer.singleShot(0, lambda: self.reload(force=True))

    def attach_editor(self, editor):
        self.todo_editor = editor
        editor.detailsRequested.connect(self.show_item_details)
        editor.datedChanged.connect(lambda: self.reload(force=True))

    def show_item_details(self, row):
        editor = self.todo_editor
        event = row.get("event") if row else None
        plain = row if row and not event else None
        title = plain["text"] if plain else editor.input.text().strip()
        day = self.selected if self.isVisible() and self.mode in ("day", "week") else campus_now().date()
        dialog = EventDialog(self, day, event, title=title, from_todo=plain)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if row is None:
                editor.input.clear()
                if editor.mode == "done":
                    editor.set_filter("pending")
                if self.isVisible() and self.mode in ("week", "day"):
                    self.selected = dialog.start.date().toPython()
            editor.message.hide()
            editor.refresh()
            self.reload(force=True)

    def edit(self, entry):
        if LessonDialog(self, entry).exec() == QDialog.DialogCode.Accepted:
            self.reload(force=True)

    def view(self, mode):
        self.mode = mode
        self.render()

    def step(self, direction):
        self.selected += timedelta(days=direction * (7 if self.mode == "week" else 1))
        self.render()

    def today(self):
        self.selected = campus_now().date()
        self.view("day")

    def jump_to_recorded(self):
        self.selected = min(max(self.selected, self.table.start_date), self.table.end_date)
        self.view("week")

    def column_clicked(self, index):
        if index:
            self.selected += timedelta(days=index - 1 - self.selected.weekday())
            self.view("day")

    def choose_date(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("选择日期")
        layout = QVBoxLayout(dialog)
        calendar = QCalendarWidget()
        calendar.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        calendar.setSelectedDate(qdate(self.selected))
        calendar.activated.connect(dialog.accept)
        layout.addWidget(calendar)
        buttons = QDialogButtonBox()
        buttons.addButton("前往", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.selected = calendar.selectedDate().toPython()
            self.render()

    def import_dialog(self):
        name, _ = QFileDialog.getOpenFileName(self, "导入课表", "", "课表 JSON (*.json)")
        if not name:
            return
        try:
            try:
                import_file(self.path, name)
            except ImportConflict:
                answer = QMessageBox.question(self, "替换已有课表", "用所选文件替换整个课表及已保存的单次调整？",
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                              QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return
                import_file(self.path, name, replace=True)
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "导入失败", notice(code_for(exc, "AGENDA-004"), exc))
            return
        self.reload(force=True)
        if self.table:
            self.jump_to_recorded()
