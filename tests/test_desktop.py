"""A real Qt event loop talks to a real background Pipecat loop in this smoke test."""

from google.genai import live as sdk
from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtWidgets import QApplication

from butler import live, windows
from butler.__main__ import Desktop
from butler.metrics import CallMetrics
from butler.settings import Settings
from butler.ui import MainWindow
from tests.fake_live import FakePortAudio, FakeWebSocket


def pump_until(predicate):
    loop = QEventLoop()
    timer = QTimer()
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start(20)
    deadline = QTimer(singleShot=True)
    deadline.timeout.connect(loop.quit)
    deadline.start(8000)
    loop.exec()
    assert predicate()


def test_window_close_during_call_releases_devices_and_worker(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    audio, wire = FakePortAudio(), FakeWebSocket()
    monkeypatch.setattr(live.pyaudio, "PyAudio", lambda: audio)
    monkeypatch.setattr(sdk, "ws_connect", wire.connect)
    for key in ("GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Settings, "load", lambda: Settings("offline", voice_url="invalid"))
    monkeypatch.setattr(CallMetrics, "save", lambda self, failed: None)
    target = windows.Window(5, 1, "test.exe", "合成窗口")
    monkeypatch.setattr(windows, "list_windows", lambda: [target])
    monkeypatch.setattr(windows, "valid", lambda item: item == target)
    window = MainWindow()
    settings = QSettings(str(tmp_path / "pet.ini"), QSettings.Format.IniFormat)
    settings.setValue("builtin", True)
    desktop = Desktop(window, pet_settings=settings)
    window.show()
    try:
        pump_until(window.start.isEnabled)
        assert not audio.opened and not wire.setups
        assert desktop.companion.pet.isVisible()
        window.pet_enabled.click()
        assert not desktop.companion.pet.isVisible()
        window.pet_enabled.click()
        assert desktop.companion.pet.isVisible()
        window.start.click()
        pump_until(lambda: "已接通" in window.status.text())
        window.choose_window.click()
        dialog = window.window_dialog
        pump_until(lambda: dialog.windows.count() == 1)
        dialog.windows.setCurrentRow(0)
        dialog.confirm.click()
        pump_until(lambda: "合成窗口" in window.share_notice.accessibleName())
        window.mute.click()
        pump_until(lambda: "已静音" in window.status.text())
        assert "暂停" in window.share_notice.accessibleName()
        assert wire.sent.empty()
    finally:
        window.close()
        desktop.shutdown()
        app.processEvents()
    assert not desktop._thread.is_alive()
    assert not desktop.companion.pet.isVisible()
    assert wire.closed == 1 and len(wire.setups) == 1
    assert len(audio.opened) == 2 and all(s["closed"] for s in audio.opened)
