"""Compare both D3D11 drivers in fresh workers using only our own changing card."""


def _worker(driver):
    from butler import screen_worker, window_capture

    original = window_capture._resources

    def selected(item, size):
        from winrt.windows.graphics.directx.direct3d11 import interop

        create = interop.create_direct3d11_device

        def force_driver(*, driver_type):
            # A fallback would hide a driver failure in this comparison.
            if driver_type != interop.D3dDriverType.WARP:
                raise RuntimeError("Unexpected fallback")
            return create(driver_type=interop.D3dDriverType[driver])

        interop.create_direct3d11_device = force_driver
        return original(item, size)

    window_capture._resources = selected
    screen_worker._main()


async def test_driver_equivalence(monkeypatch):
    import asyncio
    import statistics
    from io import BytesIO

    from PIL import Image

    from butler.screen_worker import observe
    from butler.window_capture import WindowImage
    from tests.live_cards import card

    drivers = ("HARDWARE", "WARP")
    samples = {key: [] for key in drivers}
    numbers = ("6152", "7284", "1538", "1973", "6540", "3401")
    previous = None
    spawn = asyncio.create_subprocess_exec

    async def launch(executable, *args, **kwargs):
        assert args == ("-m", "butler.screen_worker")
        return await spawn(executable, "-m", "tests.manual_capture_drivers", driver, **kwargs)

    async with card("image", numbers[0]) as test:
        monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
        for index, digits in enumerate(numbers):
            if index:
                await test.change(digits)
            pair = []
            for driver in drivers if index % 2 == 0 else reversed(drivers):
                result = await asyncio.wait_for(observe(test.window, "look_at_screen"), 6)
                assert isinstance(result, WindowImage), result
                with Image.open(BytesIO(result)) as im:
                    red, green, blue = im.getpixel((im.width // 2, round(im.height * 0.065)))
                    assert blue > max(120, 2 * red, 2 * green)
                    assert min(im.getpixel((im.width // 2, im.height // 6))) > 200
                samples[driver].append(result.timings_ms)
                print(driver, result.encoded_size, result.timings_ms)
                pair.append(result)
            assert pair[0] == pair[1] and pair[0] != previous
            previous = pair[0]

    for driver, timings in samples.items():
        for key in ("capture", "total"):
            intervals = [entry[key] for entry in timings]
            print(driver, key, "median/max ms", statistics.median(intervals), max(intervals))


if __name__ == "__main__":
    import sys

    _worker(sys.argv[1])
