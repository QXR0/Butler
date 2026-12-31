"""Exercise actual Gemini SDK messages with synthetic targets, pixels and sound."""

import asyncio
import base64
import io
from unittest.mock import AsyncMock, Mock

import pytest
from google.genai.live import AsyncSession
from PIL import Image

from butler import screen, windows
from tests.test_runtime import app as app

EDITOR = windows.Window(1, 15, "editor.exe", "private-document")
BROWSER = windows.Window(2, 16, "browser.exe", "private-tab")


def card(color):
    with io.BytesIO() as buf:
        Image.new("RGB", (12, 9), color).save(buf, "JPEG")
        return buf.getvalue()


@pytest.fixture
async def phone(app, monkeypatch):
    app.enumerate = Mock(return_value=[EDITOR, BROWSER])
    app.read = AsyncMock(return_value={"status": "ok", "text": "private-selection"})
    monkeypatch.setattr(windows, "list_windows", app.enumerate)
    monkeypatch.setattr(windows, "valid", lambda target: target in (EDITOR, BROWSER))
    monkeypatch.setattr(screen, "observe", app.read)
    await app.runtime.start(0, 1)
    await app.expect("call", "connected")
    return app


async def authorize(phone, index=0):
    await phone.runtime.windows()
    _, choices = await phone.expect("windows")
    token, label = choices[index]
    await phone.runtime.share(token)
    await phone.expect("shared", label)
    return token


async def test_explicit_blocking_tools_and_no_implicit_consent(phone):
    setup = phone.wire.setups[0]
    (tools,) = setup["tools"]
    declarations = tools["functionDeclarations"]
    assert {fn["name"] for fn in declarations} == {
        "inspect_pointer",
        "get_context",
        "get_selection",
        "read_page",
        "look_at_screen",
        "zoom_pointer",
        "guide_control",
        "guide_image",
    }
    assert all(fn["behavior"] == "BLOCKING" for fn in declarations)
    for fn in declarations:
        if fn["name"] in screen.GUIDE_TOOLS:
            assert set(fn["parameters"]["required"]) == set(screen.PARAMETERS[fn["name"]])
        else:
            assert "parameters" not in fn and "parametersJsonSchema" not in fn
    assert "inputAudioTranscription" not in setup and "outputAudioTranscription" not in setup
    phone.wire.tool("look_at_screen", "a")
    assert await phone.wire.result("a") == {"status": "not_shared"}
    phone.enumerate.assert_not_called()
    phone.wire.output(b"v" * 960, turnComplete=True)
    await asyncio.wait_for(phone.audio.written.wait(), 1)
    assert phone.audio.writes == [b"v" * 960]
    await phone.runtime.windows()
    _, choices = await phone.expect("windows")
    await phone.runtime.dismiss_picker()
    await phone.runtime.share(choices[0][0])
    await phone.expect("shared", "")
    phone.wire.tool("read_page", "b")
    assert await phone.wire.result("b") == {"status": "not_shared"}
    phone.read.assert_not_called()


async def test_muted_tools_never_read_and_unmute_does_not_restore_revoked_consent(phone):
    await authorize(phone)
    await phone.runtime.mute(True)
    await phone.runtime.windows()
    phone.enumerate.assert_called_once()
    phone.wire.tool("get_selection", "muted")
    assert await phone.wire.result("muted") == {"status": "muted"}
    await phone.runtime.share("")
    await phone.runtime.mute(False)
    phone.wire.tool("look_at_screen", "resumed")
    assert await phone.wire.result("resumed") == {"status": "not_shared"}
    phone.read.assert_not_called()


@pytest.mark.parametrize("name", ["get_selection", "look_at_screen"])
async def test_window_replaced_before_transport_never_sends_private_content(
    phone, monkeypatch, name
):
    await authorize(phone)

    async def replace(*_):
        monkeypatch.setattr(windows, "valid", lambda _: False)
        return card("red") if name == "look_at_screen" else {"status": "ok", "text": "private"}

    phone.read.side_effect = replace
    phone.wire.tool(name, "late")
    assert await phone.wire.result("late") == {"status": "window_closed"}
    await phone.expect("shared", "")
    assert phone.wire.sent.empty()


async def test_only_the_cancelled_tool_loses_its_result(phone):
    await authorize(phone)
    started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read(_, name):
        if name == "get_selection":
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                return {"status": "ok", "text": "stale-selection"}
        await release.wait()
        return {"status": "ok", "name": "播放"}

    phone.read.side_effect = read
    phone.wire.tool("get_selection", "selection")
    await asyncio.wait_for(started.wait(), 1)
    phone.wire.tool("inspect_pointer", "button")
    phone.wire.cancel_tools("selection")
    await asyncio.wait_for(cancelled.wait(), 1)
    release.set()
    assert await phone.wire.result("button") == {"status": "ok", "name": "播放"}
    assert phone.wire.sent.empty()


async def test_context_no_caption_and_only_declared_zero_argument_tools(phone, tmp_path):
    await authorize(phone)
    phone.wire.tool("get_context", "c")
    context = await phone.wire.result("c")
    assert context == {"status": "ok", "app": EDITOR.app, "tools": list(screen.TOOLS)}
    phone.wire.tool("get_selection", "with-arg", hwnd=BROWSER.hwnd)
    assert await phone.wire.result("with-arg") == {"status": "invalid_request"}
    phone.wire.tool("click", "write")
    assert await phone.wire.result("write") == {"status": "invalid_request"}
    phone.read.assert_not_called()
    for name in ("get_selection", "read_page", "inspect_pointer"):
        phone.wire.tool(name, name)
        assert await phone.wire.result(name) == phone.read.return_value
        phone.read.assert_awaited_with(EDITOR, name)
    await phone.runtime.hangup()
    logs = (tmp_path / "calls.jsonl").read_text("utf-8")
    assert "private" not in logs and EDITOR.app not in logs


def attached_image(frame, call_id):
    (reply,) = frame["tool_response"]["functionResponses"]
    assert reply["id"] == call_id and reply["name"] == "look_at_screen"
    assert reply["response"]["status"] == "ok"
    assert reply["response"]["scope"] == "shared_window"
    (part,) = reply["parts"]
    blob = part.get("inlineData") or part["inline_data"]
    assert blob.get("mimeType", blob.get("mime_type")) == "image/jpeg"
    return base64.urlsafe_b64decode(blob["data"])


async def assert_card(wire, call_id, expected):
    frame = await asyncio.wait_for(wire.sent.get(), 2)
    raw = attached_image(frame, call_id)
    assert raw == expected
    with Image.open(io.BytesIO(raw)) as image:
        assert image.format == "JPEG" and image.size == (12, 9)
        image.verify()
    assert wire.sent.empty()


async def test_image_is_bound_to_call_rate_limited_and_not_sent_to_rvc(phone, service):
    await phone.runtime.voice("voice-1")
    await phone.expect("voice", "active")
    await authorize(phone)
    red, blue = card("red"), card("blue")
    phone.read.side_effect = [red, blue]
    phone.wire.tool("look_at_screen", "one")
    await assert_card(phone.wire, "one", red)
    phone.wire.tool("look_at_screen", "two")
    assert await phone.wire.result("two") == {"status": "busy"}
    phone.read.assert_awaited_once()
    assert not service.pcm and not phone.audio.writes
    await asyncio.sleep(1.02)
    phone.wire.tool("look_at_screen", "three")
    await assert_card(phone.wire, "three", blue)
    phone.wire.output(b"v" * 960, turnComplete=True)
    await asyncio.wait_for(phone.audio.written.wait(), 2)
    assert service.pcm.startswith(b"v" * 960) and phone.audio.writes[0] == b"v" * 960


async def test_cancel_during_image_send_never_replies_or_replays(phone, monkeypatch):
    await authorize(phone)
    started, cancelled = asyncio.Event(), asyncio.Event()
    send = AsyncSession.send_tool_response

    async def stall(session, *, function_responses):
        if function_responses.parts:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        await send(session, function_responses=function_responses)

    monkeypatch.setattr(AsyncSession, "send_tool_response", stall)
    phone.read.return_value = card("red")
    phone.wire.tool("look_at_screen", "outgoing")
    await asyncio.wait_for(started.wait(), 1)
    phone.wire.cancel_tools("outgoing")
    await asyncio.wait_for(cancelled.wait(), 1)
    phone.wire.tool("look_at_screen", "outgoing")
    phone.wire.tool("get_context", "next")
    assert (await phone.wire.result("next"))["app"] == EDITOR.app
    phone.read.assert_awaited_once()
    assert phone.wire.sent.empty()


async def block_read(phone):
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hold(*_):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # Simulate a provider which returns a stale image despite cancellation.
            cancelled.set()
        return card("red")

    phone.read.side_effect = hold
    phone.wire.tool("look_at_screen", "slow")
    await asyncio.wait_for(entered.wait(), 1)
    return cancelled, release


async def test_cancellation_by_id_never_replies_or_replays(phone):
    await authorize(phone)
    cancelled, _ = await block_read(phone)
    phone.wire.tool("look_at_screen", "overlap")
    assert await phone.wire.result("overlap") == {"status": "busy"}
    phone.wire.cancel_tools("slow", "before-dispatch")
    phone.wire.received.put_nowait({"serverContent": {"interrupted": True}})
    await asyncio.wait_for(cancelled.wait(), 1)
    for duplicate in ("slow", "before-dispatch", "overlap"):
        phone.wire.tool("look_at_screen", duplicate)
    phone.wire.tool("get_context", "current")
    assert (await phone.wire.result("current"))["app"] == EDITOR.app
    phone.read.assert_awaited_once()
    assert phone.wire.sent.empty()


async def test_audio_interruption_is_not_a_tool_cancellation(phone):
    await authorize(phone)
    _, release = await block_read(phone)
    phone.wire.output(b"A" * 960, interrupted=True)
    phone.wire.output(b"B" * 960)
    phone.wire.received.put_nowait({"serverContent": {"turnComplete": True}})
    phone.wire.output(b"C" * 960, turnComplete=True)
    await asyncio.wait_for(phone.audio.written.wait(), 2)
    assert phone.audio.writes == [b"C" * 960]
    release.set()
    await assert_card(phone.wire, "slow", card("red"))


@pytest.mark.parametrize("action", ["mute", "stop", "change", "closed"])
async def test_local_revocation_discards_even_uncooperative_capture(phone, action, monkeypatch):
    await authorize(phone)
    cancelled, _ = await block_read(phone)
    if action == "mute":
        await phone.runtime.mute(True)
        await phone.runtime.mute(False)
    if action == "stop":
        await phone.runtime.share("")
    if action == "change":
        await authorize(phone, 1)
    if action == "closed":
        monkeypatch.setattr(windows, "valid", lambda _: False)
        await phone.expect("shared", "")
    await asyncio.wait_for(cancelled.wait(), 1)
    denial = await phone.wire.result("slow")
    assert denial["status"] in {"muted", "revoked", "window_closed"}
    phone.wire.tool("get_context", "new")
    current = await phone.wire.result("new")
    if action in ("stop", "closed"):
        assert current == {"status": "not_shared"}
    else:
        assert current["app"] == (BROWSER if action == "change" else EDITOR).app


@pytest.mark.parametrize("redial", [False, True])
async def test_disconnect_or_hangup_cancels_read_and_expires_tokens(phone, redial):
    token = await authorize(phone)
    cancelled, _ = await block_read(phone)
    if redial:
        await asyncio.wait_for(phone.runtime.hangup(), 2)
        await phone.runtime.start(0, 1)
    else:
        phone.wire.received.put_nowait(ConnectionError("offline"))
        await phone.expect("call", "reconnecting")
    await phone.expect("call", "connected")
    assert cancelled.is_set()
    await phone.runtime.share(token)
    await phone.expect("shared", "")
    phone.wire.tool("inspect_pointer", "new")
    assert await phone.wire.result("new") == {"status": "not_shared"}
    phone.read.assert_awaited_once()


async def test_timeout_and_failures_are_content_free_and_do_not_end_call(phone, monkeypatch):
    await authorize(phone)
    monkeypatch.setattr(screen, "READ_TIMEOUT", 0.1)
    cancelled, _ = await block_read(phone)
    assert await phone.wire.result("slow") == {"status": "timeout"}
    assert cancelled.is_set()
    phone.read.side_effect = RuntimeError("private")
    phone.wire.tool("inspect_pointer", "e")
    assert await phone.wire.result("e") == {"status": "unavailable"}
    phone.read.side_effect = None
    phone.read.return_value = card("blue")
    send = AsyncMock(side_effect=OSError())
    monkeypatch.setattr(AsyncSession, "send_tool_response", send)
    phone.wire.tool("look_at_screen", "failed")
    await phone.expect("call", "reconnecting")
    await phone.expect("call", "connected")
    send.assert_awaited_once()
    assert phone.wire.sent.empty()
    phone.wire.output(b"D" * 960, turnComplete=True)
    await asyncio.wait_for(phone.audio.written.wait(), 1)


async def test_zoom_is_bound_to_pointer_scope_and_shares_throttle(phone):
    await authorize(phone)
    phone.read.return_value = card("green")
    phone.wire.tool("zoom_pointer", "detail")
    await phone.expect("reading", "zooming")
    msg = await asyncio.wait_for(phone.wire.sent.get(), 2)
    (response,) = msg["tool_response"]["functionResponses"]
    assert (response["id"], response["name"]) == ("detail", "zoom_pointer")
    assert response["response"]["scope"] == "pointer_area"
    assert len(response["parts"]) == 1
    await phone.expect("reading", "sent")
    phone.wire.tool("look_at_screen", "other")
    assert await phone.wire.result("other") == {"status": "busy"}
    phone.read.assert_awaited_once_with(EDITOR, "zoom_pointer")
