@echo off
chcp 65001 >nul
title VozduxCMD v1.0.5

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [РћРЁРР‘РљРђ] Python РЅРµ РЅР°Р№РґРµРЅ РІ СЃРёСЃС‚РµРјРµ!
    pause
    exit /b 1
)

python "%~dp0vozdux_cmd.py"
if %errorlevel% neq 0 (
    echo.
    echo [VozduxCMD Р·Р°РІРµСЂС€РёР»СЃСЏ СЃ РѕС€РёР±РєРѕР№]
    pause
)