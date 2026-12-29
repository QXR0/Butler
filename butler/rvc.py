"""Local VCClient v3 (server API v1) REST control and mono PCM audio."""

import asyncio
import json
import math
import re
import ssl
import struct
from contextlib import suppress

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, WebSocketException

DEFAULT_URL = "http://127.0.0.1:18888"
# Plain HTTP on numeric loopback only. Avoid reloading the platform CA bundle
# on every stream reset. Keep certificate verification required for any TLS.
_HTTP_CONTEXT = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_HEADER = struct.Struct("<IIQQ")
_ROUTE = {"input": "ws", "output": "ws", "monitor_device": None}
_BUSY = "VCClient 正在使用中，请先停止其他变声会话。"
_BAD_RESPONSE = "VCClient 返回的数据格式不符，请检查是否为 v3 版。"
_DISCONNECTED = "VCClient 音频连接已断开。"


class VoiceError(RuntimeError):
    """A local, user-facing message. Never expose response bodies or raw exceptions."""


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise VoiceError(_BAD_RESPONSE)
    return value


def _check_route(value: object) -> None:
    route = _object(value)
    if not _ROUTE.items() <= route.items():
        raise VoiceError("VCClient 输入和输出必须为 WebSocket，且需关闭额外的监听设备。")


def _audio_frame(message: str | bytes) -> tuple[int, int, int, bytes]:
    if isinstance(message, str):
        raise VoiceError("VCClient 报告音频流错误，请检查模型或减小负载。")
    if len(message) < _HEADER.size:
        raise VoiceError("VCClient 音频帧头不完整。")
    seq, samples, input_end, dropped = _HEADER.unpack_from(message)
    if not samples or len(message) != _HEADER.size + 2 * samples:
        raise VoiceError("VCClient 音频帧长度不符。")
    return seq, input_end, dropped, message[_HEADER.size :]


async def _rest(http: httpx.AsyncClient, method: str, path: str, **kwargs) -> dict:
    try:
        response = await http.request(method, path, **kwargs)
        response.raise_for_status()
        return _object(response.json())
    except httpx.HTTPStatusError as exc:
        reason = {
            401: "VCClient 需要授权，请使用仅限本机的默认 v3 实例。",
            403: "VCClient 拒绝了本机连接，请检查服务设置。",
            404: "未找到音色或接口，请确认 VCClient v3 并刷新音色列表。",
            409: "请在 VCClient 中检查音色、共享模型下载状态及其他占用。",
            422: "当前变声后端不可用，请在 VCClient 中检查 DirectML 或改用 CPU。",
        }.get(exc.response.status_code, "VCClient 请求失败，请检查服务和模型状态。")
        raise VoiceError(reason) from None
    except httpx.HTTPError:
        raise VoiceError("无法连接本机 VCClient v3，请启动服务并检查端口。") from None
    except ValueError:
        raise VoiceError(_BAD_RESPONSE) from None


async def _models(http: httpx.AsyncClient) -> list[tuple[str, str]]:
    rows = (await _rest(http, "GET", "models")).get("models")
    if not isinstance(rows, list):
        raise VoiceError(_BAD_RESPONSE)
    models = []
    for row in rows:
        model_id = _object(row).get("id")
        name = row.get("name")
        # v3 rejects RVC v1 and training checkpoints during import. Its Model
        # metadata has no version field. Ignore any explicitly incompatible entry.
        if row.get("version", "v2") not in ("v2", 2, "2"):
            continue
        if not isinstance(model_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", model_id):
            raise VoiceError(_BAD_RESPONSE)
        if not isinstance(name, str):
            raise VoiceError(_BAD_RESPONSE)
        models.append((model_id, name.strip() or model_id))
    return models


class VoiceClient:
    """Maintain one exclusive /ws/audio connection. Run send and receive concurrently."""

    def __init__(self, base_url: str = DEFAULT_URL):
        match = re.fullmatch(
            r"http://(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", base_url
        )
        if not match or not 1 <= int(match[2] or 80) <= 65535:
            raise VoiceError("VCClient 地址必须是本机 HTTP 地址，例如 http://127.0.0.1:18888。")
        self._host = "::1" if match[1] == "[::1]" else "127.0.0.1"
        self._address = f"{match[1].replace('localhost', '127.0.0.1')}:{match[2] or 80}"
        self._lock = asyncio.Lock()
        self._socket: ClientConnection | None = None
        self._session: int | None = None
        self._progress = asyncio.Event()
        self._rate = self._seq = self._latency = 0
        self.chunk_samples = self.sent_samples = self.input_end = self.dropped_samples = 0

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://{self._address}/api/v1/",
            trust_env=False,
            timeout=2,
            verify=_HTTP_CONTEXT,
        )

    async def list_models(self) -> list[tuple[str, str]]:
        async with self._http() as http:
            return await _models(http)

    async def open(self, model_id: str, sample_rate: int = 24000) -> None:
        if not 8000 <= sample_rate <= 192000 or sample_rate % 100:
            raise VoiceError("VCClient 采样率应在 8000 到 192000 Hz 之间且为 100 的倍数。")
        async with self._lock:
            await self._close()
            try:
                async with self._http() as http:
                    await self._open(http, model_id, sample_rate)
            except BaseException:
                await self._close()
                raise

    async def _open(self, http: httpx.AsyncClient, model_id: str, rate: int) -> None:
        if model_id not in dict(await _models(http)):
            raise VoiceError("未找到所选音色，请在 VCClient 中导入 RVC v2 推理模型并刷新。")
        status = await _rest(http, "GET", "status")
        if status.get("ws") or status.get("state") in ("running", "loading"):
            raise VoiceError(_BUSY)

        try:
            # Claim the server's single-client slot before mutating its settings.
            # Pin host and bypass system proxies, including on any WS redirect.
            self._socket = await connect(
                f"ws://{self._address}/ws/audio",
                host=self._host,
                proxy=None,
                compression=None,
                max_queue=4,
                open_timeout=2,
                close_timeout=0.5,
                ping_interval=5,
                ping_timeout=3,
            )
            route = await _rest(http, "PUT", "route?wait_ms=1500", json=_ROUTE)
            _check_route(route.get("route"))
            selected = await _rest(http, "POST", f"models/{model_id}/select?wait_ms=1500")
            if selected.get("selected") != model_id:
                raise VoiceError("VCClient 未选中指定音色，请刷新后重试。")
            settings = _object(selected.get("settings"))
            if _object(settings.get("global")).get("passthrough") is not False:
                raise VoiceError("请在 VCClient 中关闭原声直通（passthrough）后重试。")
            session = await self._hello(self._socket, rate)
        except InvalidStatus as exc:
            raise VoiceError(_BUSY if exc.response.status_code == 409 else _BAD_RESPONSE) from None
        except (WebSocketException, OSError, ValueError):
            raise VoiceError("无法建立 VCClient 音频连接，请检查 v3 服务和端口。") from None

        self._session = session
        result = await _rest(http, "POST", "start?wait_ms=15000", timeout=16)
        status = _object(result.get("status"))
        if result.get("settled") is not True or status.get("state") != "running":
            raise VoiceError("VCClient 启动失败或超时，请检查共享模型和推理后端。")
        _check_route(status.get("route"))
        ws = _object(status.get("ws"))
        engine = _object(status.get("engine"))
        if (
            status.get("model") != model_id
            or engine.get("model") != model_id
            or ws.get("session") != session
            or status.get("monitor_device") is not None
            or any(
                obj.get(key) != rate
                for obj in (engine, ws)
                for key in ("in_sample_rate", "out_sample_rate")
            )
        ):
            raise VoiceError("VCClient 正在使用的音色、路由或采样率与协商结果不一致。")
        chunk = engine.get("chunk_sec")
        latency = engine.get("latency_sec")
        if not isinstance(chunk, (int, float)) or not 0.01 <= chunk <= 2:
            raise VoiceError(_BAD_RESPONSE)
        if not isinstance(latency, (int, float)) or not 0 <= latency <= 3:
            raise VoiceError(_BAD_RESPONSE)
        self._rate = rate
        self._latency = math.ceil(rate * latency)
        self.chunk_samples = round(rate * chunk)
        self.sent_samples = self.input_end = self.dropped_samples = self._seq = 0

    @staticmethod
    async def _hello(ws: ClientConnection, rate: int) -> int:
        audio = {"sample_rate": rate, "out_sample_rate": rate, "format": "i16", "out_format": "i16"}
        async with asyncio.timeout(3):
            await ws.send(json.dumps({"type": "hello", "channels": 1, **audio}))
            message = await ws.recv()
        if not isinstance(message, str):
            raise VoiceError(_BAD_RESPONSE)
        ready = _object(json.loads(message))
        if (
            ready.get("type") != "ready"
            or ready.get("channels", 1) != 1
            or not audio.items() <= ready.items()
            or not isinstance(ready.get("session"), int)
            or ready.get("frame_header")
            != "u32 seq, u32 n_samples, u64 input_end, u64 dropped (little endian, 24 bytes), then PCM"
        ):
            raise VoiceError("VCClient 未接受单声道 PCM16 音频协议，请核对服务版本。")
        _check_route(ready.get("route"))
        return ready["session"]

    async def send(self, pcm: bytes) -> None:
        if not pcm or len(pcm) % 2:
            raise VoiceError("变声输入必须是完整的 PCM16 音频。")
        ws = self._socket
        if not ws or not self._rate:
            raise VoiceError(_DISCONNECTED)
        try:
            while pcm:
                # Bound server-side backlog as well as the caller's queue. VCClient
                # drops old samples if a fast Gemini burst outruns inference.
                if ws is not self._socket:
                    raise VoiceError(_DISCONNECTED)
                room = self.chunk_samples - (self.sent_samples - self.input_end)
                if room <= 0:
                    self._progress.clear()
                    await asyncio.wait_for(self._progress.wait(), 3)
                    continue
                block, pcm = pcm[: 2 * room], pcm[2 * room :]
                self.sent_samples += len(block) // 2
                await asyncio.wait_for(ws.send(block), 3)
        except TimeoutError:
            raise VoiceError("VCClient 处理超时，请检查推理后端。") from None
        except (WebSocketException, OSError):
            raise VoiceError(_DISCONNECTED) from None

    async def flush(self) -> None:
        """Pad an unfinished chunk, including the engine delay, at a normal turn end."""
        if not self._rate:
            raise VoiceError(_DISCONNECTED)
        count = self._latency + (-(self.sent_samples + self._latency) % self.chunk_samples)
        if count:
            await self.send(bytes(2 * count))

    async def receive(self) -> tuple[bytes, int]:
        ws = self._socket
        if not ws or not self._rate:
            raise VoiceError(_DISCONNECTED)
        try:
            message = await ws.recv()
        except (WebSocketException, OSError):
            raise VoiceError(_DISCONNECTED) from None
        if ws is not self._socket:
            raise VoiceError(_DISCONNECTED)
        seq, end, dropped, pcm = _audio_frame(message)
        if (
            seq != self._seq
            or not self.input_end < end <= self.sent_samples
            or not self.dropped_samples <= dropped <= end
        ):
            raise VoiceError("VCClient 音频序号或采样位置异常。")
        self._seq = (seq + 1) & 0xFFFFFFFF
        self.input_end = end
        self.dropped_samples = dropped
        self._progress.set()
        return pcm, self._rate

    async def close(self) -> None:
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        ws, self._socket = self._socket, None
        self._rate = 0
        self._progress.set()
        if ws is None:
            return
        try:
            if self._session is not None:
                session, self._session = self._session, None
                with suppress(VoiceError):
                    async with self._http() as http:
                        if ws.close_code is not None:
                            # A disconnected server can already have a new owner.
                            status = await _rest(http, "GET", "status", timeout=0.4)
                            current = status.get("ws")
                            if current and _object(current).get("session") != session:
                                return
                            _check_route(status.get("route"))
                        await _rest(http, "POST", "stop?wait_ms=350", timeout=0.6)
        finally:
            with suppress(WebSocketException, OSError):
                await ws.close()
