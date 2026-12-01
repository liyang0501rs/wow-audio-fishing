@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist ".env.fishing.toml" (
    ".venv\Scripts\python.exe" -B wow_fishing.py --config .env.fishing.toml gui %*
) else (
    ".venv\Scripts\python.exe" -B wow_fishing.py gui %*
)
set "status=%ERRORLEVEL%"
popd
exit /b %status%
