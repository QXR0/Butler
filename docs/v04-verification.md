# Butler V0.4 本机验收

2026-12-31，Windows 11，RTX 5070 Ti Laptop 12 GB，屏幕缩放 125%。沿用 Python 3.13.9、PySide6 Essentials 6.12.1、Pipecat 1.19、Google Gen AI SDK 3.12、VCClient 3.0.5。变声使用本机 18889、A40（`a-astraf0-40`）及已有参数，Gemini Live 使用 Leda。未改动模型、训练目录、全局语音配置或密钥。

## 当前交付

- 从 `feature/screen-live-validation` 的 `4cdd656` 创建 `feature/butler-v04`，在独立 worktree 并行开发。窗口读取为 `136d796`、`b8b23b6`、`7271052`，单窗驱动优化为 `cd9964c`。标注层为 `5555658`，工具与主窗口集成为 `9439ca9`。播放联动为 `dbfddb5`，手办渲染为 `8b5d230`、`53105ac`。只在本机提交。
- 按用户最后提供的手办图，用内置 imagegen 制作带独立头发和身体的透明图集。本机默认 `models/hitori-figure/model.json`。琴盒、后发、身体与前发按遮罩叠放，头颈转动、眼睑、瞳孔、嘴部和脸颊各自控制。手与身体共用图层，指引时靠视线和身体朝向配合。当前为具有手办质感的二维桌宠，不能自由旋转查看背面。
- [角色包规范](pet-models.md) 说明校验与切换。本机还保留 `models/hitori-q/` 的插画和 `models/hitori/` 的全身版。三个目录内的 `parts.png`、`model.json` 及内置工具使用的 `prompt.txt` 均由 Git 忽略。重新克隆只包含通用渲染代码和小岚。

## V0.2.1 单窗口读取

更新前在一条真实原声连接中测试，连续换图 2/2 读对，复合读图和打断 1/1 完成，未复现历史的漏调工具或读图前开场白。保留 [V0.2 历史失败与计时](live-verification.md)。现在明确要求重复提问、读图再解释时每次获取新证据。工具成功、图片发送和回答匹配分别核验。没有另开视频流。

| 测量 | 本机结果 |
| --- | --- |
| 单窗驱动对照 | 同一 HWND 中依次换六张 550 × 240 数字卡，每张交替顺序比较两种驱动。两轮共 24 次，全部取图成功，同一张卡的两份 JPEG 逐字节相同。第二轮硬件总耗时中位 1530.81 ms，WARP 为 881.16 ms，降 42.4%。只在初始化资源失败且没有拒绝权限时尝试同一窗口的硬件设备。 |
| 定位与缩放 | 初测 UIA 中心偏差 212 px。单次读取进程启用 Per Monitor V2 后，在 1300 × 850 物理像素窗口实测偏差 0.5 px。读取多行编辑区通过。 |
| 局部图 | 指针稳定时真实采集 960 × 640，验证裁剪原点及指定像素。一次耗时 875.45 ms，启动、预检、采集、编码、复核、传输和退出分别为 131.19、248.00、353.16、58.31、26.03、58.76 ms。只将局部图编码发送，WGC 在隔离进程中临时获得授权窗口的帧。 |
| 整窗图 | 同一窗口一次耗时 867.90 ms。另用两个重叠合成窗口，模拟 SDK 接收 JPEG 耗时 958、979 ms。中心颜色正确，上方遮挡窗口未混入，密码窗口被拒绝。 |
| 浏览器 | 临时独立 Chrome 159 配置，仅访问本地合成页面，强制启用辅助功能。首次因系统面板归属不明拒读。改为核验实际文档、祖先链和密码输入后，同一页面的正文、唯一按钮和同名歧义检查通过。整窗截图仍保留独立的保护检查。 |

鼠标、遮挡与前台选区易受用户同时操作影响。早期定位与局部图联合测试连续五次中一次全通过，另四次在定位或局部取图时越界被拒。初测还出现 `pointer_moved`，未放宽指针校验。编辑器选区早期五次中一次精确读出目标数字，四次前台或焦点不符。最后的 Windows 联测中定位、整窗、局部图和 Chrome 均通过，编辑器未获前台，单独重测仍返回 `outside_window`。这类拒绝没有回传选区，也没有改读其他窗口。

## V0.3 视觉指引

控件优先精确匹配。图像定位使用同一次工具回复中的随机编号，绑定当前共享、图像范围、窗口与时效。模型返回的框为图内千分坐标 `[上, 左, 下, 右]`。只在本机复取一次相同范围，严格比较 JPEG 摘要和几何关系，内容改变时拒画，复核图不传给 Gemini。高频动画、光标闪烁也可能让复核失败。按显示器恢复物理坐标与 Qt 逻辑坐标。Qt 确认实际显示后才回传 `shown`。

实机合成窗口平移前后标注中心偏差均为 0 px，原窗口保持焦点，Windows 原生命中测试穿透，WGC 像素不变。滚动通知、缩放、遮挡均撤下标注和视线。可见期间只检查目标的 Windows 事件和几何信息，不轮询截图。未发布辅助功能事件的自绘界面可能在最长约五秒内保留旧标注。Esc 只在标注可见时检测。混合 DPI、负坐标和多屏裁切已用离线几何测试覆盖，未接第二块物理显示器。

## V0.4 语音与手办

原声或变声后的单声道 PCM 经 Pipecat 重采样、分块后交给唯一的 Speaker。每次写入成功后计算约 20 ms 的 RMS 包络，按单调时钟、驱动报告的输出延迟和连续块顺序估计播放时刻。渲染只读至多 80 个数值块，不保存 PCM。切换音色、打断、设备故障、挂断时丢弃旧代次。表情来自音量和连接、读取等事件，不做语义情绪识别。正式通话关闭双向转写。

真实在线使用 Windows 中文 SAPI 在内存合成问题，真实 Gemini Live 原生回复和本机 A40，按 24 kHz 实时消耗的测试播放端。仅将自建测试窗口授权给本次会话，仅在测试进程中临时开启模型输出转写核对随机编号。首声计至首个 RMS 达到 −40 dBFS 的 20 ms 块，口型时间取 Qt 定时器更新后的开度。以下时间均不包括实际耳机、声卡或显示器扫描延迟。

第一轮联动使用全身版，原声后切至 A40。两路共 14 个场景全部通过，含闲聊、圈出导出按钮、同窗两张卡、图片箭头、读图打断和普通打断。四次打断均无迟到的有效语音或口型。图片箭头中心相对数字卡中心偏差 56 和 55 px，控件圈选偏差均为 1 px。Qt 运行 159.87 秒，更新间隔中位 32.66 ms、P95 37.44 ms，最长 116.42 ms。此轮使用优化前的截图库。

第二轮使用 Q 版手办和 WARP，先 A40 后原声。共 14 次请求，12 次按预期完成，2 次局部放大未发图。下表为软件播放端的单次计时，单位为毫秒。换图两次均在同一窗口内完成。

| 项目 | 原声 | A40 |
| --- | ---: | ---: |
| 闲聊问完到有效语音，均未调工具 | 1168 | 1501 |
| 圈出导出按钮，均走 UIA，无截图 | 2472 | 2512 |
| 同窗第一张卡截图工具处理 / 首声 | 933 / 3109 | 986 / 4798 |
| 同窗换图截图工具处理 / 首声 | 911 / 3193 | 915 / 3691 |
| 读图后画箭头并说出数字，问完到首声 | 4464 | 5649 |
| 读图回答时插话到旧音停止 | 309 | 345 |
| 插话结束到新回复有效语音 | 1203 | 1432 |

两路控件圈选的中心偏差均为 1 px，图片标注相对数字卡中心的偏差均为 0 px。这是特定合成图的结果，第一轮的偏差说明模型定位仍有波动。两路同窗换图共 4/4 回答正确，读图打断各 1/1，确认本次编号且没有先于图片出声。清空后 20 ms 至插话结束未发现旧有效音块，清空后 40 至 500 ms 未见口型残留。两路均无队列丢块、服务丢样或变声失败。停声仍超过 300 ms 建议值，A40 闲聊这一次比 1.5 秒建议值晚 1 ms。样本量不足以估计稳定分位数。

在这 12 轮成功请求中，首个开口更新相对首个有效音块为 +7 至 +52 ms，最后开口更新相对最后有效音块结束为 +90 至 +189 ms。驱动硬件缓冲由正常应用读取，测试播放端不模拟耳机缓冲。手办在线测试进程运行 177.2 秒，Qt 更新 5308 帧，间隔中位 33.13 ms、P95 36.96 ms，最长 1828.89 ms。记录到一次长间隔，原因未确认。验收程序在一个线程轮询 Qt 和 asyncio，实际应用将两者分线程。在线测试期间 18 次全机 GPU 采样为 1% 至 20%，显存 2159 至 2543 MiB，包含其他进程。此轮之后又优化了高 DPI 绘制并补充表情。

两次局部放大都调用了 `zoom_pointer`，均返回 `outside_window`，原声随后无有效语音而超时。将合成目标扩大至 1010 × 676 个逻辑像素后，两路单独重测仍各拒绝一次，两个回复均未读出数字。另一次本机诊断中起初指针在窗口里，约半秒后失去命中，取图时检测到指针移动。共 4 次在线局部问题未通过，没有扩大授权或补发旧图。稳定指针条件下的局部截图已由 Windows 合成窗验证。

## 本机通话控制与资源

同一段本机 Leda 音频回放，原声与 A40 各 10 轮，20 个刻意注入的旧块均被丢弃，无漏播、队列丢块、服务丢样或变声故障。播放处理器首个有效语音块中位耗时分别为 0.045 和 398.63 ms，A40 连接重置中位 47.835 ms。该实验计至播放处理器交出 PCM，不含实际声卡或云端。

最终桌面验收运行真实 Qt 主窗口、桌宠和后台通话循环，使用模拟 Gemini WebSocket、合成麦克风、真实的本机 A40 和定速软件播放。早期脚本漏送麦克风心跳，设备看门狗如期终止会话，已补入 20 ms 合成静音输入后复测。两条路径均通过共享、真实 UIA 圈选、视线、静音期间继续播放及张嘴、打断后闭嘴、停止共享、挂断、重拨和关窗释放。桌宠隐藏和重新显示均能工作。每路各一次开关对照，首声从注入本机音频算起，不能据此推断稳定的额外开销。

| 模式 | 开桌宠 / 关桌宠到首声 | 嘴型起点 / 末次张嘴与语音结束之差 | 进程 CPU 占一个逻辑核，开 / 关 |
| --- | ---: | ---: | ---: |
| 待机 | 无音频 | 零误动 | 27.3% / 0.0% |
| 原声 | 60 / 45 ms | +29 / +33 ms | 53.2% / 3.5% |
| A40 | 319 / 265 ms | +38 / +85 ms | 48.3% / 3.1% |

待机改为 67 ms 更新一次，实测中位 66.6 ms。通话时定时器为 33 ms。CPU 以测试进程时间除以墙钟时间，含测试程序，不是整机百分比。另有 90,000 个合成音频块通过 30 分钟**虚拟时钟**测试，未出现队列增长或累积漂移。未进行 30 分钟真人在线通话、真实麦克风和耳机回环、声学回声、音色自然度、真实锁屏或多屏拔插验收。没有为这些项目填入推测值。

## 复验与回滚

代码基线为 `8d2af98`，含手办性能优化 `828cfa7`。默认离线测试 256 项通过，Ruff 静态和格式检查通过。uv 离线锁文件检查通过，91 个已安装包兼容。后续浏览器手测曾两次返回 `no_text`，诊断显示后台 Chrome 没有暴露文档控件。仅在独立测试配置中禁用后台降级并让验证过归属的测试窗置顶，最终 Chrome 通过。选区测试在未获前台时要求先证明拒读，再报告跳过。第二版启动器自检确认待机状态下 A40 激活、Leda 生效，默认入口枚举出 26 个输入和 24 个输出条目，普通 18888 服务未运行。

最后用 `Butler-Second.cmd` 正常启动并保留运行。按启动进程核验，第二版主窗口（1198 × 860）和桌宠（308 × 385）均可见。辅助功能树确认手办已选、变声已开启、处于待机并显示“开始通话”和“接通后可共享”。18889 服务运行且已有连接。此次打开未发起通话或屏幕共享。

以下命令在仓库根目录按需单独运行。离线测试不调用 Gemini，也不打开音频流。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\python.exe -X utf8 -m butler.pet_model models/hitori-figure
.\.venv\Scripts\python.exe -X utf8 -m butler --check
```

以下 Windows 实测会短暂显示合成窗口。不要移动指针或抢走编辑框焦点。含 A40 的测试和启动器自检需要 18889 空闲，请先结束体验实例。手测使用的浏览器会在单独的临时用户目录打开合成页面。

```powershell
.\.venv\Scripts\python.exe -m pytest -qs tests/manual_vision.py tests/manual_screen.py tests/manual_apps.py
.\.venv\Scripts\python.exe -m pytest -qs tests/manual_capture_drivers.py
.\.venv\Scripts\python.exe -X utf8 -m tests.manual_guide
.\.venv\Scripts\python.exe -X utf8 -m tests.manual_rvc
.\.venv\Scripts\python.exe -X utf8 -m tests.manual_companion --rvc
.\.venv\Scripts\python.exe -X utf8 "$env:LOCALAPPDATA\Butler\Voice\VoiceLab\start.pyw" --check
```

以下每条命令使用一条真实连接并消耗 Gemini 配额。测试只授权自己创建且验证进程身份的窗口。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m tests.manual_live --pet --switch --routes original rvc --cases chat guide image image locate image_cut cut
.\.venv\Scripts\python.exe -X utf8 -m tests.manual_live --pet --switch --routes rvc original --cases chat guide image image locate image_cut zoom
```

临时停用可取消主窗口的「显示桌宠」或「视觉指引」。回滚版本时先关闭 Butler，核对并保留自己的本地改动，执行 `git switch feature/screen-live-validation` 回到原分支，再通过原有第二版快捷方式启动。执行 `git switch feature/butler-v04` 恢复本版。模型和角色包都不受这两个切换操作影响。

## 调研依据

- [Gemini Live 函数调用](https://ai.google.dev/gemini-api/docs/live-api/tools)和[图片边界框约定](https://ai.google.dev/gemini-api/docs/image-understanding#object-detection)用于工具模式、响应与千分坐标。项目保持原生语音与每次调用独立的 JPEG。
- 对照 [Microsoft WARP](https://learn.microsoft.com/en-us/windows/win32/direct3darticles/directx-warp)、[Win32CaptureSample](https://github.com/robmikh/Win32CaptureSample) 和 [Windows UIA 缩放](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-screenscaling) 复核同窗设备选择和物理坐标。
- [Qt 高 DPI](https://doc.qt.io/qt-6/highdpi.html)、[QImageReader](https://doc.qt.io/qt-6/qimagereader.html) 及 [SetWinEventHook](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwineventhook) 用于跨屏映射、受限图层解码和短期布局监测。
- 核对 [Pipecat v1.19 输出路径](https://github.com/pipecat-ai/pipecat/blob/v1.19.0/src/pipecat/transports/local/audio.py)、[PortAudio 输出延迟](https://portaudio.com/docs/v19-doxydocs/structPaStreamInfo.html) 和 [OBS 电平计实现](https://github.com/obsproject/obs-studio/blob/master/libobs/obs-audio-controls.c)。本次未引入新语音引擎或转写服务。
