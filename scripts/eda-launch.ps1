<#
.SYNOPSIS
  Launch EasyEDA Pro with the Chrome DevTools debug port open, so the UI can be
  automated when the eda.* API cannot do the job.

.DESCRIPTION
  Several PCB APIs are broken on v2.2.47.7 (all pcb_PrimitiveAttribute /
  pcb_PrimitiveString methods, setDocumentSource, sch_Drc.check). UI automation
  over CDP is the fallback: it drives the app exactly as a human would.

  Use this INSTEAD of the normal shortcut whenever you want scripted UI control.

.EXAMPLE
  ./scripts/eda-launch.ps1
  ./scripts/eda-launch.ps1 -Port 9224 -Force
#>
[CmdletBinding()]
param(
    [int]$Port = 9224,
    [string]$Exe = "C:\Program Files\easyeda-pro\easyeda-pro.exe",
    [switch]$Force   # close a running instance without asking
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $Exe)) {
    throw "EasyEDA Pro not found at '$Exe'. Pass -Exe with the correct path."
}

# Already listening? nothing to do.
try {
    $v = Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 2
    Write-Host "Debug port $Port already open - $($v.Browser)" -ForegroundColor Green
    return
} catch { }

$running = Get-Process -Name "easyeda-pro" -ErrorAction SilentlyContinue
if ($running) {
    if (-not $Force) {
        Write-Warning "EasyEDA Pro is running WITHOUT the debug port."
        Write-Warning "Save your work, then re-run with -Force to close and relaunch it."
        return
    }
    Write-Host "Closing $($running.Count) EasyEDA process(es)..." -ForegroundColor Yellow
    $running | ForEach-Object { $_.CloseMainWindow() | Out-Null }
    Start-Sleep -Seconds 3
    Get-Process -Name "easyeda-pro" -ErrorAction SilentlyContinue |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

Write-Host "Launching with --remote-debugging-port=$Port ..." -ForegroundColor Cyan
Start-Process -FilePath $Exe -ArgumentList "--remote-debugging-port=$Port"

for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 1
    try {
        $v = Invoke-RestMethod "http://127.0.0.1:$Port/json/version" -TimeoutSec 2
        Write-Host "READY - $($v.Browser)" -ForegroundColor Green
        Write-Host "Now open your project, then run the automation script." -ForegroundColor Green
        return
    } catch { }
}
throw "Debug port $Port did not open within 40s."
