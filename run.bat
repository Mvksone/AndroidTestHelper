@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title Android Test Helper

call :detect_python
if not errorlevel 1 goto :run

echo.
echo Не найден Python 3.10 или новее с Tkinter.
echo Python нужен для запуска Android Test Helper.
echo.
choice /c YN /n /m "Установить Python автоматически? [Y/N] "
if errorlevel 2 goto :declined
if errorlevel 1 goto :install

:declined
echo.
echo Установка отменена. Установите Python вручную с https://www.python.org/downloads/
echo и отметьте компонент "tcl/tk and IDLE".
pause
endlocal
exit /b 1

:install
echo.
call :install_python
if errorlevel 1 goto :install_failed
call :detect_python
if not errorlevel 1 goto :run

:install_failed
echo.
echo Не удалось установить или найти Python с Tkinter.
echo Установите Python вручную с https://www.python.org/downloads/
echo и отметьте компонент "tcl/tk and IDLE".
pause
endlocal
exit /b 1

:run
"%PY_EXE%" %PY_ARGS% app.py
if errorlevel 1 pause
endlocal
exit /b

:detect_python
set "PY_EXE="
set "PY_ARGS="
call :try_python "py" "-3"
if defined PY_EXE exit /b 0
call :try_python "python" ""
if defined PY_EXE exit /b 0
call :try_python "python3" ""
if defined PY_EXE exit /b 0
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if not defined PY_EXE call :try_python "%%~fD\python.exe" ""
)
if defined PY_EXE exit /b 0
for /d %%D in ("%ProgramFiles%\Python3*") do (
    if not defined PY_EXE call :try_python "%%~fD\python.exe" ""
)
if defined PY_EXE exit /b 0
exit /b 1

:try_python
if defined PY_EXE exit /b 0
"%~1" %~2 -c "import sys, tkinter; tkinter.Tcl(); sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY_EXE=%~1"
set "PY_ARGS=%~2"
exit /b 0

:install_python
where winget >nul 2>nul
if errorlevel 1 goto :download_python
echo Установка Python через winget...
call winget install --id Python.Python.3.12 --exact --source winget --silent --force --accept-package-agreements --accept-source-agreements
if not errorlevel 1 exit /b 0
echo.
echo winget не смог установить Python, пробую официальный установщик с python.org...
:download_python
call powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'Stop'; $arch = 'amd64'; if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { $arch = 'arm64' }; $ver = '3.12.10'; $suffix = '-' + $arch; if ($env:PROCESSOR_ARCHITECTURE -eq 'x86') { $suffix = '' }; $url = 'https://www.python.org/ftp/python/' + $ver + '/python-' + $ver + $suffix + '.exe'; $out = Join-Path $env:TEMP ('python-' + $ver + '-installer.exe'); Write-Host ('Скачивание ' + $url + ' ...'); Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $out; Write-Host 'Установка Python...'; $p = Start-Process -FilePath $out -ArgumentList '/quiet InstallAllUsers=0 PrependPath=1 Include_tcltk=1 Include_pip=1' -Wait -PassThru; exit $p.ExitCode"
if errorlevel 1 exit /b 1
exit /b 0
