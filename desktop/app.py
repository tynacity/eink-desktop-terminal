"""Native Windows control panel for the desktop e-paper terminal."""

import argparse
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4
import zlib

from PySide6.QtCore import QEvent, QLocale, Qt, QTimer, QLockFile, QUrl, QSize
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QImage, QPainter, QPalette, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
    QLayout, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSlider,
    QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from app_runtime import (DATA_DIR, DRAFT_FILE, LOG_FILE, EjectWorker, FrameWorker, LoadSamples, RefreshState, Settings,
                         recent_uploads, remember_upload, write_json)
from codex_events import CodexMonitor
from codex_hook import permission_observed_at
from control_commands import edited_settings, settings_record, todo_reply
from shared_todos import TodoStore
from agenda.planner import AgendaPane
from agenda.timetable import campus_now, database_path
from todo_editor import TodoEditor
from einkctl import listen_for_controls, listen_for_pushes, listen_for_status, status_snapshot, worker_reply
from image_processing import image_frame, load_image
from minute_refresh import MinuteQueue
from peripheral_battery import BatterySamples
from windows_integration import WindowsEvents, login_startup_enabled, set_login_startup
import main as backend
from terminal_errors import code_for, describe, notice, tagged


STYLE = """
QWidget { color: #263b36; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
QMainWindow, #workspace, #settingsContent { background: #f3f5f2; }
#sidebar { background: #162d28; }
#brand { color: #f4f6ee; font-size: 20px; font-weight: 700; }
#navigation::item:disabled { color: #9ab9a8; padding: 6px 4px 2px; }
#navigation { background: transparent; border: none; color: #b9cdc3; outline: none; }
#navigation::item { padding: 8px 12px; margin-bottom: 2px; border-radius: 8px; }
#navigation::item:selected { background: #315147; color: white; }
#navigation::item:hover { background: #254239; }
#pageTitle { font-size: 27px; font-weight: 700; }
#muted, #caption { color: #718078; }
#caption { font-size: 12px; }
#card { background: white; border: 1px solid #e1e7e1; border-radius: 12px; }
#cardTitle { font-size: 15px; font-weight: 700; }
#value { font-size: 25px; font-weight: 700; }
#badge { background: #e5eee7; color: #365b43; border-radius: 8px; padding: 8px 12px; }
#notice { background: #eaf0e9; color: #526650; border-radius: 8px; padding: 10px 14px; }
#preview { background: #f7f8f4; border: 1px solid #e0e4dc; border-radius: 6px; }
QPushButton { background: white; border: 1px solid #d2dcd4; border-radius: 7px;
              padding: 9px 15px; min-height: 18px; }
QPushButton:hover { background: #edf3ec; border-color: #8da898; }
QPushButton:pressed { background: #dfeadd; }
QPushButton:disabled { color: #a4afa7; background: #eff2ed; border-color: #e1e7df; }
QPushButton#primary { background: #2b634c; color: white; border: 1px solid #2b634c; font-weight: 600; }
QPushButton#primary:hover { background: #34785a; }
QPushButton#primary:disabled { background: #a7bdb0; border-color: #a7bdb0; }
QLineEdit, QComboBox, QSpinBox { background: #fbfcfa; border: 1px solid #d7dfd6;
                              border-radius: 6px; padding: 8px; min-height: 20px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #5a8b6d; }
QLineEdit:disabled { color: #9aa69c; background: #f0f3ee; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: white; selection-background-color: #dfeadd; color: #263b36; }
QCheckBox { spacing: 9px; padding: 5px 0; }
QCheckBox::indicator { width: 17px; height: 17px; }
QPlainTextEdit { background: #172b27; color: #d4e2d4; border: none; border-radius: 10px;
                 padding: 14px; font-family: Consolas, 'Microsoft YaHei UI'; font-size: 12px; }
QScrollArea { border: none; background: transparent; }
QScrollArea#updateControls QPushButton { padding: 5px 10px; }
QScrollBar:vertical { width: 8px; background: transparent; }
QScrollBar::handle:vertical { background: #ced8cd; min-height: 30px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
#taskEntry { background: white; padding: 11px 15px; font-size: 15px; }
#taskFilter { background: transparent; color: #53695e; border: none; padding: 7px 13px; }
#taskFilter:checked { background: #dcebe1; color: #214c38; font-weight: 700; }
#taskAction { padding: 4px 11px; }
#tasks { background: white; border: none; outline: none; font-size: 15px; }
#tasks::item { padding: 10px 7px; border-bottom: 1px solid #e9eee9; }
#tasks::item:selected { background: #eaf2ed; color: #193f31; }
#tasks::indicator { width: 19px; height: 19px; }
#compactLink { background: #243e35; color: #e0ebe3; border: 1px solid #436052; }
#compactLink:hover { background: #345344; }
QMenu { background: white; border: 1px solid #d7dfd6; padding: 6px; }
QMenu::item { padding: 9px 26px; }
QMenu::item:selected { background: #e4eee1; }
"""


def label(text, name=None, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    widget.clicked.connect(callback)
    return widget


def card(title=None):
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(12)
    if title:
        layout.addWidget(label(title, "cardTitle"))
    return frame, layout


def application_icon():
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#24513e"))
    painter.drawRoundedRect(0, 0, 64, 64, 14, 14)
    painter.setBrush(QColor("#f3f5e9"))
    painter.drawRoundedRect(11, 13, 42, 32, 4, 4)
    painter.setBrush(QColor("#24513e"))
    for x, height in ((18, 8), (28, 15), (38, 21)):
        painter.drawRoundedRect(x, 39 - height, 6, height, 1, 1)
    painter.setBrush(QColor("#c4d5ba"))
    painter.drawRoundedRect(22, 50, 20, 3, 1, 1)
    painter.end()
    return QIcon(pixmap)


class Preview(QLabel):
    def __init__(self):
        super().__init__("正在生成预览…")
        self.source = QPixmap()
        self.setObjectName("preview")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(160, 60)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def set_frame(self, payload):
        image = QImage(payload, backend.WIDTH, backend.HEIGHT, backend.WIDTH // 8,
                       QImage.Format.Format_Mono).copy()
        image.setColorTable([QColor("black").rgba(), QColor("white").rgba()])
        self.source = QPixmap.fromImage(image)
        self.scale_frame()

    def scale_frame(self):
        if not self.source.isNull():
            self.setPixmap(self.source.scaled(self.size() - QSize(16, 16),
                                             Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.scale_frame()


class MainWindow(QMainWindow):
    def __init__(self, start_enabled=True, initial_preview=True):
        super().__init__()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        load_warning = ""
        try:
            self.settings = Settings.load()
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self.settings = Settings()
            load_warning = f"已使用默认设置。{notice(code_for(error, 'INPUT-003'), error)}"
        self.todo_store = TodoStore()
        self.refresh_state = RefreshState()
        self.codex_monitor = None
        self.load_samples = None
        self.battery_samples = None
        self.minute_queue = None
        self.automatic = False
        self.worker = None
        self.push_reply = None
        self.offline_reply = None
        self.preview_reply = None
        self.transport_lock = None
        self.removal = "eject_unconfirmed" if backend.removal_record().get("blocked") else None
        self.eject_worker = None
        self.eject_replies = []
        self.ejected_port = None
        self.connected_port = None
        self.link_port = None
        self.next_link = 0.0
        self.retry_at = 0.0
        self.quitting = False
        self.quit_finished = False
        self.quit_unlink_port = None
        self.external_stop_pending = False
        self.update_count = 0
        self.last_error = ""
        self.last_result = "idle"
        self.last_issue = None
        self.preview_payload = None
        self.image_source = None
        self.image_payload = None
        self.pending_kind = ""
        self.pending_payload = None
        self.system_pauses = set()
        self.resume_automatic = False
        self.stopping = False
        self.image_source_path = ""
        self.restoring_editor = False
        self.recent_uploads = []
        self.image_preview_timer = QTimer(self)
        self.image_preview_timer.setSingleShot(True)
        self.image_preview_timer.setInterval(120)
        self.image_preview_timer.timeout.connect(self.render_image_preview)
        self.tray_hint_shown = False
        self.setWindowTitle("桌面终端")
        self.setWindowIcon(application_icon())
        self.resize(1220, 850)
        self.setMinimumSize(860, 560)
        self.build_ui()
        self.build_tray()
        self.fill_settings()
        self.refresh_ports()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        self.log_message("墨水屏控制台已打开。预览不会触发屏幕刷新。")
        for message in (load_warning, self.refresh_state.warning):
            if message:
                self.log_message(message)
                self.notice.setText(message)
        if initial_preview:
            QTimer.singleShot(0, self.preview)
        self.restore_image_editor()
        self.load_recent_uploads()
        self.refresh_controls()
        if (start_enabled and not self.removal and not self.refresh_state.offline_mode.exists()
                and self.settings.start_updates and self.settings.content == "status"):
            QTimer.singleShot(100, self.start_updates)

    def build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(164)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 23, 14, 16)
        brand = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(28, 28))
        brand.addWidget(mark)
        brand.addWidget(label("桌面终端", "brand"))
        brand.addStretch()
        side.addLayout(brand)
        side.addSpacing(12)
        self.navigation = QListWidget()
        self.navigation.setObjectName("navigation")
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.nav_items = {}
        for key, title in (("", "个人"), ("todos", "清单"), ("agenda", "日历"),
                           ("", "墨水屏"), ("device", "设备总览"), ("image", "自定义图片"),
                           ("design", "状态页设计"), ("settings", "画面与更新"), ("logs", "运行日志")):
            item = QListWidgetItem(title, self.navigation)
            if key:
                item.setData(Qt.ItemDataRole.UserRole, key)
                self.nav_items[key] = item
            else:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                font = item.font()
                font.setPixelSize(12)
                item.setFont(font)
                item.setSizeHint(QSize(90, 34))
        side.addWidget(self.navigation, 1)
        compact = button("今日小窗", lambda: self.open_page("compact"))
        compact.setObjectName("compactLink")
        side.addWidget(compact)
        root_layout.addWidget(sidebar)
        workspace = QWidget()
        workspace.setObjectName("workspace")
        body = QVBoxLayout(workspace)
        body.setContentsMargins(24, 20, 24, 18)
        body.setSpacing(16)
        self.header = QWidget()
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        self.page_title = label("清单", "pageTitle")
        header.addWidget(self.page_title)
        header.addStretch()
        self.task_date = label("", "muted")
        header.addWidget(self.task_date)
        self.device_actions = QWidget()
        actions = QHBoxLayout(self.device_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.badge = label("自动更新已暂停", "badge")
        actions.addWidget(self.badge)
        self.eject_button = button("安全拔出", self.eject)
        self.resume_button = button("恢复连接", self.resume_connection)
        actions.addWidget(self.eject_button)
        actions.addWidget(self.resume_button)
        header.addWidget(self.device_actions)
        body.addWidget(self.header)
        self.pages = QStackedWidget()
        body.addWidget(self.pages, 1)
        self.todo_editor = TodoEditor(self.todo_store)
        body.insertWidget(1, self.todo_editor.entry)
        self.agenda = AgendaPane(self.todo_store.path.with_name("timetable.sqlite3"))
        self.agenda.attach_editor(self.todo_editor)
        self.agenda.compactChanged.connect(self.switch_compact)
        self.page_widgets = {"todos": self.todo_editor, "agenda": self.agenda,
                             "device": self.build_overview(), "image": self.build_image_editor(),
                             "design": self.build_design(), "settings": self.build_settings(), "logs": self.build_logs()}
        for page in self.page_widgets.values():
            self.pages.addWidget(page)
        self.notice = label("生成预览只更新电脑窗口。点击「刷新屏幕」才会传图。", "notice", True)
        body.addWidget(self.notice)
        root_layout.addWidget(workspace, 1)
        self.navigation.currentRowChanged.connect(self.change_page)
        self.open_page("todos")
        quick_add = QAction("记一件事", self)
        quick_add.setShortcut("Ctrl+N")
        quick_add.triggered.connect(self.focus_task_entry)
        self.addAction(quick_add)

    def build_overview(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        agent_row = QHBoxLayout()
        self.codex_label = label("Codex · 正在读取本机的对话", "cardTitle", True)
        agent_row.addWidget(self.codex_label, 1)
        self.follow_button = button("跟随 Codex 到墨水屏", self.follow_codex)
        self.follow_button.setEnabled(False)
        agent_row.addWidget(self.follow_button)
        layout.addLayout(agent_row)
        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stat_values = {}
        for key, title, value, detail in (
            ("cpu", "CPU 使用率", "—", "预览采样"),
            ("gpu", "GPU 使用率", "—", "等待采样"),
            ("ram", "内存使用率", "—", "预览采样"),
        ):
            frame, inner = card()
            inner.addWidget(label(title, "muted"))
            value_label = label(value, "value")
            detail_label = label(detail, "caption")
            inner.addWidget(value_label)
            inner.addWidget(detail_label)
            self.stat_values[key] = (value_label, detail_label)
            stats.addWidget(frame)
        layout.addLayout(stats)
        middle = QHBoxLayout()
        middle.setSpacing(16)
        frame, preview_layout = card()
        row = QHBoxLayout()
        row.addWidget(label("屏幕画面", "cardTitle"))
        row.addStretch()
        self.preview_tag = label("本地预览", "caption")
        row.addWidget(self.preview_tag)
        preview_layout.addLayout(row)
        self.screen = Preview()
        preview_layout.addWidget(self.screen, 1)
        self.preview_caption = label("648 × 480  ·  1-bit 黑白  ·  未发送", "caption", True)
        preview_layout.addWidget(self.preview_caption)
        middle.addWidget(frame, 2)
        control, control_layout = card("更新控制")
        control_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        control_layout.setContentsMargins(16, 14, 16, 14)
        control_layout.setSpacing(7)
        self.connection = label("自动查找设备", "cardTitle", True)
        self.connection_detail = label("USB 串口连接", "caption", True)
        control_layout.addWidget(self.connection)
        control_layout.addWidget(self.connection_detail)
        control_layout.addSpacing(8)
        control_layout.addWidget(label("后台状态", "muted"))
        self.activity = label("已暂停", "cardTitle", True)
        control_layout.addWidget(self.activity)
        self.countdown = label("可刷新", "caption", True)
        control_layout.addWidget(self.countdown)
        self.auto_button = button("开始自动更新", self.toggle_updates, True)
        self.send_button = button("刷新屏幕", self.send_once)
        self.preview_button = button("重新生成预览", self.preview)
        self.return_button = button("返回电脑状态页", self.restore_status)
        self.control_rows = (QHBoxLayout(), QHBoxLayout())
        for row, first, second in ((self.control_rows[0], self.auto_button, self.send_button),
                                   (self.control_rows[1], self.preview_button, self.return_button)):
            row.addWidget(first, 1)
            row.addWidget(second, 1)
            control_layout.addLayout(row)
        control_layout.addSpacing(6)
        control_layout.addWidget(label("上次确认刷新", "muted"))
        self.confirmed_label = label("尚无记录", "caption", True)
        control_layout.addWidget(self.confirmed_label)
        self.summary = label("", "caption", True)
        control_layout.addWidget(self.summary)
        control_layout.addStretch()
        control_layout.addWidget(button("导出当前预览", self.export_preview))
        self.control_scroll = QScrollArea()
        self.control_scroll.setObjectName("updateControls")
        self.control_scroll.setWidgetResizable(True)
        self.control_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.control_scroll.setMinimumWidth(200)
        self.control_scroll.setMaximumWidth(300)
        self.control_scroll.setWidget(control)
        self.control_viewport = self.control_scroll.viewport()
        self.control_viewport.installEventFilter(self)
        middle.addWidget(self.control_scroll, 1)
        layout.addLayout(middle, 1)
        return page

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.control_viewport:
            margins = self.control_scroll.widget().layout().contentsMargins()
            width = event.size().width() - margins.left() - margins.right() - 2
            needed = max(row.itemAt(i).widget().sizeHint().width()
                         for row in self.control_rows for i in (0, 1))
            across = width >= 2 * needed + self.control_rows[0].spacing()
            for row in self.control_rows:
                row.setDirection(QBoxLayout.Direction.LeftToRight if across else QBoxLayout.Direction.TopToBottom)
        return super().eventFilter(watched, event)

    def build_image_editor(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(button("导入图片…", self.browse_image, True))
        self.image_info = label("选择 PNG / JPG / BMP / WebP；原图保持不变。", "caption", True)
        row.addWidget(self.image_info, 1)
        layout.addLayout(row)
        recent = QHBoxLayout()
        recent.addWidget(label("最近上传", "cardTitle"))
        self.recent_combo = QComboBox()
        self.recent_combo.setIconSize(QSize(54, 40))
        self.recent_combo.setPlaceholderText("上传成功后，自动保留最近 5 张黑白画面")
        self.recent_combo.activated.connect(self.restore_recent_upload)
        recent.addWidget(self.recent_combo, 1)
        recent.addWidget(label("点选只加载预览", "caption"))
        layout.addLayout(recent)
        body = QHBoxLayout()
        controls = QWidget()
        controls.setFixedWidth(280)
        options = QVBoxLayout(controls)
        options.setContentsMargins(0, 0, 8, 0)
        self.fit_combo = QComboBox()
        self.fit_combo.addItem("居中裁切 · 铺满屏幕", "crop")
        self.fit_combo.addItem("完整保留 · 等比缩放留白", "contain")
        self.conversion_combo = QComboBox()
        self.conversion_combo.addItem("照片 · 黑白网点", "dither")
        self.conversion_combo.addItem("文字 / 线稿 · 黑白阈值", "threshold")
        self.threshold_input = QSpinBox()
        self.threshold_input.setRange(1, 255)
        self.threshold_input.setValue(128)
        self.threshold_input.setPrefix("阈值 ")
        self.threshold_input.setEnabled(False)
        for widget in (self.fit_combo, self.conversion_combo, self.threshold_input):
            options.addWidget(widget)
        self.image_adjustments = {}
        for key, title, low, high, default in (
            ("brightness", "亮度", 25, 200, 100), ("contrast", "对比度", 25, 250, 100),
            ("gamma", "中间调 · 越大越亮", 30, 250, 100), ("sharpness", "锐化", 0, 200, 0),
            ("crop_x", "裁切横向 · 左 → 右", 0, 100, 50),
            ("crop_y", "裁切纵向 · 上 → 下", 0, 100, 50),
        ):
            options.addWidget(label(title, "caption"))
            row = QHBoxLayout()
            slider = QSlider(Qt.Orientation.Horizontal)
            spin = QSpinBox()
            for control in (slider, spin):
                control.setRange(low, high)
                control.setValue(default)
            spin.setFixedWidth(76)
            slider.valueChanged.connect(spin.setValue)
            spin.valueChanged.connect(slider.setValue)
            spin.valueChanged.connect(self.schedule_image_preview)
            self.image_adjustments[key] = (slider, spin, default)
            row.addWidget(slider, 1)
            row.addWidget(spin)
            options.addLayout(row)
        self.rotation_combo = QComboBox()
        for angle in (0, 90, 180, 270):
            self.rotation_combo.addItem(f"顺时针旋转 {angle}°", angle)
        self.invert_check = QCheckBox("黑白反转")
        options.addWidget(self.rotation_combo)
        options.addWidget(self.invert_check)
        options.addWidget(button("重置图片调整", self.reset_image_adjustments))
        options.addWidget(button("导出图片预览…", self.export_image_preview))
        options.addWidget(label("照片模式使用亮度、对比度和中间调；阈值仅用于文字模式。所有调整先预览，点击上传才改变屏幕。", "caption", True))
        options.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(controls)
        scroll.setFixedWidth(292)
        body.addWidget(scroll)
        frame, inner = card("上传效果预览")
        self.image_screen = Preview()
        self.image_screen.setText("导入图片后，在这里查看实际上传的黑白画面")
        inner.addWidget(self.image_screen, 1)
        self.image_status = label("预览不会上传，也不会更改当前屏幕。", "caption", True)
        inner.addWidget(self.image_status)
        body.addWidget(frame, 1)
        layout.addLayout(body, 1)
        actions = QHBoxLayout()
        self.image_upload_button = button("上传此预览", self.upload_image, True)
        self.cancel_upload_button = button("取消待上传", self.cancel_pending)
        self.image_return_button = button("返回电脑状态页", self.restore_status)
        actions.addWidget(self.image_upload_button)
        actions.addWidget(self.cancel_upload_button)
        actions.addStretch()
        actions.addWidget(self.image_return_button)
        layout.addLayout(actions)
        layout.addWidget(label("上传后保留图片，暂停状态页自动更新；返回时恢复原来的更新方式。若尚在刷新间隔内，会等待后再发送。", "caption", True))
        self.fit_combo.currentIndexChanged.connect(self.schedule_image_preview)
        self.conversion_combo.currentIndexChanged.connect(self.schedule_image_preview)
        self.threshold_input.valueChanged.connect(self.schedule_image_preview)
        self.rotation_combo.currentIndexChanged.connect(self.schedule_image_preview)
        self.invert_check.toggled.connect(self.schedule_image_preview)
        return page

    def build_design(self):
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QWidget()
        options = QVBoxLayout(controls)
        options.setContentsMargins(0, 0, 10, 0)
        self.style_combo = QComboBox()
        for title, value in (("经典大数字 · 保留原版", "classic"), ("极简信息", "minimal"),
                             ("卡片待办", "cards"), ("课表总览 · 桌面终端", "timetable")):
            self.style_combo.addItem(title, value)
        options.addWidget(self.style_combo)
        self.title_input = QLineEdit()
        self.title_input.setMaxLength(13)
        self.subtitle_input = QLineEdit()
        self.subtitle_input.setMaxLength(23)
        self.note_input = QLineEdit()
        self.note_input.setMaxLength(30)
        for title, control in (("页面标题", self.title_input), ("信息区标题", self.subtitle_input), ("底部提示", self.note_input)):
            options.addWidget(label(title, "caption"))
            options.addWidget(control)
        self.font_size_input = QSpinBox()
        self.font_size_input.setRange(18, 28)
        self.font_size_input.setPrefix("正文字号 ")
        self.dark_header_check = QCheckBox("黑底白字标题")
        self.border_check = QCheckBox("显示外边框")
        self.metrics_check = QCheckBox("显示 CPU / GPU / 内存")
        for control in (self.font_size_input, self.dark_header_check, self.border_check, self.metrics_check):
            options.addWidget(control)
        options.addWidget(button("打开待办清单", lambda: self.open_page("todos")))
        options.addWidget(label("首页显示当前课程或日程、接下来的安排和待办。", "caption", True))
        options.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(controls)
        left = QWidget()
        left.setFixedWidth(300)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(scroll, 1)
        left_layout.addWidget(button("预览未保存的调整", self.preview_design))
        left_layout.addWidget(button("保存并应用", self.apply_settings, True))
        layout.addWidget(left)
        frame, inner = card("状态页预览")
        self.design_screen = Preview()
        self.design_screen.setText("点击「预览未保存的调整」查看状态页")
        inner.addWidget(self.design_screen, 1)
        inner.addWidget(label("仅显示真实采样数据；点击预览不会传图。保存后，自动更新在下一次允许刷新时应用。", "caption", True))
        layout.addWidget(frame, 1)
        self.style_combo.currentIndexChanged.connect(self.update_design_controls)
        return page

    def update_design_controls(self):
        style = self.style_combo.currentData()
        for control in (self.title_input, self.subtitle_input, self.note_input):
            control.setEnabled(style != "timetable")
        for control in (self.font_size_input, self.dark_header_check, self.border_check, self.metrics_check):
            control.setEnabled(style != "classic")

    def design_settings(self):
        return replace(self.settings, title=self.title_input.text().strip(),
                       subtitle=self.subtitle_input.text().strip(), note=self.note_input.text().strip(),
                       dashboard_style=self.style_combo.currentData(), dashboard_font_size=self.font_size_input.value(),
                       dark_header=self.dark_header_check.isChecked(), dashboard_border=self.border_check.isChecked(),
                       show_metrics=self.metrics_check.isChecked())

    def preview_design(self):
        if self.worker is not None or self.quitting or self.system_pauses:
            self.notice.setText("请等当前任务结束后再预览。")
            return
        settings = replace(self.design_settings(), content="status")
        try:
            settings.validate()
        except ValueError as error:
            self.notice.setText(notice(code_for(error, "INPUT-003"), error))
            return
        self.launch_worker(False, settings_override=settings)

    def build_settings(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("settingsContent")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 12, 0)
        layout.setSpacing(14)
        content_card, inner = card("画面内容")
        form = QFormLayout()
        form.setSpacing(12)
        self.content_label = label("")
        form.addRow("当前模式", self.content_label)
        inner.addLayout(form)
        inner.addWidget(label("在「状态页设计」调整版式和文字，在「自定义图片」导入图片。", "caption", True))
        layout.addWidget(content_card)
        device_card, inner = card("连接与更新")
        form = QFormLayout()
        form.setSpacing(12)
        port_row = QHBoxLayout()
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(200)
        port_row.addWidget(self.port_combo, 1)
        port_row.addWidget(button("重新检测", self.refresh_ports))
        form.addRow("设备串口", port_row)
        self.refresh_combo = QComboBox()
        self.refresh_combo.addItem("快刷 · 固件定期自动全刷清理", "fast")
        self.refresh_combo.addItem("普通全刷", "full")
        self.refresh_combo.addItem("首页每分钟更新 · 五次局刷后全刷", "minute")
        form.addRow("刷新方式", self.refresh_combo)
        self.interval_input = QSpinBox()
        self.interval_input.setRange(180, 86400)
        self.interval_input.setSingleStep(60)
        self.interval_input.setSuffix(" 秒")
        interval_label = QLabel()
        def interval_caption():
            interval_label.setText("全刷间隔" if self.refresh_combo.currentData() == "minute" else "完成后等待")
        self.refresh_combo.currentIndexChanged.connect(interval_caption)
        interval_caption()
        form.addRow(interval_label, self.interval_input)
        self.baud_combo = QComboBox()
        self.baud_combo.addItem("460800 · 当前固件", 460800)
        self.baud_combo.addItem("115200 · 旧版固件", 115200)
        form.addRow("串口速率", self.baud_combo)
        inner.addLayout(form)
        inner.addWidget(label("分钟更新用于课表首页。时钟、待办和状态在整分钟更新，性能栏随全刷更新。", "caption", True))
        layout.addWidget(device_card)
        offline_card, inner = card("离线课表")
        inner.addWidget(button("预览离线首页", self.preview_term))
        for title, operation in (("同步学期课表和待办", "sync"), ("写入课表文件", "install"),
                                 ("开始离线显示", "start"), ("读取设备状态", "status")):
            inner.addWidget(button(title, lambda checked=False, op=operation: self.offline_action(op)))
        self.offline_status = label("设备持续供电时会按课表换页。", "caption", True)
        inner.addWidget(self.offline_status)
        layout.addWidget(offline_card)
        behavior_card, inner = card("程序行为")
        self.tray_check = QCheckBox("关闭窗口时留在系统托盘，后台继续运行")
        self.start_check = QCheckBox("下次打开此程序时，自动开始更新")
        self.login_check = QCheckBox("登录 Windows 时打开控制台（当前用户）")
        inner.addWidget(self.tray_check)
        inner.addWidget(self.start_check)
        inner.addWidget(self.login_check)
        inner.addWidget(label("登录自启与自动更新分别设置。图片模式不会自动重复上传；睡眠恢复后保留手动暂停状态。", "caption", True))
        inner.addWidget(label("托盘菜单可重新打开窗口、暂停更新或完全退出。", "caption"))
        layout.addWidget(behavior_card)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("保存并应用", self.apply_settings, True))
        layout.addStretch()
        scroll.setWidget(page)
        container = QWidget()
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll, 1)
        outer.addLayout(actions)
        return container

    def offline_action(self, operation):
        request = {"command": "offline", "operation": operation}
        if operation == "install":
            path, _ = QFileDialog.getOpenFileName(self, "选择课表文件", "", "离线课表 (*.einkterm *.einkday)")
            if not path:
                return
            request["package"] = path
        self.control_from_cli(request, lambda result: self.offline_status.setText(
            result.get("message") or notice(result.get("code", "CTL-001"))))

    def preview_term(self):
        from offline_term import make_term, render_term
        try:
            frame, _ = render_term(make_term(interval=self.settings.interval),
                                   datetime.now(timezone(timedelta(hours=8))))
            self.open_page("device")
            self.show_preview(frame, None)
            self.preview_tag.setText("离线首页预览")
        except (OSError, ValueError) as error:
            self.offline_status.setText(str(error))

    def build_logs(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        toolbar.addWidget(label("连接、发送回执和错误记录", "muted"))
        toolbar.addStretch()
        toolbar.addWidget(button("打开日志目录", self.open_data_folder))
        toolbar.addWidget(button("停止其他后台", self.stop_external))
        layout.addLayout(toolbar)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1500)
        if LOG_FILE.exists():
            try:
                self.log_view.setPlainText(LOG_FILE.read_text(encoding="utf-8")[-60000:])
            except OSError:
                pass
        layout.addWidget(self.log_view, 1)
        layout.addWidget(label("「停止其他后台」用于从旧版命令行更新程序切换到此控制台。", "caption", True))
        return page

    def build_tray(self):
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("桌面终端 · 自动更新已暂停")
        menu = QMenu(self)
        menu.addAction("打开桌面终端", self.show_window)
        menu.addAction("记一件事", self.focus_task_entry)
        menu.addAction("今日小窗", lambda: self.activate_page("compact"))
        self.tray_toggle = menu.addAction("开始自动更新", self.toggle_updates)
        menu.addSeparator()
        menu.addAction("退出程序", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.show_window() if reason in (
            QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        self.tray.show()
        quit_action = QAction("退出程序", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.quit_app)
        self.addAction(quit_action)

    def open_page(self, key):
        if key == "compact":
            self.agenda.set_compact(True)
            return
        if not self.agenda.compact_view.isHidden():
            self.agenda.set_compact(False)
        self.navigation.setCurrentItem(self.nav_items[key])
        if key == "todos":
            self.todo_editor.input.setFocus()

    def change_page(self, index):
        item = self.navigation.item(index)
        key = item.data(Qt.ItemDataRole.UserRole) if item else None
        if key not in self.page_widgets:
            return
        self.pages.setCurrentWidget(self.page_widgets[key])
        self.page_title.setText(item.text())
        self.setWindowTitle(f"{item.text()} · 桌面终端")
        controls = key not in ("todos", "agenda")
        self.todo_editor.entry.setVisible(not controls)
        self.task_date.setVisible(not controls)
        self.device_actions.setVisible(controls)
        self.notice.setVisible(controls)

    def switch_compact(self, enabled):
        # Hand the same top-level window to the compact view, keeping the controller alive.
        if enabled:
            self.full_workspace = self.takeCentralWidget()
            self.full_workspace.hide()
            self.setCentralWidget(self.agenda)
            self.agenda.show()
        else:
            self.takeCentralWidget()
            self.setCentralWidget(self.full_workspace)
            self.pages.addWidget(self.agenda)
            self.full_workspace.show()
            self.navigation.setCurrentItem(self.nav_items["agenda"])
            self.pages.setCurrentWidget(self.agenda)
            self.agenda.show()

    def activate_page(self, key):
        if key != "show":
            self.open_page(key)
        self.show_window()

    def open_tray_message(self):
        if self.agenda.reminder_shown:
            self.activate_page("agenda")
            self.agenda.open_reminder()
        else:
            self.show_window()

    def focus_task_entry(self):
        if self.pages.currentWidget() is self.agenda and self.agenda.compact_view.isHidden():
            self.show_window()
            self.todo_editor.input.setFocus()
        else:
            self.activate_page("todos")

    def fill_settings(self):
        settings = self.settings
        self.title_input.setText(settings.title)
        self.subtitle_input.setText(settings.subtitle)
        self.note_input.setText(settings.note)
        self.refresh_combo.setCurrentIndex(self.refresh_combo.findData(settings.refresh))
        self.interval_input.setValue(settings.interval)
        self.baud_combo.setCurrentIndex(self.baud_combo.findData(settings.baudrate))
        self.tray_check.setChecked(settings.close_to_tray)
        self.start_check.setChecked(settings.start_updates)
        try:
            self.login_check.setChecked(login_startup_enabled())
        except (OSError, ValueError) as error:
            self.login_check.setEnabled(False)
            self.log_message(f"无法读取登录自启设置 · {notice(code_for(error, 'STORE-005'), error)}")
        self.style_combo.setCurrentIndex(self.style_combo.findData(settings.dashboard_style))
        self.font_size_input.setValue(settings.dashboard_font_size)
        self.dark_header_check.setChecked(settings.dark_header)
        self.border_check.setChecked(settings.dashboard_border)
        self.metrics_check.setChecked(settings.show_metrics)
        self.update_design_controls()
        self.update_summary()

    def refresh_ports(self, selected=None):
        selected = selected or self.port_combo.currentData() or self.settings.port
        self.port_combo.clear()
        self.port_combo.addItem("自动识别 CH340", "auto")
        try:
            for port in backend.list_ports.comports():
                self.port_combo.addItem(f"{port.device} · {port.description}", port.device)
        except OSError as error:
            self.log_message(f"串口检测失败 · {notice(code_for(error, 'USB-003'), error)}")
        if self.port_combo.findData(selected) < 0:
            self.port_combo.addItem(f"{selected} · 未连接", selected)
        self.port_combo.setCurrentIndex(self.port_combo.findData(selected))
        self.check_connection()

    def check_connection(self):
        port = None
        try:
            port = backend.resolve_port(self.settings.port)
        except backend.serial.SerialException:
            self.connection.setText("未检测到设备")
            self.connection_detail.setText(notice("USB-001"))
        except (ValueError, OSError) as error:
            self.connection.setText("需要选择串口")
            self.connection_detail.setText(notice(code_for(error, "USB-003"), error))
        else:
            self.connection.setText(f"USB 已连接 · {port}")
            self.connection_detail.setText("传图时核对固件和完成回执")
        self.check_ejected_port(port)

    def check_ejected_port(self, port):
        if port != self.connected_port:
            self.minute_queue = None
            self.next_link = 0.0
        self.connected_port = port
        if self.removal == "safe_to_unplug" and port != self.ejected_port:
            self.removal = "eject_unconfirmed"
            self.ejected_port = None
            self.notice.setText("设备连接已变化。传输已暂停，重新接入后可以恢复连接。")

    def browse_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入屏幕图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.import_image(path)

    def import_image(self, path):
        try:
            source = load_image(path)
            payload = image_frame(source, **self.image_options())
            digest = hashlib.sha256(str(source.size).encode() + source.tobytes()).hexdigest()[:24]
            managed = DATA_DIR / "images" / ("source-" + digest + ".png")
            managed.parent.mkdir(parents=True, exist_ok=True)
            if not managed.exists():
                temporary = managed.with_suffix(".tmp")
                source.save(temporary, format="PNG")
                temporary.replace(managed)
        except Exception as error:
            self.notice.setText(f"图片未导入 · {notice(code_for(error, 'INPUT-002'), error)}")
            return False
        self.image_source = source
        self.image_source_path = str(managed)
        self.image_preview_timer.stop()
        self.image_info.setText(f"{Path(path).name}  ·  原图 {source.width} × {source.height}")
        self.image_payload = payload
        self.image_screen.set_frame(payload)
        self.image_status.setText("本地预览 · 648 × 480 · 黑白 · 38,880 字节 · 尚未上传")
        self.refresh_controls()
        self.save_image_editor()
        return True

    def image_options(self):
        return dict(fit=self.fit_combo.currentData(), conversion=self.conversion_combo.currentData(),
                    threshold=self.threshold_input.value(), rotation=self.rotation_combo.currentData(),
                    invert=self.invert_check.isChecked(),
                    **{key: spin.value() for key, (_, spin, _) in self.image_adjustments.items()})

    def load_recent_uploads(self):
        self.recent_uploads = []
        try:
            self.recent_uploads = recent_uploads(DATA_DIR)
        except (OSError, ValueError) as error:
            self.log_message(f"最近上传记录未恢复 · {notice(code_for(error, 'STORE-004'), error)}")
        self.refresh_recent_uploads()

    def refresh_recent_uploads(self):
        self.recent_combo.clear()
        self.recent_combo.setPlaceholderText(
            f"已保存 {len(self.recent_uploads)}/5 张 · 点击选择历史画面" if self.recent_uploads
            else "上传成功后，自动保留最近 5 张黑白画面")
        for index, record in enumerate(self.recent_uploads, 1):
            path = DATA_DIR / "recent-uploads" / (record["id"] + ".png")
            self.recent_combo.addItem(QIcon(str(path)), f"{index} · {record['time']}")
        self.recent_combo.setCurrentIndex(-1)
        self.recent_combo.setEnabled(bool(self.recent_uploads))

    def remember_uploaded_image(self, payload):
        self.recent_uploads = remember_upload(DATA_DIR, payload, self.refresh_state.last_confirmed,
                                              self.recent_uploads)
        self.refresh_recent_uploads()

    def restore_recent_upload(self, index):
        if not 0 <= index < len(self.recent_uploads):
            return
        record = self.recent_uploads[index]
        path = DATA_DIR / "recent-uploads" / (record["id"] + ".png")
        if self.import_image(path):
            self.reset_image_adjustments()
            self.image_info.setText(f"最近上传 · {record['time']} · 已保存的黑白画面")
            self.image_status.setText("已载入历史上传效果；点击「上传此预览」才会再次发送。")

    def save_image_editor(self):
        if self.restoring_editor or not self.image_source_path:
            return
        try:
            write_json(DATA_DIR / "image-edit.json", {"source": self.image_source_path, "options": self.image_options()})
        except OSError as error:
            self.notice.setText(f"预览可用，但图片编辑状态未保存 · {notice(code_for(error, 'STORE-005'), error)}")

    def restore_image_editor(self):
        self.restoring_editor = True
        try:
            path = DATA_DIR / "image-edit.json"
            if path.exists():
                value = json.loads(path.read_text(encoding="utf-8"))
                options = value["options"]
                for combo, key in ((self.fit_combo, "fit"), (self.conversion_combo, "conversion"),
                                   (self.rotation_combo, "rotation")):
                    index = combo.findData(options[key])
                    if index < 0:
                        raise ValueError("图片选项无效")
                    combo.setCurrentIndex(index)
                self.threshold_input.setValue(int(options["threshold"]))
                self.invert_check.setChecked(bool(options["invert"]))
                for key, (_, spin, _) in self.image_adjustments.items():
                    spin.setValue(int(options[key]))
                if not self.import_image(value["source"]):
                    raise ValueError("保存的图片源文件无法读取")
            elif self.settings.image:
                self.import_image(self.settings.image)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.notice.setText(f"图片编辑状态未恢复 · {notice(code_for(error, 'STORE-004'), error)}。可重新导入原图。")
        finally:
            self.restoring_editor = False
            self.schedule_image_preview()

    def reset_image_adjustments(self):
        self.restoring_editor = True
        self.fit_combo.setCurrentIndex(0)
        self.conversion_combo.setCurrentIndex(0)
        self.threshold_input.setValue(128)
        self.rotation_combo.setCurrentIndex(0)
        self.invert_check.setChecked(False)
        for _, spin, default in self.image_adjustments.values():
            spin.setValue(default)
        self.restoring_editor = False
        self.image_preview_timer.stop()
        self.render_image_preview()

    def schedule_image_preview(self):
        self.threshold_input.setEnabled(self.conversion_combo.currentData() == "threshold")
        for key in ("crop_x", "crop_y"):
            for control in self.image_adjustments[key][:2]:
                control.setEnabled(self.fit_combo.currentData() == "crop")
        if self.restoring_editor or self.image_source is None:
            return
        self.image_preview_timer.start()
        self.image_status.setText("正在更新预览…")
        self.refresh_controls()

    def render_image_preview(self):
        self.image_preview_timer.stop()
        self.threshold_input.setEnabled(self.conversion_combo.currentData() == "threshold")
        if self.image_source is None:
            return
        self.image_payload = image_frame(self.image_source, **self.image_options())
        self.image_screen.set_frame(self.image_payload)
        self.image_status.setText("本地预览 · 648 × 480 · 黑白 · 38,880 字节 · 尚未上传")
        self.refresh_controls()
        self.save_image_editor()

    def export_image_preview(self):
        if self.image_payload is None or self.image_preview_timer.isActive():
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出图片预览", "墨水屏图片.png", "PNG 图片 (*.png)")
        if path:
            try:
                backend.save_preview(self.image_payload, Path(path))
            except OSError as error:
                self.notice.setText(f"图片未导出 · {notice(code_for(error, 'STORE-005'), error)}")

    def upload_image(self):
        if (self.image_payload is None or (self.worker is not None and not self.link_worker())
                or self.quitting or self.external_stop_pending
                or self.image_preview_timer.isActive() or self.system_pauses):
            return
        self.submit_image(self.image_payload)

    def link_worker(self):
        request = getattr(self.worker, "offline_request", None)
        return request is not None and request["operation"] in ("link", "unlink")

    def cli_busy(self):
        return bool(self.worker is not None or self.pending_kind or self.quitting or
                    self.external_stop_pending or self.system_pauses)

    def cli_status(self):
        result = status_snapshot(self.settings, self.refresh_state, "panel", busy=self.cli_busy(),
                                 owns_transport=self.transport_lock is not None)
        self.check_ejected_port(result["port"])
        result.update(self.schedule_status())
        result["last_environment"] = self.refresh_state.last_environment
        if self.battery_samples is not None:
            result["batteries"] = self.battery_samples.latest
        if self.removal:
            result.update(status=self.removal, safe_to_unplug=self.removal == "safe_to_unplug")
        if self.last_issue:
            result["last_issue"] = self.last_issue
        if self.codex_monitor is not None:
            snap = self.codex_monitor.latest
            result["codex"] = {"state": snap.state, "thread_id": snap.thread or None,
                               "updated_at": snap.updated_at or None, "source": snap.detail,
                               "scope": "machine", "project": snap.project or None,
                               "working_threads": snap.working_threads, "waiting_threads": snap.waiting_threads,
                               "pending_questions": snap.pending_questions, "permission_observed_at": None}
            try:
                result["codex"]["permission_observed_at"] = permission_observed_at(
                    DATA_DIR / "codex-hook.sqlite3", snap.thread, snap.turn_id)
            except (OSError, sqlite3.Error):
                result["codex"]["observation_warning"] = describe("CTL-009")
            if snap.code:
                result["codex"]["warning"] = describe(snap.code)
        return result

    def schedule_status(self):
        queue = self.minute_queue
        return {"content": self.settings.content, "dashboard_style": self.settings.dashboard_style,
                "automatic": self.automatic,
                "minute_refresh": ({"partials": queue.partials, "last_mode": queue.last_mode,
                                    "next_tick_in_s": 60 - int(time.time()) % 60} if queue else None),
                "pending": self.pending_kind or None, "in_flight": bool(self.worker and self.worker.send),
                "stopping": self.stopping, "handover_pending": self.external_stop_pending}

    def control_from_cli(self, request, reply):
        cmd = request["command"]
        if cmd == "login":
            op = request.get("operation")
            if op not in ("get", "on", "off"):
                reply({"status": "invalid_request", "message": "Unknown login operation."})
                return
            try:
                if op != "get":
                    set_login_startup(op == "on")
                enabled = login_startup_enabled()
                if op != "get":
                    self.login_check.setChecked(enabled)
                reply({"status": "ok", "enabled": enabled})
            except (OSError, ValueError) as error:
                reply({"status": "not_sent", "message": str(error), "code": code_for(error, "STORE-005")})
            return
        if cmd == "quit":
            reply({"status": "accepted", "action": cmd})
            QTimer.singleShot(0, self.quit_app)
            return
        if self.quitting or self.system_pauses:
            reply({"status": "busy", "code": "CTL-007", "message": "Controller is exiting or suspended."})
            return
        if cmd == "eject":
            self.eject(reply)
            return
        if cmd == "resume":
            self.resume_connection(reply)
            return
        if self.removal and cmd in ("refresh", "queue", "follow", "restore", "takeover", "offline"):
            reply({"status": "not_sent", "code": "CTL-010", "message": notice("CTL-010")})
            return
        if cmd == "pause":
            self.stop_updates()
        elif cmd == "cancel":
            self.cancel_pending()
        elif cmd == "takeover":
            if self.transport_lock is None and not self.external_stop_pending:
                if self.stop_external() is False:
                    reply({"status": "not_sent", "message": self.notice.text()})
                    return
        elif cmd == "follow" and self.settings.content == "status" and self.automatic:
            pass  # An already active follow remains successful even during a transfer.
        elif cmd == "todo":
            try:
                result = todo_reply(self.settings, self.todo_store, request)
            except (KeyError, ValueError, TypeError) as error:
                result = {"status": "invalid_request", "code": code_for(error, "INPUT-001"), "message": str(error)}
            except (OSError, sqlite3.Error) as error:
                result = {"status": "not_sent", "code": code_for(error, "STORE-005"), "message": str(error)}
            self.todo_editor.refresh()
            reply(result)
            return
        # Returning home replaces the next frame. An image already on the wire drains normally.
        elif self.cli_busy() and (cmd != "restore" or self.external_stop_pending):
            reply({"status": "busy", "message": "Controller has an active or pending operation."})
            return
        elif cmd == "settings":
            self.edit_from_cli(request, reply)
            return
        elif cmd == "offline":
            op = request.get("operation")
            if (op not in ("install", "sync", "start", "status")
                    or (op == "install" and not isinstance(request.get("package"), str))):
                reply({"status": "invalid_request", "code": "INPUT-001", "message": "请选择离线课表操作。"})
                return
            if not self.acquire_transport():
                reply({"status": "busy", "message": self.notice.text()})
                return
            self.offline_reply = reply
            self.launch_worker(True, offline_request=request)
            return
        elif cmd in ("restore", "follow"):
            if self.settings.content == "image":
                result = self.restore_status()
                if self.settings.content != "status":
                    reply({"status": result or "busy", "message": self.notice.text()})
                    return
            if cmd == "follow":
                self.start_updates()
                if not self.automatic:
                    reply({"status": "busy", "message": self.notice.text()})
                    return
        elif cmd == "queue":
            try:
                frame = base64.b64decode(request["frame"], validate=True)
                if len(frame) != backend.FRAME_BYTES:
                    raise ValueError("Invalid frame length.")
            except (ValueError, TypeError, KeyError) as error:
                reply({"status": "invalid_request", "message": str(error)})
                return
            result = self.submit_image(frame)
            if result != "accepted":
                reply({"status": result, "message": self.notice.text()})
                return
            reply({"status": "accepted", "crc32": f"{zlib.crc32(frame):08X}", **self.schedule_status()})
            return
        elif cmd in ("preview", "refresh"):
            settings = replace(self.settings, content="status") if request.get("dashboard") else self.settings
            if cmd == "preview" and request.get("editor"):
                if self.image_preview_timer.isActive():
                    self.image_preview_timer.stop()
                    self.render_image_preview()
                reply(self.preview_result(self.image_payload))
                return
            if cmd == "preview" and request.get("draft"):
                settings = replace(self.design_settings(), content="status")
            try:
                if cmd == "preview" and request.get("values"):
                    settings = edited_settings(settings, {"command": "settings", "values": request["values"]})
                settings.validate()
            except (ValueError, TypeError) as error:
                reply({"status": "invalid_request", "message": str(error)})
                return
            if settings.content == "status" and self.codex_monitor and not self.codex_monitor.ready.is_set():
                reply({"status": "busy", "reason": "initializing", "message": "Loading Codex status."})
                return
            if cmd == "refresh":
                if self.minute_queue:
                    reply({"status": "accepted", "action": "refresh", **self.schedule_status()})
                    return
                remaining = self.refresh_state.remaining()
                if remaining:
                    reply({"status": "cooldown", "retry_after_s": remaining})
                    return
                if not self.acquire_transport():
                    reply({"status": "busy", "message": self.notice.text()})
                    return
                self.push_reply = reply
            else:
                self.preview_reply = reply
            self.launch_worker(cmd == "refresh", settings_override=settings)
            return
        else:
            reply({"status": "invalid_request", "message": "Unknown control command."})
            return
        reply({"status": "accepted", "action": cmd, **self.schedule_status()})

    def edit_from_cli(self, request, reply):
        if self.form_settings() != self.settings:
            reply({"status": "busy", "reason": "unsaved_settings",
                   "message": "The panel has unsaved changes to its settings."})
            return
        try:
            updated = edited_settings(self.settings, request)
            record = settings_record(updated, self.todo_store.list())
            updated.save()
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            reply({"status": "invalid_request", "code": code_for(error, "INPUT-003"), "message": str(error)})
            return
        except (OSError, sqlite3.Error) as error:
            reply({"status": "not_sent", "message": str(error), "code": code_for(error, "STORE-005")})
            return
        self.settings = updated
        login_draft = self.login_check.isChecked()
        self.fill_settings()
        self.login_check.setChecked(login_draft)
        self.refresh_ports(updated.port)
        reply({"status": "ok", "settings": record})

    def show_codex(self, snap):
        state = backend.CODEX_LABELS[snap.state]
        project = Path(snap.project).name if snap.project and snap.state != "idle" else "本机"
        source = notice(snap.code, snap.detail) if snap.code else snap.detail
        detail = f" · {source}" if snap.detail != "本机 Codex 桌面对话" else ""
        self.codex_label.setText(f"Codex · {state}　{project}{detail}")
        self.codex_label.setToolTip(f"本机所有 Codex 桌面主对话\n工作中 {snap.working_threads} · 等待答复 {snap.waiting_threads}"
                                   f"\n{snap.detail}\n{snap.updated_at}\n{snap.thread}")
        if self.codex_label.property("previous_state") != (snap.state, snap.code):
            self.log_message(f"Codex · {state} · {source}")
        self.codex_label.setProperty("previous_state", (snap.state, snap.code))
        self.refresh_controls()

    def follow_codex(self):
        if self.settings.content == "image":
            self.restore_status()
        if self.settings.content == "status":
            self.start_updates()

    def push_from_cli(self, payload, reply):
        if self.removal:
            reply({"status": "not_sent", "code": "CTL-010", "message": notice("CTL-010")})
            return
        if self.cli_busy():
            reply({"status": "busy", "message": "Control panel is busy."})
            return
        remaining = self.refresh_state.remaining()
        if remaining:
            reply({"status": "cooldown", "retry_after_s": remaining})
            return
        self.submit_image(payload, reply)

    def submit_image(self, payload, reply=None):
        if not self.acquire_transport():
            if reply:
                reply({"status": "busy", "message": self.notice.text()})
            return "busy"
        path = DATA_DIR / "images" / (hashlib.sha256(payload).hexdigest()[:24] + ".png")
        settings = replace(self.settings, content="image", image=str(path),
                           image_resume_updates=(self.automatic if self.settings.content == "status"
                                                 else self.settings.image_resume_updates))
        try:
            backend.save_preview(payload, path)
            settings.save()
        except (OSError, ValueError) as error:
            if not self.automatic and not self.pending_kind:
                self.release_transport()
            self.notice.setText(f"图片未上传 · {notice(code_for(error, 'STORE-005'), error)}")
            if reply:
                reply({"status": "not_sent", "message": str(error), "code": code_for(error, "STORE-005")})
            return "not_sent"
        self.settings = settings
        self.automatic = False
        self.next_link = 0.0
        self.update_summary()
        if reply:
            self.push_reply = reply
            self.launch_worker(True, payload)
            return "accepted"
        self.pending_kind, self.pending_payload = "image", payload
        self.notice.setText("已暂停状态页更新。将上传本次确认的预览，完成后保留图片。")
        self.log_message("自定义图片已排队，上传用户确认的预览。")
        self.tick()
        return "accepted"

    def restore_status(self):
        if self.quitting or self.system_pauses or self.external_stop_pending or self.settings.content != "image":
            return
        settings = replace(self.settings, content="status")
        if not self.acquire_transport():
            return "busy"
        try:
            settings.save()
        except (OSError, ValueError) as error:
            if self.worker is None and not self.pending_kind:
                self.release_transport()
            self.notice.setText(f"无法切回状态页 · {notice(code_for(error, 'STORE-005'), error)}")
            return "not_sent"
        self.settings = settings
        self.automatic = settings.image_resume_updates
        self.pending_kind, self.pending_payload = "status", None
        self.retry_at = 0
        self.update_summary()
        self.notice.setText("已切回电脑状态页；当前传输及等待间隔结束后刷新，原有文字设置已保留。")
        self.log_message("返回电脑状态页，恢复原来的自动更新开关。")
        self.tick()

    def cancel_pending(self):
        if self.pending_kind:
            self.pending_kind, self.pending_payload = "", None
            self.stop_updates()
            self.notice.setText("已取消等待中的上传。屏幕保留最后画面。")
            self.image_status.setText("已取消待上传 · 当前预览未发送，可重新上传或返回电脑状态页。")

    def form_settings(self):
        return replace(self.design_settings(),
            port=self.port_combo.currentData(), baudrate=self.baud_combo.currentData(),
            interval=self.interval_input.value(), refresh=self.refresh_combo.currentData(),
            close_to_tray=self.tray_check.isChecked(),
            start_updates=self.start_check.isChecked(),
        )

    def apply_settings(self):
        settings = self.form_settings()
        try:
            settings.validate()
            settings.save()
            if self.login_check.isEnabled() and self.login_check.isChecked() != login_startup_enabled():
                try:
                    set_login_startup(self.login_check.isChecked())
                except (OSError, ValueError) as error:
                    self.notice.setText(f"画面设置已保存，登录自启未更改 · {notice(code_for(error, 'STORE-005'), error)}")
                    self.settings = settings
                    self.update_summary()
                    return
        except (OSError, ValueError, TypeError) as error:
            QMessageBox.warning(self, "设置未保存", notice(code_for(error, "INPUT-003"), error))
            return
        self.settings = settings
        self.update_summary()
        self.log_message("设置已保存；正在传输的画面完成后，下一帧使用新设置。")
        self.notice.setText("设置已保存。新内容将在下一次刷新时应用；现有等待间隔继续保留。")
        self.check_connection()
        if self.worker is None and not self.system_pauses:
            self.preview()

    def update_summary(self):
        mode = "快刷" if self.settings.refresh == "fast" else "普通全刷"
        content = "电脑状态页" if self.settings.content == "status" else "自定义图片"
        if self.settings.content == "status" and self.settings.dashboard_style == "timetable":
            content = "课表总览"
        if self.settings.refresh == "minute" and content == "课表总览":
            self.summary.setText(f"{content}\n每分钟更新 · 全刷至少间隔 {self.settings.interval} 秒")
        else:
            self.summary.setText(f"{content}\n{mode} · 完成后等待 {self.settings.interval} 秒")
        self.content_label.setText(content)

    def log_message(self, message):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        self.log_view.appendPlainText(line)
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
                LOG_FILE.replace(LOG_FILE.with_suffix(".previous.log"))
            with LOG_FILE.open("a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now().strftime('%Y-%m-%d')} {line}\n")
        except OSError:
            self.notice.setText(notice("STORE-005", "日志无法写入，请检查 output 文件夹。"))

    def acquire_transport(self, *, resuming=False):
        if self.removal and not resuming:
            self.notice.setText(notice("CTL-010"))
            return False
        if self.transport_lock is not None:
            return True
        try:
            self.transport_lock = backend.acquire_watch_lock()
            backend.STOP_FILE.unlink(missing_ok=True)
            return True
        except OSError as error:
            self.release_transport()
            self.log_message(f"串口任务未启动 · {notice(code_for(error, 'CTL-001'), error)}")
            self.notice.setText(notice("CTL-001", "另一个程序正在更新屏幕。可在「运行日志」中停止旧后台后重试。"))
            return False

    def release_transport(self):
        if self.transport_lock is not None:
            backend.STOP_FILE.unlink(missing_ok=True)
            self.transport_lock.close()
            self.transport_lock = None

    def preview(self):
        if self.worker is None and not self.quitting and not self.system_pauses:
            self.launch_worker(False)

    def send_once(self):
        if self.worker is not None or self.automatic or self.pending_kind or self.quitting or self.external_stop_pending or self.system_pauses:
            return
        if self.refresh_state.remaining():
            self.notice.setText(f"刷新间隔尚未结束，还需等待 {self.refresh_state.remaining()} 秒。")
            return
        if self.acquire_transport():
            self.launch_worker(True)

    def start_updates(self):
        if self.quitting or self.system_pauses or self.automatic or self.external_stop_pending or self.settings.content == "image":
            return
        if self.acquire_transport():
            try:
                self.refresh_state.offline_mode.unlink(missing_ok=True)
            except OSError as error:
                self.release_transport()
                self.notice.setText(notice(code_for(error, "STORE-005"), error))
                return
            self.automatic = True
            self.next_link = 0.0
            self.retry_at = 0
            self.last_error = ""
            self.log_message("自动更新已开始。USB 断开时等待重连。")
            self.tick()

    def toggle_updates(self):
        self.stop_updates() if self.automatic else self.start_updates()

    def stop_updates(self):
        self.next_link = 0.0
        self.automatic = False
        self.resume_automatic = False
        self.pending_kind, self.pending_payload = "", None
        if self.worker is not None:
            self.stopping = True
            # Cancellation is observed before sending; an active transfer completes normally.
            self.worker.requestInterruption()
        else:
            self.release_transport()
        self.notice.setText("已暂停自动更新。当前传输会正常结束，屏幕保留最后画面。")
        self.log_message("已请求暂停自动更新。")
        self.tick()

    def eject(self, reply=None):
        if self.removal == "safe_to_unplug":
            self.check_connection()
        if self.removal == "safe_to_unplug":
            if reply:
                reply({"status": "ok", "safe_to_unplug": True, "port": self.ejected_port})
            return
        if not self.removal:
            try:
                write_json(backend.removal_file(), {"blocked": True, "generation": uuid4().hex,
                           "automatic": self.automatic or self.resume_automatic})
            except OSError as error:
                message = notice(code_for(error, "STORE-005"), error)
                self.notice.setText(message)
                if reply:
                    reply({"status": "not_sent", "code": code_for(error, "STORE-005"), "message": message})
                return
        if reply:
            self.eject_replies.append(reply)
        if self.removal == "ejecting":
            return
        if self.worker is not None and self.worker.send:
            self.eject_settings = replace(self.worker.settings, port=self.worker.port or self.worker.settings.port)
        else:
            self.eject_settings = replace(self.settings)
        self.removal = "ejecting"
        self.stop_updates()
        self.notice.setText("正在等待当前传输结束并确认屏幕休眠，请暂时保留连接。")

    def start_eject_when_idle(self):
        if self.removal != "ejecting" or self.worker is not None or self.eject_worker is not None or self.system_pauses:
            return
        self.release_transport()
        self.external_stop_pending = False
        self.eject_worker = EjectWorker(self.eject_settings, self.refresh_state, self)
        self.eject_worker.finished.connect(self.eject_finished)
        self.eject_worker.start()

    def eject_finished(self):
        worker, self.eject_worker = self.eject_worker, None
        error = worker.error
        if worker.suspended or self.system_pauses:
            error = tagged(RuntimeError("系统已暂停，请重新检查设备。"), "CTL-007")
        self.ejected_port = None if error else worker.port
        worker.deleteLater()
        self.finish_eject(error)
        if self.quitting:
            self.finish_quit()

    def finish_eject(self, error):
        if error is None:
            self.removal = "safe_to_unplug"
            self.link_port = None
            message = "可以拔出 USB 线。屏幕会保留当前画面。"
            result = {"status": "ok", "safe_to_unplug": True, "port": self.ejected_port}
        else:
            self.removal = "eject_unconfirmed"
            code = code_for(error, "USB-003")
            message = "尚未确认可以拔出。可以重新检查。 " + notice(code, error)
            result = {"status": "unconfirmed", "safe_to_unplug": False, "code": code, "message": message}
        self.log_message(message)
        self.notice.setText(message)
        replies, self.eject_replies = self.eject_replies, []
        for reply in replies:
            reply(result)
        self.refresh_controls()

    def resume_connection(self, reply=None):
        result = {"status": "ok"}
        if self.removal == "ejecting" or (self.removal and self.worker and self.worker.send):
            result = {"status": "busy", "message": "正在确认设备状态，请稍候。"}
        elif self.removal:
            try:
                port = backend.resolve_port(self.settings.port)
                record = backend.removal_record()
                if not self.acquire_transport(resuming=True):
                    raise tagged(RuntimeError(self.notice.text()), "CTL-001")
                write_json(backend.removal_file(), {"blocked": False, "generation": record.get("generation") or uuid4().hex})
            except (OSError, ValueError, RuntimeError) as error:
                self.release_transport()
                code = code_for(error, "STORE-005")
                result = {"status": "not_sent", "code": code, "message": notice(code, error)}
            else:
                self.removal = self.ejected_port = None
                self.automatic = record.get("automatic") is True and self.settings.content == "status"
                self.next_link = 0.0
                self.retry_at = 0
                if not self.automatic:
                    self.release_transport()
                message = "已恢复连接。" + ("自动更新将按原间隔继续。" if self.automatic else "可以手动刷新屏幕。")
                self.log_message(message)
                result.update(port=port, message=message)
                self.tick()
        if "message" in result:
            self.notice.setText(result["message"])
        if reply:
            reply({**result, **self.schedule_status()})

    def system_pause(self, reason):
        if reason in self.system_pauses or self.quitting:
            return
        if not self.system_pauses:
            self.resume_automatic = self.automatic
        self.system_pauses.add(reason)
        self.minute_queue = None
        if self.eject_worker:
            self.eject_worker.suspended = True
        elif self.removal == "ejecting":
            self.finish_eject(tagged(RuntimeError("系统已暂停，请重新检查设备。"), "CTL-007"))
        elif self.removal == "safe_to_unplug":
            self.removal = "eject_unconfirmed"
        self.automatic = False
        self.pending_kind, self.pending_payload = "", None
        self.timer.stop()
        if self.worker is not None:
            self.worker.interrupt_for_system()
        else:
            self.release_transport()
        try:
            self.refresh_state.hold(max(self.refresh_state.remaining(), self.settings.interval + 35))
        except OSError as error:
            self.resume_automatic = False
            self.log_message(f"系统暂停时无法保存刷新等待，自动恢复已取消 · {notice(code_for(error, 'STORE-005'), error)}")
        self.notice.setText("系统即将休眠或退出会话。已停止调度，未完成的传输不会标记为成功。")
        self.image_status.setText("系统暂停已取消待上传请求；恢复后可重新预览并上传。")
        self.log_message("收到系统暂停通知，取消待上传请求并保存刷新等待。")
        self.refresh_controls()

    def system_resume(self, reason):
        if reason not in self.system_pauses or self.quitting:
            return
        self.system_pauses.discard(reason)
        if self.system_pauses:
            return
        try:
            self.refresh_state.hold(max(self.refresh_state.remaining(), self.settings.interval))
        except OSError as error:
            self.resume_automatic = False
            self.log_message(f"恢复后的等待记录无法保存，保持暂停 · {notice(code_for(error, 'STORE-005'), error)}")
        self.automatic = (self.resume_automatic and self.settings.content == "status"
                          and self.acquire_transport())
        self.resume_automatic = False
        self.retry_at = 0
        self.next_port_check = 0
        self.next_link = 0.0
        self.timer.start(500)
        self.notice.setText("系统已恢复。重新检测 USB，并等待完整刷新间隔；手动暂停和图片模式保持暂停。")
        self.log_message(self.notice.text())
        self.tick()

    def launch_worker(self, send, payload=None, settings_override=None, minute_queue=None, offline_request=None):
        self.stopping = False
        self.worker = FrameWorker(replace(settings_override or self.settings), self.refresh_state, send, self, payload=payload)
        self.worker.todo_store = self.todo_store
        self.worker.codex_monitor = self.codex_monitor
        self.worker.load_samples = self.load_samples
        if (self.battery_samples is not None and payload is None and offline_request is None
                and self.worker.settings.content == "status" and self.worker.settings.dashboard_style == "timetable"):
            self.battery_samples.sample_if_due()
            self.worker.battery_samples = self.battery_samples
        self.worker.offline_request = offline_request
        if send and offline_request is None:
            self.worker.follow_home = (self.automatic and self.worker.settings.content == "status"
                                       and self.worker.settings.dashboard_style == "timetable")
            if self.worker.follow_home:
                self.link_port = self.connected_port
            if minute_queue:
                self.worker.minute_queue = minute_queue
                self.worker.minute_slot = minute_queue.slot
            else:
                self.minute_queue = None
        self.worker.log.connect(self.log_message)
        self.worker.phase.connect(self.activity.setText)
        self.worker.prepared.connect(self.show_preview)
        self.worker.result.connect(self.handle_result)
        self.worker.offline_result.connect(self.handle_offline_result)
        self.worker.finished.connect(self.worker_finished)
        self.last_result = "working"
        self.worker.start()
        self.refresh_controls()

    def handle_offline_result(self, result):
        op = self.worker.offline_request["operation"]
        if op in ("link", "unlink"):
            self.last_result = "idle"
            if result["status"] in ("ok", "unsupported"):
                if op == "unlink" or result.get("link_mode") != "follow":
                    self.link_port = None
                if op == "link" and result.get("page_from"):
                    # A frame drawn offline invalidates the computer's partial-refresh baseline.
                    self.minute_queue = None
                    if result["retry_after_s"] > self.refresh_state.remaining():
                        try:
                            self.refresh_state.hold(result["retry_after_s"])
                        except OSError as error:
                            self.log_message(notice(code_for(error, "STORE-005"), error))
            elif result["status"] != "cancelled":
                message = result.get("message", "设备连接暂时不可用。")
                if message != self.last_error:
                    self.log_message(message)
                    self.last_error = message
                self.next_link = time.monotonic() + 10
            return
        if op == "start" and result["status"] in ("ok", "unconfirmed"):
            self.automatic = self.resume_automatic = False
            self.minute_queue = None
            self.link_port = None
        self.last_result = "idle" if result["status"] == "ok" else "waiting"
        message = result["message"]
        if result["status"] == "ok" and op == "status":
            if result["day_start"]:
                zone = timezone(timedelta(hours=8))
                date_text = datetime.fromtimestamp(result["day_start"], zone).strftime("%m 月 %d 日")
                if result.get("term_end"):
                    last = datetime.fromtimestamp(result["term_end"]-1, zone).strftime("%m 月 %d 日")
                    date_text += f" 至 {last}，共 {result['course_count']} 次课"
                message += f" 已存课表 {date_text}。"
                if result["page_from"]:
                    since = datetime.fromtimestamp(result["page_from"], zone).strftime("%H:%M")
                    message += f" 屏幕显示 {since} 起的页面。"
                if result["retry_after_s"]:
                    message += f" 距可刷新还有 {result['retry_after_s']} 秒。"
            else:
                message += " 还没有课表。"
        result["message"] = message
        self.offline_status.setText(message)
        self.log_message(message)
        reply, self.offline_reply = self.offline_reply, None
        if reply is not None:
            reply(result)

    def show_preview(self, payload, status):
        self.preview_payload = payload
        self.screen.set_frame(payload)
        self.preview_tag.setText("本地预览")
        self.preview_caption.setText(f"648 × 480  ·  1-bit 黑白  ·  {datetime.now().strftime('%H:%M:%S')} 生成，尚未发送")
        if status:
            self.design_screen.set_frame(payload)
            for key in ("cpu", "gpu", "ram"):
                value = status[key]
                self.stat_values[key][0].setText("—" if value is None else f"{value:.0f}%")
            self.stat_values["cpu"][1].setText(f"{status['threads']} 个逻辑处理器")
            self.stat_values["ram"][1].setText(f"{status['ram_used']:.1f} / {status['ram_total']:.1f} GB")
            temperature = status["gpu_temperature"]
            self.stat_values["gpu"][1].setText("暂不可读" if temperature is None else f"温度 {temperature:.0f} °C")
        else:
            for value, detail in self.stat_values.values():
                value.setText("—")
                detail.setText("当前显示自定义图片")

    def handle_result(self, kind, message, elapsed):
        self.last_result = kind
        if self.worker.lost_base and self.worker.minute_queue is self.minute_queue:
            self.minute_queue = None
        if self.removal == "ejecting" and kind == "unconfirmed":
            self.finish_eject(tagged(RuntimeError(message), self.worker.issue_code or "FRAME-001"))
        if self.preview_reply is not None:
            reply, self.preview_reply = self.preview_reply, None
            if kind == "preview":
                reply(self.preview_result(self.worker.payload))
            else:
                reply({"status": "not_sent", "message": message, "code": self.worker.issue_code or "CTL-008"})
        if kind == "confirmed":
            if self.worker.follow_home and self.automatic:
                self.next_link = time.monotonic() + 60
            self.update_count += 1
            self.preview_tag.setText("设备已确认")
            self.preview_caption.setText(f"648 × 480  ·  设备已确认显示  ·  耗时 {elapsed:.2f} 秒")
            self.last_error = ""
            if self.worker.settings.content == "image":
                try:
                    self.remember_uploaded_image(self.worker.payload)
                except OSError as error:
                    self.worker.issue_code = "STORE-007"
                    message += " · " + notice(self.worker.issue_code, error)
                if self.image_payload == self.worker.payload:
                    self.image_status.setText("设备已确认本图 · 648 × 480 · 黑白 · 屏幕保留此画面")
                else:
                    self.image_status.setText("设备已确认此前上传的图片；当前编辑预览尚未上传。")
            elif not self.pending_kind:
                self.image_status.setText("电脑状态页已恢复；图片预览保留，可随时重新上传。")
        elif kind == "waiting":
            self.retry_at = time.monotonic() + self.worker.retry_delay
        elif kind == "error":
            self.automatic = False
        if self.worker.issue_code:
            self.last_issue = {**describe(self.worker.issue_code), "message": message, "result": kind}
        elif kind == "confirmed":
            self.last_issue = None
        if self.push_reply is not None:
            reply, self.push_reply = self.push_reply, None
            reply(worker_reply(kind, message, elapsed, self.worker.payload, self.worker.issue_code,
                               self.refresh_state.remaining()))
        if message != self.last_error:
            self.log_message(message)
        if kind in ("waiting", "error", "unconfirmed"):
            self.last_error = message
            if self.worker.settings.content == "image":
                self.image_status.setText("上传未完成确认；可在等待间隔结束后重新点击上传。")
        self.notice.setText(message)

    @staticmethod
    def preview_result(frame):
        if frame is None:
            return {"status": "not_sent", "code": "INPUT-002", "message": "No image is loaded in the editor."}
        return {"status": "preview", "frame": base64.b64encode(frame).decode("ascii"),
                "crc32": f"{zlib.crc32(frame):08X}"}

    def worker_finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.stopping = False
        if not self.automatic and not self.pending_kind:
            self.release_transport()
        if self.quitting:
            self.finish_quit()
        else:
            self.tick()

    def tick(self):
        if self.system_pauses:
            self.refresh_controls()
            return
        if self.external_stop_pending:
            self.check_external_stop()
        self.start_eject_when_idle()
        if self.transport_lock is not None and backend.STOP_FILE.exists() and (self.automatic or self.pending_kind):
            self.stop_updates()
            return
        remaining = self.refresh_state.remaining()
        wall = time.time()
        minute = (self.automatic and self.settings.refresh == "minute" and self.settings.content == "status"
                  and self.settings.dashboard_style == "timetable" and not self.removal and not self.quitting)
        if not minute:
            self.minute_queue = None
        elif self.minute_queue is None:
            self.minute_queue = MinuteQueue(wall)
        queue = self.minute_queue
        due = queue.due(wall) if queue and self.worker is None else False
        if (self.battery_samples is not None and self.automatic and not self.quitting and not self.removal
                and self.settings.content == "status" and self.settings.dashboard_style == "timetable"):
            self.battery_samples.sample_if_due()
        source_ready = (self.settings.content != "status" or self.codex_monitor is None
                        or self.codex_monitor.ready.is_set())
        if (self.load_samples and self.automatic and (minute or (remaining and self.worker is None)) and not self.quitting
                and self.settings.dashboard_style == "timetable" and self.settings.show_metrics):
            self.load_samples.sample_if_due(minute=minute)
        if self.worker is None and not self.removal and not self.quitting and source_ready:
            if queue and due and (queue.frame is not None or not remaining) and time.monotonic() >= self.retry_at:
                self.pending_kind, self.pending_payload = "", None
                self.launch_worker(True, minute_queue=queue)
            elif not queue and not remaining and self.pending_kind:
                payload = self.pending_payload
                self.pending_kind, self.pending_payload = "", None
                self.launch_worker(True, payload)
            elif not queue and not remaining and self.automatic and time.monotonic() >= self.retry_at:
                self.launch_worker(True)
        if (self.worker is None and self.connected_port and not self.removal and not self.quitting
                and not self.external_stop_pending and time.monotonic() >= self.next_link):
            follow = self.automatic and self.settings.content == "status" and self.settings.dashboard_style == "timetable"
            if (follow or self.link_port == self.connected_port) and self.acquire_transport():
                self.next_link = time.monotonic() + 60
                self.link_port = self.connected_port
                self.launch_worker(True, settings_override=replace(self.settings, port=self.connected_port),
                                   offline_request={"operation": "link" if follow else "unlink"})
        if self.worker is None:
            if self.pending_kind:
                target = "自定义图片" if self.pending_kind == "image" else "电脑状态页"
                self.activity.setText(f"等待上传{target}")
            elif self.automatic:
                self.activity.setText("等待重试" if self.last_result == "waiting" and not remaining else "等待下次更新")
            else:
                self.activity.setText({"error": "发生错误 · 已暂停", "unconfirmed": "结果未确认 · 已暂停",
                                       "waiting": "本次未刷新 · 已暂停"}.get(self.last_result, "更新已暂停"))
        if queue and (queue.frame is not None or not remaining):
            self.countdown.setText(f"下一整分钟还有 {60 - int(wall) % 60} 秒 · 已局刷 {queue.partials}/5 次")
        else:
            self.countdown.setText(f"下次可刷新：{remaining} 秒后" if remaining else "等待间隔已结束，可刷新")
        stamp = self.refresh_state.last_confirmed
        self.confirmed_label.setText(f"{stamp}\n耗时 {self.refresh_state.last_elapsed:.2f} 秒 · 本次已更新 {self.update_count} 次" if stamp else "尚无控制台刷新记录")
        self.refresh_controls()
        if not hasattr(self, "next_port_check") or time.monotonic() >= self.next_port_check:
            self.next_port_check = time.monotonic() + 5
            self.check_connection()

    def refresh_controls(self):
        active = self.worker is not None
        self.follow_button.setEnabled(self.codex_monitor is not None and not self.automatic and
                                      not self.quitting and not self.system_pauses and not self.external_stop_pending)
        image_mode = self.settings.content == "image"
        self.auto_button.setText("图片模式 · 单次上传" if image_mode else
                                 ("暂停自动更新" if self.automatic else "开始自动更新"))
        self.tray_toggle.setText(self.auto_button.text())
        self.auto_button.setEnabled(not image_mode and not self.quitting and not self.external_stop_pending
                                    and (self.automatic or not active))
        self.tray_toggle.setEnabled(self.auto_button.isEnabled())
        self.send_button.setEnabled(not active and not self.automatic and not self.pending_kind and not self.refresh_state.remaining()
                                    and not self.quitting and not self.external_stop_pending)
        self.preview_button.setEnabled(not active and not self.quitting)
        self.image_upload_button.setEnabled(self.image_payload is not None and (not active or self.link_worker()) and not self.quitting
                                            and not self.external_stop_pending and not self.pending_kind
                                            and not self.image_preview_timer.isActive())
        self.cancel_upload_button.setVisible(bool(self.pending_kind))
        for control in (self.return_button, self.image_return_button):
            control.setEnabled(image_mode and not self.quitting and not self.external_stop_pending)
        if self.pending_kind:
            target = "图片" if self.pending_kind == "image" else "电脑状态页"
            self.image_status.setText(f"此前确认的{target}已排队 · 等待当前任务及刷新间隔结束 · 还需 {self.refresh_state.remaining()} 秒")
        elif active and self.worker.send and self.last_result == "working" and self.worker.settings.content == "image":
            self.image_status.setText("正在上传已确认的预览 · 等待设备完成回执…")
        text = "自动更新运行中" if self.automatic else "自动更新已暂停"
        if image_mode:
            text = "图片模式 · 自动更新已暂停"
        if self.pending_kind:
            text = "等待上传图片" if self.pending_kind == "image" else "等待返回电脑状态页"
        if active and self.worker.send and not self.automatic:
            text = "正在完成当前传输"
        if self.stopping and active:
            text = "正在停止 · 等待当前任务结束"
            self.activity.setText(text)
        if self.system_pauses:
            text = "系统暂停 · 已停止调度"
            self.activity.setText(text)
            for control in (self.auto_button, self.tray_toggle, self.send_button, self.preview_button,
                            self.image_upload_button, self.return_button, self.image_return_button):
                control.setEnabled(False)
        if self.removal:
            text = {"ejecting": "正在准备拔出", "safe_to_unplug": "可以拔出",
                    "eject_unconfirmed": "传输已暂停 · 待确认"}[self.removal]
            if self.removal == "eject_unconfirmed" and self.connected_port is None:
                text = "设备未连接 · 传输已暂停"
            self.activity.setText(text)
            self.countdown.setText("恢复连接后可刷新")
            for control in (self.auto_button, self.follow_button, self.tray_toggle, self.send_button,
                            self.image_upload_button, self.return_button, self.image_return_button):
                control.setEnabled(False)
        self.eject_button.setVisible(self.removal != "safe_to_unplug")
        self.eject_button.setText("重新检查" if self.removal == "eject_unconfirmed" else "安全拔出")
        self.eject_button.setEnabled(not self.system_pauses and not self.quitting and self.removal != "ejecting")
        self.resume_button.setVisible(bool(self.removal))
        self.resume_button.setEnabled(not self.system_pauses and not self.quitting and self.removal != "ejecting")
        self.badge.setText(text)
        self.task_date.setText(QLocale(QLocale.Language.Chinese).toString(campus_now().date(), "M 月 d 日  dddd"))
        self.tray.setToolTip(f"墨水屏控制台 · {text}")

    def stop_external(self):
        if self.removal:
            self.notice.setText(notice("CTL-010"))
            return False
        if self.transport_lock is not None:
            self.stop_updates()
        else:
            try:
                with backend.acquire_watch_lock():
                    self.notice.setText("没有其他后台正在更新屏幕。")
            except BlockingIOError:
                try:
                    backend.STOP_FILE.touch()
                except OSError as error:
                    self.notice.setText(f"无法请求旧后台停止 · {notice(code_for(error, 'STORE-005'), error)}")
                    return False
                self.external_stop_pending = True
                self.notice.setText("已请求旧后台停止；等待当前传输结束后接管，并保留完整刷新间隔。")
                self.log_message("请求旧后台停止，等待串口任务锁释放。")
                self.refresh_controls()
            except OSError as error:
                self.notice.setText(notice(code_for(error, "STORE-005"), error))
                return False

    def check_external_stop(self):
        try:
            with backend.acquire_watch_lock():
                backend.STOP_FILE.unlink(missing_ok=True)
                self.refresh_state.hold(self.settings.interval)
        except BlockingIOError:
            return
        except OSError as error:
            self.notice.setText(f"旧后台交接失败 · {notice(code_for(error, 'CTL-004'), error)}")
            self.log_message(self.notice.text())
        else:
            self.notice.setText(f"旧后台已停止。等待 {self.settings.interval} 秒后可由控制台刷新。")
            self.log_message(self.notice.text())
        self.external_stop_pending = False

    def export_preview(self):
        if self.preview_payload is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出当前预览", "墨水屏画面.png", "PNG 图片 (*.png)")
        if path:
            try:
                backend.save_preview(self.preview_payload, Path(path))
                self.notice.setText(f"预览已导出：{path}")
            except OSError as error:
                QMessageBox.warning(self, "导出失败", notice(code_for(error, "STORE-005"), error))

    def open_data_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA_DIR)))

    def show_window(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if not self.quitting and self.settings.close_to_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
            event.ignore()
            if not self.tray_hint_shown:
                self.agenda.reminder_shown = False
                self.tray.showMessage("墨水屏控制台", "窗口已收起。右键托盘图标可暂停更新或退出程序。")
                self.tray_hint_shown = True
        elif self.worker is not None or self.eject_worker is not None:
            event.ignore()
            self.quit_app()
        else:
            self.quit_app()
            event.accept()

    def quit_app(self):
        if (not self.quitting and not self.automatic and not self.removal and not self.system_pauses
                and self.link_port == self.connected_port):
            self.quit_unlink_port = self.link_port
        self.quitting = True
        self.automatic = False
        self.pending_kind, self.pending_payload = "", None
        self.timer.stop()
        self.image_preview_timer.stop()
        if self.image_source is not None:
            self.save_image_editor()
        if self.worker is not None:
            if self.link_worker() and self.worker.offline_request["operation"] == "unlink":
                self.quit_unlink_port = None
            else:
                self.worker.requestInterruption()
            self.notice.setText("正在等待当前任务结束，随后退出程序…")
            self.refresh_controls()
        else:
            self.finish_quit()

    def finish_quit(self):
        self.start_eject_when_idle()
        if self.quit_finished or self.worker is not None or self.eject_worker is not None:
            return
        if self.quit_unlink_port:
            port, self.quit_unlink_port = self.quit_unlink_port, None
            if self.acquire_transport():
                self.launch_worker(True, settings_override=replace(self.settings, port=port),
                                   offline_request={"operation": "unlink"})
                return
        self.quit_finished = True
        self.release_transport()
        self.log_message("控制台已退出，后台更新已停止。")
        self.tray.hide()
        QApplication.instance().quit()


def main():
    parser = argparse.ArgumentParser(description="桌面终端")
    parser.add_argument("--page", choices=("todos", "agenda", "device", "image", "design", "settings", "logs"))
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--login", action="store_true")
    parser.add_argument("--data-dir", help="打开指定目录中的个人课表与待办")
    args = parser.parse_args()
    target = "compact" if args.compact else args.page or "todos"
    app = QApplication(sys.argv[:1])
    QLocale.setDefault(QLocale(QLocale.Language.Chinese, QLocale.Country.China))
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in ((QPalette.ColorRole.Window, "#f3f5f2"),
                        (QPalette.ColorRole.WindowText, "#263b36"),
                        (QPalette.ColorRole.Base, "#ffffff"),
                        (QPalette.ColorRole.Text, "#263b36"),
                        (QPalette.ColorRole.Button, "#ffffff"),
                        (QPalette.ColorRole.ButtonText, "#263b36"),
                        (QPalette.ColorRole.Highlight, "#2b634c"),
                        (QPalette.ColorRole.HighlightedText, "#ffffff")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    app.setStyleSheet(STYLE)
    if args.data_dir and database_path(args.data_dir).parent != TodoStore().path.parent:
        # A separately opened timetable directory has no ownership of the USB device.
        window = AgendaPane(database_path(args.data_dir), standalone=True)
        window.setWindowIcon(application_icon())
        tray = QSystemTrayIcon(window.windowIcon(), window)
        tray.setToolTip("桌面终端 · 日程提醒")
        def open_events():
            window.set_compact(False)
            window.open_reminder()
            window.showNormal()
            window.raise_()
            window.activateWindow()
        tray.messageClicked.connect(open_events)
        tray.show()
        window.start_reminders(tray)
        if target == "compact":
            window.set_compact(True)
        elif target == "todos":
            window.view("todos")
        window.show()
        return app.exec()
    app.setQuitOnLastWindowClosed(False)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    name = "EInkTerminal-" + hashlib.sha256(str(DATA_DIR.resolve()).lower().encode()).hexdigest()[:16]
    background = args.background
    instance_lock = QLockFile(str(DATA_DIR / "control-panel.lock"))
    if not instance_lock.tryLock(0):
        if background:
            return 0
        socket = QLocalSocket()
        socket.connectToServer(name)
        if socket.waitForConnected(1000):
            socket.write((target + "\n").encode("ascii"))
            socket.waitForBytesWritten(1000)
        else:
            QMessageBox.information(None, "桌面终端", "桌面终端已经启动，可从系统托盘打开。")
        return 0
    server = QLocalServer()
    QLocalServer.removeServer(name)
    server.listen(name)
    window = MainWindow(start_enabled=not background, initial_preview=not background)
    window.open_page(target)
    window.agenda.reminderFailed.connect(window.log_message)
    window.tray.messageClicked.connect(window.open_tray_message)
    window.agenda.start_reminders(window.tray)
    window.load_samples = LoadSamples(window)
    window.battery_samples = BatterySamples(window)
    monitor = CodexMonitor(window)
    window.codex_monitor = monitor
    monitor.changed.connect(window.show_codex)
    monitor.start()
    try:
        listen_for_pushes(window, DATA_DIR, window.push_from_cli)
        listen_for_status(window, DATA_DIR, window.cli_status)
        listen_for_controls(window, DATA_DIR, window.control_from_cli)
    except OSError as error:
        window.log_message(f"CLI 接口未全部启动 · {notice(code_for(error, 'CTL-004'), error)}")
    windows_events = WindowsEvents(window)
    app.installNativeEventFilter(windows_events)

    def activate_existing():
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()

            def read_page(peer=socket):
                if peer.canReadLine():
                    request = bytes(peer.readLine()).strip().decode("ascii", errors="replace")
                elif bytes(peer.peek(4)) == b"show":  # Previous releases sent four bytes.
                    request = "show"
                else:
                    return
                window.activate_page(request if request in (*window.nav_items, "compact") else "show")
                peer.disconnectFromServer()

            socket.readyRead.connect(read_page)
            socket.disconnected.connect(socket.deleteLater)
            read_page()

    server.newConnection.connect(activate_existing)
    if background or (args.login and window.settings.close_to_tray and QSystemTrayIcon.isSystemTrayAvailable()):
        window.hide()
    else:
        window.show()
    result = app.exec()
    window.load_samples.wait()
    window.battery_samples.wait()
    monitor.closed.set()
    monitor.wait()
    app.removeNativeEventFilter(windows_events)
    server.close()
    instance_lock.unlock()
    return result


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        import traceback
        detail = notice(code_for(error), error)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "startup-error.log").write_text(detail + "\n" + traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise RuntimeError(detail) from error
