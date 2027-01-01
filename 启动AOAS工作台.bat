@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY="
if exist ".venv-v4\Scripts\python.exe" (
  ".venv-v4\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
  if not errorlevel 1 set "PY=.venv-v4\Scripts\python.exe"
)
if not defined PY (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
  )
)
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY=python"
  )
)
if not defined PY (
  echo 未找到可用的 Python 3.9 及以上版本。
  echo 请先安装 Python 3.9+，或在项目目录创建 .venv-v4 虚拟环境（.venv-v4\Scripts\python.exe）。
  echo 本工具离线运行，不会自动联网安装任何组件；安装依赖请执行：pip install -r requirements-v4-run.txt
  if "%~1"=="" pause
  exit /b 1
)
%PY% -c "import openpyxl" >nul 2>nul
if errorlevel 1 (
  echo [提示] 未检测到 openpyxl 依赖；导入/导出 Excel 前请在项目目录执行：pip install -r requirements-v4-run.txt
)
%PY% -m aoas_ads %*
if errorlevel 1 (
  echo.
  echo 启动失败。请查看上方中文提示；若缺少依赖，请执行：pip install -r requirements-v4-run.txt
  echo 数据目录默认位于 %LOCALAPPDATA%\AOAS Ads，诊断日志位于数据目录 logs\ 下。
  if "%~1"=="" pause
)
endlocal
