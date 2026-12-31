# Butler 屏幕感知与电脑操作调研记录

核对日期为 2026-12-31。项目基线为 `c0c0603`。本页记录代码事实、外部资料和验证范围。下一轮实现步骤见[开发交接](screen-handoff.md)。

## 当前代码能做什么

[项目指引](../agent.md) 和 [同内容的另一份指引](../AGENTS%20.md) 将屏幕采集、系统控制和其他 Agent 调度列在 V0.1 之后。[README](../README.md) 描述现有原生通话和可选变声。仓库尚未注册桌面工具，也没有屏幕采集器。

| 入口 | 当前实现与接入影响 |
| --- | --- |
| [依赖声明](../pyproject.toml)、[版本锁](../uv.lock) | 本机为 Python 3.13.9、Pipecat 1.19.0、Google Gen AI SDK 3.12.0、PySide6 Essentials 6.12.1。检查时未安装 `winrt`、`mss`、`pywinauto`、`uiautomation` 或 `comtypes` |
| [配置](../butler/settings.py)、[配置示例](../.env.example) | 默认 `models/gemini-live-1`。`BUTLER_GEMINI_VOICE` 控制变声前的发音人。留空沿用默认值。实际模型可被环境变量覆盖 |
| [界面](../butler/ui.py)、[主线程与后台队列](../butler/__main__.py#L16-L62)、[通话管理](../butler/runtime.py) | Qt 主线程通过信号和命令队列连接后台 asyncio 循环。`Runtime._run` 每次创建一个 `LiveCall`。挂断、重拨与关窗都要覆盖新增资源 |
| [Gemini 适配](../butler/live.py#L66-L137) | 视频初始暂停。`AUDIO` 指回复形式，允许另行发送视觉输入。双向语音转写都关闭。首次握手后初始化 `LLMContext()`，已有滑动窗口压缩与会话恢复 |
| [输入](../butler/live_audio.py#L42-L99)、[音频管线](../butler/live.py#L268-L290) | `Microphone`、`_Gemini`、`Playback`、`Speaker` 依次处理音频。麦克风 16 kHz，原生回复 24 kHz。`CaptureGate` 只管麦克风，静音不会自动拦截未来的图像或工具结果 |
| [中断消息](../butler/live.py#L163-L193)、[播放](../butler/playback.py#L224-L263)、[本地变声](../butler/rvc.py) | `_discard` 丢弃中断后的残余模型内容。`live_turn` 标识回复。断线也会产生 `InterruptionFrame`。`Playback` 清理播放与变声缓存，未管理桌面任务 |
| [模拟连接](../tests/fake_live.py)、[Live 测试](../tests/test_live.py)、[运行时测试](../tests/test_runtime.py)、[关窗测试](../tests/test_desktop.py) | 已能模拟握手、原声、插话、断网重连、重拨、RVC 与退出。新增工具可沿用真实 SDK 和模拟 WebSocket |

## Gemini Live 和 Pipecat

### 工具调用与取消

[Gemini Live 1](https://ai.google.dev/gemini-api/docs/models/gemini-live-1) 支持语音、视觉输入和工具调用。Butler 使用 `BidiGenerateContent`。模型通过工具描述、系统指令、用户语音和已有上下文选择是否发起调用。未提供的窗口、选区和鼠标位置不会自动进入模型上下文。若工具把本地读到的文字传给模型，这些文字也离开了本机。

- [Google 工具调用说明](https://ai.google.dev/gemini-api/docs/live-api/tools#async-function-calling) 说明 `gemini-live-1` 默认使用 `NON_BLOCKING`。默认或 `MINIMAL` 思考模式可显式声明 `BLOCKING`。`LOW`、`MEDIUM`、`HIGH` 只允许非阻塞函数。此结论仅针对所列模型和协议。
- 在该模型的 `BidiGenerateContent` 连接中，只有默认或 `MINIMAL` 模式下显式声明 `BLOCKING` 的函数才可能收到 `tool_call_cancellation`。消息携带要取消的调用 ID，见 [Live 协议](https://ai.google.dev/api/live#BidiGenerateContentToolCallCancellation)。本地停止不能依赖这条消息。
- [Pipecat 服务配置](https://docs.pipecat.ai/api-reference/server/services/s2s/gemini-live) 支持构造时传入 `tools=`。[1.19.0 的声明逻辑](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/services/google/gemini_live/llm.py#L570-L638) 会按识别出的模型版本设置行为。处理器的 `cancel_on_interruption=True` 与握手中显式声明 `BLOCKING` 是两个不同设置。
- [工具分发](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/services/google/gemini_live/llm.py#L2289-L2317) 按函数名和调用 ID 运行处理器。[结果处理](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/services/google/gemini_live/llm.py#L1075-L1106) 将 `result_callback` 的结果转为 JSON，再经 [SDK 的 `send_tool_response`](https://github.com/googleapis/python-genai/blob/v3.12.0/google/genai/live.py#L356-L416) 发送。当前管线可直接回传结构化结果，不需要为此开启转写。
- [服务器消息处理](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/services/google/gemini_live/llm.py#L1663-L1731) 在 `interrupted` 时广播中断，在 `tool_call` 时分发函数。该段未按 `tool_call_cancellation.ids` 取消工具。回合结束、工具结束、用户主动停止属于不同事件。观察到的行为见下方实验。

### 视频和响应顺序

[实时视频说明](https://ai.google.dev/gemini-api/docs/live-api/capabilities#send-video) 给出每秒最多一帧的输入限制。[Pipecat 1.19.0 的视频路径](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/services/google/gemini_live/llm.py#L1984-L2008) 在暂停、断开、未就绪或与前帧间隔不足一秒时直接返回。`InputImageRawFrame` 需要原始像素、尺寸和像素格式。服务再编码为 JPEG，交给 [SDK 的 `send_realtime_input`](https://github.com/googleapis/python-genai/blob/v3.12.0/google/genai/live.py#L251-L355)。把 JPEG 字节填成 RGB 像素会破坏输入。

工具结果和视频是两条消息。现有 Pipecat 回调路径不会把 JSON 中的一串图片数据自动变成模型可见的图像。发送视频后再回传状态是可测的候选方案，本地发送顺序不能证明云端已将图像绑定到本次问题。单纯等待固定毫秒数也不能证明这一点。

[会话管理文档](https://ai.google.dev/gemini-api/docs/live-api/session-management) 说明未开启上下文压缩时，音视频会话存在较短的时长限制。现有压缩和连接恢复配置仍有价值。恢复云端会话不代表本地共享授权也应恢复。

## 本次离线实验

现有测试套件通过 73 项，Ruff 静态检查和格式检查通过。[旧验收记录](verification.md) 中的 71 项属于 2026-12-29 的版本。本次额外实验使用临时内存替身，未写入测试套件，不包含在 73 项里。

实验在当前虚拟环境中运行 `LiveCall`，用 `FakePortAudio` 和 `FakeWebSocket` 代替硬件与网络。仅在测试进程内为 `GeminiLiveLLMService` 构造函数注入工具。没有连接 Gemini、采集桌面或控制电脑。

| 实验 | 输入与复现条件 | 观察结果 |
| --- | --- | --- |
| 普通工具 | 构造时传 `FunctionSchema` 列表，调用 `register_function(..., cancel_on_interruption=True)`。模拟 `toolCall.functionCalls`，传入 `get_context` 和 ID `t1` | 握手有函数名，没有显式 `behavior`。回调返回模拟对象，`tool_response.functionResponses` 中名称和 ID 一致 |
| 显式等待 | 改用原生 `function_declarations` 字典，声明 `behavior=BLOCKING` | 模拟握手中出现 `BLOCKING`。真实服务器是否接受具体配置仍待测 |
| 取消后迟到 | 模拟 ID `slow` 的处理器等待 `asyncio.Event`。发送 `toolCallCancellation.ids=["slow"]`，再发送 `serverContent.interrupted=true`。确认适配器已处理两条消息且下游收到中断帧后释放等待 | 仍收到 ID 为 `slow` 的成功响应。单独发送取消消息的实验也能复现。此结论限于本次临时接法 |
| 视频限流 | 直接测试 `_send_user_video`。暂停时投递合成 RGB 帧，解除暂停后连续投递两帧 | 暂停时零帧。连续两帧只发出一帧。此实验没有覆盖正式采集器 |
| 工具请求图像 | 在模拟 `look_at_screen` 中先调用上述视频方法，再回传固定成功对象。一秒内请求两次 | 首次收到可解码的 12 × 9 JPEG，随后收到工具结果。第二次只收到结果。模拟下行音频仍可播放。正常返回不足以判断图片已发送 |

待实测的重点是中文语音能否选择合适工具、截图能否对应当前问题、切换目标时是否越界、实机插话延迟和实际 API 消耗。离线测试只验证客户端行为。

## 六个参考项目

以下链接固定到本次阅读的提交。仅检查源码、说明与测试用例，未安装或运行这些项目。各项目的阈值属于其自身实现。

| 项目与协议 | 源码证据 | 对 Butler 的启发 |
| --- | --- | --- |
| OpenDive · MIT | [窗口选择与旧画面校验](https://github.com/elreco/opendive/blob/0839ab0cedda9977e1c4d54dc6e49e72c658d222/app/cua-live.js#L268-L347)、[回执](https://github.com/elreco/opendive/blob/0839ab0cedda9977e1c4d54dc6e49e72c658d222/app/cua-live.js#L367-L400)、[审批中断测试](https://github.com/elreco/opendive/blob/0839ab0cedda9977e1c4d54dc6e49e72c658d222/test/cua-live.test.js#L314-L414) | 把目标绑定到窗口和画面。区分输入已送出、界面已改变、任务已完成。审批后重新验证 |
| Jarvis · MIT | [后台采样](https://github.com/Slim-Hady/Jarvis/blob/458eead5a7361731979f636182c11b8156fcf593/src-tauri/src/live_voice.rs#L376-L406)、[验证图与回执顺序](https://github.com/Slim-Hady/Jarvis/blob/458eead5a7361731979f636182c11b8156fcf593/src-tauri/src/live_voice.rs#L1380-L1401)、[任务管理](https://github.com/Slim-Hady/Jarvis/blob/458eead5a7361731979f636182c11b8156fcf593/src-tauri/src/jobs.rs#L166-L259) | 后台路径每 3 秒比较缩略图，变化值达到 1.5 才发。该策略可供持续观察参考。回传前等待 120 毫秒是项目取值 |
| Wind · MIT | [灰度缩略图](https://github.com/anshkumarjain2/skywindows-voice/blob/a95cbba83d122518dc839c1351e9d809c52650be/src/windows_wind/screen.py#L31-L78)、[按活动发送](https://github.com/anshkumarjain2/skywindows-voice/blob/a95cbba83d122518dc839c1351e9d809c52650be/src/windows_wind/live.py#L713-L761)、[取消队列](https://github.com/anshkumarjain2/skywindows-voice/blob/a95cbba83d122518dc839c1351e9d809c52650be/src/windows_wind/live.py#L555-L581)、[循环检测](https://github.com/anshkumarjain2/skywindows-voice/blob/a95cbba83d122518dc839c1351e9d809c52650be/src/windows_wind/live.py#L880-L918)、[插话测试](https://github.com/anshkumarjain2/skywindows-voice/blob/a95cbba83d122518dc839c1351e9d809c52650be/tests/test_live.py#L385-L450) | Python 实现与现有工程接近。常规帧按变化过滤，用户请求和操作验证单独处理。取消时同时清理任务与队列 |
| GLIDE · MIT | [控件查询与截图选择](https://github.com/YajatArora7518/GLIDE/blob/46be1646caffacb2eef439e0602e8ed6a7a4b261/GLIDE/Automation/Tools.cs#L340-L375)、[选区和控件执行](https://github.com/YajatArora7518/GLIDE/blob/46be1646caffacb2eef439e0602e8ed6a7a4b261/GLIDE/Automation/UiaHelper.cs#L366-L426)、[轮次取消](https://github.com/YajatArora7518/GLIDE/blob/46be1646caffacb2eef439e0602e8ed6a7a4b261/GLIDE/Live/LiveClient.cs#L192-L222) | 明确请求图片或命名控件少于 12 个时补图。控件数量不能保证内容可读。浏览器无明显变化时补点的做法有重复提交风险 |
| Dive Makeup · Apache-2.0 | [只读指引](https://github.com/web-casa/divemakeup/blob/666b6ad23f61c667f738ae33dd419b8880d246d2/README.zh-CN.md#L71-L82)、[中文指代](https://github.com/web-casa/divemakeup/blob/666b6ad23f61c667f738ae33dd419b8880d246d2/internal/decision/grounding/deictic.go#L115-L150)、[窗口绑定](https://github.com/web-casa/divemakeup/blob/666b6ad23f61c667f738ae33dd419b8880d246d2/internal/broker/observe_guard.go#L189-L239)、[Windows 用户接管](https://github.com/web-casa/divemakeup/blob/666b6ad23f61c667f738ae33dd419b8880d246d2/internal/platform/takeover/windows_watcher.go#L147-L240) | 区分“这个”和“整页”。先指引再代操作。限制一次观察可授权的目标，区分用户输入与程序注入的事件 |
| Opensky · MIT | [语音输入和文字回复](https://github.com/saadkamal/opensky/blob/5a99f75c46dd0f80e3e13f8b35ebadc15e056ae8/README.md#L320-L332)、[实时采样](https://github.com/saadkamal/opensky/blob/5a99f75c46dd0f80e3e13f8b35ebadc15e056ae8/app/gemini.js#L77-L139)、[目标变化](https://github.com/saadkamal/opensky/blob/5a99f75c46dd0f80e3e13f8b35ebadc15e056ae8/test/gemini.test.js#L214-L272)、[重复调用](https://github.com/saadkamal/opensky/blob/5a99f75c46dd0f80e3e13f8b35ebadc15e056ae8/test/gemini.test.js#L1228-L1252)、[图片中断用例](https://github.com/saadkamal/opensky/blob/5a99f75c46dd0f80e3e13f8b35ebadc15e056ae8/test/gemini.test.js#L1779-L1808) | 保留请求时的目标。新调用 ID 也可能重复同一操作。图片相关中断是该项目覆盖的情形，是否在 Butler 出现需实测 |

## Windows 实现边界

- [Windows.Graphics.Capture](https://learn.microsoft.com/en-us/windows/apps/develop/media-authoring-processing/screen-capture) 支持系统选择器、单窗口与显示器采集。Python 3.13 接入、Qt 窗口句柄和图像格式转换尚未验证。[Qt 的 `grabWindow`](https://doc.qt.io/qt-6/qscreen.html#grabWindow) 可能采到遮挡窗口的内容，不能单独满足只共享指定窗口的承诺。
- [UIA 控件模式](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-controlpatternsoverview) 与 [TextPattern.GetSelection](https://learn.microsoft.com/en-us/dotnet/api/system.windows.automation.textpattern.getselection?view=windowsdesktop-10.0) 取决于目标应用的支持。空选区可能是零长度文本范围。[密码字段属性](https://learn.microsoft.com/en-us/dotnet/api/system.windows.automation.automationelement.automationelementinformation.ispassword?view=windowsdesktop-10.0) 只覆盖能正确暴露属性的控件。
- [UIA 线程说明](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-threading) 建议使用不持有窗口的专用 COM 多线程单元线程。[屏幕缩放说明](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-screenscaling) 指出 UIA 使用物理坐标。Qt 标注和局部截图须保留各屏幕原点、缩放比与裁剪偏移。
- [Cua Driver 平台支持](https://cua.ai/docs/cua-driver/concepts/platform-support) 列出 Windows 支持和受限场景。[SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput) 受 Windows 完整性级别约束。二者均未在 Butler 验证。后续可按相同任务对照原生 UIA 与 Cua Driver。
- [Google 电脑操作安全建议](https://ai.google.dev/gemini-api/docs/computer-use) 涵盖屏幕中的诱导指令与用户确认。该文档描述独立的电脑操作产品。Butler 使用自定义 Live 工具时，仍由本地应用落实授权、范围和结果复核。
