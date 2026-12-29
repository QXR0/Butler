"""Offline Qt interactions. No audio, account or VCClient is required."""

import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from butler.ui import MainWindow


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


@pytest.fixture
def ready(window):
    window.set_key_available(True)
    window.set_devices([(9, "USB"), (0, "内置")], [(5, "耳机")])
    return window


def test_key_and_devices_are_required_but_rvc_is_optional(window):
    refreshes = []
    window.refresh_requested.connect(lambda: refreshes.append(True))
    assert "待机" in window.status.text()
    assert not window.start.isEnabled()
    assert "Gemini 云端" in window.findChild(QLabel, "privacy").text()
    window.set_key_available(False)
    assert ".env" in window.notice.text()
    assert "GOOGLE_API_KEY" in window.notice.text()
    window.refresh.click()
    assert refreshes == [True]
    window.set_key_available(True)
    window.set_devices([], [(1, "耳机")])
    assert not window.start.isEnabled()
    assert "麦克风" in window.notice.text()
    window.set_devices([(2, "内置")], [(1, "耳机")], "设备已断开")
    assert not window.start.isEnabled()
    assert "设备已断开" in window.notice.text()
    window.set_devices([(2, "内置")], [(1, "耳机")])
    window.set_models([], "VCClient 未运行")
    assert not window.switch.isEnabled()
    assert not window.models.isEnabled()
    assert "未运行" in window.voice_notice.text()
    assert window.start.isEnabled()


def test_start_connect_mute_reconnect_and_end(ready):
    starts = []
    mutes = []
    endings = []
    ready.start_requested.connect(lambda mic, out: starts.append((mic, out)))
    ready.mute_requested.connect(mutes.append)
    ready.hangup_requested.connect(lambda: endings.append(True))
    ready.inputs.setCurrentIndex(1)
    ready.set_devices([(9, "USB"), (0, "内置")], [(5, "耳机")])
    ready.start.click()
    ready.start.click()
    assert starts == [(0, 5)]
    assert not ready.refresh.isEnabled() and not ready.inputs.isEnabled()
    assert "连接中" in ready.status.text()
    assert ready.hangup.isVisible() and ready.hangup.isEnabled()
    ready.set_call("connected")
    assert "已接通" in ready.status.text()
    ready.mute.click()
    ready.set_muted(True)
    assert "已静音" in ready.status.text()
    ready.set_call("reconnecting")
    assert "已静音" in ready.status.text()
    ready.mute.click()
    assert mutes == [True, False]
    ready.set_muted(False)
    assert "已静音" not in ready.status.text()
    ready.hangup.click()
    ready.hangup.click()
    assert endings == [True]
    assert "挂断" in ready.status.text()
    assert not ready.start.isEnabled()
    ready.set_call("idle")
    assert ready.start.isEnabled()
    ready.start.click()
    assert len(starts) == 2
    ready.set_call("error", "鉴权失败")
    assert ready.start.isEnabled() and ready.refresh.isEnabled()
    assert "鉴权失败" in ready.notice.text()


def test_only_confirmed_voice_is_shown_active(ready):
    requests = []
    ready.voice_requested.connect(requests.append)
    ready.set_models([])
    assert not ready.switch.isEnabled()
    ready.set_models([("a", "一"), ("b", "二")])
    ready.models.setCurrentIndex(1)
    assert not requests
    ready.switch.click()
    assert requests == ["b"]
    assert not ready.switch.isChecked()
    assert not ready.start.isEnabled()
    assert "变声已开启" not in ready.voice_notice.text()
    ready.set_voice("active", "b")
    assert ready.switch.isChecked() and ready.start.isEnabled()
    assert "变声已开启" in ready.voice_notice.text()
    QTest.keyClick(ready.models, Qt.Key.Key_Up)
    assert requests == ["b", "a"]
    assert not ready.start.isEnabled()
    ready.set_voice("active", "a")
    ready.switch.click()
    assert requests[-1] == ""
    ready.set_voice("original")
    assert ready.start.isEnabled() and not ready.switch.isChecked()


def test_voice_failure_never_blocks_call_controls(ready):
    requests = []
    ready.voice_requested.connect(requests.append)
    ready.set_models([("2", "音色")])
    ready.set_call("connected")
    ready.set_voice("active", "2")
    ready.set_voice("error", "2", "连接中断")
    assert "连接中断" in ready.voice_notice.text()
    assert ready.retry.isVisible() and ready.fallback.isVisible()
    assert ready.mute.isVisible() and ready.mute.isEnabled()
    assert ready.hangup.isVisible() and ready.hangup.isEnabled()
    ready.retry.click()
    assert requests == ["2"]
    ready.set_voice("error", "2")
    ready.fallback.click()
    assert requests == ["2", ""]
    ready.set_voice("original")
    assert not ready.retry.isVisible()
    assert not ready.fallback.isVisible()
    assert "已接通" in ready.status.text()


@pytest.mark.parametrize("state", ["idle", "connecting", "connected", "reconnecting"])
def test_close_requests_release_even_before_a_call(ready, state):
    requests = []
    ready.hangup_requested.connect(lambda: requests.append(True))
    ready.set_call(state)
    ready.close()
    assert requests == [True]
