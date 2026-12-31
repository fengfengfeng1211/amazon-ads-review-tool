@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "广告复盘标记工具.py" %*
) else (
  python "广告复盘标记工具.py" %*
)
pause
