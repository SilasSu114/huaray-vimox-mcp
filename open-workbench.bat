@echo off
title Reopen Camera Mini-Window - Huaray MCP
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $r = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/api/open_preview' -TimeoutSec 4; if ($r.opened) { exit 0 } else { Write-Host ('[WARN] Window open result: ' + ($r | ConvertTo-Json -Compress)); exit 1 } } catch { Write-Host '[ERROR] MCP server is not running on http://127.0.0.1:8765.'; Write-Host '        Please start start-camera.bat / start-sim.bat / install-autostart.bat first.'; exit 1 }"
if errorlevel 1 pause
