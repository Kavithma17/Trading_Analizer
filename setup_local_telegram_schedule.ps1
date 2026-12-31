$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root ".venv\Scripts\python.exe"
$taskName = "Trading Analyzer Telegram 4h Scan"

if (-not (Test-Path $python)) {
    throw "Project Python was not found. Set up the project environment before installing this task."
}

Push-Location $root
try {
    & $python -c "from analyzer.alerts import bot_token, telegram_chats; import sys; sys.exit(0 if bot_token() and telegram_chats() else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw "Telegram alert setup is incomplete. Pair a chat with 8_friend_telegram.bat and check ALERT_BOT_TOKEN and ALERT_TELEGRAM_CHATS."
    }
}
finally {
    Pop-Location
}

$triggerTimes = @(
    foreach ($hour in 0, 4, 8, 12, 16, 20) {
        $utc = [DateTime]::SpecifyKind(
            [DateTime]::UtcNow.Date.AddHours($hour).AddMinutes(5),
            [DateTimeKind]::Utc
        )
        [TimeZoneInfo]::ConvertTimeFromUtc($utc, [TimeZoneInfo]::Local).TimeOfDay
    }
)
$triggers = @(
    foreach ($time in $triggerTimes) {
        New-ScheduledTaskTrigger -Daily -At ([DateTime]::Today.Add($time))
    }
)

$action = New-ScheduledTaskAction `
    -Execute (Join-Path $root ".venv\Scripts\pythonw.exe") `
    -Argument "-m analyzer.trigger --run-now" `
    -WorkingDirectory $root
$principal = New-ScheduledTaskPrincipal `
    -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive `
    -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -WakeToRun `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $triggers `
    -Principal $principal `
    -Settings $settings `
    -Description "Backup for cron-job.org: wakes the PC and runs the 4-hour scan (Telegram result) unless that candle was already scanned." `
    -Force | Out-Null

$times = $triggerTimes | Sort-Object | ForEach-Object { ([DateTime]::Today.Add($_)).ToString("HH:mm") }
Write-Host "Installed scheduled task: $taskName"
Write-Host "Daily scan times in this PC's local timezone: $($times -join ', ')"
Write-Host "The task uses this Windows account and runs when you are signed in."
Write-Host "Keep the PC online. Use Task Scheduler to run, disable, or remove the task."
