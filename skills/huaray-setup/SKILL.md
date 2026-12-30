---
name: huaray-setup
title: 华睿相机环境检查与接入引导
description: 检查华睿相机 MCP 连接状态、当前相机后端与参数范围，未就绪时逐步引导连接并打开实时预览窗。
---

# 华睿相机环境检查与接入引导

按以下步骤检查并确认当前相机 MCP 环境是否就绪：

1. 调用 `camera_status` 读取当前服务状态（版本、后端类型 `huaray`/`webcam`/`sim`、连接状态、设备型号与序列号、`exposure_range`、`gain_range`、`white_balance` 硬件白平衡与去灰状态、`auto_swap` 换件自动拍状态、`has_pillow`、预览地址 `ui_url`）。
   - 如果提示找不到相机 MCP 工具或服务未连通，**立即停止**：明确引导用户先双击 `start-camera.bat`（无真机可用 `start-sim.bat` 或 `start-webcam.bat`），再到 **设置 → MCP → 添加服务器** 填入 `http://127.0.0.1:8765/mcp`（Token 留空）并确认开关已启用。
   - **硬约束**：严禁通过 Shell / PowerShell 搜索本地目录、复制或自行启动 `server.py`、绕过 MCP 直调 HTTP 接口，或私自用 `--sim` 仿真模式冒充相机连接。
2. 如果服务在线但 `connected=false`：
   - 优先按用户意图调用 `camera_connect`（默认 `backend="huaray"` 连接真实华睿工业相机；仅在用户明确要求无硬件测试或用普通摄像头时才传 `backend="sim"` 或 `backend="webcam"`，不要擅自切仿真冒充真机）。
   - 若提示未枚举到华睿相机，提醒用户检查：电源与网线/USB 是否正常、是否已关闭占用相机的 **MV Viewer**。
3. 如用户需要边看画面边调焦/打光，可调用 `open_preview_window` 弹出实时预览窗口。
4. 最后输出一份简明状态清单（服务版本、相机型号/后端、曝光与增益合法范围、白平衡模式与去灰开关、换件自动拍状态、Pillow/JPEG 状态、实时预览地址），并提示接下来可用 `/huaray-snap`（弹窗确认拍图）、`/huaray-watch`（固定间隔或换件静止自动拍）或 `/huaray-tune`（调曝光/增益/白平衡/去灰）。
