@echo off
rem ===================================================================
rem  dsh-mini 聊天界面启动器（双击运行）
rem  1) 自动探测 Python 3.10+（python / py -3 / python3 依次尝试）
rem  2) 首次运行自动安装本目录的 dsh-mini 及依赖
rem  3) 默认 preset=web，没有 DEEPSEEK_API_KEY 时自动退化为离线演示模型
rem  额外参数会原样传给 chat，例如：run-chat.cmd -p research
rem ===================================================================
chcp 65001 >nul
setlocal
rem 切到本脚本所在目录（即含 pyproject.toml 的项目根），双击时当前目录才正确
cd /d "%~dp0"

rem ---------- 1. 找一个可用的 Python ----------
set "PY_EXE="
where python >nul 2>nul && set "PY_EXE=python"
if not defined PY_EXE (
    py -3 -c "import sys" >nul 2>nul && set "PY_EXE=py -3"
)
if not defined PY_EXE (
    where python3 >nul 2>nul && set "PY_EXE=python3"
)
if not defined PY_EXE (
    echo.
    echo [错误] 没有找到 Python。
    echo 请到 https://www.python.org/downloads/windows/ 下载 3.10 或更高版本，
    echo 安装第一步务必勾选 "Add python.exe to PATH"，装完重新双击本文件。
    echo.
    pause
    exit /b 1
)

rem 版本不够（<3.10）也直接退出，避免后面报一堆看不懂的错
%PY_EXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [错误] Python 版本过低，本项目要求 3.10 及以上。
    %PY_EXE% --version
    echo 请安装新版后重试（旧版可与新版共存，安装时勾选 PATH 即可）。
    echo.
    pause
    exit /b 1
)

rem ---------- 2. 首次运行：装本目录的包 ----------
%PY_EXE% -c "import dsh_mini" >nul 2>nul
if errorlevel 1 (
    echo 首次运行：正在安装 dsh-mini 及依赖（只需一次，约 1 分钟）...
    %PY_EXE% -m pip install -e .
    if errorlevel 1 (
        echo 构建隔离安装失败，改用本机 setuptools 再试一次...
        %PY_EXE% -m pip install -e . --no-build-isolation
    )
    if errorlevel 1 (
        echo.
        echo [错误] 依赖安装失败。手动重试：
        echo     %PY_EXE% -m pip install -e .
        echo 网络慢可换国内镜像：
        echo     %PY_EXE% -m pip install -e . -i https://pypi.tuna.tsinghua.edu.cn/simple
        echo.
        pause
        exit /b 1
    )
)

rem ---------- 3. 启动聊天界面 ----------
%PY_EXE% -m dsh_mini chat -p web %*
endlocal
