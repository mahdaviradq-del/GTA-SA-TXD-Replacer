@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo GTA SA TXD Replacer - Portable EXE Build
echo ==========================================
echo.

python -m pip install --upgrade pip
if errorlevel 1 goto :error
python -m pip install -r requirements.txt
if errorlevel 1 goto :error
python -m pip install --upgrade pyinstaller
if errorlevel 1 goto :error

if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

python make_icon_ico.py
if errorlevel 1 goto :error

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "GTA SA TXD Replacer" ^
  --icon "icon.ico" ^
  --add-data "icon.ico;." ^
  main.py

if errorlevel 1 goto :error

call Refresh_Icon_Cache.bat

echo.
echo ==========================================
echo BUILD SUCCESSFUL
echo EXE:
echo %CD%\dist\GTA SA TXD Replacer.exe
echo ==========================================
pause
exit /b 0

:error
echo.
echo BUILD FAILED.
echo Check the error messages above.
pause
exit /b 1
