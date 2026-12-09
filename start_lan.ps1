$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$LocalIp = (Get-NetIPAddress -AddressFamily IPv4 |
  Where-Object {
    $_.IPAddress -notlike "127.*" -and
    $_.IPAddress -notlike "169.254.*" -and
    $_.InterfaceAlias -notmatch "vEthernet|Loopback|Virtual"
  } |
  Select-Object -First 1 -ExpandProperty IPAddress)

if (-not $LocalIp) { $LocalIp = "TU_IP_LOCAL" }

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " SciTrace listo para tu red Wi-Fi (LAN)" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " Desde este PC:        http://localhost:5173"
Write-Host " Desde otros equipos:  http://$LocalIp`:5173" -ForegroundColor Green
Write-Host " API Backend (LAN):    http://$LocalIp`:8000"
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host ""

$VenvPython = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
  $VenvPython = "py"
  $BackendCmd = "Set-Location '$RootDir'; py -3.14 -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000 --reload"
} else {
  $BackendCmd = "Set-Location '$RootDir'; & '$VenvPython' -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000 --reload"
}

Start-Process powershell -ArgumentList "-NoExit", "-Command", $BackendCmd
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$RootDir\frontend'; npm run dev"
