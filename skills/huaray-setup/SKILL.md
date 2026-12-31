---
name: huaray-setup
title: 华睿相机环境检查与智能双模工作台接入引导
description: 检查华睿相机 MCP 连接状态、相机后端、自动释放（MV Viewer 零冲突）配置与参数范围，未就绪时逐步引导连接并说明静默后台自启与智能双模预览用法。
---

# 华睿相机环境检查与智能双模工作台接入引导

按以下步骤检查并确认当前相机 MCP 环境是否就绪：

1. 调用 `camera_status` 读取当前服务状态（版本、后端类型 `huaray`/`webcam`/`sim`、连接状态、`idle_release_sec` 空闲自动释放秒数、`auto_released`、`exposure_range`、`gain_range`、`white_balance` 硬件白平衡与去灰状态、`auto_swap` 换件自动拍状态、`has_pillow`、预览地址 `ui_url`）。
   - 如果提示找不到相机 MCP 工具或服务未连通，**立即停止**：明确引导用户先双击 `install-autostart.bat`（推荐：开机静默后台待机、不占相机，不影响 MV Viewer）或 `start-camera.bat`（无真机可用 `start-sim.bat` / `start-webcam.bat`），再到 **设置 → MCP → 添加服务器** 填入 `http://127.0.0.1:8765/mcp`（Token 留空）并确认开关已启用。
   - **硬约束**：严禁通过 Shell / PowerShell 搜索本地目录、复制或自行启动 `server.py`、绕过 MCP 直调 HTTP 接口，或私自用 `--sim` 仿真模式冒充相机连接。
2. 如果服务在线且 `connected=false`：
   - 说明服务当前处于**待机/已自动释放状态（未占用相机，MV Viewer 可直接使用）**；无需在检查阶段强占相机，除非用户要求立刻测试连接。
   - 若用户要求立刻连接，按用户意图调用 `camera_connect`（默认 `backend="huaray"` 连接真实华睿工业相机；仅在用户明确要求无硬件测试或普通摄像头时才传 `backend="sim"` 或 `backend="webcam"`）。若提示连接失败，提醒先在 **MV Viewer** 中点击「断开」释放相机。
   - 若用户用完后想立刻切回 MV Viewer（且工作台标签页仍保持打开），可随时调用 `camera_connect(action="disconnect")` 立即释放句柄，或在前端「设置 → 断开释放」一键释放。
3. 介绍两种预览用法（智能双模）：
   - **自动贴边小窗**：直接敲 `/huaray-snap`，未打开任何预览页时会自动唤醒相机并在屏幕右侧贴边弹出纯黑极简置顶小窗；关闭小窗约 3.5 秒后自动释放相机给 MV Viewer。
   - **ViMo X 内嵌右栏**：若想完全嵌进 ViMo X 窗口内，在 **ViMo X 右侧工作台 → 工具 → 浏览器** 打开 `http://127.0.0.1:8765/`；只要右侧开着该页，`/huaray-snap` 就不会再弹外部小窗。
4. 最后输出一份简明状态清单（服务版本、相机型号/后端、待机/连接状态与空闲自动释放秒数、曝光与增益合法范围、白平衡模式与去灰开关、换件自动拍状态、Pillow/JPEG 状态、工作台地址），并提示可用 `/huaray-snap`、`/huaray-watch`、`/huaray-tune`。
