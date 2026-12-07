@echo off
setlocal
title lumine2-docker-deploy
set "PYTHONUTF8=1"
pushd "%~dp0"
if errorlevel 1 goto bad_folder

py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto use_py
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto missing_python
python -B "docker\menu.py"
goto done

:use_py
py -3 -B "docker\menu.py"
goto done

:missing_python
echo Install Python 3.10 or later and add it to PATH, then run this file again.
echo https://www.python.org/downloads/windows/
popd
pause
exit /b 1

:bad_folder
echo Extract the full ZIP to a writable folder before running this file.
pause
exit /b 1

:done
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
