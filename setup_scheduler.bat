@echo off
REM Run once as Administrator to register Agent 2 jobs
REM Usage: setup_scheduler.bat C:\path\to\python.exe C:\agent2

set PYTHON=%1
set AGENT_DIR=%2

schtasks /Create /TN "Agent2_Onboarding" ^
  /TR "%PYTHON% %AGENT_DIR%\content_mill_agent.py onboarding" ^
  /SC DAILY /ST 09:00 ^
  /RU SYSTEM /RL HIGHEST /F

schtasks /Create /TN "Agent2_WeeklyRun" ^
  /TR "%PYTHON% %AGENT_DIR%\content_mill_agent.py weekly" ^
  /SC WEEKLY /D MON /ST 06:00 ^
  /RU SYSTEM /RL HIGHEST /F

echo Tasks created:
echo   Agent2_Onboarding  - daily 9:00 AM
echo   Agent2_WeeklyRun   - every Monday 6:00 AM
echo Verify: taskschd.msc
