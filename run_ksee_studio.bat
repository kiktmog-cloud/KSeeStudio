@echo off
pushd "%~dp0"

if not exist "ksee_studio.py" (
    echo [ERROR] ksee_studio.py not found!
    pause
    popd
    exit /b 1
)

python "ksee_studio.py" %*

if not "%~1"=="" (
    pause > nul
)
popd
