@echo off
rem ===================================================================
rem  dsh-mini headless agent  (for harness-bench / any judge)
rem  one task in  ->  one answer out
rem    stdin  : task text   (used when no argument is given)
rem    argv   : task text   (used when an argument is given)
rem    stdout : final answer ONLY  (this is what the judge scores)
rem    stderr : tool trace, appended to agent-debug.log
rem ===================================================================
setlocal EnableExtensions
rem  NOTE: do NOT run "chcp 65001" here. When stdin is redirected (which is how
rem  a judge feeds the task in), chcp re-opens the console input handle and the
rem  redirected file/pipe is lost -- the agent then reads 0 bytes and exits 2.
rem  Python's own encoding is forced below, so the code page does not matter.
cd /d "%~dp0"

set "LOG=%~dp0agent-debug.log"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem  make sure THIS folder is what runs, even if another copy is installed
if exist "%~dp0src\dsh_mini\__init__.py" set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

>>"%LOG%" echo [%DATE% %TIME%] start argv=[%*] cwd=[%CD%]

set "PY_EXE="
python -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_EXE=python"
if defined PY_EXE goto :have_python
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY_EXE=py -3"
if defined PY_EXE goto :have_python
if exist "D:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe" set "PY_EXE=D:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe"
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY_EXE goto :have_python
>>"%LOG%" echo [ERROR] no python found in PATH
echo no python found >&2
exit /b 3

:have_python
>>"%LOG%" echo python=[%PY_EXE%] PYTHONPATH=[%PYTHONPATH%]

if not "%~1"=="" (
  %PY_EXE% -m dsh_mini ask %* -p web --trace 2>>"%LOG%"
) else (
  %PY_EXE% -m dsh_mini ask - -p web --trace 2>>"%LOG%"
)
set "RC=%ERRORLEVEL%"
>>"%LOG%" echo exit=%RC%
exit /b %RC%
