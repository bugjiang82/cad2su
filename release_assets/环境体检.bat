@echo off
chcp 65001 >nul
title CAD2SU 环境体检 (Doctor)
set "ROOT=%~dp0"
set "EXE=%ROOT%app\.venv\Scripts\cad2su.exe"
if not exist "%EXE%" (
    echo [错误] 尚未运行安装向导，请先双击运行【安装向导.bat】。
    pause
    exit /b 1
)
"%EXE%" --workspace "%ROOT%." doctor
echo.
pause
