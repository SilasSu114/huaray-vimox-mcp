---
name: huaray-watch
title: 华睿相机连续抓拍与换件自动拍识别
description: 开启固定间隔连续抓拍或“变动静止 1 秒自动截屏”，持续获取工业相机画面并用 ViMo X 视觉模型逐帧识别；拍完指定张数后自动停拍，避免长期占用 MV Viewer 相机。
---

# 华睿相机连续抓拍与换件自动拍识别

## 前置硬约束（必须遵守）

- 仅通过已挂载的相机 MCP 工具操作相机。
- **若当前会话未挂载相机 MCP 工具或服务未启动**：立即停止并提示用户双击项目目录里的 **`setup-all.bat`**（一键完成 Skill 安装 + 开机静默后台待机 + ViMo X MCP 注册启用，待机时不占 MV Viewer 相机），然后重启一次 ViMo X 即可永久自动连通。**严禁**使用 PowerShell / Shell 搜索本地文件、私自拉起 `server.py --sim` 或绕过 MCP 调 HTTP 接口。

## 执行步骤

按以下步骤持续收集相机动态画面并用当前视觉模型逐帧分析：

1. 先调用 `camera_status` 确认服务在线；若当前处于待机/未连接状态，后续 `capture_control` / `auto_swap_control` 会自动按需连接真实华睿相机并**自动在右侧贴边拉起工作台小窗**（若用户已在 ViMo X 右侧浏览器或小窗中打开则自动复用不重复弹；不要擅自切仿真，仅用户明确说明测试仿真或 USB 摄像头时才传对应 `backend`）。
2. 如果用户希望先预览并由自己决定连拍节奏和张数（例如“让我先看看画面再连拍”），改用 `capture_interactive(default_mode="interval", default_count=3, default_interval_sec=2.0)`，等待用户确认并按 `capture_interactive_poll` 接住所有帧后统一分析。
3. 如果用户要求**“每次换件自动拍 / 画面变动后静止超过 1 秒自动截屏”**：
   - 先调用 `auto_swap_control(action="start", mode="motion", hold_sec=1.0, skip_empty=true)`（默认 `motion` 模式不挑零件大小与颜色；如果用户需要跳过拿走零件后的空台面，提醒先清空台面调用一次 `auto_swap_control(action="calibrate_bg")` 做 5 帧空背景校准；只有用户明确要求防切边/传送带严格框选时才传 `mode="strict"`）；
   - 再循环调用 `wait_next_capture(after_frame_id=..., timeout_sec=45)` 接住每一次换件后自动截取的图像并逐件识别；
   - 拍完用户要求的件数后，调用 `auto_swap_control(action="stop")` 停止后台监控（除非用户明确要求一直保持后台监控），让相机在空闲后自动释放给 MV Viewer。
4. 否则进入全自动固定间隔连续监测（例如“每 3 秒连拍 3 张”）：
   - 调用 `capture_control`，设置 `action="start"`，`interval_sec` 按用户指定秒数（默认 `2.0` 秒）。
   - 按用户指定轮次（未指定默认连续识别 `3` 帧）：
     - 第 1 帧调用 `get_latest_frame` 获取最新画面；
     - 后续每帧调用 `wait_next_capture`，传入上一帧的 `frame_id` 作为 `after_frame_id`（`timeout_sec` 设为 `max(10, interval_sec * 3)` 且不超过 `45`）；
     - 每收到一帧图像，立刻结合原图输出：**帧号与时间、画面主要工件状态、是否出现外观异常或位置变化、以及曝光清晰度评价**。
   - **关键收尾（防止一直连拍并释放给 MV Viewer）**：抓够用户指定的帧数后，除非用户明确说“持续一直拍不要停”，否则**立刻调用 `capture_control(action="stop")`** 停止连续抓拍！这样拍完空闲后后台会自动断开并释放相机句柄给 MV Viewer。
5. 全部轮次完成后汇总一张简明对比表，说明已自动停止连拍（不会长期占用 MV Viewer 相机），并询问用户是否继续监测或微调曝光/增益/白平衡。
