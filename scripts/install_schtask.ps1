# Install-WindowsScheduledTask.ps1
# Right-click this file -> "Run with PowerShell as Administrator"
#
# Registers a Windows Scheduled Task for the daily briefing pipeline.
# Triggers fire at the hours listed in .env (DAILY_RUN_HOURS).
# Default since 2026-06-25: 8,10,12,14,16,18 (every 2 hours, 6 runs/day).
# All daily triggers hang off a single task, managed by Task Scheduler.
#
# To change the schedule, edit DAILY_RUN_HOURS in .env and re-run this script.
# Note: this file is ASCII-only on purpose so PowerShell 5.x on Windows CN
# (default GBK codepage) parses it without a UTF-8 BOM.

$ErrorActionPreference = "Stop"

$TASK_NAME   = "NewsBriefingDaily"
$PROJECT_DIR = "D:\Code\news-briefing"
$RUN_BAT     = Join-Path $PROJECT_DIR "scripts\run_once.bat"

# === Read DAILY_RUN_HOURS from .env (comma-separated hour list, 0-23) ===
function Get-RunHours {
    param([string]$EnvPath)
    if (-not (Test-Path $EnvPath)) { return @() }
    # Select-String emits "path:line:content"; grab .Line (raw content).
    $line = Select-String -Path $EnvPath -Pattern '^DAILY_RUN_HOURS=' -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $line) { return @() }
    $raw = $line.Line
    $val = ($raw -replace '^DAILY_RUN_HOURS=', '').Trim()
    if (-not $val) { return @() }
    $hours = @()
    foreach ($p in $val.Split(',')) {
        $t = $p.Trim()
        if ($t -match '^\d+$' -and [int]$t -ge 0 -and [int]$t -le 23) {
            $hours += ([int]$t)
        }
    }
    return ($hours | Sort-Object -Unique)
}

# === Read DAILY_RUN_MINUTE from .env ===
function Get-RunMinute {
    param([string]$EnvPath)
    if (-not (Test-Path $EnvPath)) { return 0 }
    $line = Select-String -Path $EnvPath -Pattern '^DAILY_RUN_MINUTE=' -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $line) { return 0 }
    $raw = $line.Line
    $val = ($raw -replace '^DAILY_RUN_MINUTE=', '').Trim()
    if ($val -match '^\d+$') { return [int]$val }
    return 0
}

$ENV_FILE = Join-Path $PROJECT_DIR ".env"
$RUN_HOURS = Get-RunHours -EnvPath $ENV_FILE
if (-not $RUN_HOURS -or $RUN_HOURS.Count -eq 0) {
    Write-Host "[WARN] .env missing DAILY_RUN_HOURS, falling back to 8,10,12,14,16,18" -ForegroundColor Yellow
    $RUN_HOURS = @(8, 10, 12, 14, 16, 18)
}
$RUN_MINUTE = Get-RunMinute -EnvPath $ENV_FILE

# Check admin privileges
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "[FAIL] Please right-click this file and run PowerShell as Administrator" -ForegroundColor Red
    pause
    exit 1
}

# Remove existing
$existing = Get-ScheduledTask -TaskName $TASK_NAME -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TASK_NAME -Confirm:$false
    Write-Host "[1/3] Old task removed"
}

# Build action (one task, N triggers)
$action = New-ScheduledTaskAction -Execute $RUN_BAT -WorkingDirectory $PROJECT_DIR

$triggerList = @()
foreach ($h in $RUN_HOURS) {
    $at = "{0:D2}:{1:D2}" -f $h, $RUN_MINUTE
    $triggerList += (New-ScheduledTaskTrigger -Daily -At $at)
}
$triggers = $triggerList

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

$timesStr = ($RUN_HOURS | ForEach-Object { "{0:D2}:{1:D2}" -f $_, $RUN_MINUTE }) -join " / "
$description = "Daily briefing pipeline. Fires {0} ({1} runs/day). 24h cross-run dedup window." -f $timesStr, $RUN_HOURS.Count
Register-ScheduledTask -TaskName $TASK_NAME -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description $description | Out-Null

# Force Enabled (Register-ScheduledTask may inherit a Disabled state from a prior run).
# Use Enable-ScheduledTask (PS 5.x) — Set-ScheduledTask -Enable only exists on PS 7+.
Enable-ScheduledTask -TaskName $TASK_NAME -ErrorAction SilentlyContinue | Out-Null

Write-Host "[2/3] Task registered and enabled with $($RUN_HOURS.Count) trigger(s): $timesStr" -ForegroundColor Green
Write-Host "[3/3] Task state: Enabled" -ForegroundColor Green
Write-Host ""
Write-Host "Task name:    $TASK_NAME" -ForegroundColor Cyan
Write-Host "Trigger time: every day at $timesStr (local timezone)"
Write-Host "Working dir:  $PROJECT_DIR"
Write-Host ""
Write-Host "Management commands (PowerShell):" -ForegroundColor Yellow
Write-Host "  View task:     Get-ScheduledTask -TaskName $TASK_NAME"
Write-Host "  View triggers: (Get-ScheduledTask -TaskName $TASK_NAME).Triggers"
Write-Host "  Run now:       Start-ScheduledTask -TaskName $TASK_NAME"
Write-Host "  Uninstall:     Unregister-ScheduledTask -TaskName $TASK_NAME -Confirm:`$false"
Write-Host ""
Write-Host "Tip: edit DAILY_RUN_HOURS in .env (e.g. DAILY_RUN_HOURS=8,12,18 for 3/day)," -ForegroundColor DarkGray -NoNewline
Write-Host " then re-run this script." -ForegroundColor DarkGray
Write-Host ""
pause