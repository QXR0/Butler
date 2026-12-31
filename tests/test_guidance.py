"""Drive the real SDK and queued Pipecat handlers against one synthetic window."""

import asyncio

import pytest

from butler import windows
from tests.test_runtime import app as app
from tests.test_screen import EDITOR, authorize, card
from tests.test_screen import phone as phone

FRAME = (-640, 10, 360, 710)
RECT = (-590, 110, -390, 250)


class Image(bytes):
    bounds = FRAME
    crop = (100, 100, 600, 500)
    full_size = (1000, 700)
    encoded_size = (250, 200)


@pytest.fixture
async def shared(phone, monkeypatch):
    monkeypatch.setattr(windows, "frame_bounds", lambda _: FRAME)
    await authorize(phone)
    return phone


async def capture(shared):
    shared.read.return_value = Image(card("red"))
    shared.wire.tool("zoom_pointer", "read")
    msg = await asyncio.wait_for(shared.wire.sent.get(), 3)
    (response,) = msg["tool_response"]["functionResponses"]
    result = response["response"]
    assert set(result) == {"status", "scope", "image_id"}
    assert "bounds" not in str(msg)
    return dict(image_id=result["image_id"], box=[250, 100, 500, 300], style="arrow")


async def test_guide_control_is_acknowledged_and_cleared_on_mute(shared):
    shared.read.return_value = {"status": "ok", "bounds": RECT}
    shared.wire.tool("guide_control", "a", label="导出", style="circle")
    _, mark = await shared.expect("guide")
    shared.read.assert_awaited_once_with(EDITOR, "locate_control", "导出")
    assert mark.window == EDITOR and mark.rect == RECT
    assert not mark.completion.done() and shared.wire.sent.empty()
    mark.finish(True)
    assert await shared.wire.result("a") == {"status": "ok", "shown": True}
    await shared.runtime.mute(True)
    await shared.expect("guide", None)
    assert mark.revoked


async def test_scope_and_source_version_checked_before_every_mark(shared):
    params = await capture(shared)
    shared.wire.tool("guide_image", "a", **params)
    _, mark = await shared.expect("guide")
    assert mark.rect == (-490, 210, -390, 310)
    assert mark.style == "arrow" and shared.read.await_count == 2
    mark.finish(False)
    assert await shared.wire.result("a") == {"status": "not_visible"}
    shared.wire.tool("guide_image", "b", **params)
    assert await shared.wire.result("b") == {"status": "stale_image"}
    assert shared.read.await_count == 2


@pytest.mark.parametrize("action", ["replaced", "revoked", "disabled", "cancelled", "invalid"])
async def test_stale_or_disabled_images_never_reach_ui(shared, action):
    params = await capture(shared)
    if action == "revoked":
        await authorize(shared, 1)
    elif action == "disabled":
        await shared.runtime.guides(False)
    elif action == "cancelled":
        shared.wire.cancel_tools("read")
    elif action == "invalid":
        params["box"] = [-1, 0, 100, 100]
    shared.read.return_value = Image(card("blue"))
    shared.wire.tool("guide_image", "test", **params)
    expected = {"disabled": "guide_disabled", "invalid": "invalid_request"}.get(
        action, "stale_image"
    )
    assert await shared.wire.result("test") == {"status": expected}
    assert shared.read.await_count == (2 if action == "replaced" else 1)
    assert shared.runtime._call.screen.guidance.mark is None


async def test_no_arbitrary_target_or_ambiguous_label(shared):
    shared.wire.tool("guide_control", "foreign", label="a", style="circle", hwnd=9)
    assert await shared.wire.result("foreign") == {"status": "invalid_request"}
    shared.read.assert_not_called()
    shared.read.return_value = {"status": "ambiguous"}
    shared.wire.tool("guide_control", "multi", label="a", style="circle")
    assert await shared.wire.result("multi") == {"status": "ambiguous"}
    assert shared.runtime._call.screen.guidance.mark is None


async def test_cancel_during_qt_dispatch_and_hangup(shared):
    shared.read.return_value = {"status": "ok", "bounds": RECT}
    shared.wire.tool("guide_control", "x", label="导出", style="highlight")
    _, pending = await shared.expect("guide")
    shared.wire.cancel_tools("x")
    await shared.expect("guide", None)
    assert pending.revoked
    pending.finish(True)
    assert shared.wire.sent.empty()
    await shared.runtime.hangup()
