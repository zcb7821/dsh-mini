@echo off
setlocal EnableExtensions
title dsh-mini
chcp 65001 >nul 2>nul
cd /d "%~dp0"

rem ===================================================================
rem  dsh-mini 一键启动器：双击运行即可
rem  １ 自动找 Python 3.10+（python / py -3 / python3 / 常见安装目录）
rem  ２ 找不到时可自动下载安装 Python（装到当前用户，不需要管理员）
rem  ３ 首次运行自动安装本目录的 dsh-mini 及依赖
rem  ４ 任何失败都会停住窗口并写入 run-chat.log，不会一闪而过
rem  额外参数原样传给 chat，例如：run-chat.cmd -p research
rem ===================================================================

set "LOG=%~dp0run-chat.log"
set "PY_EXE="
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

>"%LOG%" echo [%DATE% %TIME%] launcher start "%CD%"

echo.
echo  ==========================================================
echo    dsh-mini  ·  插件式 agent 演示
echo    日志文件：run-chat.log（出问题把它发出来即可）
echo  ==========================================================
echo.

rem ------------------------ 1. 查找 Python ------------------------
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

rem ---------------------- 2. 没找到：问是否自动装 ----------------------
echo  [提示] 没检测到可用的 Python 3.10 及以上版本。
echo.
set "ANS="
set /p "ANS=  输入 Y 自动下载安装 Python 3.12（约 26MB，装到当前用户，不需要管理员），直接回车退出："
if /i not "%ANS%"=="Y" goto :no_python

set "DL=%TEMP%\python-3.12.10-amd64.exe"
if exist "%DL%" del "%DL%" >nul 2>&1
echo  正在下载 Python 安装包，请稍候...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference='SilentlyContinue'; try { Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile ($env:TEMP + '\python-3.12.10-amd64.exe') -UseBasicParsing } catch { Write-Host ('下载失败：' + $_.Exception.Message); exit 1 }" >>"%LOG%" 2>&1
if not exist "%DL%" goto :download_failed

echo  正在静默安装，约 1-2 分钟，请勿关闭窗口...
"%DL%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 >>"%LOG%" 2>&1
if not exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto :install_failed
set "PY_EXE="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
call :check_py
if not defined PY_EXE goto :install_failed
echo  安装完成。
goto :got_python

rem ------------------------ 3. 校验与装依赖 ------------------------
:got_python
echo  解释器：%PY_EXE%
%PY_EXE% --version >>"%LOG%" 2>&1
%PY_EXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :old_python

%PY_EXE% -c "import dsh_mini" >nul 2>&1
if not errorlevel 1 goto :run
echo.
echo  首次运行：正在安装 dsh-mini 及依赖（只需一次，约 1 分钟）...
%PY_EXE% -m pip install -e . >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
echo  第一次没成功，关闭构建隔离重试...
%PY_EXE% -m pip install -e . --no-build-isolation >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
echo  再试一次国内镜像...
%PY_EXE% -m pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple >>"%LOG%" 2>&1
if not errorlevel 1 goto :installed
goto :pip_failed

:installed
echo  安装完成。
goto :run

rem --------------------------- 4. 启动 ---------------------------
:run
echo.
%PY_EXE% -m dsh_mini chat -p web %*
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" goto :chat_failed
echo  已退出。完整日志：run-chat.log
endlocal & exit /b 0

rem --------------------------- 子过程 ---------------------------
:check_py
%PY_EXE% -c "import sys" >nul 2>&1
if errorlevel 1 set "PY_EXE="
exit /b 0

rem --------------------------- 错误出口 ---------------------------
:no_python
echo.
echo  [错误] 没有可用的 Python 3.10+。
echo  手动安装：https://www.python.org/downloads/windows/
echo  安装第一步务必勾选 "Add python.exe to PATH"，装完重新双击 run-chat.cmd。
echo.
pause
endlocal & exit /b 1

:download_failed
echo.
echo  [错误] Python 安装包下载失败（网络问题）。手动下载：
echo  https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
echo  装好后重新双击 run-chat.cmd。
echo.
pause
endlocal & exit /b 1

:install_failed
echo.
echo  [错误] Python 静默安装未完成。手动下载安装：
echo  https://www.python.org/downloads/windows/
echo  装好后重新双击 run-chat.cmd。日志：run-chat.log
echo.
pause
endlocal & exit /b 1

:old_python
echo.
echo  [错误] 当前 Python 版本过低，本项目要求 3.10 及以上：
%PY_EXE% --version
echo  请安装新版（可与旧版共存），装好后重新双击 run-chat.cmd。
echo.
pause
endlocal & exit /b 1

:pip_failed
echo.
echo  [错误] 依赖安装失败。请在当前目录手动执行：
echo      %PY_EXE% -m pip install -e .
echo  详细报错见 run-chat.log
echo.
pause
endlocal & exit /b 1

:chat_failed
echo  [错误] dsh-mini 异常退出（返回码 %RC%），上面最后几行就是原因。
echo  详细日志：run-chat.log
echo.
pause
endlocal & exit /b 1
