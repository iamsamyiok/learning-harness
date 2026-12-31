@echo off
chcp 65001 >nul
cd /d "%~dp0"
learning-harness.exe setup
echo.
echo (配置完成后, 这个窗口可以关闭)
pause
