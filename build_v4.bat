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
  echo 未找到可用的 Python 3.9 及以上版本，无法执行打包脚本。
  echo 请先安装 Python 3.9+，并安装打包依赖：pip install -r requirements-v4-dev.txt
  if "%~1"=="" pause
  exit /b 1
)
%PY% "%~dp0scripts\build_v4.py" %*
if errorlevel 1 (
  echo.
  echo 打包未完成：请查看上方中文提示（常见原因：未安装 PyInstaller / 缺少文件 / Python 版本过低）。
  if "%~1"=="" pause
)
endlocal
