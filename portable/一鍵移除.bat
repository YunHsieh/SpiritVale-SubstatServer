@echo off
chcp 65001 >nul
setlocal
echo.
echo   本工具完全不會安裝到系統，也不會碰遊戲資料夾。
echo   要移除，直接把整個資料夾刪掉就好。
echo.
echo   目前位置：
echo     %~dp0
echo.
echo   注意：資料夾裡的 data\spiritvale.db 存著你記錄過的
echo   裝備與價格，刪掉就沒了。想保留的話請先備份。
echo.
pause
