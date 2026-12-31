# Butler V0.2 屏幕感知离线验收

本文保留 `2b2b881` 的基线记录。后续真实问答发现单独发送视频帧可能导致模型读到上一张图，当前版本已改为在工具结果中附上本次 JPEG。最新的在线问答、第二版变声、打断数据与复测方法见[真实 Gemini Live 验收](live-verification.md)。

2026-12-31 在本机 Windows、Python 3.13.9、Pipecat 1.19.0、Google Gen AI SDK 3.12.0 和 PySide6 Essentials 6.12.1 上核验。语音基线为 `c0c0603`。本轮未使用真实账号配额、麦克风、扬声器或训练音色。两组测试都使用模拟 Gemini WebSocket。

## 离线复测

在项目根目录运行，默认不会列出桌面窗口或读取屏幕。最终离线套件 122 项通过，0 项失败。Ruff 静态检查和格式检查通过。

```powershell
py -3.13 -m uv sync --locked
py -3.13 -m uv pip check --python .venv\Scripts\python.exe
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -m butler --check
```

| 检查 | 结果 |
| --- | --- |
| 安装和依赖 | 锁文件可用，91 个包通过兼容性检查。语音依赖版本未变。 |
| 语音和变声 | 原有 73 项测试通过。保留发音人、静音、插话、迟到音频、重拨、连接恢复和本地回环 VCClient 检查。 |
| [通话与屏幕](../tests/test_screen.py) | 使用实际 SDK 序列化握手、图像和工具回执。默认模型显式声明五个无参数 `BLOCKING` 工具。验证默认拒绝、取消指定 ID、并发调用、重复 ID、静音、停止、换窗、关闭、超时、断线和重拨。 |
| [窗口边界](../tests/test_windows.py)和[采集](../tests/test_window_capture.py) | 模拟密码、空选区、指针移动、遮挡、范围不明、锁屏、窗口身份改变、分辨率变化、透明像素和 GPU 超时。 |
| [读取进程](../tests/test_screen_worker.py) | 截图前后任一次安全检查失败都不输出图片。用休眠的 Python 解释器代替卡住的控件提供程序，验证取消会终止实际工作进程。 |
| [界面](../tests/test_ui.py)和[后台队列](../tests/test_desktop.py) | 测试授权、取消、换窗、停止、长标题、静音、断线、通话中关窗和资源释放。 |
| 本机配置检查 | 检测到密钥，未请求 Gemini。列出 26 个输入和 24 个输出条目，含不同驱动。测试时 18888、18889 两个端口均无 VCClient 监听。 |

## Windows 单窗口实测

以下命令会短暂显示三个同名且重叠的合成窗口，按测试进程提供的句柄读取。仅在 Windows 交互桌面上单独运行，默认测试不包含此项。测试不枚举其他应用、不保存图像。

```powershell
.\.venv\Scripts\python.exe -m pytest -qs tests/manual_screen.py
```

[实测脚本](../tests/manual_screen.py)使用真实的 UI Automation、Windows.Graphics.Capture、独立子进程、Pipecat 和 SDK。红、蓝两窗的多行文字符合预期，模拟连接收到的 JPEG 中心颜色分别正确，两个窗口均未混入上层绿色窗口的颜色。含密码框的第三个窗口拒绝整页文字和图片。关闭测试窗口后共享自动撤销。测试期间合成麦克风帧持续上行。

最后一轮两次截图用时分别为 1.357 秒和 1.365 秒。从注入工具调用计至模拟 WebSocket 收到 JPEG，包含子进程启动、控件检查、采集、编码及 SDK 序列化，不包含真实网络、云端推理、变声或听到回复的时间。样本量不足以估计日常延迟。

## 已修复的失败

- 基线临时接法会在收到取消后回传旧成功。现在先移除对应调用 ID，再取消任务。普通音频中断只负责清除旧语音。用户本地停止或静音时，仍在等待的有效请求最多收到无内容的拒绝状态。挂断、网络中断和服务端取消直接丢弃旧请求。
- 基线限流路径第二次没有发图却报告成功。现在最多同时采一张图，发送后至少间隔一秒。忙碌时不截图。只在 SDK 发送返回后回传 `transport_sent`。测试逐张解码核对 JPEG，并确认图片不进入变声或播放。
- 实测曾遇到图形采集释放后的崩溃和虚拟环境启动器与工作进程 PID 不一致。采集库保留到一次性工作进程退出，Windows 直接启动虚拟环境对应的解释器。修复后独立采集测试连续 10 次成功，完整实测通过。

实现依据包括 [Gemini Live 工具行为](https://ai.google.dev/gemini-api/docs/live-api/tools#async-function-calling)、[按 ID 取消](https://ai.google.dev/api/live#BidiGenerateContentToolCallCancellation)、[实时视频输入](https://ai.google.dev/gemini-api/docs/live-api/capabilities#send-video)、[Windows 单窗口采集](https://learn.microsoft.com/en-us/windows/win32/api/windows.graphics.capture.interop/nf-windows-graphics-capture-interop-igraphicscaptureiteminterop-createforwindow)、[UI Automation 线程模型](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading)和[采集库释放问题](https://github.com/robmikh/Win32CaptureSample/issues/99)。

## 基线阶段待测项

1. 用真实账号和无敏感内容的测试窗口验证中文闲聊不触发观察，指向按钮、选区、整页、图片各自触发合适工具。分两次显示独立随机数字卡，确认模型回答每次的新数字。客户端发送状态不能证明云端已读取或正确关联图片。
2. 用真实鼠标和前台焦点验证浏览器、编辑器及不同权限的应用。开发期间的控件实测使用自建 Qt 窗口，指针坐标和焦点对象由测试注入。还需覆盖多显示器混合缩放、锁屏、HDR 和不提供完整辅助功能信息的应用。
3. 依照 [V0.1 语音验收口径](verification.md)，对比纯语音、共享但未读取、调用截图时的出声与打断延迟、重连和 30 分钟稳定性。使用现有原声和第二版 RVC 分别试听，并核对 API 用量。
