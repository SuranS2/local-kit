@echo off
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
set "PYTHONUTF8=1"
python -m local_kit %*
