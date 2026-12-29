@echo off
setlocal
title TG MCP - Telegram API
color 0F
"%~dp0.venv\Scripts\python.exe" -I -m tg_mcp login
pause
