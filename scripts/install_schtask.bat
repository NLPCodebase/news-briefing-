@echo off
REM 安装/重建 Windows 任务计划:每天 8/10/12/14/16/18 点各触发一次,共 6 次
REM 如需修改触发时间,直接编辑下方 HOURS 列表,然后重新运行本脚本(管理员)
REM 推荐用 PowerShell 版 install_schtask.ps1(会自动从 .env 读 DAILY_RUN_HOURS)

set TASK_NAME=NewsBriefingDaily
set PROJECT_DIR=D:\Code\news-briefing
set PS_SCRIPT=%PROJECT_DIR%\scripts\install_schtask.ps1

echo ============================================================
echo 市场商机日报 - Windows 任务计划安装
echo 时间:每天 8/10/12/14/16/18 点,共 6 次
echo ============================================================
echo.
echo 推荐:此 .bat 现在直接调用 PowerShell 版脚本(会自动从 .env 读 DAILY_RUN_HOURS)
echo.

powershell -ExecutionPolicy Bypass -File "%PS_SCRIPT%"

if %ERRORLEVEL%==0 (
  echo.
  echo ============================================================
  echo [OK] 任务计划已安装:%TASK_NAME%
  echo ============================================================
  echo 查看任务:schtasks /Query /TN "%TASK_NAME%" /V /FO LIST
  echo 立即试运行:schtasks /Run /TN "%TASK_NAME%"
  echo 卸载任务:schtasks /Delete /TN "%TASK_NAME%" /F
) else (
  echo [FAIL] 任务创建失败,请用管理员身份运行本脚本
)
pause