# 在 Windows 上建置便攜版。需要 Python 3.11+。
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "[1/5] 建立虛擬環境..." -ForegroundColor Cyan
if (-not (Test-Path ".venv")) { python -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -e ".[build]"

Write-Host "[2/5] 執行測試..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "測試未通過，中止建置" }

Write-Host "[3/5] 打包 exe..." -ForegroundColor Cyan
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
& .\.venv\Scripts\pyinstaller.exe --clean --noconfirm packaging\SpiritValeSubstat.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失敗" }

Write-Host "[4/5] 組裝便攜版..." -ForegroundColor Cyan
$out = "dist\SpiritVale詞條評分_便攜版"
Remove-Item -Recurse -Force $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path $out | Out-Null
Copy-Item -Recurse "dist\SpiritValeSubstat\*" $out
Copy-Item "portable\*" $out
New-Item -ItemType Directory -Path "$out\data" -Force | Out-Null
Copy-Item "data\class_weights.yaml","data\potential_pools.yaml" "$out\data"

Write-Host "[5/5] 壓縮..." -ForegroundColor Cyan
$zip = "dist\SpiritVale詞條評分_便攜版.zip"
Remove-Item -Force $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$out\*" -DestinationPath $zip

Write-Host ""
Write-Host "完成： $zip" -ForegroundColor Green
Write-Host "請在乾淨的 Windows 上解壓縮並雙擊「一鍵啟動.bat」實測後再發布。" -ForegroundColor Yellow
