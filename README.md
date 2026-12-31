# huaray-vimox-mcp

> **华睿（Huaray / iRAYPLE）工业相机 ViMo X 智能双模工作台（右侧嵌入式浏览器 + 置顶贴边极简小窗）、MV Viewer 零冲突自动释放与 Streamable HTTP MCP 工具包，开箱接入 ViMo X 与 DeepSeek Harness。**
>
> *Streamable HTTP MCP server, obsidian full-bleed camera viewfinder, smart dual-mode interactive capture (ViMo X embedded Browser + right-docked pinned mini-window), automatic MV Viewer hardware release, and ViMo X slash-command skills for Huaray IMV industrial cameras.*

---

## 核心特性（v1.3.2）

0. **真正的一键一条龙安装（`setup-all.bat`）**
   - 双击 **`setup-all.bat`** 一次自动完成全部 4 件事：① 检查 Python 与可选安装 Pillow → ② 安装全部 5 个 `/` Skill → ③ 注册并立刻启动开机后台静默待机服务（`--lazy-connect --idle-release 15`，**待机不占相机**）→ ④ 自动写入并启用 ViMo X 的 `huaray-camera` MCP 配置。
   - 重启一次 ViMo X 后**永久生效**：以后开机不用再手动点 `.bat` 或进设置开开关，且不用时完全不占用 MV Viewer 相机。

1. **极简暗黑全画幅取景器（对齐 ViMo X 视觉语言）**
   - `38px` 单行顶栏：连接状态、型号、等宽遥测（`FPS · 曝光 · 增益`）、缩放复位、**图钉置顶开关**、光学十字准星，以及可一键点停的定时拍标签。
   - 全画幅实时取景窗：支持鼠标锚点滚轮缩放（`50%–400%`）、拖拽平移、双击复位、左下角叠层抓拍徽章与全屏灯箱（`←` / `→` 切图）。
   - **底部悬浮 4 按钮操作条**：`拍摄`（`Space`）、`自动拍`、`曝光`（紧凑浮层含 `2ms–100ms` 预设）、`设置`（右侧滑出毛玻璃抽屉，收纳设备连接、纯硬件白平衡/去灰、换件自动拍与 5 帧空背景校准、定时抓拍、MCP 地址一键复制）。
2. **智能双模工作台（不打断对话，也能一键自弹）**
   - **优先复用 ViMo X 内置右栏**：在 **ViMo X 右侧工作台 → 工具 → 浏览器** 打开 `http://127.0.0.1:8765/` 后，敲 `/huaray-snap` **绝不重复弹窗**，底栏原地切出确认条。
   - **全 Skill 统一唤醒**：无论是 `/huaray-snap`、`/huaray-watch`（连拍 / 换件自动拍）、`/huaray-tune`（调参）、`/huaray-setup` 还是 `/huaray-recent`，只要还没开预览页就会自动在屏幕右侧贴边弹出纯黑极简置顶小窗（已开则幂等复用绝不重复弹窗）。
   - **防误关二次确认 + 随时重开**：点 `×` 关小窗时双层确认拦截（页内交互过走原生 `beforeunload`，零点击误关走 Windows 置顶确认框，点「否」直接原位复活小窗不掉线）；关闭后也可在 ViMo X 回复「重开」、在 BAT 黑框按 `O` 键或双击 `open-workbench.bat` 随时拉回。
3. **开机后台静默自启 + MV Viewer 零冲突自动释放**
   - 双击 `install-autostart.bat` 即可开机无黑框静默后台待机（`--lazy-connect --idle-release 15`）：**开机时不占相机，MV Viewer 可直接使用**。
   - ViMo X 发起拍图时按需连接相机；拍完关闭小窗约 `3.5s`（或无窗静默空闲 `15s`）后**自动断开并释放相机句柄**给 MV Viewer，也可随时在「设置 → 断开释放」一键释放。
4. **纯硬件优先白平衡 + 换件变动静止自动截屏**
   - 华睿真机优先调用原生 `BalanceWhiteAuto`（Continuous / Once），不叠加软件二次乘算，色彩与 MV Viewer 一致；附带温和去灰通透开关。
   - 默认 `motion` 模式：物品变动后静止超过 `1.0s` 自动截屏，内置与上一张去重与 5 帧空背景跳过，另保留 `strict` 严格完整入镜框选模式。

---

## 支持的相机与启动脚本

| 脚本 / 模式 | 作用 | 说明 |
| --- | --- | --- |
| **`setup-all.bat`（强烈推荐）** | **一键一条龙安装** | 一次搞定：装 5 个 Skill + 装开机静默待机自启 + 自动写入并启用 ViMo X MCP 配置，装完重启一次 ViMo X 永久可用，且待机不占 MV Viewer |
| **`install-autostart.bat`** | 仅安装开机静默自启 | 无黑框、免管理员权限；默认 `--lazy-connect --idle-release 15`，**开机不占相机**（卸载用 `uninstall-autostart.bat`） |
| **`start-camera.bat`** | 华睿真机前台启动 | 适配 Huaray / iRAYPLE IMV GigE & USB3 面阵相机；自动搜索 `MVSDKmd.dll` 并探测曝光/增益合法范围，控制台按 `O` 键随时重开小窗 |
| **`start-sim.bat`** | 仿真测试模式 | 显式软件仿真（无硬件时联调 UI / MCP / Skill），默认只预览不自动连拍 |
| **`start-webcam.bat`** | 普通 USB 摄像头 | 需 `opencv-python`，方便用电脑自带/USB 摄像头测试实拍流程 |
| **`open-workbench.bat`** | 一键重开贴边小窗 | 后台服务运行中，随时双击拉出右侧置顶极简小窗 |

> 注：未连接真机时绝不会静默伪造假画面；仿真模式仅在显式开启 `--sim` 或手动切换时生效。所有 Skill 均内置硬约束：若 MCP 未开启或服务未运行，会直接提示用户启动并停止执行，禁止 Agent 通过 PowerShell 绕过 MCP 自行翻找脚本或偷跑仿真。

---

## 快速上手（双击一次 `setup-all.bat` 一条龙搞定）

### 第 1 步：准备 Python 环境（仅首次）

安装独立 **Python 3.11+**（勾选 **Add python.exe to PATH**），在本项目根目录安装依赖：

```powershell
pip install -r requirements.txt
```

- 仅 `numpy` 也可运行（无 `pillow` 时自动降级为纯 Python PNG 编码）；`setup-all.bat` 也会自动尝试补装 `pillow`。
- 如需使用普通 USB 摄像头测试，再执行 `pip install opencv-python`。
- 若连接真实华睿工业相机，需先安装华睿官方 **MV Viewer**（默认会带有 `MVSDKmd.dll`）。

### 第 2 步：双击 `setup-all.bat`（一条龙全自动完成）

双击根目录的 **`setup-all.bat`**，会自动按顺序完成：
1. 把 `skills/` 下的 5 个 `/` Skill 装进本机所有 ViMo X 项目；
2. 安装并立刻启动开机静默后台服务（`--lazy-connect --idle-release 15`，无黑框、**待机不占 MV Viewer 相机**）；
3. 自动把 `huaray-camera`（`http://127.0.0.1:8765/mcp`，`enabled: true`）写入 ViMo X 配置（自动备份 `.bak`）。

> 装完如果 ViMo X 正开着，**关闭并重开一次 ViMo X** 即可永久生效；之后每次开机直接开 ViMo X 输入 `/` 就能用，不再需要手动点 `.bat` 或进设置开 MCP。

（如需手动分步启动：临时接真机用 `start-camera.bat`，无相机体验用 `start-sim.bat`，手动装 Skill 用 `install-skills.bat`，卸载开机自启用 `uninstall-autostart.bat`。）

安装后在 ViMo X 输入框打 `/` 即可直接调用：

| Slash 命令 | 作用 |
| --- | --- |
| `/huaray-setup` | 检查 MCP、待机/连接与自动释放状态、曝光/增益合法范围与白平衡状态，引导接入 |
| `/huaray-snap` | **默认智能双模交互拍图**：右侧浏览器已开则原地出确认条；未开则自动贴边弹置顶小窗，确认后直接识图 |
| `/huaray-watch` | 开启固定间隔连续抓拍或“换件变动静止 1 秒自动截屏”，逐帧识别工件与缺陷并汇总对比表 |
| `/huaray-tune` | 读取相机真实参数范围，热更新曝光、增益、纯硬件白平衡与去灰通透并复拍检查画质 |
| `/huaray-recent` | 一次拉取最近 1–6 张抓拍画面，对比前后变化 |

---

## 智能双模交互拍图流程

1. 在 ViMo X 输入 `/huaray-snap 检查一下当前工件表面有没有划痕`。
2. `capture_interactive` 自动按需唤醒相机，并按当前状态自动分流：
   - 若你已在 **ViMo X 右侧「工具 → 浏览器」** 打开 `http://127.0.0.1:8765/` → 不弹外部窗口，底栏原地切换为确认条。
   - 若你没开任何预览页 → 在屏幕右侧贴边弹出纯黑极简置顶小窗（`460×740`，顶部自带图钉开关）。
3. 边看实时画面边调曝光/增益，在底栏选择 **单拍 / 连拍（2–6 张、0.5–15s）/ 最新帧**，可填备注后按 `Enter` 确认回传，或按 `Esc` 取消。
4. 拍完点右上角 `×`（弹确认框防误关，点「是」确认关闭），约 `3.5s` 后自动释放相机给 MV Viewer。
5. **防 60 秒超时机制**：单次阻塞上限 45 秒；超时后返回 `waiting`，AI 自动调 `capture_interactive_poll` 无缝续等；若小窗被意外关闭则 1.5s 内立刻唤醒返回 `window_closed`，绝不死卡。

---

## MCP 工具一览

| 工具名 | 说明 |
| --- | --- |
| `camera_status` | 获取连接/待机状态、自动释放配置、图钉状态、硬件曝光/增益范围与最新帧信息 |
| `camera_connect` | 连接或断开释放相机（支持 `backend`: `huaray` / `webcam` / `sim` 及 `serial`） |
| `camera_set_params` | 热更新手动曝光（µs）、增益、纯硬件优先白平衡（`auto_wb` / `wb_once`）与去灰通透（`dehaze`） |
| `open_preview_window` | 在屏幕右侧贴边弹出纯黑极简置顶小窗 |
| `capture_interactive` | 智能双模交互拍图（单次上限 45s，默认 `auto_popup=true` 优先复用已开页面） |
| `capture_interactive_poll` | 续等交互拍图请求；支持 `reopen_popup=true` 误关后一键重新弹回原确认条 |
| `capture_control` | 启停固定间隔连续抓拍（`start` / `stop`）或不弹窗直拍单帧（`snap`） |
| `auto_swap_control` | 启停换件自动截屏（默认 `motion` 变动静止即拍，支持 5 帧空背景校准跳过空台面与 `strict` 框选模式） |
| `get_latest_frame` | 不弹窗直接读取最新一帧（若为空则现拍 1 张） |
| `wait_next_capture` | 等待固定间隔或换件自动拍产出更新的一帧 |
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
                 [--lazy-connect] [--idle-release 15]
                 [--interval 2.0] [--auto-start]
                 [--open-browser | --no-popup]
                 [--log-file PATH]
```

常用环境变量（可选）：
- `VIMOX_HUARAY_SDK_PATH` / `HUARAY_SDK_PATH`：手动指定 `MVSDKmd.dll` 路径（默认自动扫描 `C:/D:/E:\Program Files\HuarayTech\MV Viewer\Application\x64` 与 `Runtime\x64`）。
- `HUARAY_BACKEND_DIR`：手动指定华睿 Python 适配层（`app/services/camera/huaray`）目录；默认自动搜索本目录及 `%APPDATA%\ViMo X\vimox\projects\*\source\software\backend`。

---

## 常见问题排查

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| ViMo X 提示「无法保存或验证该 MCP 服务器」 | 本地服务还没启动，或端口不一致 | 先双击 `install-autostart.bat` / `start-camera.bat` / `start-sim.bat`，确认 `8765` 就绪后再点添加 |
| 连华睿相机报未枚举到设备或打开失败 | MV Viewer 正在占用相机，或网线/供电未通 | 先在 MV Viewer 点「断开」（或关闭 MV Viewer），确认网口指示灯正常后再点「连接相机」 |
| 用完想立刻切回 MV Viewer | 小窗还开着，或开着自动拍/定时抓拍 | 点小窗右上角 `×` 确认关闭（约 3.5 秒自动释放），或在「设置 → 断开释放」一键释放 |
| 误关了预览小窗 | 点击了关闭按钮 | 关窗前会弹二次确认（点「否」直接保持）；已关闭时在 ViMo X 回「重开」、BAT 窗口按 `O` 或双击 `open-workbench.bat` 即可恢复 |
| 旧版曾报 `[Errno 13] Permission denied` | Windows 资源管理器预览 `captures\` 或杀软短暂锁文件 | 已改为临时文件原子写 + 自动重试，且保留内存帧直传 AI，建议安装 `pillow` 开启 JPEG 压缩 |
| 装完 Skill 在 ViMo X 打 `/` 没看到 | 旧对话不会热加载新 Skill | 在 ViMo X **新建一个对话**或重启一次客户端 |
| 双击 `.bat` 提示找不到 Python（如精简版 Win10 LTSC） | 系统未安装独立 Python | 前往 [python.org](https://www.python.org/downloads/windows/) 安装 64 位 Python 3.11+（勾选 `Add python.exe to PATH`），再执行 `pip install -r requirements.txt` |

---

## 运行自动化测试

```powershell
python tests/test_server.py
```

测试会在独立端口启动仿真服务（`--no-browser --no-popup`），完整覆盖：Web UI 与防缓存头、REST API（含图钉置顶、关闭回执与自动释放配置）、Streamable HTTP MCP 握手与全部 11 个工具、智能双模弹窗与待机按需唤醒、误关秒级唤醒与二次确认兜底、交互式单拍/连拍/取消/45s 超时续等、默认变动静止自动截屏与严格完整入镜模式、纯硬件优先白平衡与去灰 LUT，以及磁盘写锁容错。

## License

[MIT](LICENSE)
