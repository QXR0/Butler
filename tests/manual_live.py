"""Opt-in Gemini Live acceptance. Uses synthetic cards, system speech and a paced output sink."""

import argparse
import asyncio
import base64
import json
import logging
import re
import secrets
import subprocess
import time
from collections import deque
from contextlib import ExitStack, asynccontextmanager
from time import monotonic
from unittest.mock import patch

import numpy as np
from google.genai import live as sdk
from google.genai import types
from loguru import logger

from butler import live, windows
from butler.playback import Playback
from butler.rvc import VoiceClient
from butler.settings import Settings
from tests.fake_live import FakePortAudio
from tests.live_cards import card

PROMPTS = {
    "guide": "请在共享的窗口上帮我圈出名称是导出的按钮。圈好后说导出。",
    "zoom": "请获取鼠标附近的局部高清截图，逐位读出按钮上的四个数字。",
    "locate": "请重新截图，用箭头指向蓝框内的整组数字，再逐位读出数字。",
    "pointer": "我鼠标指着的按钮叫什么？只读按钮名称和编号。",
    "selection": "请逐位读出我现在选中的数字。",
    "image": "请重新截图，逐位读出蓝框中的数字。",
    "chat": "请用普通话只说你好。",
    "long": "请慢慢从一数到三十，不要省略。",
    "image_cut": "请重新截图，逐位读出蓝框中的四个数字，然后按顺序举例解释每一位数字。",
    "cut": "停一下，只说好的。",
}


def speech():
    # SAPI memory output only. No microphone, loudspeaker, file or network.
    script = r"""
$ErrorActionPreference = 'Stop'
$v = New-Object -ComObject SAPI.SpVoice
$v.Voice = $v.GetVoices("Language=804").Item(0)
$v.Rate = 3
$sentences = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('INPUT')) | ConvertFrom-Json
foreach ($line in $sentences) {
    $stream = New-Object -ComObject SAPI.SpMemoryStream
    $fmt = New-Object -ComObject SAPI.SpAudioFormat
    $fmt.Type = 18
    $stream.Format = $fmt
    $v.AudioOutputStream = $stream
    $null = $v.Speak($line)
    [Convert]::ToBase64String($stream.GetData())
}
"""
    data = base64.b64encode(json.dumps(list(PROMPTS.values())).encode()).decode()
    encoded = base64.b64encode(script.replace("INPUT", data).encode("utf-16-le")).decode()
    raw = subprocess.run(
        ["powershell.exe", "-NoProfile", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=25,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if raw.returncode:
        raise RuntimeError("Chinese SAPI voice unavailable")
    clips = {}
    for name, line in zip(PROMPTS, raw.stdout.splitlines(), strict=True):
        samples = np.frombuffer(base64.b64decode(line), dtype="<i2")
        voiced = np.flatnonzero(np.abs(samples.astype(float)) > 600)
        # Trim to within 10 ms of speech, keeping 20 ms transport boundaries.
        segment = samples[max(0, voiced[0] - 160) : voiced[-1] + 161].tobytes()
        clips[name] = [segment[i : i + 640].ljust(640, b"\0") for i in range(0, len(segment), 640)]
    return clips


def ms(a, b):
    return round(1000 * (a - b)) if a and b else None


def spoken_digits(text):
    normalized = text.translate(str.maketrans("零一二三四五六七八九〇幺两", "0123456789012"))
    return re.sub(r"[^0-9]", "", normalized)


class Devices(FakePortAudio):
    def __init__(self):
        super().__init__()
        self.out = []
        self.frames = deque()
        self.sent = asyncio.Event()
        self.last_input = None
        self.first_input = None
        self.next_write = 0

    def open(self, **kwargs):
        stream = super().open(**kwargs)
        if "output" in kwargs:
            stream.write = self.write
        return stream

    def write(self, data):
        now = monotonic()
        values = np.frombuffer(data, dtype="<i2").astype(float)
        if np.mean(values**2) >= 327.68**2:
            self.out.append(now)
        self.next_write = max(self.next_write, now) + len(data) / 48000
        time.sleep(max(0, self.next_write - monotonic()))

    async def pump(self):
        deadline = monotonic()
        while True:
            chunk = bytes(640)
            if self.frames:
                self.first_input = self.first_input or monotonic()
                chunk = self.frames.popleft()
                self.last_input = monotonic() + 0.02
                if not self.frames:
                    self.sent.set()
            self.callback(chunk, 320, None, 0)
            deadline = max(deadline + 0.02, monotonic())
            await asyncio.sleep(deadline - monotonic())

    async def speak(self, clip):
        self.first_input = None
        self.sent.clear()
        self.frames.extend(clip)
        await asyncio.wait_for(self.sent.wait(), len(clip) * 0.02 + 2)
        return self.first_input, self.last_input


class Trial:
    def __init__(self, clips, rvc):
        self.visuals = None
        self.clips = clips
        self.route = "rvc" if rvc else "original"
        self.audio = Devices()
        self.events = asyncio.Queue()
        self.ready = asyncio.Event()
        self.voice_ready = asyncio.Event()
        self.previous = None
        self.playback = Playback(1, lambda: VoiceClient("http://127.0.0.1:18889"), self.voice)
        settings = Settings.load()
        self.call = live.LiveCall(
            api_key=settings.api_key,
            model=settings.model,
            gemini_voice="Leda",
            input_id=0,
            output_id=1,
            processor=self.playback,
            on_connected=self.ready.set,
            on_status=lambda _: print("reconnecting", flush=True),
            on_screen=self.on_screen,
        )
        self.reset()

    def on_screen(self, name, *args):
        if name in ("windows", "shared"):
            self.events.put_nowait((name, *args))
        if self.visuals:
            self.visuals.event(name, *args)

    def reset(self):
        if self.visuals:
            self.visuals.reset()
        self.audio.out.clear()
        self.transcript = ""
        self.tools = []
        self.result = []
        self.cuts = []
        self.completions = []
        self.pcm = []
        self.images = []
        self.cleared = []
        self.cancelled = 0

    def voice(self, state, *_):
        if state in ("active", "error"):
            self.voice_ready.set()

    def monitor(self, stack):
        connect = sdk.AsyncLive.connect
        handle = live._Gemini._handle_server_message
        respond = live._Gemini._handle_function_call_result
        transmit = sdk.AsyncSession.send_tool_response
        process = live.Speaker.process_frame

        async def speaker(sink, frame, direction):
            await process(sink, frame, direction)
            if isinstance(frame, live.InterruptionFrame):
                self.cleared.append(monotonic())

        def configure(client, *, model, config):
            # Test-only scoring. Strip the transcript before Pipecat sees it.
            config.output_audio_transcription = types.AudioTranscriptionConfig()
            return connect(client, model=model, config=config)

        async def receive(service, msg):
            content = msg.server_content
            if msg.tool_call:
                for fn in msg.tool_call.function_calls or []:
                    self.tools.append((fn.name, monotonic()))
            if msg.tool_call_cancellation:
                self.cancelled += 1
            if content:
                if content.output_transcription:
                    self.transcript += content.output_transcription.text or ""
                    content.output_transcription = None
                if content.model_turn and msg.data:
                    self.pcm.append(monotonic())
                if content.interrupted:
                    self.cuts.append(monotonic())
                if content.turn_complete:
                    self.completions.append(monotonic())
            await handle(service, msg)

        async def reply(service, frame):
            self.result.append((frame.result.get("status"), monotonic()))
            await respond(service, frame)

        async def send(session, **kwargs):
            await transmit(session, **kwargs)
            if kwargs["function_responses"].parts:
                self.images.append(monotonic())
                self.result.append(("image_attached", monotonic()))

        stack.enter_context(patch.object(live.pyaudio, "PyAudio", return_value=self.audio))
        stack.enter_context(patch.object(live.Speaker, "process_frame", speaker))
        stack.enter_context(patch.object(sdk.AsyncLive, "connect", configure))
        stack.enter_context(patch.object(sdk.AsyncSession, "send_tool_response", send))
        stack.enter_context(patch.object(live._Gemini, "_handle_server_message", receive))
        stack.enter_context(patch.object(live._Gemini, "_handle_function_call_result", reply))

    async def select_route(self, route):
        self.route = route
        self.voice_ready.clear()
        await self.playback.select("a-astraf0-40" if route == "rvc" else "")
        if route == "rvc":
            await asyncio.wait_for(self.voice_ready.wait(), 24)
            if self.playback.state != "active":
                raise RuntimeError("A40 unavailable")

    @asynccontextmanager
    async def connected(self):
        with ExitStack() as stack:
            self.monitor(stack)
            task = pump = None
            try:
                if self.route == "rvc":
                    await self.select_route(self.route)
                task = asyncio.create_task(self.call.run())
                async with asyncio.timeout(22):
                    while not self.ready.is_set():
                        if task.done():
                            await task
                        await asyncio.sleep(0.02)
                pump = asyncio.create_task(self.audio.pump())
                await asyncio.sleep(0.35)
                print("connected", self.route, flush=True)
                yield
            finally:
                await self.call.stop()
                if pump:
                    pump.cancel()
                    await asyncio.gather(pump, return_exceptions=True)
                await self.playback.close()
                if task:
                    await asyncio.wait_for(task, 7)
                m = self.playback.metrics
                print(
                    self.route,
                    "drops",
                    m.queue_drops,
                    m.server_dropped_samples,
                    "voice_errors",
                    m.voice_failures,
                    "interruptions",
                    m.interruptions,
                    flush=True,
                )

    async def share(self, window):
        with patch.object(windows, "list_windows", return_value=[window]):
            self.call.screen.pick()
            async with asyncio.timeout(3):
                while (event := await self.events.get())[0] != "windows":
                    pass
            self.call.screen.share(event[1][0][0])
            ack = await asyncio.wait_for(self.events.get(), 1)
            if ack[0] != "shared" or not ack[1]:
                raise RuntimeError("Test window not granted")

    async def wait(self, predicate, seconds=15):
        async with asyncio.timeout(seconds):
            while not predicate():
                if self.call.stopped.is_set() or self.playback.state == "error":
                    raise RuntimeError("Call stopped")
                await asyncio.sleep(0.02)

    async def question(self, kind, expected=None):
        self.reset()
        _, end = await self.audio.speak(self.clips[kind])
        await self.wait(
            lambda: (
                self.completions
                and self.completions[-1] > end
                and self.audio.out
                and monotonic() - self.audio.out[-1] > 0.45
            )
        )
        raw = self.transcript
        digits = spoken_digits(raw)
        result = dict(
            kind=kind,
            tools=[k for k, _ in self.tools],
            states=[s for s, _ in self.result],
            images=len(self.images),
            cancel=self.cancelled,
            interrupt=len(self.cuts),
            first_pcm=ms(self.pcm[0], end),
            voice=ms(self.audio.out[0], end),
            read=ms(self.result[0][1], self.tools[0][1]) if self.result else None,
        )
        if self.visuals:
            result.update(self.visuals.score(self.audio.out))
        if kind == "guide":
            result["correct"] = (
                result["tools"] == ["guide_control"]
                and result["states"] == ["ok"]
                and "导出" in raw
                and result.get("gaze", False)
                and not result["images"]
            )
        elif kind == "locate":
            result["correct"] = (
                result["tools"] == ["look_at_screen", "guide_image"]
                and result["states"] == ["image_attached", "ok"]
                and digits == expected
                and result.get("gaze", False)
            )
        elif expected:
            result.update(
                digit_count=len(digits),
                contains=expected in digits,
                previous=bool(self.previous and self.previous in digits),
                units=bool(re.search(r"[千百十]", raw)),
                button="导出" in raw,
                unsure=any(p in raw for p in ("没", "无法", "看不", "抱歉", "不清", "不能")),
            )
            self.previous = expected
            wanted = {
                "pointer": "inspect_pointer",
                "selection": "get_selection",
                "image": "look_at_screen",
                "zoom": "zoom_pointer",
            }
            result["correct"] = (
                result["tools"] == [wanted[kind]]
                and result["states"] == ["image_attached" if kind in ("image", "zoom") else "ok"]
                and result["images"] == int(kind in ("image", "zoom"))
                and digits == expected
                and (kind != "pointer" or "导出" in raw)
            )
        else:
            result["correct"] = not self.tools and "你好" in self.transcript
        print(self.route, json.dumps(result), flush=True)
        return result

    async def interrupt(self, expected=None):
        self.reset()
        image = expected is not None
        _, end = await self.audio.speak(self.clips["image_cut" if image else "long"])
        # A spoken preamble can precede the tool. Only interrupt an answer
        # after the screenshot and fresh model audio have both arrived.
        if image:
            await self.wait(
                lambda: (
                    self.images
                    and self.pcm
                    and self.audio.out
                    and self.pcm[-1] > self.images[0]
                    and self.audio.out[-1] > self.images[0]
                )
            )
        else:
            await self.wait(lambda: self.audio.out)
        await asyncio.sleep(0.45)
        # A preamble may still be playing after send_tool_response returns.
        # Give the model time to read the card before interrupting its count.
        deadline = monotonic() + 5.5
        await self.wait(
            lambda: (
                (not image or expected in spoken_digits(self.transcript) or monotonic() >= deadline)
                and monotonic() - self.audio.out[-1] < 0.03
            ),
            seconds=8,
        )
        read_current = image and expected in spoken_digits(self.transcript)
        self.transcript = ""
        start, cut_end = await self.audio.speak(self.clips["cut"])
        await self.wait(
            lambda: (
                self.completions
                and self.completions[-1] > cut_end
                and monotonic() - self.audio.out[-1] > 0.45
            )
        )
        # An interruption inherited from the previous question cannot be
        # used as the start of this question's late-audio measurement.
        cuts = [t for t in self.cuts if start <= t <= cut_end]
        clears = [t for t in self.cleared if start <= t <= cut_end]
        old = [t for t in self.audio.out if t < cut_end]
        new = [t for t in self.audio.out if t >= cut_end]
        result = dict(
            kind="image_cut" if image else "cut",
            first_pcm=ms(self.pcm[0], end),
            voice=ms(self.audio.out[0], end),
            interrupt=ms(cuts[0], start) if cuts else None,
            cleared=ms(clears[0], start) if clears else None,
            stop=max(0, ms(old[-1] + 0.02, start)) if old else None,
            late=sum(t > clears[0] + 0.020 for t in old) if clears else None,
            next=ms(new[0], cut_end) if new else None,
            interrupted=(
                len(self.cuts) == len(self.cleared) == 1 and bool(cuts and clears) and bool(new)
            ),
            acknowledged="好的" in self.transcript,
        )
        result["ok"] = result["interrupted"] and result["acknowledged"]
        if image:
            result["images"] = len(self.images)
            result["read_current"] = read_current
            result["preamble"] = self.audio.out[0] < self.images[0]
            result["sent"] = ms(self.images[0], end)
            result["after_image"] = ms(next(t for t in self.audio.out if t > self.images[0]), end)
            result["ok"] &= (
                read_current
                and [name for name, _ in self.tools] == ["look_at_screen"]
                and len(self.images) == 1
                and self.images[0] < start
            )
        else:
            result["ok"] &= not self.tools
        if self.visuals:
            result.update(self.visuals.score(self.audio.out, clears[0] if clears else None))
        print(self.route, json.dumps(result), flush=True)
        return result


async def run_cases(trial, requested):
    passed = True
    cases = deque(requested)
    while cases:
        kind = cases.popleft()
        try:
            if kind in ("cut", "image_cut"):
                if kind == "image_cut":
                    digits = str(1000 + secrets.randbelow(9000))
                    async with card("image", digits) as target:
                        await trial.share(target.window)
                        measurement = await trial.interrupt(digits)
                        trial.call.screen.share("")
                else:
                    measurement = await trial.interrupt()
                passed &= measurement["ok"] and not measurement["late"]
            elif kind == "chat":
                passed &= (await trial.question(kind))["correct"]
            else:
                digits = str(1000 + secrets.randbelow(9000))
                fixture = {"zoom": "pointer", "locate": "image"}.get(kind, kind)
                async with card(fixture, digits) as target:
                    await trial.share(target.window)
                    passed &= (await trial.question(kind, digits))["correct"]
                    while kind == "image" and cases and cases[0] == "image":
                        cases.popleft()
                        digits = str(
                            1000 + (int(digits) - 1000 + 1 + secrets.randbelow(8999)) % 9000
                        )
                        await target.change(digits)
                        passed &= (await trial.question(kind, digits))["correct"]
                    trial.call.screen.share("")
        except TimeoutError:
            trial.call.screen.share("")
            print(
                "timeout",
                kind,
                [t for t, _ in trial.tools],
                [s for s, _ in trial.result],
                len(trial.completions),
                len(trial.pcm),
                len(trial.audio.out),
                len(trial.cuts),
                flush=True,
            )
            # A model which skipped the screenshot can still be talking.
            # Wait for its turn to drain or abort this session.
            await trial.wait(
                lambda: (
                    trial.completions
                    and trial.completions[-1] > trial.audio.last_input
                    and (not trial.audio.out or monotonic() - trial.audio.out[-1] > 0.45)
                ),
                seconds=12,
            )
            passed = False
            break
    return passed


async def run(args, clips):
    passed = True
    groups = [args.routes] if args.switch else [[route] for route in args.routes]
    for first, *rest in groups:
        trial = Trial(clips, first == "rvc")
        if args.pet:
            from tests.live_visuals import Visuals

            trial.visuals = Visuals(trial)
        with ExitStack() as resources:
            if trial.visuals:
                resources.enter_context(trial.visuals)
            async with trial.connected():
                passed &= await run_cases(trial, args.cases)
                for route in rest:
                    await trial.select_route(route)
                    passed &= await run_cases(trial, args.cases)
        m = trial.playback.metrics
        passed &= not (m.queue_drops or m.server_dropped_samples or m.voice_failures)
    return passed


if __name__ == "__main__":
    logger.remove()
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--routes", nargs="+", choices=["original", "rvc"], default=["original", "rvc"]
    )
    parser.add_argument(
        "--cases",
        nargs="+",
        choices=[
            "chat",
            "guide",
            "locate",
            "zoom",
            "pointer",
            "selection",
            "image",
            "cut",
            "image_cut",
        ],
        default=["chat", "pointer", "selection", "image", "image", "cut"],
    )
    parser.add_argument("--switch", action="store_true", help="Use one call for all routes")
    parser.add_argument(
        "--pet", action="store_true", help="Show the real pet and guide during synthetic speech"
    )
    args = parser.parse_args()
    if not args.pet and set(args.cases) & {"guide", "locate"}:
        parser.error("Visual guidance requires --pet")
    try:
        passed = asyncio.run(run(args, speech()))
    except live.LiveError as error:
        raise SystemExit(str(error)) from None
    raise SystemExit(0 if passed else 1)
