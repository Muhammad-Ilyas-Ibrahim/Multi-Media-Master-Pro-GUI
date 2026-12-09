@echo off
REM ============================================================
REM  Multi-Media-Master-Pro - Windows build
REM  Produces dist\MultiMediaMasterPro\MultiMediaMasterPro.exe
REM  (macOS / Linux: use build.sh)
REM ============================================================
setlocal

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python is not installed or not on PATH.
    pause
    exit /b 1
)

echo [1/2] Installing / checking dependencies...
python -m pip install --upgrade pip >nul 2>&1
python -m pip install -r requirements.txt pyinstaller pillow
if errorlevel 1 (
    echo ERROR: could not install dependencies.
    pause
    exit /b 1
)

echo [2/2] Building (this can take a few minutes)...
python scripts\build.py %*
if errorlevel 1 (
    echo.
    echo ERROR: Build failed! See the messages above.
    pause
    exit /b 1
)

echo.
echo  Executable: dist\MultiMediaMasterPro\MultiMediaMasterPro.exe
echo.
pause
endlocal
