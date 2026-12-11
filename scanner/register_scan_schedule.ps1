# Registers the Windows scheduled task that runs scheduled_scan.py on weekdays
# and sends the results to Telegram. Re-run it to change the time:
#   powershell -ExecutionPolicy Bypass -File register_scan_schedule.ps1 -At 2:30PM
param([string]$At = '2:30PM', [string]$TaskName = 'TradingScannerTelegram')
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$act = New-ScheduledTaskAction -Execute (Join-Path $dir 'run_scheduled_scan.bat') -WorkingDirectory $dir
$trg = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $At
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
         -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Minutes 45)
Register-ScheduledTask -TaskName $TaskName -Action $act -Trigger $trg -Settings $set -Force | Out-Null
$i = Get-ScheduledTaskInfo -TaskName $TaskName
"Registered '$TaskName' weekdays at $At | next run: $($i.NextRunTime) | time zone: $((Get-TimeZone).Id)"
