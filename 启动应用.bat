@echo off
cd /d "%~dp0"
if exist "..\.venv\Scripts\python.exe" (
    "..\.venv\Scripts\python.exe" App.py
) else (
    python App.py
)
if errorlevel 1 (
    echo.
    echo 程序启动出错，请把上面的报错信息截图发我。
    pause
)
