@echo off
setlocal
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "CW_DEFER_CATALOG=1"
set "CW_ASSEMBLY=%ROOT%\assembly\mcp.yaml"
call "%ROOT%\bin\cw.cmd" %*
exit /b %ERRORLEVEL%
