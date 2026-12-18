@echo off
chcp 65001 >nul
title CAD2SU v0.2.0 一键安装向导
set "ROOT=%~dp0"
set "SCRIPT=%ROOT%scripts\install_wizard.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $PSScriptRoot='%ROOT%scripts'; $code=[System.IO.File]::ReadAllText('%SCRIPT%', [System.Text.Encoding]::UTF8); Invoke-Expression $code"
echo.
pause
