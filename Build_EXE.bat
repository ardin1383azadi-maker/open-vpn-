@echo off
title OpenVPN RGB Tester - Auto EXE Builder
cd /d "%~dp0"

echo ========================================================
echo   OpenVPN RGB Tester - Automatic Windows .EXE Builder
echo ========================================================
echo.
echo Working folder: "%~dp0"
echo.

if not exist "openvpn_tester.py" goto NO_PY_FILE
if not exist "requirements.txt" goto NO_REQ_FILE

set "PY_CMD="

where py >nul 2>nul
if errorlevel 1 goto TRY_PYTHON
py -3 --version >nul 2>nul
if errorlevel 1 goto TRY_PYTHON
set "PY_CMD=py -3"
goto FOUND_PYTHON

:TRY_PYTHON
where python >nul 2>nul
if errorlevel 1 goto TRY_WINGET
python --version >nul 2>nul
if errorlevel 1 goto TRY_WINGET
set "PY_CMD=python"
goto FOUND_PYTHON

:TRY_WINGET
echo [INFO] Python is not installed yet.
echo [INFO] Attempting automatic install of Python 3.12 via winget...
where winget >nul 2>nul
if errorlevel 1 goto NO_PYTHON
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%D\python.exe" set "PY_CMD=%%D\python.exe"
if defined PY_CMD goto FOUND_PYTHON
goto NO_PYTHON

:FOUND_PYTHON
echo [1/4] Python found: %PY_CMD%
echo.
if exist ".venv\Scripts\python.exe" goto VENV_READY
echo [2/4] Creating virtual environment (.venv)...
%PY_CMD% -m venv .venv
if errorlevel 1 goto FAIL_VENV

:VENV_READY
echo [2/4] Activating .venv environment...
call ".venv\Scripts\activate.bat"
if errorlevel 1 goto FAIL_VENV

echo.
echo [3/4] Installing required packages (PyQt6, requests, pyinstaller)...
echo       This may take 1-2 minutes depending on your internet speed.
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 goto FAIL_PIP

echo.
echo [4/4] Building OpenVPN-RGB-Tester.exe (with Admin UAC)...
pyinstaller --noconfirm --clean --onefile --windowed --uac-admin --name "OpenVPN-RGB-Tester" openvpn_tester.py
if errorlevel 1 goto FAIL_BUILD

if not exist "dist\OpenVPN-RGB-Tester.exe" goto FAIL_OUTPUT
copy /Y "dist\OpenVPN-RGB-Tester.exe" "%USERPROFILE%\Desktop\OpenVPN-RGB-Tester.exe" >nul 2>nul

echo.
echo ========================================================
echo   [SUCCESS] OpenVPN-RGB-Tester.exe is ready!
echo   Folder : "%~dp0dist\OpenVPN-RGB-Tester.exe"
if exist "%USERPROFILE%\Desktop\OpenVPN-RGB-Tester.exe" echo   Desktop: "%USERPROFILE%\Desktop\OpenVPN-RGB-Tester.exe"
echo ========================================================
echo.
explorer /select,"%~dp0dist\OpenVPN-RGB-Tester.exe"
goto END

:NO_PY_FILE
echo [ERROR] openvpn_tester.py was NOT found in this folder!
echo Make sure you EXTRACTED the zip file first (do not run inside the zip).
goto END

:NO_REQ_FILE
echo [ERROR] requirements.txt was NOT found in this folder!
echo Make sure ALL files from the zip are extracted into the same folder.
goto END

:NO_PYTHON
echo.
echo [ERROR] Python 3.10+ is not installed or could not be installed automatically.
echo Opening Python download page in your browser...
start "" "https://www.python.org/downloads/"
echo Install Python (CHECK "Add python.exe to PATH"), then run Build_EXE.bat again.
goto END

:FAIL_VENV
echo.
echo [ERROR] Failed to create or activate the .venv virtual environment.
goto END

:FAIL_PIP
echo.
echo [ERROR] Failed to install packages. Check your internet connection or VPN.
goto END

:FAIL_BUILD
echo.
echo [ERROR] PyInstaller failed to build the .exe. Read the red/error lines above.
goto END

:FAIL_OUTPUT
echo.
echo [ERROR] Build finished but dist\OpenVPN-RGB-Tester.exe was not found.
goto END

:END
echo.
echo Press any key to close this window...
pause >nul
