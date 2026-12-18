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
echo Attention Agent 一键安装，会依次：
echo   1. 安装 Claude Code hook：修改 %USERPROFILE%\.claude\settings.json，改之前自动备份，不动已有条目
echo   2. 导入历史项目：已导入过就跳过
echo   3. 开启开机自启
echo   4. 在后台启动常驻进程
echo.
echo 按任意键开始，直接关掉这个窗口就是取消。
pause >nul
echo.
"%ATTN%" setup --yes
echo.
echo 按任意键关闭窗口。
pause >nul
