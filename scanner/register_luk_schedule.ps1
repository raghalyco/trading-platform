$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$log = Join-Path $dir 'luk_schedule.log'
try {
  $act  = New-ScheduledTaskAction -Execute (Join-Path $dir 'run_luk_scan_silent.bat') -WorkingDirectory $dir
  $trg  = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 2:00PM
  $set  = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
  Register-ScheduledTask -TaskName 'MartinLukScan' -Action $act -Trigger $trg -Settings $set -Force | Out-Null
  $t = Get-ScheduledTask -TaskName 'MartinLukScan'
  $i = Get-ScheduledTaskInfo -TaskName 'MartinLukScan'
  "OK registered $(Get-Date) | state=$($t.State) | next run=$($i.NextRunTime) | tz=$((Get-TimeZone).Id)" | Out-File $log -Encoding utf8
} catch { "FAILED $(Get-Date): $_" | Out-File $log -Encoding utf8 }
