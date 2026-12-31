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


def test_window_access_requires_a_connected_call_selection_and_confirmation(ready):
    events = []
    ready.windows_requested.connect(lambda: events.append("list"))
    ready.share_requested.connect(events.append)
    dialog = ready.window_dialog
    ready.refresh.click()
    ready.choose_window.click()
    ready.start.click()
    ready.choose_window.click()
    ready.set_call("connected")
    assert not events and not ready.stop_share.isVisible()
    ready.choose_window.click()
    assert events == ["list"] and not dialog.confirm.isEnabled()
    disclosure = dialog.findChild(QLabel, "disclosure").text()
    for term in ("选中文字", "控件", "页面文本", "截图", "Gemini 云端", "无法撤回"):
        assert term in disclosure
    ready.set_windows([("token-a", "窗口一"), ("token-b", "窗口二")])
    assert not dialog.confirm.isEnabled()
    dialog.windows.setCurrentRow(1)
    assert dialog.confirm.isEnabled()
    dialog.cancel.click()
    assert dialog.windows.count() == 0
    assert events == ["list"] and ready.mute.isEnabled() and ready.hangup.isEnabled()

    ready.choose_window.click()
    ready.set_windows([], "未找到目标")
    assert "未找到" in dialog.hint.text() and not dialog.confirm.isEnabled()
    dialog.refresh.click()
    ready.set_windows([("new-a", "窗口一"), ("new-b", "窗口二")])
    dialog.windows.setCurrentRow(1)
    dialog.confirm.click()
    assert events == ["list", "list", "list", "new-b"]
    assert not dialog.isVisible() and dialog.windows.count() == 0
    assert "窗口二" not in ready.share_notice.text()
    ready.set_shared("窗口二")
    assert "窗口二" in ready.share_notice.text() and ready.stop_share.isVisible()


def test_switch_window_mute_and_stop_while_muted(ready):
    requests = []
    ready.share_requested.connect(requests.append)
    ready.set_call("connected")
    ready.set_shared("旧窗口")
    ready.choose_window.click()
    ready.set_windows([("next", "新窗口")])
    dialog = ready.window_dialog
    dialog.windows.setCurrentRow(0)
    assert "旧窗口" in ready.share_notice.text()
    dialog.confirm.click()
    assert requests == ["next"]
    ready.set_shared("新窗口")
    assert "新窗口" in ready.share_notice.text()
    ready.choose_window.click()
    ready.set_muted(True)
    ready.set_windows([("late", "迟到列表")])
    assert not dialog.isVisible() and not dialog.windows.count()
    assert not ready.choose_window.isEnabled() and "暂停" in ready.share_notice.text()
    ready.set_muted(False)
    assert "新窗口" in ready.share_notice.text() and requests == ["next"]
    ready.set_muted(True)
    ready.stop_share.click()
    assert requests == ["next", ""]
    ready.set_shared("")
    ready.set_muted(False)
    assert not ready.stop_share.isVisible() and "新窗口" not in ready.share_notice.text()


def test_stop_remains_available_while_waiting_for_the_grant(ready):
    requests = []
    ready.share_requested.connect(requests.append)
    ready.set_call("connected")
    ready.choose_window.click()
    ready.set_windows([("id", "目标窗口")])
    ready.window_dialog.windows.setCurrentRow(0)
    ready.window_dialog.confirm.click()
    ready.stop_share.click()
    ready.set_shared("目标窗口")
    assert requests == ["id", ""] and "目标窗口" not in ready.share_notice.text()
    ready.set_shared("")
    assert ready.choose_window.isEnabled() and not ready.stop_share.isVisible()


def test_target_loss_closes_change_dialog_and_keeps_call_controls(ready):
    ready.set_call("connected")
    ready.set_shared("已关闭的窗口")
    ready.choose_window.click()
    ready.set_shared("", "窗口不可用，请重新选择。")
    ready.set_windows([("late", "迟到列表")])
    assert "不可用" in ready.share_notice.text()
    assert not ready.window_dialog.isVisible() and not ready.window_dialog.windows.count()
    assert ready.choose_window.isEnabled() and ready.mute.isEnabled() and ready.hangup.isEnabled()


@pytest.mark.parametrize("state", ["reconnecting", "ending", "idle", "error"])
def test_call_transition_drops_picker_and_previous_grant(ready, state):
    ready.set_call("connected")
    ready.set_shared("旧窗口")
    ready.choose_window.click()
    ready.set_windows([("token", "新窗口")])
    dialog = ready.window_dialog
    dialog.windows.setCurrentRow(0)
    ready.set_call(state)
    ready.set_shared("旧窗口")
    ready.set_windows([("late", "迟到列表")])
    ready.set_call("connected")
    assert not dialog.isVisible() and not dialog.windows.count()
    assert not ready.stop_share.isVisible()
    assert "旧窗口" not in ready.share_notice.text()
    assert ready.choose_window.isEnabled()


def test_long_window_titles_are_plain_text_and_do_not_expand_the_layout(app, ready):
    title = '<img src="example">' + "超长标题" * 300
    ready.resize(742, 510)
    ready.set_call("connected")
    original_width = ready.width()
    ready.choose_window.click()
    ready.set_windows([("id", title)])
    dialog = ready.window_dialog
    assert "<img" not in dialog.windows.item(0).toolTip()
    dialog.cancel.click()
    ready.set_shared(title)
    ready.set_voice("error", "1")
    app.processEvents()
    assert ready.share_notice.textFormat() == Qt.TextFormat.PlainText
    assert "<img" not in ready.share_notice.toolTip()
    assert title in ready.share_notice.accessibleName()
    assert title not in ready.share_notice.text()
    assert ready.width() == original_width
    assert ready.stop_share.isVisible() and ready.hangup.isEnabled() and ready.retry.isEnabled()
