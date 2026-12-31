# Butler · Windows 中文语音通话

V0.1 让你戴上耳机直接与 Gemini Live 对话，支持连续交谈、插话、静音和挂断。只用原声时无需安装变声服务。可选的本机 VCClient v3 能将 Gemini 的回复转换成已获授权的 RVC v2 音色。

**当前验证范围**　已完成 Windows 离线集成测试。真实 Gemini 账号、30 分钟通话和 RVC 听感尚待实测。详见[验收记录和复测方法](docs/verification.md)。

![Butler 待机界面，使用模拟的设备和音色列表](docs/preview.png)

## 在这台电脑上启动

1. 在项目根目录的 `.env` 中填写 `GOOGLE_API_KEY`，保存为 UTF-8。已有可用环境变量时可跳过。密钥只放本机。
2. 双击 `Butler.cmd`，或在项目目录的 PowerShell 里运行 `.\.venv\Scripts\python.exe -m butler`。改过配置后在待机界面点「刷新」。
3. 选择麦克风和耳机，先保持「本地变声」关闭。默认优先显示系统默认设备。同一设备可能列出多个驱动，建议先试 MME。
4. 点击「开始通话」才会打开音频设备。显示「已接通」后说话，语音将发送到 **Gemini 云端**，可能消耗 API 配额。模型回答时可以直接插话。「静音」暂停上行语音，「挂断」或关窗会终止会话并释放设备。

### 首次在另一台 Windows 电脑安装

使用 64 位 Python 3.13。项目用 `uv.lock` 锁定依赖，以下 PowerShell 命令从项目根目录运行，无需激活虚拟环境。

```powershell
py -3.13 -m pip install --user uv==0.14.0
py -3.13 -m uv sync --locked
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
notepad.exe .env
```

保存配置后执行以下命令。第一条只读本机配置、设备列表和本机音色，不打开录音流或请求 Gemini。

```powershell
.\.venv\Scripts\python.exe -m butler --check
.\.venv\Scripts\python.exe -m butler
```

| 配置项 | 默认值与用途 |
| --- | --- |
| `GOOGLE_API_KEY` | 必填。使用具备 Live 权限的 [Gemini API 密钥](https://aistudio.google.com/apikey)。 |
| `GEMINI_LIVE_MODEL` | `models/gemini-live-1`，与锁定的 Pipecat 默认值一致。模型或账号不支持时显示错误。 |
| `BUTLER_GEMINI_VOICE` | 可选的 Gemini 预设发音人，例如 `Aoede`。留空沿用 Pipecat 默认的 `Charon`。此项决定变声前的回复声音，RVC 音色仍在窗口内选择。 |
| `VCCLIENT_URL` | `http://127.0.0.1:18888`，仅允许本机 HTTP 地址。 |

非空环境变量优先于根目录 `.env`。刷新会重新读取文件。若修改文件后仍提示鉴权失败，请检查启动进程的同名环境变量。

## 可选的本地变声

1. 按 [w-okada VCClient v3 说明](https://github.com/w-okada/voice-changer/blob/v.3/README_zh.md) 准备本机服务。通过 VCClient 界面导入本人或已授权的 **RVC v2 推理用** `.pth`，可配套 `.index`。不要使用训练检查点。完成共享模型下载，关闭原声直通（passthrough）。Windows 优先选择 DirectML，再用 CPU 对照。
2. 保持服务在线并停止其他转换或音频客户端。使用默认的仅本机、无需令牌的实例。Butler 不会接管正在运行的其他转换。选择变声时，它会在 VCClient 中切换并保留所选音色和双向 WebSocket 路由，关闭额外监听输出。
3. 在 Butler 待机时点「刷新」，选择注册音色，打开「本地变声」。看到「变声已开启」再开始测试。也可以在通话中切换。切换会丢弃当前回复的余音，下一轮使用新音色。
4. 变声故障时回复播放暂停，麦克风、静音和挂断仍可用。选择「重试」或「切回原声」后开始下一轮。挂断后恢复原声待机。

## 故障排查

| 现象 | 操作 |
| --- | --- |
| 无设备、无法打开或设备断开 | 在 Windows 声音设置和隐私设置中检查桌面应用麦克风权限，插好耳机后刷新，换用支持 16 kHz 输入、24 kHz 输出的驱动。 |
| 鉴权、配额或模型错误 | 核对 API 密钥、项目配额和账号可用的 Live 模型。修正后刷新并手动重拨。应用不会切换到文字播报。 |
| 网络中断 | 已接通的会话会尝试有限次数的连接恢复。挂断可取消恢复。失败后手动重拨。 |
| 未找到音色 | 检查 v3 服务端口、导入的推理模型和是否有其他客户端占用。没有音色也能开始原声通话。 |
| 断字、积压或卡顿 | 保持设备和网络不变对比原声，查看本机计数并核对 VCClient 的推理后端、分块和性能面板。 |

## 数据和实现

- PySide6 只负责界面。后台 asyncio 循环运行 Pipecat 本地音频传输和 `GeminiLiveLLMService`。麦克风以 16 kHz 单声道 PCM16 上行，Gemini 的 24 kHz 原生音频只走原声或变声中的一路。没有独立 ASR、TTS、摄像头或屏幕采集。
- 每次通话有独立的播放处理器。回复编号、打断标记与变声连接代次共同拦截迟到帧。变声发送队列最多容纳 50 个 40 ms 音频块，超限丢弃最旧块并计数。收到插话时清除播放缓存，变声通道重新连接后才接收新音频。
- `logs/calls.jsonl` 每次通话追加一条本机计时和计数记录，默认不保存录音、逐字稿、回复内容、请求体或密钥。可随时删除该文件。软件计时范围见[验收说明](docs/verification.md#计时口径)。
- 与版本有关的接入点见 [Pipecat Gemini Live](https://docs.pipecat.ai/api-reference/server/services/s2s/gemini-live)、[Google 会话管理](https://ai.google.dev/gemini-api/docs/live-session)、[实时音频与插话](https://ai.google.dev/gemini-api/docs/live-guide)和[本次核对的 VCClient v3 协议](https://github.com/w-okada/voice-changer/blob/dee52c3e4cd7ac5965ae2400a0812729535fff15/src/apps/vcclient-server/docs/api.md)。升级依赖时应重新验证这些接口。

## 离线检查

测试使用模拟的 Gemini WebSocket、音频硬件和回环 VCClient 服务，默认不消耗真实 API 配额。

```powershell
py -3.13 -m uv sync --locked
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
```
