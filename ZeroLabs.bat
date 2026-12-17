@echo off
REM Double-click to start ZeroLabs. First run installs everything (needs internet).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
if errorlevel 1 (
  echo.
  echo ZeroLabs stopped with an error. See the messages above.
  pause
)
