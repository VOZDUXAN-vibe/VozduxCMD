@echo off
chcp 65001 >nul
title VozduxCMD v2.0.0

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [Р С›Р РЃР ВР вЂР С™Р С’] Python Р Р…Р Вµ Р Р…Р В°Р в„–Р Т‘Р ВµР Р… Р Р† РЎРѓР С‘РЎРѓРЎвЂљР ВµР СР Вµ!
    pause
    exit /b 1
)

python "%~dp0vozdux_cmd.py"
if %errorlevel% neq 0 (
    echo.
    echo [VozduxCMD Р В·Р В°Р Р†Р ВµРЎР‚РЎв‚¬Р С‘Р В»РЎРѓРЎРЏ РЎРѓ Р С•РЎв‚¬Р С‘Р В±Р С”Р С•Р в„–]
    pause
)