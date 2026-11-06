@echo off
rem Starts live subtitles from any folder. Run it after the setup steps in README.md.
cd /d "%~dp0"
call conda activate live-trans || exit /b 1
python -m livetrans %*
