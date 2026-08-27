@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "SpiritValeSubstat.exe" goto :missing
echo.
echo   正在啟動 SpiritVale 詞條評分...
echo   瀏覽器會自動打開，關掉這個視窗即可結束。
echo.
start "" "SpiritValeSubstat.exe"
exit /b 0
:missing
echo.
echo   找不到 SpiritValeSubstat.exe
echo.
echo   請確認你已經把壓縮檔「完整解壓縮」到一個資料夾，
echo   而不是直接在壓縮檔裡面點擊執行。
echo.
pause
exit /b 1
