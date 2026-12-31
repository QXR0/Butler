"""One on-demand Windows.Graphics.Capture snapshot of an already authorized HWND."""

from contextlib import ExitStack, contextmanager
from functools import cache
from io import BytesIO
from time import monotonic, perf_counter, sleep

from .windows import Bounds

type Size = tuple[int, int]
ZOOM_SIZE = (960, 640)


class WindowImage(bytes):
    """JPEG with local coordinate provenance. Only the bytes go to the model."""

    def __new__(
        cls, data: bytes, bounds: Bounds, crop: Bounds, encoded_size: Size
    ) -> "WindowImage":
        if any(type(v) is not int for v in (*bounds, *crop, *encoded_size)):
            raise ValueError("invalid image geometry")
        x, y, right, bottom = bounds
        width, height = right - x, bottom - y
        x1, y1, x2, y2 = crop
        w, h = encoded_size
        if not (
            0 <= x1 < x2 <= width
            and 0 <= y1 < y2 <= height
            and 0 < w <= min(1600, x2 - x1)
            and 0 < h <= min(1600, y2 - y1)
            and data.startswith(b"\xff\xd8")
            and data.endswith(b"\xff\xd9")
        ):
            raise ValueError("invalid window image")
        image = super().__new__(cls, data)
        image.full_size = (width, height)
        image.crop = crop
        image.bounds = bounds
        image.encoded_size = encoded_size
        image.timings_ms: dict[str, float] = {}
        return image

    def __repr__(self):
        return f"<WindowImage {self.encoded_size}>"


@cache
def _capture_library():
    # WGC can run a final callback after RoUninitialize. Hold the system DLL until
    # the worker exits. See github.com/robmikh/Win32CaptureSample/issues/99.
    from ctypes import WinDLL

    return WinDLL("GraphicsCapture.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32


def capture_jpeg(hwnd: int, bounds: Bounds, pointer: Size | None = None) -> WindowImage:
    """Run only in the isolated observation worker, never on the audio or UI thread."""
    if hwnd <= 0:
        raise ValueError("invalid window")

    start = perf_counter()
    from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

    _capture_library()
    init_apartment(ApartmentType.MULTI_THREADED)
    try:
        size, pixels = _snapshot(hwnd)
    finally:
        uninit_apartment()
    captured = perf_counter()
    result = _jpeg(size, pixels, bounds, pointer)
    result.timings_ms.update(
        capture=round((captured - start) * 1000, 2),
        encode=round((perf_counter() - captured) * 1000, 2),
    )
    return result


def _snapshot(hwnd):
    from winrt.windows.graphics.capture import GraphicsCaptureSession
    from winrt.windows.graphics.capture.interop import create_for_window

    if not GraphicsCaptureSession.is_supported():
        raise RuntimeError("window capture unavailable")
    item = create_for_window(hwnd)
    size = item.size
    # Limit the raw BGRA buffer to 64 MiB before allocating any frame pool.
    if min(size.width, size.height) <= 0 or size.width * size.height > 16 * 1024 * 1024:
        raise ValueError("unsupported window size")
    with _resources(item, size) as (pool, session):
        # Keep WGC's default exclusion of secondary windows and the system border.
        session.is_cursor_capture_enabled = False
        session.start_capture()
        return _first_frame(pool, size, monotonic() + 2.0)


@contextmanager
def _resources(item, size):
    from winrt.windows.graphics.capture import Direct3D11CaptureFramePool
    from winrt.windows.graphics.directx import DirectXPixelFormat
    from winrt.windows.graphics.directx.direct3d11.interop import (
        D3dDriverType,
        create_direct3d11_device,
    )

    # One-shot WARP setup is faster on the target laptop. Only retry resource
    # creation, never permission failures or anything after capture starts.
    format_ = DirectXPixelFormat.B8_G8_R8_A8_UINT_NORMALIZED
    for driver in (D3dDriverType.WARP, D3dDriverType.HARDWARE):
        with ExitStack() as stack:
            try:
                device = stack.enter_context(create_direct3d11_device(driver_type=driver))
                pool = stack.enter_context(
                    Direct3D11CaptureFramePool.create_free_threaded(device, format_, 1, size)
                )
                session = stack.enter_context(pool.create_capture_session(item))
            except PermissionError:
                raise
            except OSError as error:
                denied = getattr(error, "winerror", None) in (5, -2147024891, 0x80070005)
                if denied or driver == D3dDriverType.HARDWARE:
                    raise
                continue
            yield pool, session
            return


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


def _crop(bounds: Bounds, pointer: Size | None) -> Bounds:
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if pointer is None:
        return 0, 0, width, height
    x, y = pointer
    if not (left <= x < right and top <= y < bottom):
        raise ValueError("pointer outside capture")
    w, h = min(width, ZOOM_SIZE[0]), min(height, ZOOM_SIZE[1])
    x1 = max(0, min(x - left - w // 2, width - w))
    y1 = max(0, min(y - top - h // 2, height - h))
    return x1, y1, x1 + w, y1 + h


def _jpeg(size: Size, pixels, bounds: Bounds, pointer: Size | None = None) -> WindowImage:
    from PIL import Image

    if size != (bounds[2] - bounds[0], bounds[3] - bounds[1]):
        raise ValueError("window frame changed")
    crop = _crop(bounds, pointer)
    x1, y1, x2, y2 = crop
    if crop != (0, 0, *size):
        # Cut before decoding/resizing. Samples outside the crop cannot bleed in.
        source = memoryview(pixels)
        pixels = b"".join(
            source[4 * (y * size[0] + x1) : 4 * (y * size[0] + x2)] for y in range(y1, y2)
        )
        size = x2 - x1, y2 - y1
    with (
        Image.frombytes("RGBA", size, pixels, "raw", "BGRA") as image,
        Image.new("RGB", size) as rgb,
        BytesIO() as output,
    ):
        # Mask before resampling. No hidden RGB, and only three channels to resize.
        rgb.paste(image, mask=image.getchannel("A"))
        rgb.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        if not rgb.getbbox():
            raise ValueError("empty or protected frame")
        if pointer is None:
            rgb.save(output, format="JPEG", quality=85)
        else:
            rgb.save(output, format="JPEG", quality=94, subsampling=0)
        return WindowImage(output.getvalue(), bounds, crop, rgb.size)
