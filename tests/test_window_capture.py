"""Offline WGC checks. The fake projection never creates a native device or reads a window."""

import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest
from PIL import Image

from butler import window_capture as capture

FRAME = (-144, -48, -112, -32)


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
    create = Mock(return_value=device)
    module(
        "windows.graphics.directx.direct3d11.interop",
        create_direct3d11_device=create,
        D3dDriverType=SimpleNamespace(WARP=5, HARDWARE=1),
    )
    module(
        "windows.graphics.imaging",
        SoftwareBitmap=SimpleNamespace(create_copy_from_surface_async=lambda surface: copy),
    )
    yield SimpleNamespace(
        target=target,
        create=create,
        device=device,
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
    with Image.open(BytesIO(capture.capture_jpeg(123, FRAME))) as image:
        assert image.format == "JPEG" and image.size == (32, 16)
        assert image.getpixel((8, 4)) == pytest.approx((230, 20, 10), abs=3)
    wgc.select.assert_called_once_with(123)
    wgc.create.assert_called_once_with(driver_type=5)
    wgc.pool.create_capture_session.assert_called_once_with(wgc.target)
    assert not wgc.session.is_cursor_capture_enabled
    wgc.session.start_capture.assert_called_once()
    wgc.copy.close.assert_called_once()


def test_hardware_fallback_reuses_one_authorized_item(wgc):
    wgc.create.side_effect = [OSError("WARP unavailable"), wgc.device]
    assert capture.capture_jpeg(123, FRAME).bounds == FRAME
    assert wgc.create.call_args_list == [call(driver_type=5), call(driver_type=1)]
    wgc.select.assert_called_once_with(123)
    wgc.pool.create_capture_session.assert_called_once_with(wgc.target)
    wgc.session.start_capture.assert_called_once()


def test_never_retries_authorization_failure_or_captures_twice(wgc):
    wgc.create.side_effect = PermissionError
    with pytest.raises(PermissionError):
        capture.capture_jpeg(123, FRAME)
    wgc.create.assert_called_once_with(driver_type=5)
    wgc.session.start_capture.assert_not_called()


def test_winrt_access_denied_hresult_stops_at_first_driver(wgc):
    denied = OSError()
    denied.winerror = -2147024891
    wgc.pool.create_capture_session.side_effect = denied
    with pytest.raises(OSError):
        capture.capture_jpeg(123, FRAME)
    wgc.create.assert_called_once_with(driver_type=5)
    wgc.session.start_capture.assert_not_called()


def test_failure_after_start_does_not_reopen_capture(wgc):
    wgc.pool.try_get_next_frame.side_effect = OSError
    with pytest.raises(OSError):
        capture.capture_jpeg(123, FRAME)
    wgc.create.assert_called_once_with(driver_type=5)
    wgc.session.start_capture.assert_called_once()


def test_no_device_aborts_before_capture(wgc):
    wgc.create.side_effect = OSError
    with pytest.raises(OSError):
        capture.capture_jpeg(123, FRAME)
    assert wgc.create.call_count == 2
    wgc.select.assert_called_once_with(123)
    wgc.session.start_capture.assert_not_called()


def test_invalid_handle_or_rejected_window_never_falls_back(wgc):
    with pytest.raises(ValueError):
        capture.capture_jpeg(0, FRAME)
    wgc.select.side_effect = PermissionError
    with pytest.raises(PermissionError):
        capture.capture_jpeg(123, FRAME)
    wgc.select.assert_called_once_with(123)
    wgc.session.start_capture.assert_not_called()


def test_frame_timeout_closes_session_without_copy(wgc, monkeypatch):
    monkeypatch.setattr(capture, "monotonic", Mock(side_effect=[0, 1, 3]))
    wgc.pool.try_get_next_frame.return_value = None
    with pytest.raises(TimeoutError):
        capture.capture_jpeg(123, FRAME)
    wgc.pool.try_get_next_frame.assert_called_once()
    wgc.copy.wait.assert_not_called()


def test_slow_gpu_copy_is_cancelled(wgc):
    wgc.copy.wait.return_value = "started"
    with pytest.raises(TimeoutError):
        capture.capture_jpeg(123, FRAME)
    wgc.copy.cancel.assert_called_once()
    wgc.copy.get_results.assert_not_called()


def test_resize_discards_surface_before_read(wgc):
    wgc.frame.content_size = SimpleNamespace(width=24, height=16)
    with pytest.raises(ValueError):
        capture.capture_jpeg(123, FRAME)
    wgc.bitmap.copy_to_buffer.assert_not_called()


def test_oversized_source_rejected_before_session(wgc):
    wgc.target.size = SimpleNamespace(width=8192, height=4096)
    with pytest.raises(ValueError):
        capture.capture_jpeg(123, FRAME)
    wgc.session.start_capture.assert_not_called()


def test_jpeg_bounds_and_transparency():
    visible = bytes([10, 20, 230, 255]) * 1600
    hidden = bytes([255, 255, 255, 0]) * 1600
    result = capture._jpeg((3200, 32), (visible + hidden) * 32, (-3200, 0, 0, 32))
    assert result.full_size == (3200, 32)
    assert result.encoded_size == (1600, 16)
    assert result.crop == (0, 0, 3200, 32)
    with Image.open(BytesIO(result)) as image:
        assert image.size == (1600, 16)
        assert image.getpixel((1400, 8)) == (0, 0, 0)
    with pytest.raises(ValueError):
        capture._jpeg((100, 16), hidden, (0, 0, 100, 16))


@pytest.mark.parametrize(
    "pointer, expected",
    [
        ((-1920, -800), (0, 0, 960, 640)),
        ((-960, -200), (480, 280, 1440, 920)),
        ((-1, 399), (960, 560, 1920, 1200)),
    ],
)
def test_physical_pointer_crop_clamped_to_authorized_pixels(pointer, expected):
    assert capture._crop((-1920, -800, 0, 400), pointer) == expected
    assert capture._crop(FRAME, (-114, -40)) == (0, 0, 32, 16)


def test_zoom_cuts_raw_rows_before_encoding():
    red = bytes([10, 20, 230, 255]) * 960
    blue = bytes([230, 20, 10, 255]) * 960
    pixels = (red + blue) * 640 + (blue + blue)
    result = capture._jpeg((1920, 641), pixels, (-1920, -400, 0, 241), (-1920, -400))
    assert result.bounds == (-1920, -400, 0, 241)
    assert result.full_size == (1920, 641)
    assert result.crop == (0, 0, 960, 640)
    assert result.encoded_size == (960, 640)
    assert "WindowImage" in repr(result)
    with Image.open(BytesIO(result)) as image:
        assert image.size == result.encoded_size
        assert image.getpixel((959, 639)) == pytest.approx((230, 20, 10), abs=3)


def test_size_mismatch_and_outside_pointer_reject_pixels(wgc):
    with pytest.raises(ValueError, match="frame changed"):
        capture.capture_jpeg(123, (0, 0, 31, 16))
    with pytest.raises(ValueError, match="outside"):
        capture._crop(FRAME, (-112, -44))
    with pytest.raises(ValueError, match="outside"):
        capture._crop(FRAME, (-120, -32))


def test_dropped_or_inconsistent_worker_metadata_never_yields_a_jpeg():
    for jpeg, crop in ((b"\xff\xd8", (0, 0, 32, 16)), (b"\xff\xd8\xff\xd9", (-1, 0, 32, 16))):
        with pytest.raises(ValueError):
            capture.WindowImage(jpeg, FRAME, crop, (32, 16))
