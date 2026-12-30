# huaray-vimox-mcp

> **华睿（Huaray / iRAYPLE）工业相机实时预览、交互式弹窗拍图与 Streamable HTTP MCP 工具包，开箱接入 ViMo X 与 DeepSeek Harness。**
>
> *Streamable HTTP MCP server, MV Viewer-style live preview workbench, interactive capture confirmation popup, and ViMo X slash-command skills for Huaray IMV industrial cameras.*

---

## 它解决什么问题

在 ViMo X 里调工业相机做视觉检测时，常见痛点有三个：
1. **相机独占冲突**：开着 MV Viewer 看画面，代码就抢不到相机；关了 MV Viewer 又看不到实时画面。
2. **盲拍不好用**：AI 直接在后台抓拍时，工件还没放正、曝光还没调好就拍完了。
3. **反复切工具**：调曝光、连拍存图、把图喂给 ViMo X 视觉模型，来回折腾很慢。

`huaray-vimox-mcp` 用一个零框架的本地 Python 服务把这三件事串起来：
- **单句柄同时预览 + 抓拍**：本地提供 MV Viewer 风格的实时预览台（~10 FPS MJPEG）、曝光/增益滑块、**纯硬件优先白平衡**（华睿原生 `BalanceWhiteAuto` 连续/单次白平衡，对齐 MV Viewer 色彩）以及一键**去灰通透**开关。
- **换件自动截屏（默认「变动静止即拍」）**：画面发生变动（放入或更换物品）并静止超过 **1.0 秒** 自动截屏，不挑零件大小、颜色与透明度；内置**与上一张去重**（路过晃影不重拍）与**空台面自动跳过**（任意底板清空点一次「设为当前空背景」即可 5 帧自适应校准），另保留「严格完整入镜框选」模式可选。
- **交互式弹窗确认拍图**：在 ViMo X 输入 `/huaray-snap`，本地自动弹出独立预览窗口并在顶部高亮确认条——你可以边看画面边摆工件、拉曝光，现场决定**单拍 1 张**、**自定义间隔连拍 2–6 张**、**直接用最新帧**，或者**取消本次拍摄**。
- **原生接入 ViMo X 视觉模型**：通过标准 **Streamable HTTP MCP** 直接回传图像块，复用 ViMo X 内置多模态模型识图，不需要额外申请第三方大模型 API Key。

---

## 支持的相机与模式

| 后端模式 | 启动脚本 / 参数 | 说明 |
| --- | --- | --- |
| **华睿工业相机（主支持）** | `start-camera.bat`（默认） | 适配 Huaray / iRAYPLE IMV GigE & USB3 面阵相机；自动搜索 `MVSDKmd.dll`，连接后动态读取该型号的曝光与增益合法范围，并自动兼容无 `ExposureAuto` 节点的机型 |
| **普通 USB 摄像头（可选）** | `start-webcam.bat` / `--webcam` | 需安装 `opencv-python`，方便没有华睿相机的用户用电脑摄像头直接测试实拍和弹窗流程 |
| **仿真测试模式** | `start-sim.bat` / `--sim --auto-start` | 显式软件仿真（带动态移动纽扣电池与周期性模拟划痕），无硬件时用于联调 UI、MCP 和 Skill |

> 注：未连接真机时绝不会静默伪造假画面；仿真模式仅在显式开启 `--sim` 或手动切换时生效。所有 Skill 均内置硬约束：若 MCP 未开启或服务未运行，会直接提示用户启动并停止执行，禁止 Agent 通过 PowerShell 绕过 MCP 自行翻找脚本或偷跑仿真。其他工业相机品牌（海康 MVS、Basler、大恒等）暂未纳入，后续按需扩展后端类即可。

---

## 快速上手（3 步在 ViMo X 中用起来）

### 第 1 步：准备 Python 环境

推荐安装独立 **Python 3.11+**（安装时勾选 **Add python.exe to PATH**），然后在本项目根目录安装依赖：

```powershell
pip install -r requirements.txt
```

- 仅 `numpy` 也可运行（无 `pillow` 时自动降级为纯 Python PNG 编码）；强烈建议装 `pillow`，JPEG 编码更快且大幅减少磁盘占用。
- 如需使用普通 USB 摄像头测试，再执行 `pip install opencv-python`。
- 若连接真实华睿工业相机，需先安装华睿官方 **MV Viewer**（默认会带有 `MVSDKmd.dll`），并在启动本服务前**关闭 MV Viewer**（相机为独占设备）。

### 第 2 步：启动本地服务 + 挂载 ViMo X MCP

1. 双击启动对应脚本（或命令行运行 `python server.py`）：
   - 接华睿真机：双击 `start-camera.bat`
   - 无相机先体验：双击 `start-sim.bat`
   - 用普通 USB 摄像头：双击 `start-webcam.bat`
2. 启动后会自动弹出独立预览窗口（默认 `http://127.0.0.1:8765/`），此时 MCP 接口 `http://127.0.0.1:8765/mcp` 已就绪。
3. 打开 **ViMo X → 设置 → MCP → 添加服务器**：
   - **名称**：`huaray-camera`
   - **服务器 URL**：`http://127.0.0.1:8765/mcp`
   - **Bearer Token**：**留空**
   - 点击 **添加 MCP 服务器** 即可验证通过。

> **注意**：务必先运行 `start-*.bat`，再去 ViMo X 里点「添加 MCP 服务器」，否则 ViMo X 校验连通性会提示无法验证。

### 第 3 步：一键安装 5 个 `/` 快捷 Skill

双击运行 **`install-skills.bat`**，会自动把 `skills/` 下的 5 个 Skill 安装到本机所有 ViMo X 工程的 `.agents/skills/` 目录。

也可以传自定义目标目录：
```cmd
install-skills.bat "D:\path\to\your\project\.agents\skills"
```

安装后在 ViMo X 新建对话（或重启一次），输入框打 `/` 即可直接调用：

| Slash 命令 | 作用 |
| --- | --- |
| `/huaray-setup` | 检查 MCP 与相机状态、曝光/增益合法范围、白平衡与换件自动拍状态，引导连接与弹出预览窗 |
| `/huaray-snap` | **默认触发交互式弹窗拍图**：弹出预览窗让你实时决定拍不拍、单拍还是连拍，确认后直接识图 |
| `/huaray-watch` | 开启固定间隔连续抓拍或“换件变动静止 1 秒自动截屏”，逐帧识别工件与缺陷并输出汇总表 |
| `/huaray-tune` | 读取相机真实参数范围，热更新曝光、增益、纯硬件白平衡与去灰通透并复拍检查画质 |
| `/huaray-recent` | 一次拉取最近 1–6 张抓拍画面，对比前后变化 |

---

## 交互式弹窗拍图是怎么工作的

1. 你在 ViMo X 输入 `/huaray-snap 检查一下当前工件表面有没有划痕`。
2. ViMo X 调用 `capture_interactive` 工具：
   - 如果本地预览窗口未打开，服务端自动以 Edge/Chrome 独立应用窗口（`--app=`）弹出；若窗口已开，顶部直接高亮确认栏并提示。
3. 你看着实时画面摆正工件、拖动右侧**曝光 / 增益**滑块，在顶部确认栏选择：
   - **单张拍摄（1 张）**
   - **固定间隔连拍**（现场改张数 `2–6` 和间隔 `0.5–15` 秒，连拍期间画面保持流畅预览，方便你转动工件多角度拍）
   - **直接用最新帧**
   - 可顺手填一行备注（如“换了暗场条形光 / 背面”），会连同图像一起发给 AI
4. 点 **「确认拍摄并回传 AI」**（或按 `Enter`），图像立即传回 ViMo X 识图；如果不想拍，点 **「取消本次拍摄」**（或按 `Esc`），AI 会收到明确取消信号而不会强制盲拍。
5. **防 60 秒超时机制**：ViMo X 单次 MCP 工具调用超时为 60 秒；本工具单次阻塞上限为 45 秒，如果你调灯/换件超过 45 秒，工具会优雅返回 `waiting` 状态，由 AI 自动调用 `capture_interactive_poll` 无缝续等，不会报错中断。

---

## MCP 工具一览

| 工具名 | 说明 |
| --- | --- |
| `camera_status` | 获取连接状态、后端类型、型号/IP、硬件曝光/增益范围、抓拍状态与最新帧信息 |
| `camera_connect` | 连接/断开相机（支持指定 `backend`: `huaray` / `webcam` / `sim` 及 `serial`） |
| `camera_set_params` | 热更新手动曝光（µs）、增益、纯硬件优先白平衡（`auto_wb` / `wb_once`）与去灰通透开关（`dehaze`） |
| `open_preview_window` | 手动弹出本地实时预览与调参窗口 |
| `capture_interactive` | 弹出/激活交互式拍图确认窗口并等待用户决策（单次上限 45s） |
| `capture_interactive_poll` | 续等超过 45s 仍在调整或连拍中的交互拍图请求 |
| `capture_control` | 直接启停固定间隔连续抓拍（`start` / `stop`）或不弹窗直拍单帧（`snap`） |
| `auto_swap_control` | 启停换件自动截屏（默认 `motion` 变动静止即拍，支持 5 帧空背景校准跳过空桌与 `strict` 严格完整入镜模式） |
| `get_latest_frame` | 不弹窗直接读取最新一帧（若为空则现拍 1 张） |
| `wait_next_capture` | 等待固定间隔连续抓拍产出更新的一帧 |
| `get_recent_frames` | 批量获取最近 1–6 帧抓拍图像 |

---

## 接入 DeepSeek Harness（DSH）

如果你使用独立的 DeepSeek Harness，把 [`docs/dsh-config-example.yml`](docs/dsh-config-example.yml) 合并到 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`：

```yaml
plugins:
  mcp:
    servers:
      huaray-camera:
        transport: streamable-http
        url: http://127.0.0.1:8765/mcp
```

---

## 命令行参数

```text
python server.py [--host 127.0.0.1] [--port 8765]
                 [--serial SERIAL]
                 [--sim | --webcam [--webcam-index 0]]
                 [--interval 2.0] [--auto-start]
                 [--no-browser] [--no-popup]
```

常用环境变量（可选）：
- `VIMOX_HUARAY_SDK_PATH` / `HUARAY_SDK_PATH`：手动指定 `MVSDKmd.dll` 路径（默认自动扫描 `C:/D:/E:\Program Files\HuarayTech\MV Viewer\Application\x64` 与 `Runtime\x64`）。
- `HUARAY_BACKEND_DIR`：手动指定华睿 Python 适配层（`app/services/camera/huaray`）目录；默认自动搜索本目录及 `%APPDATA%\ViMo X\vimox\projects\*\source\software\backend`。

---

## 常见问题排查

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| ViMo X 提示「无法保存或验证该 MCP 服务器」 | 本地服务还没启动，或端口不一致 | 先双击 `start-camera.bat` / `start-sim.bat`，确认终端显示 `8765` 已启动后再点添加 |
| 连华睿相机报未枚举到设备或打开失败 | MV Viewer 正在占用相机，或网线/供电未通 | 先彻底关闭 MV Viewer，确认相机与网口指示灯正常后再点「连接相机」 |
| 旧版曾报 `[Errno 13] Permission denied` | Windows 资源管理器预览 `captures\` 或杀软短暂锁文件 | 当前版本已改为临时文件原子写 + 自动重试；即使磁盘被短暂占用也会保留内存帧直传 AI，同时建议安装 `pillow` 开启 JPEG 压缩 |
| 调参报错 `IMV_INVALID_RANGE` 或 `IMV_INVALID_ACCESS` | 部分华睿机型无 `ExposureAuto` 节点，或增益下限为 `1.0` 不能传 `0` | 本服务已内置安全包装与动态范围探测；通过 `/huaray-tune` 或界面滑块调参即可避免越界 |
| 装完 Skill 在 ViMo X 打 `/` 没看到 | 旧对话不会热加载新 Skill | 在 ViMo X **新建一个对话**或重启一次客户端 |
| 双击 `.bat` 提示找不到 Python（如精简版 Win10 LTSC 无 winget） | 系统未安装独立 Python（ViMo X 内置 Python 带 ACL 沙箱限制，外部 cmd 无法直接运行） | 前往 [python.org](https://www.python.org/downloads/windows/) 安装 64 位 Python 3.11+，安装时务必勾选 `Add python.exe to PATH`，再执行 `pip install -r requirements.txt` |

---

## 运行自动化测试

```powershell
python tests/test_server.py
```

测试会在独立端口启动仿真服务（`--no-browser --no-popup`），完整覆盖：Web UI 与防缓存头、REST API、Streamable HTTP MCP 握手、全部 11 个工具、交互式单拍/连拍/取消/45s 超时续等（`capture_interactive_poll`）、默认变动静止自动截屏与严格完整入镜模式、纯硬件优先白平衡与去灰 LUT，以及磁盘写锁容错。

## License

[MIT](LICENSE)
