@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "NoDefaultCurrentDirectoryInExePath=1"
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
pushd "%~dp0" || exit /b 1
if exist "dist\OzakiStudio" (
  echo Existing dist\OzakiStudio detected. Move it before building again.
  goto fail
)
python -I -c "import sys,sysconfig,PyInstaller; sys.exit(0 if sys.version_info[:2]==(3,12) and sysconfig.get_platform()=='win-amd64' and PyInstaller.__version__=='6.22.3' else 1)"
if errorlevel 1 (
  echo Expected Python 3.12 x64 with requirements-build.txt. See docs\windows.md.
  goto fail
)
python -m unittest discover -v || goto fail
python studio.py --self-test || goto fail
python -I -m PyInstaller --clean --noupx --onedir --console --name OzakiStudio --add-data "web:web" --exclude-module imageio_ffmpeg "studio.py" || goto fail
python -I checks\bundle_tls.py "dist\OzakiStudio" || goto fail
if not exist "dist\OzakiStudio\_internal\web\index.html" goto fail
if not exist "dist\OzakiStudio\_internal\web\pilot.js" goto fail
if not exist "dist\OzakiStudio\_internal\web\afterimage.json" goto fail
mkdir "dist\OzakiStudio\docs" || goto fail
copy /y "docs\windows.md" "dist\OzakiStudio\docs\windows.md" >nul || goto fail
copy /y "docs\vidu.md" "dist\OzakiStudio\docs\vidu.md" >nul || goto fail
copy /y "docs\afterimage.md" "dist\OzakiStudio\docs\afterimage.md" >nul || goto fail
mkdir "dist\OzakiStudio\gpu" || goto fail
copy /y "gpu\README.md" "dist\OzakiStudio\gpu\README.md" >nul || goto fail
xcopy "gpu\workflows" "dist\OzakiStudio\gpu\workflows" /e /i /q /y >nul || goto fail
copy /y "Start.cmd" "dist\OzakiStudio\Start.cmd" >nul || goto fail
copy /y "Setup.cmd" "dist\OzakiStudio\Setup.cmd" >nul || goto fail
if exist "LICENSE" copy /y "LICENSE" "dist\OzakiStudio\LICENSE" >nul || goto fail
python -I -c "import sys, pathlib, shutil; d=pathlib.Path('dist/OzakiStudio'); shutil.copyfile(pathlib.Path(sys.base_prefix)/'LICENSE.txt', d/'LICENSE-Python.txt'); sys.exit(1 if list(d.rglob('ffmpeg*.exe')) else 0)" || goto fail
call "dist\OzakiStudio\Start.cmd" --self-test || goto fail
echo Windows build verified in dist\OzakiStudio.
popd
exit /b 0

:fail
echo Build failed. Do not publish this folder.
popd
exit /b 1
