@echo off
setlocal
pushd "%~dp0" || exit /b 1
if "%~1"=="" (
    "%~dp0python\python.exe" -B -m studio.server --open
) else (
    "%~dp0python\python.exe" -B -m studio.server %*
)
set "studio_exit=%errorlevel%"
popd
exit /b %studio_exit%
