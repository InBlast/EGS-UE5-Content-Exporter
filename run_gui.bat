@echo off
cd /d "%~dp0"
python -m egs_ue_downloader gui %*
if errorlevel 1 pause
