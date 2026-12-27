@echo off
setlocal
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0.mscli\engine" %*
) else (
  python "%~dp0.mscli\engine" %*
)
exit /b %errorlevel%
