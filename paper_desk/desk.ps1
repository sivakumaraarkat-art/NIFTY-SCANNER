<#
Start, stop or check the Paper Desk server (paper trading only, no orders).

  .\paper_desk\desk.ps1 start            # start in the background, open the browser
  .\paper_desk\desk.ps1 start -AutoStart # also start the live paper engine at launch
  .\paper_desk\desk.ps1 stop
  .\paper_desk\desk.ps1 restart
  .\paper_desk\desk.ps1 status

The server's output goes to paper_desk\data\server.log; its process id to
paper_desk\data\server.pid.
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "stop", "restart", "status")]
    [string]$Action = "status",
    [int]$Port = 8000,
    [switch]$AutoStart,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Desk = $PSScriptRoot
$Root = Split-Path $Desk -Parent
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$Server = Join-Path $Desk "server.py"
$DataDir = Join-Path $Desk "data"
$PidFile = Join-Path $DataDir "server.pid"
$LogFile = Join-Path $DataDir "server.log"
$ErrFile = Join-Path $DataDir "server.err.log"
$Url = "http://127.0.0.1:$Port"

function Get-DeskProcess {
    # The recorded process, if it is still a python process running server.py.
    if (Test-Path $PidFile) {
        $id = (Get-Content $PidFile -Raw).Trim()
        if ($id -match '^\d+$') {
            $p = Get-CimInstance Win32_Process -Filter "ProcessId = $id" -ErrorAction SilentlyContinue
            if ($p -and $p.CommandLine -like "*paper_desk*server.py*") { return $p }
        }
    }
    # Otherwise any paper desk server started some other way.
    Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*paper_desk*server.py*" } | Select-Object -First 1
}

function Test-PortBusy {
    [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Test-DeskUp {
    try { Invoke-WebRequest "$Url/api/state" -UseBasicParsing -TimeoutSec 3 | Out-Null; $true } catch { $false }
}

function Start-Desk {
    $running = Get-DeskProcess
    if ($running) {
        Write-Host "Paper Desk is already running (process $($running.ProcessId)) at $Url"
        return
    }
    if (Test-PortBusy) {
        Write-Host "Port $Port is used by another program. Use -Port to pick another, for example: .\paper_desk\desk.ps1 start -Port 8010" -ForegroundColor Red
        exit 1
    }
    if (-not (Test-Path $Python)) {
        Write-Host "Python environment not found at $Python" -ForegroundColor Red
        Write-Host "Create it with:  python -m venv .venv ; .\.venv\Scripts\pip install kiteconnect pandas"
        exit 1
    }
    New-Item -ItemType Directory -Force $DataDir | Out-Null
    $argList = @("-u", "`"$Server`"", "--port", "$Port")
    if ($AutoStart) { $argList += "--autostart" }
    $p = Start-Process -FilePath $Python -ArgumentList $argList -WorkingDirectory $Root `
        -WindowStyle Hidden -RedirectStandardOutput $LogFile -RedirectStandardError $ErrFile -PassThru
    Set-Content -Path $PidFile -Value $p.Id -Encoding ascii
    Write-Host "Starting Paper Desk (process $($p.Id))..." -NoNewline
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        if ($p.HasExited) { break }
        if (Test-DeskUp) {
            Write-Host " running at $Url" -ForegroundColor Green
            if ($AutoStart) { Write-Host "The live paper engine starts if Kite is connected." }
            if (-not $NoBrowser) { Start-Process $Url }
            return
        }
    }
    Write-Host " failed to start." -ForegroundColor Red
    if (Test-Path $ErrFile) { Get-Content $ErrFile -Tail 15 }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    exit 1
}

function Stop-Desk {
    $p = Get-DeskProcess
    if (-not $p) {
        Write-Host "Paper Desk is not running."
        Remove-Item $PidFile -ErrorAction SilentlyContinue
        return
    }
    Stop-Process -Id $p.ProcessId -Force -Confirm:$false
    Remove-Item $PidFile -ErrorAction SilentlyContinue
    Write-Host "Paper Desk stopped (process $($p.ProcessId)). Open paper trades are saved and reload on the next start." -ForegroundColor Yellow
}

function Show-Status {
    $p = Get-DeskProcess
    if ($p -and (Test-DeskUp)) {
        $s = Invoke-RestMethod "$Url/api/state" -TimeoutSec 3
        $engine = if ($s.running) { "running" } else { "stopped" }
        $kite = if ($s.feed.connected) { "connected" } else { "not connected" }
        Write-Host "Paper Desk is up at $Url (process $($p.ProcessId))" -ForegroundColor Green
        Write-Host "  Data mode   : $($s.active)"
        Write-Host "  Engine      : $engine - $($s.status)"
        Write-Host "  Kite        : $kite"
        Write-Host ("  Equity      : Rs {0:N0}, {1} open, {2} closed trades" -f $s.account.equity, $s.positions.Count, $s.account.trades)
    } elseif ($p) {
        Write-Host "Paper Desk process $($p.ProcessId) exists but is not answering at $Url. See $ErrFile" -ForegroundColor Yellow
    } else {
        Write-Host "Paper Desk is not running."
    }
}

switch ($Action) {
    "start"   { Start-Desk }
    "stop"    { Stop-Desk }
    "restart" { Stop-Desk; Start-Sleep -Seconds 1; Start-Desk }
    "status"  { Show-Status }
}
