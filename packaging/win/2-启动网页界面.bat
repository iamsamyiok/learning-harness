@echo off
chcp 65001 >nul
cd /d "%~dp0"
start "" /b cmd /c "timeout /t 4 >nul & start "" http://127.0.0.1:8765"
learning-harness.exe serve
echo.
echo (网页界面已停止, 这个窗口可以关闭)
pause
