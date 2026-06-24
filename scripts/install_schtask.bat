@echo off
REM 安装/重建 Windows 任务计划：每天 08:00 触发
set TASK_NAME=NewsBriefingDaily
set PYTHON_PATH=C:\Python314\python.exe
set PROJECT_DIR=C:\Users\86528\news-briefing
set RUN_BAT=%PROJECT_DIR%\scripts\run_once.bat

echo [1/2] 删除已存在的同名任务（如果有）...
schtasks /Delete /TN "%TASK_NAME%" /F 2>nul

echo [2/2] 创建新任务...
schtasks /Create ^
  /SC DAILY ^
  /TN "%TASK_NAME%" ^
  /TR "\"%RUN_BAT%\"" ^
  /ST 08:00 ^
  /RL HIGHEST ^
  /F

if %ERRORLEVEL%==0 (
  echo [OK] 任务计划已安装：%TASK_NAME% （每天 08:00 触发军工软件每日简报）
  echo.
  echo 查看任务：schtasks /Query /TN "%TASK_NAME%" /V /FO LIST
  echo 立即试运行：schtasks /Run /TN "%TASK_NAME%"
  echo 卸载任务：schtasks /Delete /TN "%TASK_NAME%" /F
) else (
  echo [FAIL] 任务创建失败，请用管理员身份运行本脚本
)

