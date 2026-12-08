@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
echo Stopping bot and SnowLuma started from this folder...
powershell -NoProfile -Command "$root=(Get-Location).Path; Get-CimInstance Win32_Process | Where-Object { ($_.Name -match 'python' -and $_.CommandLine -match 'main\.py' -and $_.CommandLine -notmatch 'ComfyUI' -and $_.ExecutablePath -like ($root + '\.venv\Scripts\python.exe')) -or ($_.Name -match 'node' -and $_.CommandLine -match 'index\.mjs' -and $_.ExecutablePath -like ($root + '\snowluma\node.exe')) } | ForEach-Object { Write-Host ('kill PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force }"
echo Done.
pause
