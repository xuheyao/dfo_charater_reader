@echo off
setlocal
pushd "%~dp0"
if not exist "runtime\pythonw.exe" (
  echo Portable Python is missing. Extract the complete package first.
  pause
  exit /b 1
)
start "DFO Reader" "runtime\pythonw.exe" "%~dp0main.pyw"
popd
