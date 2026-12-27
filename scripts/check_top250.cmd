@echo off
setlocal
pushd "%~dp0.." || exit /b 1
echo PJ2 S3 - Local ranking, selected details and preview. Press Ctrl+C to stop.
".\.venv\Scripts\python.exe" -E -s -B -X utf8 -m scripts.top250_bridge
set "rc=%ERRORLEVEL%"
popd
if not "%rc%"=="0" pause
exit /b %rc%
