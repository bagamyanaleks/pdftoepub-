@echo off
setlocal
cd /d "%~dp0"

title PDF to EPUB Studio - Gereksinim Kurulumu

echo ============================================================
echo   PDF to EPUB and AZW3 Studio - Tam Kurulum Sihirbazi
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

echo [1/2] Python paketleri yukleniyor (requirements.txt)...
%PY_CMD% -m pip install --upgrade pip
%PY_CMD% -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [!] Python paketleri yuklenirken hata olustu!
    pause
    exit /b %errorlevel%
)
echo.
echo [2/2] Tesseract 5 ve Turkce dil modelleri kuruluyor...
%PY_CMD% scripts\setup_tesseract.py
echo.
echo ============================================================
echo   [OK] Tum kurulumlar tamamlandi!
echo   Web Studio'yu baslatmak icin start_studio.bat calistirabilirsiniz.
echo ============================================================
echo.
pause
