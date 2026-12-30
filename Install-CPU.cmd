@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
set "OZ_MODE=launch"
if /i "%~1"=="--test-only" set "OZ_MODE=test"
if not defined LOCALAPPDATA goto failed
pushd "%SystemRoot%\System32" || exit /b 1
set "CUDA_VISIBLE_DEVICES=-1"
echo Ozaki AI Studio 0.1.0 / Windows x64 / CPU only
echo Checking the signed-in user's local installation. No admin rights needed.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -NoLogo -Command ^
 "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
 "function Get-LocalDigest([string]$path) {" ^
 "$hash=[Security.Cryptography.SHA256]::Create(); $stream=[IO.File]::OpenRead($path);" ^
 "try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }" ^
 "finally { $stream.Dispose(); $hash.Dispose() } };" ^
 "if (-not [Environment]::Is64BitOperatingSystem) {throw 'Windows x64 is required'};" ^
 "$root=Join-Path $env:LOCALAPPDATA 'OzakiStudio'; $dst=Join-Path $root 'app-0.1.0';" ^
 "$tmp=Join-Path $root ([guid]::NewGuid().ToString('N'));" ^
 "$null=New-Item -ItemType Directory -Path $tmp -Force;" ^
 "$sha='2a78455c22f70ff8b19ef97923bce4ef38affa8bca14b6d5e971a38801b61381';" ^
 "$url='https://github.com/cobairx-blip/ozaki-ai-studio/releases/download/v0.1.0/OzakiStudio-Windows-x64.zip';" ^
 "$zip=Join-Path $tmp 'studio.zip'; $src=Join-Path $tmp 'OzakiStudio';" ^
 "try {" ^
 "Write-Host '[1/3] Downloading the Windows package from GitHub and verifying SHA-256...';" ^
 "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
 "Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip -TimeoutSec 180;" ^
 "if ((Get-LocalDigest $zip) -ne $sha) {throw 'Incorrect SHA-256. Installation stopped.'};" ^
 "Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
 "[IO.Compression.ZipFile]::ExtractToDirectory($zip,$tmp);" ^
 "Write-Host '[2/3] Checking application files...';" ^
 "if (Test-Path -LiteralPath $dst) {" ^
 "$files=@(Get-ChildItem -LiteralPath $src -File -Force -Recurse);" ^
 "if (@(Get-ChildItem -LiteralPath $dst -File -Force -Recurse).Count -ne $files.Count) {throw 'Unexpected existing installation. No files replaced.'};" ^
 "foreach ($f in $files) {" ^
 "$p=$dst+$f.FullName.Substring($src.Length);" ^
 "if ((Get-LocalDigest $p) -ne (Get-LocalDigest $f.FullName)) {throw 'Existing files differ. No files replaced.'}" ^
 "}" ^
 "} else { [IO.Directory]::Move($src,$dst) };" ^
 "$exe=Join-Path $dst 'OzakiStudio.exe';" ^
 "Write-Host '[3/3] Testing CPU queue, media, SQLite backup and restore...';" ^
 "$result=(& $exe --self-test); if ($LASTEXITCODE -ne 0) {throw 'Self-test failed'};" ^
 "$r=$result | ConvertFrom-Json;" ^
 "if ($r.ok -ne $true -or $r.restored -ne $true -or $r.version -ne '0.1.0' -or $r.cost -ne 0 -or $r.asset -notin @('image/gif','video/mp4')) {throw 'Invalid test result'};" ^
 "$report=Join-Path $root ('cpu-'+[guid]::NewGuid().ToString('N')+'.json');" ^
 "$r | ConvertTo-Json | Set-Content -LiteralPath $report -Encoding UTF8;" ^
 "Write-Host 'PASS - CPU' $r.asset; Write-Host 'Report:' $report; Write-Host 'Installed:' $dst;" ^
 "} finally {Remove-Item -LiteralPath $tmp -Recurse -Force}"
if errorlevel 1 goto failedPop
popd
if "%OZ_MODE%"=="test" exit /b 0
echo Starting the local dashboard. Keep the console open while using it.
"%LOCALAPPDATA%\OzakiStudio\app-0.1.0\OzakiStudio.exe"
if errorlevel 1 goto failed
exit /b 0
:failedPop
popd
:failed
echo Setup or startup could not finish. Check the error above.
if not "%OZ_MODE%"=="test" pause
exit /b 1
