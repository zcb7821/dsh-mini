@echo off
rem ===================================================================
rem  dsh-mini headless agent  (for harness-bench / any judge)
rem  one task in  ->  one answer out
rem    argv   : e.g. --baseurl https://... --key <token> prompt "question"
rem    stdin  : used when no question argument is given
rem    stdout : <hb_result>{"answer":...,"outputs":[],"trace":"..."}</hb_result>
rem    stderr : tool trace / errors
rem
rem  All comments are ASCII on purpose: Windows cmd reads this file with the
rem  system GBK code page. Non-ASCII comment bytes can be mis-parsed as
rem  commands under some runner locales and stall the agent (seen in precheck).
rem
rem  The real work is done by run-agent.exe: cmd.exe would re-parse arguments
rem  and corrupt quotes / & % ^ in the question, so this script only forwards.
rem  DSH_AGENT_CWD keeps the platform's temp working dir for trace files.
rem ===================================================================
setlocal EnableExtensions
if not defined DSH_AGENT_CWD set "DSH_AGENT_CWD=%CD%"
cd /d "%~dp0"

if not exist "%~dp0run-agent.exe" call "%~dp0scripts\build_agent_launcher.cmd" >nul 2>nul
if not exist "%~dp0run-agent.exe" (
  echo [run-agent] run-agent.exe missing and auto-build failed. Run scripts\build_agent_launcher.cmd manually. >&2
  exit /b 3
)

"%~dp0run-agent.exe" %*
exit /b %ERRORLEVEL%
