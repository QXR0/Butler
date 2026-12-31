"""One on-demand Windows.Graphics.Capture snapshot of an already authorized HWND."""

from functools import cache
from io import BytesIO
from time import monotonic, sleep

from PIL import Image


@cache
def _capture_library():
    # WGC can run a final callback after RoUninitialize. Hold the system DLL until
    # the worker exits. See github.com/robmikh/Win32CaptureSample/issues/99.
    from ctypes import WinDLL

    return WinDLL("GraphicsCapture.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32


def capture_jpeg(hwnd: int) -> bytes:
    """Run only in the isolated observation worker, never on the audio or UI thread."""
    if hwnd <= 0:
        raise ValueError("invalid window")

    from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

    _capture_library()
    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        size, pixels = _snapshot(hwnd)
    finally:
        uninit_apartment()
    return _jpeg(size, pixels)


def _snapshot(hwnd):
    from winrt.windows.graphics.capture import Direct3D11CaptureFramePool, GraphicsCaptureSession
    from winrt.windows.graphics.capture.interop import create_for_window
    from winrt.windows.graphics.directx import DirectXPixelFormat
    from winrt.windows.graphics.directx.direct3d11.interop import create_direct3d11_device

    if not GraphicsCaptureSession.is_supported():
        raise RuntimeError("window capture unavailable")
    item = create_for_window(hwnd)
    size = item.size
    # Limit the raw BGRA buffer to 64 MiB before allocating any frame pool.
    if min(size.width, size.height) <= 0 or size.width * size.height > 16 * 1024 * 1024:
        raise ValueError("unsupported window size")
    format_ = DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED
    with (
        create_direct3d11_device() as device,
        Direct3D11CaptureFramePool.create_free_threaded(device, format_, 1, size) as pool,
        pool.create_capture_session(item) as session,
    ):
        # Keep WGC's default exclusion of secondary windows and the system border.
        session.is_cursor_capture_enabled = False
        session.start_capture()
        return _first_frame(pool, size, monotonic() + 2.0)


def _first_frame(pool, size, deadline):
    from winrt.windows.foundation import AsyncStatus
    from winrt.windows.graphics.imaging import SoftwareBitmap

    while monotonic() < deadline:
        frame = pool.try_get_next_frame()
        if frame is not None:
            break
        sleep(0.01)
    else:
        raise TimeoutError("no window frame")

    with frame:
        # A resize can leave undefined pixels outside the content on the GPU texture.
        if frame.content_size != size:
            raise ValueError("window resized")
        copy = SoftwareBitmap.create_copy_from_surface_async(frame.surface)
        if copy.wait(deadline - monotonic()) == AsyncStatus.STARTED:
            copy.cancel()
            raise TimeoutError("window copy timed out")
        try:
            with copy.get_results() as bitmap:
                width, height = bitmap.pixel_width, bitmap.pixel_height
                if (width, height) != (size.width, size.height):
                    raise ValueError("unexpected window surface")
                pixels = bytearray(4 * width * height)
                bitmap.copy_to_buffer(pixels)
                return (width, height), pixels
        finally:
            copy.close()


def _jpeg(size, pixels):
    with Image.frombytes("RGBA", size, pixels, "raw", "BGRA") as image:
        image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        with Image.new("RGB", image.size) as rgb, BytesIO() as output:
            # Never expose RGB hidden by transparent pixels.
            rgb.paste(image, mask=image.getchannel("A"))
            if not rgb.getbbox():
                raise ValueError("empty or protected frame")
            rgb.save(output, format="JPEG", quality=85)
            return output.getvalue()
