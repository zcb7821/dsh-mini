@echo off
setlocal EnableExtensions
title dsh-mini
chcp 65001 >nul 2>nul
cd /d "%~dp0"

rem ===================================================================
rem  dsh-mini launcher -- just double-click this file
rem  1) looks for Python 3.10+ : python / py -3 / python3 / common folders
rem  2) if none found, offers to install Python 3.12 per-user, no admin
rem  3) first run installs dsh-mini and its dependencies
rem  4) never closes silently : every error pauses and logs to run-chat.log
rem  extra args are passed to chat, e.g. :  run-chat.cmd -p research
rem ===================================================================

rem  make sure THIS folder is what runs, even if another copy is installed
if exist "%~dp0src\dsh_mini\__init__.py" set "PYTHONPATH=%~dp0src;%PYTHONPATH%"

set "LOG=%~dp0run-chat.log"
set "PY_EXE="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

>"%LOG%" echo [%DATE% %TIME%] launcher start "%CD%"

echo.
echo  ==========================================================
echo    dsh-mini : plugin based agent demo
echo    log file : run-chat.log
echo  ==========================================================
echo.

rem ------------------------ 1. find Python ------------------------
where python >nul 2>nul
if errorlevel 1 goto :try_py_launcher
where python | find /i "WindowsApps" >nul
if not errorlevel 1 goto :try_py_launcher
set "PY_EXE=python"
call :check_py
if defined PY_EXE goto :got_python

:try_py_launcher
py -3 -c "import sys" >nul 2>&1
if errorlevel 1 goto :try_python3
set "PY_EXE=py -3"
goto :got_python

:try_python3
where python3 >nul 2>nul
if errorlevel 1 goto :try_known_dirs
set "PY_EXE=python3"
call :check_py
if defined PY_EXE goto :got_python

:try_known_dirs
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY_EXE="%LOCALAPPDATA%\Programs\Python\Python313\python.exe""
if defined PY_EXE goto :got_python
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
if defined PY_EXE goto :got_python
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE="%LOCALAPPDATA%\Programs\Python\Python311\python.exe""
if defined PY_EXE goto :got_python
if exist "%ProgramFiles%\Python313\python.exe" set "PY_EXE="%ProgramFiles%\Python313\python.exe""
if defined PY_EXE goto :got_python
if exist "%ProgramFiles%\Python312\python.exe" set "PY_EXE="%ProgramFiles%\Python312\python.exe""
if defined PY_EXE goto :got_python
if exist "%USERPROFILE%\anaconda3\python.exe" set "PY_EXE="%USERPROFILE%\anaconda3\python.exe""
if defined PY_EXE goto :got_python
if exist "%USERPROFILE%\miniconda3\python.exe" set "PY_EXE="%USERPROFILE%\miniconda3\python.exe""
if defined PY_EXE goto :got_python

rem ------------------ 2. not found : offer auto install ------------------
echo  [INFO] No Python 3.10+ found on this machine.
echo.
set "ANS="
set /p "ANS=  Type Y then Enter to auto-install Python 3.12 (26MB, per-user, no admin), or just Enter to quit: "
if /i not "%ANS%"=="Y" goto :no_python

set "DL=%TEMP%\python-3.12.10-amd64.exe"
if exist "%DL%" del "%DL%" >nul 2>&1
echo.
echo  Downloading Python installer, please wait...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try { Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile ($env:TEMP + '\python-3.12.10-amd64.exe') -UseBasicParsing } catch { Write-Host ('download failed: ' + $_.Exception.Message); exit 1 }" >>"%LOG%" 2>&1
if not exist "%DL%" goto :download_failed

echo  Installing silently, 1-2 minutes. Do not close this window...
"%DL%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 >>"%LOG%" 2>&1
if not exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto :install_failed
set "PY_EXE="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
call :check_py
if not defined PY_EXE goto :install_failed
echo  Python installed.
goto :got_python

rem ------------------------ 3. deps and run ------------------------
:got_python
echo  interpreter : %PY_EXE%
%PY_EXE% --version >>"%LOG%" 2>&1
%PY_EXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :old_python

%PY_EXE% -c "import dsh_mini" >nul 2>&1
if not errorlevel 1 goto :run
echo.
echo  First run : installing dsh-mini and dependencies, about 1 minute...
%PY_EXE% -m pip install -e . >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
echo  Retry without build isolation...
%PY_EXE% -m pip install -e . --no-build-isolation >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
echo  Retry with a mirror...
%PY_EXE% -m pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
goto :pip_failed

:installed
echo  Dependencies ready.
goto :run

:run
echo.
%PY_EXE% -m dsh_mini chat -p web %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" goto :chat_failed
echo  Done. Full log: run-chat.log
endlocal & exit /b 0

rem --------------------------- subroutines ---------------------------
:check_py
%PY_EXE% -c "import sys" >nul 2>&1
if errorlevel 1 set "PY_EXE="
exit /b 0

rem --------------------------- error exits ---------------------------
:no_python
echo.
echo  [ERROR] No usable Python 3.10+ found.
echo  Manual install : https://www.python.org/downloads/windows/
echo  Tick "Add python.exe to PATH" during setup, then double-click run-chat.cmd again.
echo.
pause
endlocal & exit /b 1

:download_failed
echo.
echo  [ERROR] Python installer download failed (network issue). Manual download :
echo  https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
echo  Then double-click run-chat.cmd again.
echo.
pause
endlocal & exit /b 1

:install_failed
echo.
echo  [ERROR] Silent Python install did not finish. Manual install :
echo  https://www.python.org/downloads/windows/
echo  Then double-click run-chat.cmd again. See run-chat.log
echo.
pause
endlocal & exit /b 1

:old_python
echo.
echo  [ERROR] This Python is too old, 3.10+ is required :
%PY_EXE% --version
echo  Install a newer one, then double-click run-chat.cmd again.
echo.
pause
endlocal & exit /b 1

:pip_failed
echo.
echo  [ERROR] Dependency install failed. Run this by hand in this folder :
echo      %PY_EXE% -m pip install -e .
echo  Details are in run-chat.log
echo.
pause
endlocal & exit /b 1

:chat_failed
echo  [ERROR] dsh-mini exited with code %RC% : the lines above show why.
echo  Full log : run-chat.log
echo.
pause
endlocal & exit /b 1
