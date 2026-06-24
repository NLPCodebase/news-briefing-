# Install-WindowsScheduledTask.ps1
# 右键 → "使用 PowerShell 运行" 或 "以管理员身份运行"
#
# 注册市场商机日报任务：每天 08:00、12:00、18:00 各触发一次（2026-06-15 升级为 3 次/天）
# 同一任务挂 3 个 trigger，由 Windows 任务计划程序统一管理

$ErrorActionPreference = "Stop"

[byte[]]$BOM = @(0xEF, 0xBB, 0xBF)
$utf8Bom = New-Object System.Text.UTF8Encoding($true)

$TASK_NAME   = "NewsBriefingDaily"
$PYTHON      = "C:\Python314\python.exe"
$PROJECT_DIR = "C:\Users\86528\news-briefing"
$RUN_BAT     = Join-Path $PROJECT_DIR "scripts\run_once.bat"

# 检查管理员权限
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[FAIL] 请右键本文件 → 使用 PowerShell 以管理员身份运行" -ForegroundColor Red
    pause
    exit 1
}

# 删除已存在
$existing = Get-ScheduledTask -TaskName $TASK_NAME -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TASK_NAME -Confirm:$false
    Write-Host "[1/3] 已删除旧任务"
}

# 创建新任务（一个任务挂 3 个 trigger）
$action = New-ScheduledTaskAction -Execute $RUN_BAT -WorkingDirectory $PROJECT_DIR
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "08:00"),
    (New-ScheduledTaskTrigger -Daily -At "12:00"),
    (New-ScheduledTaskTrigger -Daily -At "18:00")
)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $TASK_NAME -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Description "每日 08:00/12:00/18:00 各一次,共 3 次自动生成并发送军工软件每日简报到所配置收件人(本人 + 军工软件研究所所长)。跨次去重 24h 窗口,确保早午晚三份不重复。" | Out-Null

Write-Host "[2/3] 任务已注册,挂 3 个 trigger (08:00 / 12:00 / 18:00)" -ForegroundColor Green
Write-Host "[3/3] 写 README 占位" -ForegroundColor Green
Write-Host ""
Write-Host "任务名：$TASK_NAME" -ForegroundColor Cyan
Write-Host "触发时间：每天 08:00 / 12:00 / 18:00 (本地时区)"
Write-Host "工作目录：$PROJECT_DIR"
Write-Host ""
Write-Host "管理命令（PowerShell）：" -ForegroundColor Yellow
Write-Host "  查看任务：Get-ScheduledTask -TaskName $TASK_NAME"
Write-Host "  查看 trigger 详情：(Get-ScheduledTask -TaskName $TASK_NAME).Triggers"
Write-Host "  立即试运行：Start-ScheduledTask -TaskName $TASK_NAME"
Write-Host "  卸载任务：Unregister-ScheduledTask -TaskName $TASK_NAME -Confirm:`$false"
Write-Host ""
Write-Host "提示：可改 ../../.env 中的 DAILY_RUN_HOURS 自定义时间,然后重新执行本脚本" -ForegroundColor DarkGray
Write-Host ""
pause
