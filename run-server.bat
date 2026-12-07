@echo off
rem =============================================
rem  НОЗО — запуск сервера (двойной клик по этому файлу)
rem =============================================
chcp 65001 >nul
cd /d "%~dp0"
title НОЗО сервер

where python >nul 2>nul
if %errorlevel%==0 goto run

where py >nul 2>nul
if %errorlevel%==0 (
   py server.py
   goto done
)

echo.
echo  Python не найден. Установи его с https://www.python.org/downloads/
echo  (при установке отметь галочку "Add Python to PATH").
echo.
pause
goto done

:run
python server.py %*
:done
pause