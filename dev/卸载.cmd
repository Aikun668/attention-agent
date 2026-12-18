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
echo Attention Agent 一键卸载：停止常驻进程、关闭开机自启、移除 Claude Code hook。记录的数据会保留。
echo.
echo 按任意键开始，直接关掉这个窗口就是取消。
pause >nul
echo.
"%ATTN%" teardown
echo.
echo 按任意键关闭窗口。
pause >nul
