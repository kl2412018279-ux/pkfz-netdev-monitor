@echo off
REM Double-click to update PKFZ Network Monitor to the latest version from GitHub.
REM Your devices, logins and settings (the "data" folder) are never touched.
cd /d "%~dp0"

where git >nul 2>nul
if errorlevel 1 goto nogit
if not exist ".git" goto noclone

echo Make sure the monitor is closed (close the black run.bat window) before updating.
echo.
pause

echo Downloading the latest version...
git pull --ff-only
if errorlevel 1 goto failed

echo.
echo Update finished. Your devices, logins and settings in the "data" folder were not changed.
echo Start run.bat again. If new packages are needed, run.bat installs them by itself.
echo.
pause
exit /b 0

:nogit
echo Git is not installed, so this folder cannot update itself.
echo.
echo Install Git for Windows from https://git-scm.com/download/win with the default options,
echo then follow "Updating" in README.md once to set this folder up for updates.
echo.
pause
exit /b 1

:noclone
echo This folder was downloaded as a ZIP file, so it cannot update itself.
echo.
echo One-time fix: follow "Updating" in README.md to download it with Git instead.
echo After that, double-clicking update.bat is all you need.
echo.
pause
exit /b 1

:failed
echo.
echo The update did not complete. The most common reasons:
echo  - no internet connection right now: try again later
echo  - files in this folder were edited by hand: Git will not overwrite them
echo Nothing was broken: the previous version is still in place and works as before.
echo.
pause
exit /b 1
