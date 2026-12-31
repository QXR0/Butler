"""Qt-only companion controller. The call loop never waits for a visual frame."""

from PySide6.QtCore import QObject, QSettings, Qt, QTimer
from PySide6.QtWidgets import QMenu

from .animation import Animation
from .pet import PetWindow
from .settings import ROOT

LOCAL_MODEL = ROOT / "models" / "hitori-figure" / "model.json"
ILLUSTRATION = ROOT / "models" / "hitori-q" / "model.json"
FULL_MODEL = ROOT / "models" / "hitori" / "model.json"


class Companion(QObject):
    def __init__(self, window, settings: QSettings | None = None):
        super().__init__(window)
        self.window = window
        self.point = None
        self.animation = Animation()
        self.settings = settings if settings is not None else QSettings("Butler", "DesktopPet")
        self.pet = PetWindow(self.settings)
        self.pet.error.connect(self._error)
        self.pet.model_changed.connect(self._model_changed)
        self.pet.hide_requested.connect(lambda: window.pet_enabled.setChecked(False))
        self.timer = QTimer(self, interval=33)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.render)
        self.menu = QMenu(window)
        window.pet_menu.setMenu(self.menu)
        self._model_changed(self.pet.model_name)
        if (
            LOCAL_MODEL.is_file()
            and not self.settings.contains("model")
            and not self.settings.value("builtin", False, type=bool)
        ):
            self._local()
        self.mouth = self._toggle("实时口型", "mouth")
        self.expression = self._toggle("动态表情", "expression")
        self.motion = self._toggle("自然动作", "motion")
        self.motion.toggled.connect(self.pet.set_motion)
        self.pet.set_motion(self.motion.isChecked())
        self.gaze = self._toggle("跟随指引视线", "gaze")
        self.menu.addSeparator()
        self._flag(
            "鼠标穿透", self.pet.passthrough, self.pet.set_passthrough, self.pet.passthrough_changed
        )
        self._flag("窗口置顶", self.pet.topmost, self.pet.set_topmost, self.pet.topmost_changed)
        self.menu.addAction("恢复位置", self.pet.reset_position)
        self.menu.addSeparator()
        self.menu.addAction("载入角色包…", self.pet.choose_model)
        if LOCAL_MODEL.is_file():
            self.menu.addAction("后藤一里 · Q 版手办", self._local)
        if ILLUSTRATION.is_file():
            self.menu.addAction("后藤一里 · Q 版插画", lambda: self._load(ILLUSTRATION))
        if FULL_MODEL.is_file():
            self.menu.addAction("后藤一里 · 全身版", lambda: self._load(FULL_MODEL))
        self.menu.addAction("小岚 · 内置角色", self.pet.reset_model)
        window.pet_enabled.toggled.connect(self._toggle_visibility)
        window.pet_enabled.setChecked(self.settings.value("visible", True, type=bool))
        window.hangup_requested.connect(self._end)

    def _end(self):
        self.point = None
        self.animation.event("call", "ending")

    def _local(self):
        self._load(LOCAL_MODEL)

    def _load(self, path):
        try:
            self.pet.load_model(path)
            if not self.settings.contains("scale"):
                self.pet.set_scale(1.1)
                self.pet.reset_position()
        except ValueError as exc:
            self._error(str(exc))

    def _model_changed(self, name):
        self.window.pet_menu.setText(name[:12])
        self.window.pet_menu.setAccessibleName("角色与动作设置 · " + name)
        self.window.pet_menu.setToolTip("调整口型、表情、视线与鼠标穿透，或载入本机角色包")

    def _error(self, message):
        self.window.pet_menu.setToolTip(message)
        self.window.statusBar().showMessage(message, 8000)

    def _toggle(self, title, key):
        action = self.menu.addAction(title)
        action.setCheckable(True)
        action.setChecked(self.settings.value(key, True, type=bool))
        action.toggled.connect(lambda value: self.settings.setValue(key, value))
        return action

    def _flag(self, title, value, setter, changed):
        action = self.menu.addAction(title)
        action.setCheckable(True)
        action.setChecked(value)
        action.toggled.connect(setter)
        changed.connect(action.setChecked)

    def _toggle_visibility(self, visible):
        self.settings.setValue("visible", visible)
        self.pet.setVisible(visible)
        if visible:
            self.render()
            self.timer.start()
        else:
            self.timer.stop()

    def render(self):
        try:
            interval = 33 if self.window._call == "connected" else 67
            if self.timer.interval() != interval:
                self.timer.setInterval(interval)
            mode, mouth, expression = self.animation.pose(
                self.window._call == "connected", self.window._muted
            )
            self.pet.set_pose(
                mode,
                mouth if self.mouth.isChecked() else 0,
                expression if self.expression.isChecked() else "neutral",
                self.point,
                gaze=self.gaze.isChecked(),
            )
        except Exception:
            self.window.pet_enabled.setChecked(False)
            self._error("桌宠已暂停，仍可继续通话。请检查角色包。")

    def avoid(self, rect):
        if self.pet.isVisible():
            left, top, right, bottom = rect
            self.pet.avoid_target(((left + right) // 2, (top + bottom) // 2))

    def shutdown(self):
        self.timer.stop()
        self.pet.close()
        self.settings.sync()
