"""Desktop controls. All I/O is owned by the controller, outside the Qt thread."""

from html import escape
from time import monotonic

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .ui_art import Picker, Ribbon, Switch, icon

_STYLE = """
QWidget { color: #172e2a; font: 14px "Microsoft YaHei UI"; }
QWidget#body, QDialog { background-color: #f2f6f5; }
QLabel { background: transparent; }
QCheckBox { spacing: 7px; font-size: 13px; }
QCheckBox::indicator { width: 16px; height: 16px; }
QLabel#brand { font: bold 24px "Segoe UI"; }
QLabel#muted { color: #596e6b; font-size: 13px; }
QLabel#title { color: white; font: 600 32px "Segoe UI"; }
QLabel#section { font-size: 17px; font-weight: bold; }
QLabel#status { color: #a6f2d5; font-weight: bold; }
QLabel#notice { color: #c5dedb; font-size: 13px; }
QLabel#privacy { color: #b1cfcb; font-size: 12px; }
QFrame#settings { background: white; border: 1px solid #dbe4e2; border-radius: 20px; }
QFrame#hero {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
      stop:0 #103e3d, stop:0.54 #0b3035, stop:1 #09272d);
    border-radius: 20px;
}
QFrame#line { background: #e2e9e7; }
QPushButton {
    border: 1px solid #cad7d5; border-radius: 9px; padding: 7px 13px;
    background: white; font-size: 13px; color: #234b45;
}
QPushButton:hover { background: #e6f2ed; }
QPushButton:pressed { background: #cee5dd; }
QPushButton:disabled { background: #f3f6f5; color: #83938e; }
QPushButton:focus { border: 2px solid #0a7968; }
QPushButton#stop_share { color: #a6373d; border-color: #e9babe; }
QPushButton#stop_share:hover { background: #ffefef; }
QPushButton#confirm:enabled { background: #087268; border-color: #087268; color: white; }
QPushButton#confirm:hover { background: #085e55; }
QListWidget {
    border: 1px solid #cad7d5; border-radius: 10px; padding: 4px; background: white;
}
QListWidget::item { border-radius: 6px; padding: 8px; }
QListWidget::item:hover { background: #e6f2ed; }
QListWidget::item:selected { color: #104039; background: #bbefd9; }
QPushButton#call, QPushButton#hangup, QPushButton#mute {
    padding: 10px 12px; font-size: 16px; font-weight: bold; color: white;
    border: 1px solid transparent; border-radius: 14px;
}
QPushButton#call { background: #89ecc4; color: #0b3531; }
QPushButton#call:hover { background: #aaf8d9; }
QPushButton#call:pressed { background: #68dfb3; }
QPushButton#hangup { background: #d64249; }
QPushButton#hangup:hover { background: #bd303c; }
QPushButton#mute { background: #275054; }
QPushButton#mute:hover { background: #346267; }
QPushButton#call:disabled, QPushButton#hangup:disabled { background: #365859; color: #afc7c4; }
QPushButton#call:focus, QPushButton#hangup:focus, QPushButton#mute:focus {
    border: 2px solid white;
}
QComboBox QAbstractItemView {
    color: #162f2b; background: white; selection-background-color: #dbf7ec;
    selection-color: #104039; padding: 3px; border: 1px solid #b7ccca;
}
QComboBox QAbstractItemView::item { min-height: 30px; padding: 0 8px; }
"""

_CALL_STATES = {
    "idle": "待机",
    "connecting": "连接中…",
    "connected": "已接通",
    "reconnecting": "重新连接中…",
    "ending": "正在挂断…",
    "error": "通话失败",
}


def _label(text="", role="", centered=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    if centered:
        widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return widget


def _button(title, role, symbol=None, color="#214b46"):
    button = QPushButton(title)
    button.setObjectName(role)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if symbol:
        button.setIcon(icon(symbol, color))
        button.setIconSize(QSize(18, 18))
    return button


def _window_label(title):
    # Titles come from other applications. Keep each choice on a single line.
    return " ".join(title.split())


class _ShareNotice(QLabel):
    """Keep long window titles out of the main layout's size calculation."""

    def __init__(self):
        super().__init__()
        self.setObjectName("muted")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def display(self, text):
        self.setAccessibleName(text)
        self.setToolTip(f"<qt>{escape(text)}</qt>")
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        self.setText(
            self.fontMetrics().elidedText(
                self.accessibleName(), Qt.TextElideMode.ElideMiddle, self.width()
            )
        )


class _WindowDialog(QDialog):
    """Non-modal so mute, stop sharing and hangup remain accessible."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("共享窗口 · Butler")
        self.setMinimumSize(390, 320)
        self.resize(450, 360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 20)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(_label("选择一个窗口", "section"))
        header.addStretch()
        self.refresh = _button("刷新列表", "windows", "refresh")
        header.addWidget(self.refresh)
        layout.addLayout(header)
        disclosure = _label(
            "本次通话中，Butler 会按需将所选窗口的选中文字、控件信息、页面文本及截图"
            "发送至 Gemini 云端。切换标签页后仍会共享。请避开敏感信息，已发送的内容无法撤回。",
            "disclosure",
        )
        disclosure.setWordWrap(True)
        layout.addWidget(disclosure)
        self.windows = QListWidget()
        self.windows.setAccessibleName("可共享窗口")
        self.windows.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.windows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.windows, 1)
        actions = QHBoxLayout()
        self.hint = _label("", "muted")
        self.hint.setWordWrap(True)
        actions.addWidget(self.hint, 1)
        self.cancel = _button("取消", "cancel")
        self.confirm = _button("开始共享", "confirm")
        actions.addWidget(self.cancel)
        actions.addWidget(self.confirm)
        layout.addLayout(actions)
        for button in (self.refresh, self.cancel, self.confirm):
            button.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        self.finished.connect(self.windows.clear)
        self.windows.itemSelectionChanged.connect(
            lambda: self.confirm.setEnabled(bool(self.windows.selectedItems()))
        )

    def load(self, changing):
        self.windows.clear()
        self.confirm.setEnabled(False)
        self.confirm.setText("确认更换" if changing else "开始共享")
        self.refresh.setEnabled(False)
        self.hint.setText("正在查找可共享窗口…")
        if not self.isVisible():
            # Keep the microphone and hangup controls reachable even on compact displays.
            parent = self.parentWidget()
            self.move(parent.mapToGlobal(QPoint(parent.width() - self.width() - 12, 64)))
            self.show()

    def populate(self, windows, message, changing):
        self.refresh.setEnabled(True)
        self.windows.clear()
        for token, title in windows:
            label = _window_label(title)
            item = QListWidgetItem(label, self.windows)
            item.setData(Qt.ItemDataRole.UserRole, token)
            item.setToolTip(f"<qt>{escape(label)}</qt>")
        hint = "确认前仍在共享原窗口。" if changing else "仅供查看，静音时暂停。"
        self.hint.setText(message or (hint if windows else "未找到可共享窗口，请刷新列表。"))


class MainWindow(QMainWindow):
    refresh_requested = Signal()
    start_requested = Signal(int, int)
    mute_requested = Signal(bool)
    hangup_requested = Signal()
    voice_requested = Signal(str)
    windows_requested = Signal()
    dismiss_picker_requested = Signal()
    share_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Butler · 语音通话")
        self.setWindowIcon(icon("brand", "#91f5c2", 32))
        desktop = self.screen().availableGeometry()
        self.resize(min(944, desktop.width() - 24), min(650, desktop.height() - 48))
        self._call = "idle"
        self._voice = "original"
        self._voice_id = ""
        self._voice_message = self._call_message = ""
        self._has_key = None
        self._device_error = "正在查找音频设备…"
        self._models_error = "正在查找本地音色…"
        self._muted = False
        self._shared = self._share_message = ""
        self._share_pending: str | None = None
        self._connected_at = None
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._update_status)

        body = QWidget()
        body.setObjectName("body")
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(24, 18, 24, 24)
        layout.setSpacing(18)
        header = QHBoxLayout()
        header.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(34, 34))
        header.addWidget(mark)
        header.addWidget(_label("Butler", "brand"))
        header.addSpacing(4)
        header.addWidget(_label("语音通话", "muted"))
        self.share_notice = _ShareNotice()
        header.addWidget(self.share_notice, 1)
        self.choose_window = _button("共享窗口", "share", "window")
        self.choose_window.clicked.connect(self._request_windows)
        self.stop_share = _button("停止共享", "stop_share")
        self.stop_share.clicked.connect(lambda: self._request_share(""))
        header.addWidget(self.choose_window)
        header.addWidget(self.stop_share)
        self.refresh = _button("刷新", "refresh", "refresh")
        self.refresh.setToolTip("重新加载 .env、音频设备和本地音色")
        self.refresh.clicked.connect(self.refresh_requested)
        header.addWidget(self.refresh)
        layout.addLayout(header)

        panels = QHBoxLayout()
        panels.setSpacing(18)
        panels.addWidget(self._call_panel(), 54)
        panels.addWidget(self._settings(), 46)
        layout.addLayout(panels, 1)
        self.options = QHBoxLayout()
        self.options.setSpacing(14)
        self.guides = QCheckBox("视觉指引")
        self.guides.setChecked(True)
        self.guides.setToolTip("仅在已共享的窗口上标注，不代你操作。按 Esc 撤下标注。")
        self.clear_guide = _button("清除标注", "clear_guide")
        self.clear_guide.setToolTip("撤下本次标注（Esc）")
        self.clear_guide.setEnabled(False)
        self.options.addWidget(self.guides)
        self.options.addWidget(self.clear_guide)
        self.options.addStretch()
        self.pet_enabled = QCheckBox("显示桌宠")
        self.pet_menu = _button("角色设置", "pet_menu")
        self.pet_menu.setStyleSheet("QPushButton {padding-right: 24px;}")
        self.options.addWidget(self.pet_enabled)
        self.options.addWidget(self.pet_menu)
        layout.addLayout(self.options)
        self.window_dialog = _WindowDialog(self)
        self.window_dialog.rejected.connect(self.dismiss_picker_requested)
        self.window_dialog.refresh.clicked.connect(self._request_windows)
        self.window_dialog.confirm.clicked.connect(self._confirm_share)
        self.setStyleSheet(_STYLE)
        self._render()

    def _call_panel(self):
        panel = QFrame()
        panel.setObjectName("hero")
        panel.setMinimumWidth(364)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 20, 0, 24)
        layout.setSpacing(10)
        layout.addStretch(1)
        self.status = _label("", "status", True)
        layout.addWidget(self.status)
        layout.addWidget(_label("Gemini Live", "title", True))
        self.notice = _label("", "notice", True)
        self.notice.setWordWrap(True)
        self.notice.setContentsMargins(20, 0, 20, 0)
        layout.addWidget(self.notice)
        layout.addWidget(Ribbon(), 5)

        actions = QHBoxLayout()
        actions.setContentsMargins(26, 0, 26, 0)
        actions.setSpacing(12)
        self.start = _button("开始通话", "call", "call", "#0b3531")
        self.start.clicked.connect(self._start)
        self.mute = _button("静音", "mute", "microphone", "white")
        self.mute.clicked.connect(lambda: self.mute_requested.emit(not self._muted))
        self.hangup = _button("挂断", "hangup", "hangup", "white")
        self.hangup.clicked.connect(self._hangup)
        for action in (self.start, self.mute, self.hangup):
            action.setFixedHeight(52)
            actions.addWidget(action)
        layout.addLayout(actions)
        layout.addSpacing(1)
        privacy = QHBoxLayout()
        privacy.setSpacing(6)
        privacy.addStretch()
        shield = QLabel()
        shield.setPixmap(icon("shield", "#b1cfcb").pixmap(15, 15))
        privacy.addWidget(shield)
        disclosure = _label("语音会发送至 Gemini 云端，本机不保存录音", "privacy")
        privacy.addWidget(disclosure)
        privacy.addStretch()
        layout.addLayout(privacy)
        return panel

    def _settings(self):
        panel = QFrame()
        panel.setObjectName("settings")
        panel.setMinimumWidth(312)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(9)
        layout.addWidget(_label("音频设备", "section"))
        layout.addStretch(1)
        self.inputs = Picker("microphone", "麦克风")
        self.outputs = Picker("headphones", "播放设备")
        for picker in (self.inputs, self.outputs):
            layout.addWidget(_label(picker.accessibleName(), "muted"))
            layout.addWidget(picker)
            layout.addStretch(2)
        rule = QFrame()
        rule.setObjectName("line")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        layout.addStretch(2)
        row = QHBoxLayout()
        row.addWidget(_label("本地变声", "section"))
        self.switch = Switch()
        self.switch.clicked.connect(self._toggle_voice)
        row.addWidget(self.switch)
        layout.addLayout(row)
        layout.addStretch(1)
        self.models = Picker("voice", "RVC v2 音色")
        self.models.activated.connect(self._choose_model)
        layout.addWidget(self.models)
        self.voice_notice = _label("", "muted")
        self.voice_notice.setWordWrap(True)
        self.voice_notice.setMinimumHeight(38)
        layout.addWidget(self.voice_notice)

        recovery = QHBoxLayout()
        self.retry = _button("重试", "retry")
        self.retry.clicked.connect(lambda: self._request_voice(self._voice_id))
        self.fallback = _button("切回原声", "fallback")
        self.fallback.clicked.connect(lambda: self._request_voice(""))
        recovery.addWidget(self.retry)
        recovery.addWidget(self.fallback)
        layout.addLayout(recovery)
        return panel

    def set_devices(self, inputs, outputs, error=""):
        self.inputs.fill(inputs, "未找到麦克风")
        self.outputs.fill(outputs, "未找到播放设备")
        self._device_error = error
        self._render()

    def set_key_available(self, available):
        self._has_key = available
        self._render()

    def set_models(self, models, error=""):
        self.models.fill(models, "无可用 RVC v2 音色")
        if self._voice_id and self.models.findData(self._voice_id) < 0:
            self.models.setCurrentIndex(-1)
            self.models.setPlaceholderText("当前音色未列出")
        self._models_error = error
        self._render()

    def set_call(self, state, message=""):
        self._call = state
        self._call_message = message
        if state != "connected":
            self._shared = self._share_message = ""
            self._share_pending = None
        if state in ("idle", "error"):
            self._timer.stop()
            self._connected_at = None
            self._muted = False
        elif state == "connected" and self._connected_at is None:
            self._connected_at = monotonic()
            self._timer.start()
        self._render()

    def set_voice(self, state, model_id="", message=""):
        self._voice = state
        self._voice_message = message
        self._voice_id = "" if state == "original" else model_id or self._voice_id
        if state == "original" and self.models.count() and self.models.currentIndex() < 0:
            self.models.setCurrentIndex(0)
        if self._voice_id:
            index = self.models.findData(self._voice_id)
            if index >= 0:
                self.models.setCurrentIndex(index)
        self._render()

    def set_muted(self, muted):
        self._muted = muted
        self._share_message = ""
        self._render()

    def _request_windows(self):
        dialog = self.window_dialog
        if not self.choose_window.isEnabled() or (
            dialog.isVisible() and not dialog.refresh.isEnabled()
        ):
            return
        dialog.load(bool(self._shared))
        self.windows_requested.emit()

    def set_windows(self, windows: list[tuple[str, str]], message: str = ""):
        dialog = self.window_dialog
        if dialog.isVisible() and not dialog.refresh.isEnabled():
            dialog.populate(windows, message, bool(self._shared))

    def _confirm_share(self):
        items = self.window_dialog.windows.selectedItems()
        if self.choose_window.isEnabled() and items:
            token = items[0].data(Qt.ItemDataRole.UserRole)
            self.window_dialog.accept()
            self._request_share(token)

    def _request_share(self, token):
        self._share_pending = token
        self._render_share()
        self.share_requested.emit(token)

    def set_reading(self, state):
        if not self._shared or self._share_pending is not None or self._muted:
            return
        self._share_message = {
            "reading": "读取中…",
            "capturing": "截图中…",
            "zooming": "局部截图中…",
            "locating": "定位中…",
            "sent": "已发送截图",
            "done": "读取完成",
            "failed": "未能读取或定位",
            "cancelled": "已取消",
        }.get(state, "")
        self._render_share()

    def set_shared(self, label: str, message: str = ""):
        if self._call != "connected" or (self._share_pending == "" and label and not message):
            return
        if self._shared and not label and self.window_dialog.isVisible():
            self.window_dialog.reject()
        if self._shared and not label and not message:
            message = "已停止共享"
        self._shared, self._share_message = _window_label(label), message
        self._share_pending = None
        self._render_share()

    def _start(self):
        self.set_call("connecting")
        self.start_requested.emit(self.inputs.currentData(), self.outputs.currentData())

    def _hangup(self):
        self.set_call("ending")
        self.hangup_requested.emit()

    def _toggle_voice(self, checked):
        self._request_voice(self.models.currentData() if checked else "")

    def _choose_model(self):
        if self._voice == "active" and self.models.currentData() != self._voice_id:
            self._request_voice(self.models.currentData())

    def _request_voice(self, model_id):
        self.set_voice("connecting", model_id)
        self.voice_requested.emit(model_id)

    def _update_status(self):
        parts = [_CALL_STATES[self._call]]
        if self._connected_at is not None:
            seconds = int(monotonic() - self._connected_at)
            parts.append(f"{seconds // 60:02}:{seconds % 60:02}")
        if self._muted:
            parts.append("已静音")
        self.status.setText("  ·  ".join(parts))

    def _render(self):
        idle = self._call in ("idle", "error")
        issue = self._device_error
        if not issue and (not self.inputs.count() or not self.outputs.count()):
            issue = "请连接麦克风和耳机，然后点击「刷新」。"
        if self._has_key is False:
            issue = "请在 .env 中配置 GOOGLE_API_KEY，然后点击「刷新」。"
        message = (issue if idle else "") or self._call_message
        if not message:
            if idle:
                message = "建议佩戴耳机，避免回声。"
            elif self._call == "connected":
                message = "已暂停发送麦克风声音。" if self._muted else "可以直接说话，随时插话。"
        self.notice.setText(message)
        self.notice.setStyleSheet(
            "color: #ffdc99;" if idle and (issue or self._call_message) else ""
        )
        self._update_status()
        self.inputs.setEnabled(idle and bool(self.inputs.count()))
        self.outputs.setEnabled(idle and bool(self.outputs.count()))
        self.refresh.setEnabled(idle and self._voice != "connecting")
        ready = self._voice in ("original", "active")
        self.start.setVisible(idle)
        self.start.setEnabled(bool(idle and self._has_key and not issue and ready))
        self.hangup.setVisible(not idle)
        self.hangup.setEnabled(not idle and self._call != "ending")
        self.mute.setVisible(self._call in ("connected", "reconnecting"))
        self.mute.setText("取消静音" if self._muted else "静音")
        self.mute.setIcon(icon("muted" if self._muted else "microphone", "white"))
        self._render_voice()
        self._render_share()

    def _render_share(self):
        connected = self._call == "connected"
        pending = self._share_pending is not None
        self.choose_window.setEnabled(connected and not self._muted and not pending)
        self.choose_window.setText("更换窗口" if self._shared else "共享窗口")
        self.stop_share.setVisible(bool(self._shared) or pending)
        self.stop_share.setEnabled(bool(self._shared or pending) and self._share_pending != "")
        if not self.choose_window.isEnabled() and self.window_dialog.isVisible():
            self.window_dialog.reject()
        if pending:
            notice = "正在确认共享…" if self._share_pending else "正在停止共享…"
        elif self._shared:
            state = "共享已暂停" if self._muted else "正在共享"
            notice = f"{state} · {self._shared}"
            if self._share_message:
                notice += f" · {self._share_message}"
        else:
            notice = self._share_message or ("未共享窗口" if connected else "接通后可共享单个窗口")
        self.share_notice.setStyleSheet(
            "color: #087268; font-weight: bold;" if self._shared else ""
        )
        self.share_notice.display(notice)

    def _render_voice(self):
        ready = self._voice in ("original", "active")
        active = self._voice == "active"
        failed = self._voice == "error"
        can_switch = ready and self._call != "ending" and not self._models_error
        self.models.setEnabled(bool(can_switch and self.models.count()))
        self.switch.setChecked(active)
        self.switch.setEnabled(self._call != "ending" and (self.models.isEnabled() or active))
        self.retry.setVisible(failed)
        self.retry.setEnabled(bool(self._voice_id) and self._call != "ending")
        self.fallback.setVisible(failed)
        self.fallback.setEnabled(self._call != "ending")
        if failed:
            reason = self._voice_message or "本地变声连接已中断。"
        elif active:
            reason = "变声已开启，仅转换 Gemini 的回复。"
        elif self._voice == "connecting":
            reason = "正在切换回复音色…"
        else:
            reason = self._models_error or self._voice_message
            if not reason and not self.models.count():
                reason = "请在 VCClient 中导入 RVC v2 音色，然后点击「刷新」。"
            reason = reason or "当前使用 Gemini 原声。开启后，仅转换回复音色。"
        self.voice_notice.setText(reason)
        self.voice_notice.setStyleSheet("color: #a6373d;" if failed else "")

    def closeEvent(self, event):
        self._hangup()
        super().closeEvent(event)
