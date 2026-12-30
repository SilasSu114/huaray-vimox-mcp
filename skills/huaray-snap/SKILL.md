---
name: huaray-snap
title: 华睿相机交互弹窗拍图识别
description: 弹出实时预览确认窗口，让用户边看画面边决定要不要拍、单拍还是连拍，确认后直接用 ViMo X 视觉模型识别。
---

# 华睿相机交互弹窗拍图识别

## 前置硬约束（必须遵守）

- 仅通过已挂载的相机 MCP 工具（`capture_interactive`、`capture_interactive_poll`、`capture_control`、`camera_connect` 等）操作相机。
- **若当前会话未挂载相机 MCP 工具、MCP 已关闭或本地 `8765` 服务未启动**：立即停止并提示用户启动 `start-camera.bat`（或 `start-sim.bat` / `start-webcam.bat`）并在 ViMo X「设置 → MCP」中开启服务。**严禁**使用 PowerShell / Shell 搜索用户本地脚本、复制并偷跑 `server.py`、绕过 MCP 调 HTTP 接口或私自启动仿真模式（`--sim`）冒充采图。

## 默认流程（交互确认弹窗）

除非用户明确要求“直接拍 / 不弹窗”，默认优先使用交互确认弹窗，让用户完全掌控拍摄时机与方式：

1. 根据用户问题构造一句简短清晰的 `prompt`（例如：“请对准待检工件正面，调整曝光后选择单拍或连拍并确认”），调用 `capture_interactive`：
   - 若用户提到“拍几张 / 多角度 / 连拍”，将 `default_mode` 设为 `"interval"` 并传入合适的 `default_count`（2–6）与 `default_interval_sec`；否则默认 `default_mode="single"`。
   - `timeout_sec` 保持 `45`（兼容 ViMo X 60 秒单次调用上限）。
2. 处理返回结果：
   - **已返回图像**：直接用当前视觉模型结合原图（及用户填写的备注）分析，输出：
     - 帧号、分辨率、当前曝光（µs）与增益值；
     - 画面中检测到的工件/元器件类别、数量与关键特征；
     - 是否存在划痕、破损、脏污、缺件或模糊/过曝/欠曝问题（如有多帧，补充逐帧对比）。
   - **返回 `waiting` 或 `capturing`**：说明用户仍在调整工件或正在连拍中，立刻调用 `capture_interactive_poll(request_id=...)` 继续等待（最多续等 3 次）；若仍未完成，礼貌告知用户窗口保持开启，确认后发消息即可继续。
   - **返回用户取消（`cancelled`）**：尊重用户决定，不要擅自改调直接抓拍，询问是否需要调整参数或重新发起拍摄。

## 直拍分支（仅当用户明确说“直接拍 / 不弹窗”）

1. 先调用 `capture_control(action="snap")` 立即抓拍 1 张；若提示相机未连接，先调用 `camera_connect` 连接相机后再拍（不要擅自切仿真）。
2. 按上述同样的结构化维度直接输出识图结果。
