@echo off
REM ===================================================================
REM  CloudedStore - one-click installer for Windows.
REM  Creates storage, installs Python deps + cloudflared, starts server.
REM ===================================================================
setlocal enabledelayedexpansion
set "SCRIPT_DIR=%~dp0"
set "SERVER_DIR=%SCRIPT_DIR%server"
set "CLOUDEDSTORE_HOME=%CLOUDEDSTORE_HOME%"
if "%CLOUDEDSTORE_HOME%"=="" set "CLOUDEDSTORE_HOME=%USERPROFILE%\CloudedStore"
set "CLOUDEDSTORE_PORT=8000"
set "PORT=%CLOUDEDSTORE_PORT%"

echo ==================================================================
echo   CloudedStore installer
echo ==================================================================

REM ---- find python ----
set "PYTHON=python"
%PYTHON% --version >nul 2>&1
if errorlevel 1 (
  set "PYTHON=py"
  %PYTHON% --version >nul 2>&1
  if errorlevel 1 (
    echo [X] Python 3 is required. Install it from python.org and re-run.
    pause
    exit /b 1
  )
)
%PYTHON% --version

REM ---- create storage structure ----
echo.
echo   Creating storage at: %CLOUDEDSTORE_HOME%
if not exist "%CLOUDEDSTORE_HOME%\uploads"       mkdir "%CLOUDEDSTORE_HOME%\uploads"
if not exist "%CLOUDEDSTORE_HOME%\public_links"  mkdir "%CLOUDEDSTORE_HOME%\public_links"
if not exist "%CLOUDEDSTORE_HOME%\config.json" (
  echo {"pin":"","tunnel":false,"tunnel_url":""}> "%CLOUDEDSTORE_HOME%\config.json"
)
if not exist "%CLOUDEDSTORE_HOME%\public_links\links.json" (
  echo {}> "%CLOUDEDSTORE_HOME%\public_links\links.json"
)

REM ---- python deps ----
%PYTHON% -c "import fastapi, uvicorn, aiofiles, multipart" >nul 2>&1
if errorlevel 1 (
  echo   Installing Python dependencies...
  %PYTHON% -m pip install --disable-pip-version-check -r "%SERVER_DIR%\requirements.txt"
) else (
  echo   Python dependencies already satisfied.
)

REM ---- cloudflared (optional) ----
where cloudflared >nul 2>&1
if errorlevel 1 (
  echo   Installing cloudflared ^(for public tunnels^)...
  curl -L --proto "=https" --tlsv1.2 -sS -o "%TEMP%\cloudflared.exe" https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
  if exist "%TEMP%\cloudflared.exe" (
    if not exist "%USERPROFILE%\bin" mkdir "%USERPROFILE%\bin"
    move /y "%TEMP%\cloudflared.exe" "%USERPROFILE%\bin\cloudflared.exe" >nul
    set "PATH=%USERPROFILE%\bin;%PATH%"
  )
  where cloudflared >nul 2>&1
  if errorlevel 1 echo   [!] cloudflared could not be installed - tunnel feature will be unavailable.
) else (
  echo   cloudflared already installed.
)

REM ---- show URLs ----
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i "IPv4"') do (
  set "IP=%%a"
  set "IP=!IP: =!"
)
echo.
echo ==================================================================
echo   CloudedStore is ready.
echo ==================================================================
echo   Local URL : http://localhost:%PORT%
if defined IP echo   LAN URL   : http://!IP!:%PORT%
echo   Storage   : %CLOUDEDSTORE_HOME%
echo.
echo   Open the URL above, or close this window to stop the server.
echo ==================================================================
echo.

REM ---- start server ----
cd /d "%SERVER_DIR%"
set "CLOUDEDSTORE_PORT=%PORT%"
set "CLOUDEDSTORE_HOME=%CLOUDEDSTORE_HOME%"
%PYTHON% app.py

endlocal
