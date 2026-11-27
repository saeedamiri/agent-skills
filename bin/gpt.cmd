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
if "%~1"=="" goto new_thread
if /i "%~1"=="resume" goto existing_thread
if /i "%~1"=="fork" goto standalone
if not "%~2"=="" goto standalone
set "FIRST_ARGUMENT=%~1"
if "%FIRST_ARGUMENT:~0,1%"=="-" goto standalone
for %%C in (agents exec review login logout mcp plugin app-server remote-control app cloud features help update doctor sandbox debug queue archive delete unarchive) do if /i "%~1"=="%%C" goto standalone
:new_thread
set "ROUTER_THREAD="
for /f "delims=" %%I in ('python "%~dp0gpt_thread.py" --codex "%CODEX_EXE%" --profile "%SETUP_HOME%\gpt.config.toml"') do set "ROUTER_THREAD=%%I"
if not defined ROUTER_THREAD exit /b 1
"%CODEX_EXE%" --remote unix:// --approve-for-me --profile gpt resume "%ROUTER_THREAD%" %*
exit /b %errorlevel%
:existing_thread
set "AGENT_ROLE="
set "CONTEXT_CAP_MAIN="
"%CODEX_EXE%" app-server daemon start >nul
if errorlevel 1 exit /b 1
"%CODEX_EXE%" --remote unix:// --approve-for-me --profile gpt %*
exit /b %errorlevel%
:standalone
set "AGENT_ROLE=router"
set "CONTEXT_CAP_MAIN=185"
"%CODEX_EXE%" --no-daemon --approve-for-me --profile gpt %*
exit /b %errorlevel%
