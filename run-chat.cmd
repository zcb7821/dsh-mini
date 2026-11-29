@echo off
rem ===================================================================
rem  dsh-mini 聊天界面启动器（双击运行）
rem  默认 preset=web，没有 DEEPSEEK_API_KEY 时自动退化为离线演示模型
rem  额外参数会原样传给 chat，例如：run-chat.cmd -p research
rem ===================================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 优先用 PATH 里的 python；找不到时退回本机已安装 dsh-mini 的解释器
set "PY_EXE=python"
where python >nul 2>nul || set "PY_EXE=D:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe"

"%PY_EXE%" -m dsh_mini chat -p web %*
if errorlevel 1 (
    echo.
    echo 启动失败。若提示找不到 dsh_mini，请先执行：
    echo     "%PY_EXE%" -m pip install -e . --no-build-isolation
    echo.
    pause
)
endlocal
