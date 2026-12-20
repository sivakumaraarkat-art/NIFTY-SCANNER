<#
Registers the "NIFTY V14.9 Paper Watchdog" task for the current Windows user.

  powershell -ExecutionPolicy Bypass -File ops\windows\install_task.ps1
  powershell -ExecutionPolicy Bypass -File ops\windows\install_task.ps1 -AutoLogin

The task starts the watchdog at 08:50 on weekdays, re-checks every 10 minutes
until 15:50 (a no-op while the watchdog is already running) and also starts it
when you sign in. It runs only while you are signed in to Windows.

-AutoLogin makes the watchdog run scripts\auto_kite_auth.py when the Kite token
is missing or rejected. Leave it off to log in to Kite yourself each morning.
#>
param([switch]$AutoLogin)
$ErrorActionPreference = 'Stop'

$taskName = 'NIFTY V14.9 Paper Watchdog'
$project  = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$pythonw  = Join-Path $project '.venv-win\Scripts\pythonw.exe'
$script   = Join-Path $PSScriptRoot 'nifty_supervisor.py'
if (-not (Test-Path $pythonw)) { throw "Missing $pythonw - create the .venv-win environment first." }

$arguments = '"{0}"' -f $script
if ($AutoLogin) { $arguments += ' --auto-login' }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $project

$daily = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At '08:50'
$repeat = New-ScheduledTaskTrigger -Once -At '08:50' -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 7)
$daily.Repetition = $repeat.Repetition

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -WakeToRun -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$description = 'Starts and watches the NIFTY V14.9 paper-trading engine and sends Telegram alerts. Paper only: no orders are placed.'

$triggers = @($daily, (New-ScheduledTaskTrigger -AtLogOn -User $user))
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings `
        -Principal $principal -Description $description -Force | Out-Null
    $logon = 'yes'
} catch {
    # A sign-in trigger needs an elevated prompt on some PCs; the weekday trigger does not.
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $daily -Settings $settings `
        -Principal $principal -Description $description -Force | Out-Null
    $logon = 'no (needs an administrator prompt; weekday trigger is active)'
}

$task = Get-ScheduledTask -TaskName $taskName
$info = Get-ScheduledTaskInfo -TaskName $taskName
"Task            : $taskName"
"State           : $($task.State)"
"Runs            : $pythonw $arguments"
"Sign-in trigger : $logon"
"Next run        : $($info.NextRunTime)"
