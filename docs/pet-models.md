# Butler V0.4 · 本机桌宠与角色包

当前内置的是原创测试角色**小岚**，戴星标帽、系橙色围巾。后藤一里的视觉形象需要用户提供可用的角色图层。第二版的 A40 权重负责声音，不能从中还原形象。更换桌宠不会修改 Gemini 发音人、RVC 服务或音色参数。

## 桌宠操作

- 按住角色拖动，滚轮缩放。也可右键选择「放大」「缩小」「重置位置」或「保持置顶」。缩放范围为 60% 到 180%，默认 224 × 280 个 Qt 逻辑像素。
- 右键「点击穿透」后可直接操作角色后方的窗口。从 Butler 主窗口关闭穿透即可重新拖动。右键「隐藏桌宠」后也能从主窗口恢复。
- 角色会暂时避开靠近自己的标注中心，撤下标注后回到原位。若在避让时主动拖动或调整大小，则按新位置保存。拔掉外接显示器后，角色会移入剩余显示器的工作区。
- Windows 版每半秒检查一次前台窗口的客户区是否覆盖该屏幕。检测到全屏时暂时停止绘制，退出后恢复。这项检查只比较窗口位置与大小。

## 导入与校验

1. 把自有或有权使用的透明 PNG 图层和 UTF-8 清单放在同一个本机文件夹。建议放在项目的 `.local\characters\` 下或项目目录外，不提交素材。
2. 在角色上右键选择「载入本机角色…」，选择清单文件。载入前会校验整个角色包。失败时保留当前角色。替换文件后重新选择清单即可刷新。
3. 可用右键「恢复小岚」切回内置角色。重启时上次的包若丢失或损坏，会临时使用小岚。
4. 也可以在项目根目录用 PowerShell 独立校验。参数可为清单文件或包含 `model.json` 的目录。退出码 0 表示成功。不会启动通话、采集桌面或上传文件。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m butler.pet_model ".local\characters\example\model.json"
```

## 清单与制图

以下是最小的 `model.json` 示例。图层名由清单映射，文件名可更换。

```json
{
  "format": "butler-png-1",
  "name": "我的桌宠",
  "layers": {
    "base": "body.png",
    "eyes": "eyes-open.png",
    "blink": "eyes-closed.png",
    "closed": "mouth-closed.png",
    "open": "mouth-open.png"
  }
}
```

建议所有图层使用同一份 640 × 800 画布，保留四周透明区域，逐层导出时关闭自动裁边。角色按比例居中显示。先画不含眼睛和嘴的身体底图，再把眼睛、嘴和其他表情分别导出为带透明通道的静态 PNG。

| 键 | 绘制与触发方式 |
| --- | --- |
| `base` | 必填，身体、衣服、头发和脸部底色 |
| `eyes`、`blink` | 必填，睁眼和眨眼时二选一 |
| `pupils` | 可选。提供时把瞳孔单独导出，在 `eyes` 中只保留眼白和眼框。最大移动量为画布宽的 1.5% 和高的 0.8%，眨眼时隐藏 |
| `closed`、`open` | 必填，按最终播放端传入的嘴部开度切换。开度不超过 0.04 时闭嘴 |
| `half` | 可选，开度在 0.04 与 0.55 之间时显示，缺省使用 `open` |
| `happy`、`shy`、`nervous`、`surprised` | 可选，叠在口眼之上的表情。适合画红晕、眉毛、汗滴等，注意避免遮挡嘴部 |
| `listening`、`thinking`、`left`、`right` | 可选，倾听、思考和指引手势。左右以屏幕方向为准，指引优先 |

各层从表格上到下合成。没有提供可选层时保留其余动画。内置角色的眼睛、嘴部和手臂使用代码连续绘制，外部角色使用上述 PNG 分层切换。当前不直接加载 Live2D、VRM、脚本或压缩包。

- 清单限 16 KiB，角色名 1 至 32 个可打印字符。图层路径只能是同目录内的文件名，禁止目录跳转、符号链接、网络 URL 和嵌入代码。请使用可信的本机文件。
- 单张 PNG 最大 8 MiB，长边不超过 2048 像素。图层尺寸必须相同，总像素数不超过 16,777,216。每层至少有一个可见像素和一个非完全不透明的像素。
- 位置、缩放、置顶、穿透和包路径通过 Qt 的 `QSettings("Butler", "DesktopPet")` 保存到本机用户设置。图层只在本机解码和显示。桌宠本身不读取麦克风、录音、逐字稿和窗口内容。

## 实现依据与复测

透明窗口依照 [Qt QWidget 的 Windows 透明窗口要求](https://doc.qt.io/qt-6/qwidget.html#creating-translucent-windows)使用无边框窗口和透明背景。[Qt 窗口标志](https://doc.qt.io/qt-6/qt.html#WindowType-enum)控制焦点与穿透。[Qt 高 DPI 说明](https://doc.qt.io/qt-6/highdpi.html#device-independent-screen-geometry)解释了不同显示器原点与像素比例的关系。在 Windows 上还请求 [WDA_EXCLUDEFROMCAPTURE](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity) 排除桌宠。该标志受系统与捕获方式影响，窗口授权仍由 Butler 独立校验。

对照了 [Jin-yah/pngtuber（MIT）](https://github.com/Jin-yah/pngtuber) 的身体、眨眼、嘴部与表情分层方式，以及 [Live2D 的原生示例](https://github.com/Live2D/CubismNativeSamples) 对额外 Cubism Core 库的要求。当前实现复用 PySide6 与 Qt SVG，未引入额外渲染 SDK、外部项目代码或第三方角色资产。

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_pet.py
```

离屏测试使用临时设置和合成 PNG，覆盖绘制、表情、眨眼、口型切换、位置恢复、隐藏后重置、指引避让、模型校验和失败回退。它们不测真实鼠标跨进程穿透、物理多屏、全屏游戏或听感。

