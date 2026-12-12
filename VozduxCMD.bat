@echo off
chcp 65001 >nul
title VozduxCMD v2.2.0

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY (
    where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
    echo [ОШИБКА] Python не найден в системе!
    echo Установите Python 3.10+ и добавьте его в PATH.
    pause
    exit /b 1
)

%PY% -c "import rich" >nul 2>nul
if errorlevel 1 (
    echo [VozduxCMD] Устанавливаю зависимости...
    %PY% -m pip install --disable-pip-version-check -r "%~dp0requirements.txt"
)

%PY% "%~dp0vozdux_cmd.py"
if errorlevel 1 (
    echo.
    echo [VozduxCMD] Завершился с ошибкой. Лог: pending_fixes\vozdux_last_error.json
    pause
)
