@echo off
setlocal
where cl.exe >nul 2>nul
if not errorlevel 1 goto :runtest
set "qa_vswhere=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%qa_vswhere%" goto :nocl
for /f "usebackq delims=" %%i in (`"%qa_vswhere%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "qa_vs=%%i"
if not defined qa_vs goto :nocl
call "%qa_vs%\Common7\Tools\VsDevCmd.bat" -no_logo -arch=x64 -host_arch=x64
if errorlevel 1 exit /b 1
:runtest
python "%~dp0restart_local.py" %*
exit /b %errorlevel%
:nocl
echo Run this test from an x64 Visual Studio Developer Command Prompt with the Windows SDK.
exit /b 1
