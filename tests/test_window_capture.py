"""Offline WGC checks. The fake projection never creates a native device or reads a window."""

import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from PIL import Image

from butler import window_capture as capture


@pytest.fixture
def wgc(monkeypatch):
    def module(name, **members):
        monkeypatch.setitem(sys.modules, "winrt." + name, SimpleNamespace(**members))

    def resource(**fields):
        obj = MagicMock(**fields)
        obj.__enter__.return_value = obj
        return obj

    size = SimpleNamespace(width=32, height=16)
    target = SimpleNamespace(size=size)
    select = Mock(return_value=target)
    device, pool, session = resource(), resource(), resource()
    pool.create_capture_session.return_value = session
    frame = resource(content_size=size)
    pool.try_get_next_frame.return_value = frame
    bitmap = resource(pixel_width=size.width, pixel_height=size.height)

    def fill(buffer):
        buffer[:] = bytes([10, 20, 230, 255]) * (size.width * size.height)

    bitmap.copy_to_buffer.side_effect = fill
    copy = Mock()
    copy.wait.return_value = "completed"
    copy.get_results.return_value = bitmap

    monkeypatch.setattr(capture, "_capture_library", Mock())
    module("runtime", ApartmentType=Mock(), init_apartment=Mock(), uninit_apartment=Mock())
    module("windows.foundation", AsyncStatus=SimpleNamespace(STARTED="started"))
    module(
        "windows.graphics.capture",
        GraphicsCaptureSession=SimpleNamespace(is_supported=lambda: True),
        Direct3D11CaptureFramePool=SimpleNamespace(create_free_threaded=lambda *args: pool),
    )
    module("windows.graphics.capture.interop", create_for_window=select)
    module("windows.graphics.directx", DirectXPixelFormat=Mock())
    module("windows.graphics.directx.direct3d11.interop", create_direct3d11_device=lambda: device)
    module(
        "windows.graphics.imaging",
        SoftwareBitmap=SimpleNamespace(create_copy_from_surface_async=lambda surface: copy),
    )
    yield SimpleNamespace(
        target=target,
        select=select,
        session=session,
        pool=pool,
        frame=frame,
        copy=copy,
        bitmap=bitmap,
    )
    for handle in (device, pool, session, frame, bitmap):
        if handle.__enter__.called:
            handle.__exit__.assert_called_once()


def test_captures_only_requested_window_and_encodes_bgra(wgc):
    with Image.open(BytesIO(capture.capture_jpeg(123))) as image:
        assert image.format == "JPEG" and image.size == (32, 16)
        assert image.getpixel((8, 4)) == pytest.approx((230, 20, 10), abs=3)
    wgc.select.assert_called_once_with(123)
    wgc.pool.create_capture_session.assert_called_once_with(wgc.target)
    assert not wgc.session.is_cursor_capture_enabled
    wgc.session.start_capture.assert_called_once()
    wgc.copy.close.assert_called_once()


def test_invalid_handle_or_rejected_window_never_falls_back(wgc):
    with pytest.raises(ValueError):
        capture.capture_jpeg(0)
    wgc.select.side_effect = PermissionError
    with pytest.raises(PermissionError):
        capture.capture_jpeg(123)
    wgc.select.assert_called_once_with(123)
    wgc.session.start_capture.assert_not_called()


def test_frame_timeout_closes_session_without_copy(wgc, monkeypatch):
    monkeypatch.setattr(capture, "monotonic", Mock(side_effect=[0, 1, 3]))
    wgc.pool.try_get_next_frame.return_value = None
    with pytest.raises(TimeoutError):
        capture.capture_jpeg(123)
    wgc.pool.try_get_next_frame.assert_called_once()
    wgc.copy.wait.assert_not_called()


def test_slow_gpu_copy_is_cancelled(wgc):
    wgc.copy.wait.return_value = "started"
    with pytest.raises(TimeoutError):
        capture.capture_jpeg(123)
    wgc.copy.cancel.assert_called_once()
    wgc.copy.get_results.assert_not_called()


def test_resize_discards_surface_before_read(wgc):
    wgc.frame.content_size = SimpleNamespace(width=24, height=16)
    with pytest.raises(ValueError):
        capture.capture_jpeg(123)
    wgc.bitmap.copy_to_buffer.assert_not_called()


def test_oversized_source_rejected_before_session(wgc):
    wgc.target.size = SimpleNamespace(width=8192, height=4096)
    with pytest.raises(ValueError):
        capture.capture_jpeg(123)
    wgc.session.start_capture.assert_not_called()


def test_jpeg_bounds_and_transparency():
    visible = bytes([10, 20, 230, 255]) * 1600
    hidden = bytes([255, 255, 255, 0]) * 1600
    with Image.open(BytesIO(capture._jpeg((3200, 32), (visible + hidden) * 32))) as image:
        assert image.size == (1600, 16)
        assert image.getpixel((1400, 8)) == (0, 0, 0)
    with pytest.raises(ValueError):
        capture._jpeg((100, 16), hidden)
