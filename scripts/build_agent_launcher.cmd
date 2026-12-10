@echo off
rem 编译 run-agent.exe（把 argv 原样转给 python -m dsh_mini.headless）
rem 依赖 Windows 自带的 .NET Framework 4.x 编译器，不需要装任何东西。
setlocal
set "ROOT=%~dp0.."
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
    echo [build] 找不到 csc.exe，请确认已安装 .NET Framework 4.x
    exit /b 1
)
"%CSC%" /nologo /optimize+ /target:exe /out:"%ROOT%\run-agent.exe" "%ROOT%\scripts\agent_launcher.cs"
if errorlevel 1 exit /b 1
echo [build] 已生成 %ROOT%\run-agent.exe
