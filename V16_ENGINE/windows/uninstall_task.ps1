<#
Stops the watchdog and the engine it started, then removes the scheduled task.

  powershell -ExecutionPolicy Bypass -File ops\windows\uninstall_task.ps1
  powershell -ExecutionPolicy Bypass -File ops\windows\uninstall_task.ps1 -StopOnly   (keep the task)
#>
param([switch]$StopOnly)
$taskName = 'NIFTY V14.9 Paper Watchdog'
$project  = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task) { Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }

# Stop only processes that belong to this project: the watchdog and the engine tree.
$mine = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object {
    $_.CommandLine -and $_.CommandLine.Contains($project) -and
    ($_.CommandLine -match 'nifty_supervisor\.py|NIFTY_V14_9_PAPER_FINAL_DB_SNAPSHOT\.py|index_oi_scanner_stage[89]\.py')
}
foreach ($p in $mine) {
    & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null
    "Stopped PID $($p.ProcessId)"
}
if (-not $mine) { 'No watchdog or engine process was running.' }

if ($task -and -not $StopOnly) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    "Removed task: $taskName"
} elseif (-not $task) {
    "Task not found: $taskName"
}
