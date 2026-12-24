@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "TARGET=%LOCALAPPDATA%\Programs\车辆台账批量查询"
echo 正在安装车辆台账批量查询到:
echo    %TARGET%
if not exist "%TARGET%" mkdir "%TARGET%"
if errorlevel 1 goto :fail
copy /y "车辆台账批量查询.exe" "%TARGET%\" >nul
copy /y "captcha_config.json" "%TARGET%\" >nul
copy /y "输入模板.xlsx" "%TARGET%\" >nul
copy /y "安装与使用说明.txt" "%TARGET%\" >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $d=Join-Path $env:LOCALAPPDATA 'Programs\车辆台账批量查询'; $s=$w.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) '车辆台账批量查询.lnk')); $s.TargetPath=(Join-Path $d '车辆台账批量查询.exe'); $s.WorkingDirectory=$d; $s.Description='车辆台账批量查询'; $s.Save()"
if errorlevel 1 goto :fail
echo.
echo 安装完成：桌面已创建「车辆台账批量查询」快捷方式，正在启动...
start "" "%TARGET%\车辆台账批量查询.exe"
exit /b 0
:fail
echo.
echo 安装失败：请检查权限，或手动把本文件夹复制到任意位置后直接运行 exe。
pause
exit /b 1
