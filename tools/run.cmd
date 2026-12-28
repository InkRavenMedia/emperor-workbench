@echo off
setlocal
pushd "%~dp0..\.." || exit /b 1
"torchenv\Scripts\python.exe" -I -B "apps\workbench\launcher.py" %*
set "status=%errorlevel%"
popd
exit /b %status%
