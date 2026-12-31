@echo off
chcp 65001 >nul
cd /d "%~dp0"
learning-harness.exe serve
rem 页面会自动打开; 没打开就手动访问 http://127.0.0.1:8765
echo.
echo (网页界面已停止, 这个窗口可以关闭)
pause
