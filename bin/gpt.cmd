@echo off
setlocal
set "SETUP_HOME=%CODEX_HOME%"
if not defined SETUP_HOME set "SETUP_HOME=%USERPROFILE%\.codex"
if not exist "%SETUP_HOME%\gpt.config.toml" (
  python "%~dp0..\install.py" codex >nul
  if errorlevel 1 exit /b 1
)
set "CODEX_EXE=%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe"
if not exist "%CODEX_EXE%" set "CODEX_EXE=codex.exe"
python "%~dp0gpt_thread.py" --codex "%CODEX_EXE%" --profile "%SETUP_HOME%\gpt.config.toml" --dispatch -- %*
exit /b %errorlevel%
