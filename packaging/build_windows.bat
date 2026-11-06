@echo off
rem Builds dist\LiveTrans\LiveTrans.exe, and the installer if Inno Setup is installed.
rem Run in an environment with requirements.txt and requirements-build.txt installed.
setlocal
cd /d "%~dp0.."
set LLAMA=b12143
if not exist build\llama\llama-server.exe (
    mkdir build\llama 2>nul
    curl -L --fail -o build\llama.zip https://github.com/ggml-org/llama.cpp/releases/download/%LLAMA%/llama-%LLAMA%-bin-win-vulkan-x64.zip || exit /b 1
    tar -xf build\llama.zip -C build\llama || exit /b 1
)
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\livetrans.spec || exit /b 1
set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ISCC%" (
    "%ISCC%" packaging\livetrans.iss || exit /b 1
    echo Installer: dist\LiveTrans-Setup.exe
) else (
    echo Inno Setup not found, so no installer. The app is in dist\LiveTrans\
)
