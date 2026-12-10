@echo off
rem ===================================================================
rem  dsh-mini headless agent  (for harness-bench / any judge)
rem  one task in  ->  one answer out
rem    argv   : e.g. --baseurl https://... --key <token> prompt "题目"
rem    stdin  : used when no question argument is given
rem    stdout : final answer ONLY  (this is what the judge scores)
rem    stderr : tool trace / errors
rem
rem  真正干活的是 run-agent.exe：cmd.exe 会把参数再解析一遍，题目里带引号或
rem  & % ^ 时会被改写，所以这里只做转发（exe 不存在就先编译）。
rem ===================================================================
setlocal EnableExtensions
cd /d "%~dp0"

if not exist "%~dp0run-agent.exe" call "%~dp0scripts\build_agent_launcher.cmd" >nul 2>nul
if not exist "%~dp0run-agent.exe" (
  echo [run-agent] 缺少 run-agent.exe，且自动编译失败：请手动运行 scripts\build_agent_launcher.cmd >&2
  exit /b 3
)

"%~dp0run-agent.exe" %*
exit /b %ERRORLEVEL%

