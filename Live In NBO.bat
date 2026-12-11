@echo off
REM Double-click to open the Live In NBO menu.
cd /d "%~dp0"
if exist ".venv\Scripts\nbo.exe" (
    ".venv\Scripts\nbo.exe"
) else (
    nbo
)
if errorlevel 1 pause
