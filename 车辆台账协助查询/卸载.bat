@echo off
chcp 65001 >nul
taskkill /f /im "车辆台账批量查询.exe" >nul 2>nul
set "TARGET=%LOCALAPPDATA%\Programs\车辆台账批量查询"
if exist "%TARGET%" rmdir /s /q "%TARGET%"
del "%USERPROFILE%\Desktop\车辆台账批量查询.lnk" >nul 2>nul
echo 已卸载车辆台账批量查询。
echo.
echo 进度/断点数据保存在: %LOCALAPPDATA%\VehicleQueryDesk
echo 如需彻底清理，可手动删除该文件夹（删除后已跑过的进度需要重新查询）。
pause
