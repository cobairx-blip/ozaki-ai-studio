# Test the public release twice, only in a fresh Windows runner profile.
$ErrorActionPreference='Stop'
$env:CUDA_VISIBLE_DEVICES='-1'
$env:LOCALAPPDATA=Join-Path $env:RUNNER_TEMP ('CPU ' + [char]0x042F + ' ' + [guid]::NewGuid().ToString('N'))
$root=Join-Path $env:LOCALAPPDATA 'OzakiStudio'
$exe=Join-Path $root 'app-0.1.0\OzakiStudio.exe'
$data=Join-Path $root 'data'
$null=New-Item -ItemType Directory -Force -Path $data
$marker=Join-Path $data 'existing.txt'
Set-Content -LiteralPath $marker -Value 'preserve'

& .\Install-CPU.cmd --test-only
if ($LASTEXITCODE -ne 0) {throw 'Clean installation failed'}
if (-not (Test-Path -LiteralPath $exe)) {throw 'Missing executable'}

# Add the optional FFmpeg component solely to the test directory.
$tools=Join-Path $root 'tools'
$null=New-Item -ItemType Directory -Path $tools
$wheelName='imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl'
$wheel=Join-Path $env:RUNNER_TEMP $wheelName
$expected='c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7'
$meta=Invoke-RestMethod -Uri 'https://pypi.org/pypi/imageio-ffmpeg/0.8.2/json' -TimeoutSec 45
$pkg=@($meta.urls | Where-Object { $_.filename -eq $wheelName })
if ($pkg.Count -ne 1 -or $pkg[0].digests.sha256 -ne $expected) {throw 'Unexpected FFmpeg package'}
$url=[uri]$pkg[0].url
if ($url.Scheme -ne 'https' -or $url.Host -ne 'files.pythonhosted.org') {throw 'Unexpected PyPI host'}
Invoke-WebRequest -UseBasicParsing -Uri $url -MaximumRedirection 0 -OutFile $wheel -TimeoutSec 150
if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($wheel))) -ne $expected) {throw 'Checksum mismatch'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip=[IO.Compression.ZipFile]::OpenRead($wheel)
try {
  $bins=@($zip.Entries | Where-Object { $_.FullName -match '^imageio_ffmpeg/binaries/ffmpeg[^/]*\.exe$' })
  if ($bins.Count -ne 1) {throw 'Expected one executable'}
  [IO.Compression.ZipFileExtensions]::ExtractToFile($bins[0],(Join-Path $tools 'ffmpeg.exe'))
} finally { $zip.Dispose() }
& .\Install-CPU.cmd --test-only
if ($LASTEXITCODE -ne 0) {throw 'Repeat installation failed'}
$reports=@(Get-ChildItem -LiteralPath $root -Filter 'cpu-*.json' | ForEach-Object { Get-Content -Raw -LiteralPath $_.FullName | ConvertFrom-Json })
if ($reports.Count -ne 2 -or 'video/mp4' -notin $reports.asset) {throw 'Missing CPU test reports'}
if ((Get-Content -LiteralPath $marker) -ne 'preserve') {throw 'Existing data changed'}
python checks/desktop.py --exe "$exe"
if ($LASTEXITCODE -ne 0) {throw 'Desktop test failed'}
python -m unittest test_studio.AppTest.test_ffmpeg -v
if ($LASTEXITCODE -ne 0) {throw 'Video inspection failed'}

# Verify the candidate too. The installer intentionally stays pinned to the public release.
$candidate = Join-Path $PSScriptRoot '..\dist\OzakiStudio\OzakiStudio.exe'
if (Test-Path -LiteralPath $candidate) {
    $acceptance = Join-Path $env:RUNNER_TEMP 'candidate-cpu.json'
    python checks/windows_acceptance.py $candidate $acceptance
    if ($LASTEXITCODE -ne 0) {throw 'Candidate CPU checks failed'}
}
