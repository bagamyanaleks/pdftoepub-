@echo off
setlocal
cd /d "%~dp0"

title PDF to EPUB Studio - Tesseract 5 Kurulumu

echo ============================================================
echo   PDF to EPUB Studio - Tesseract 5 ve Turkce Model Kurulumu
echo ============================================================
echo.
set "PY_CMD="
python -c "import sys" >nul 2>nul
if %errorlevel% equ 0 (
    set "PY_CMD=python"
) else (
    py -3 -c "import sys" >nul 2>nul
    if %errorlevel% equ 0 (
        set "PY_CMD=py -3"
    )
)

if "%PY_CMD%"=="" (
    echo [HATA] Python bulunamadi! Lutfen Python kurun ve PATH'e ekleyin.
    pause
    exit /b 1
)

%PY_CMD% scripts\setup_tesseract.py
echo.
pause
