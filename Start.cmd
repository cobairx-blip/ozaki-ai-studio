@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "_check="
set "_flag="
if /i "%~1"=="--check" set "_check=1"
if /i "%~1"=="--self-test" set "_flag=--self-test"
pushd "%~dp0" || exit /b 3
if exist "OzakiStudio.exe" goto frozen
if not exist "studio.py" goto incomplete
if not exist "web\index.html" goto incomplete
for %%P in (py.exe) do set "_launcher=%%~$PATH:P"
if not defined _launcher goto tryPython
"%_launcher%" -3 -I -c "import sys,sqlite3; sys.exit(sys.version_info[:2] < (3,10))" >nul 2>&1
if not errorlevel 1 goto useLauncher

:tryPython
for %%P in (python.exe) do set "_python=%%~$PATH:P"
if not defined _python goto tryLocal
if /i "%_python%"=="%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe" goto tryLocal
"%_python%" -I -c "import sys,sqlite3; sys.exit(sys.version_info[:2] < (3,10))" >nul 2>&1
if not errorlevel 1 goto usePython

:tryLocal
set "_python=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%_python%" goto missing
"%_python%" -I -c "import sys,sqlite3; sys.exit(sys.version_info[:2] < (3,10))" >nul 2>&1
if errorlevel 1 goto missing

:usePython
if defined _check goto success
call :tools
"%_python%" -E -s -B -X utf8 "studio.py" %_flag%
goto result

:useLauncher
if defined _check goto success
call :tools
"%_launcher%" -3 -E -s -B -X utf8 "studio.py" %_flag%
goto result

:frozen
if not exist "_internal\web\index.html" goto incomplete
if defined _check goto success
call :tools
".\OzakiStudio.exe" %_flag%
goto result

:tools
if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\OzakiStudio\tools\ffmpeg.exe" set "PATH=%LOCALAPPDATA%\OzakiStudio\tools;%PATH%"
exit /b 0

:result
set "_code=%errorlevel%"
if "%_code%"=="0" goto success
echo Ozaki Studio exited with code %_code%. See docs\windows.md.
goto failed

:incomplete
set "_code=3"
echo Extract the entire ZIP into a separate folder before running Start.cmd.
goto failed

:missing
set "_code=2"
if not defined _check echo Python 3.10+ required. Open Setup.cmd or download the Windows release.
:failed
if not defined _check if not defined _flag if not defined CI pause
popd
exit /b %_code%

:success
popd
exit /b 0
