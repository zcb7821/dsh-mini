@echo off
rem Build run-agent.exe (forwards argv verbatim to python -m dsh_mini.headless).
rem Uses the .NET Framework C# compiler shipped with Windows; no extra deps.
rem ASCII-only comments: cmd.exe reads this under GBK and mangles non-ASCII.
setlocal
set "ROOT=%~dp0.."
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
    echo [build] csc.exe not found. Install .NET Framework 4.x.
    exit /b 1
)
"%CSC%" /nologo /optimize+ /target:exe /out:"%ROOT%\run-agent.exe" "%ROOT%\scripts\agent_launcher.cs"
if errorlevel 1 exit /b 1
echo [build] Generated %ROOT%\run-agent.exe
