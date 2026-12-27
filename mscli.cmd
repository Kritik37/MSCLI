@echo off
setlocal
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0__main__.py" %*
) else (
  python "%~dp0__main__.py" %*
)
exit /b %errorlevel%
