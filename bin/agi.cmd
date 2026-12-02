@echo off
setlocal
set "SETUP_HOME=%ANTIGRAVITY_CONFIG_DIR%"
if not defined SETUP_HOME set "SETUP_HOME=%USERPROFILE%\.gemini\config"
if not exist "%SETUP_HOME%\agi.config.json" (
  python "%~dp0..\install.py" agy >nul
  if errorlevel 1 exit /b 1
)
if not exist "%SETUP_HOME%\agents\agi-router.md" (
  python "%~dp0..\install.py" agy >nul
  if errorlevel 1 exit /b 1
)
python "%~dp0agi_launcher.py" %*
exit /b %errorlevel%
