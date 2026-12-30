@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
pushd "%~dp0" || exit /b 1
echo Ozaki Studio / Windows
echo.
call ".\Start.cmd" --check
if errorlevel 3 goto failed
if not errorlevel 1 goto ready
echo The source edition needs Python 3.10 or later.
echo The Windows release works without a separate Python installation.
echo You can install Python 3.12 for your account using Python Install Manager.
echo If needed, WinGet will request the manager from Microsoft Store.
choice /c YN /n /m "Download and install these components now? [Y/N] "
if not "%errorlevel%"=="1" goto cancelled
for %%P in (pymanager.exe) do set "_manager=%%~$PATH:P"
if defined _manager goto installPython
for %%P in (winget.exe) do set "_winget=%%~$PATH:P"
if not defined _winget goto manual
"%_winget%" install --id 9NQ7512CXL7T --exact --source msstore
if errorlevel 1 goto manual
for %%P in (pymanager.exe) do set "_manager=%%~$PATH:P"
if not defined _manager goto manual

:installPython
"%_manager%" install 3.12
if errorlevel 1 goto manual
call ".\Start.cmd" --check
if errorlevel 1 goto manual

:ready
echo Offline mode is ready. GIF export works without FFmpeg.
if not defined LOCALAPPDATA goto launch
if exist "%LOCALAPPDATA%\OzakiStudio\tools\ffmpeg.exe" goto launch
for %%P in (ffmpeg.exe) do set "_ff=%%~$PATH:P"
if defined _ff goto launch
if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" goto optional
if /i "%PROCESSOR_ARCHITEW6432%"=="AMD64" goto optional
echo Automatic FFmpeg setup is available on Windows x64 only.
goto launch

:optional
echo.
echo Optional MP4 support for this account only.
echo Source: imageio-ffmpeg 0.8.2 for Windows x64 from PyPI, about 39 MB.
echo License information: https://ffmpeg.org/legal.html
choice /c YN /n /m "Download FFmpeg and verify the wheel SHA-256? [Y/N] "
if not "%errorlevel%"=="1" goto launch
set "_ps=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%_ps%" goto optionalFailed
"%_ps%" -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "$name='imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl';" ^
  "$expected='c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7';" ^
  "$dst=Join-Path $env:LOCALAPPDATA 'OzakiStudio\tools';" ^
  "$tmp=Join-Path $dst ([guid]::NewGuid().ToString('N'));" ^
  "$null=New-Item -ItemType Directory -Path $tmp -Force;" ^
  "try {" ^
  "$file=Join-Path $tmp $name; $bin=Join-Path $tmp 'ffmpeg.exe';" ^
  "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "$meta=Invoke-RestMethod -Uri 'https://pypi.org/pypi/imageio-ffmpeg/0.8.2/json' -TimeoutSec 30 -UseBasicParsing;" ^
  "$pkg=@($meta.urls | Where-Object { $_.filename -eq $name });" ^
  "if ($pkg.Count -ne 1 -or $pkg[0].digests.sha256 -ne $expected) {throw 'Unknown package'};" ^
  "$url=[uri]$pkg[0].url;" ^
  "if ($url.Scheme -ne 'https' -or $url.Host -ne 'files.pythonhosted.org') {throw 'Unexpected download host'};" ^
  "Invoke-WebRequest -UseBasicParsing -Uri $url -MaximumRedirection 0 -OutFile $file -TimeoutSec 240;" ^
  "if ((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash -ne $expected) {throw 'SHA-256 mismatch'};" ^
  "Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
  "$archive=[IO.Compression.ZipFile]::OpenRead($file);" ^
  "try {" ^
  "$exe=@($archive.Entries | Where-Object { $_.FullName -match '^imageio_ffmpeg/binaries/ffmpeg[^/]*\.exe$' });" ^
  "if ($exe.Count -ne 1) {throw 'Expected one FFmpeg executable'};" ^
  "[IO.Compression.ZipFileExtensions]::ExtractToFile($exe[0],$bin);" ^
  "} finally { $archive.Dispose() };" ^
  "$info=(& $bin -hide_banner -version); if ($LASTEXITCODE -ne 0) {throw 'FFmpeg check failed'};" ^
  "[IO.File]::Move($bin,(Join-Path $dst 'ffmpeg.exe')); Write-Host $info[0];" ^
  "} finally { Remove-Item -LiteralPath $tmp -Recurse -Force }"
if errorlevel 1 goto optionalFailed
goto launch

:optionalFailed
echo FFmpeg setup failed. GIF export remains available. See docs\windows.md.
pause
:launch
call ".\Start.cmd"
set "_rc=%errorlevel%"
popd
exit /b %_rc%

:manual
echo Install Python 3.10+ from https://www.python.org/downloads/windows/
echo Then reopen Setup.cmd. Alternatively use the Windows release ZIP.
:failed
pause
popd
exit /b 1

:cancelled
echo Cancelled. No downloads started.
popd
exit /b 0
