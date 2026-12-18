@echo off
chcp 65001 >nul
setlocal
set "ATTN=%~dp0..\.venv\Scripts\attn.exe"
if not exist "%ATTN%" (
  echo 找不到 %ATTN%
  echo 请先在项目目录创建虚拟环境：python -m venv .venv，再运行 .venv\Scripts\pip install -e .[dev]
  echo.
  pause
  exit /b 1
)
echo 正在打开 Attention Agent 实时状态视图（attnd 没运行会先在后台启动）……
"%ATTN%" view
if errorlevel 1 pause
