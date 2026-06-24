@echo off
REM ============================================================
REM Trigger news briefing pipeline (single-shot).
REM 2026-06-16 fixes:
REM   1. Removed Chinese comments (GBK/UTF-8 mismatch on
REM      Chinese Windows cmd swallowed the cd command).
REM   2. Corrected command name (was run_once, real is run-once).
REM   3. Use the project's .venv Python; the system Python
REM      C:\Python314\python.exe does NOT have the briefing
REM      package installed. Only the venv has the editable
REM      install (.venv/Lib/site-packages/__editable__.news_briefing-0.1.0.pth
REM      points to C:\...\src).
REM   4. Redirect stdout+stderr to logs\_schtask_run.log so
REM      failures are visible (schtasks last-result 1 used to
REM      give no hint about the actual error).
REM ============================================================
chcp 65001 >nul
cd /d C:\Users\86528\news-briefing
"C:\Users\86528\news-briefing\.venv\Scripts\python.exe" -m briefing run-once 1>>logs\_schtask_run.log 2>&1
