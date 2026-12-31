@echo off
cd /d "%~dp0"
echo 正在安装依赖（仅需一次，需联网）...
python -m pip install -r requirements.txt
if %errorlevel%==0 goto done
py -m pip install -r requirements.txt
if %errorlevel%==0 goto done
echo.
echo 安装失败：请确认已安装 Python 3.9 或更高版本，
echo 且安装时勾选了 Add Python to PATH。
echo 下载地址：https://www.python.org/downloads/
:done
pause
