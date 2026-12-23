@echo off
rem Double-click to open the app. Close this window to stop it.
cd /d "%~dp0"

rem The marker file exists only while an install is unfinished, so a cut-off install starts again.
if exist ".venv\installing.txt" goto install
if exist ".venv\Scripts\streamlit.exe" goto run

:install
echo Installing the app. This happens once and takes a few minutes.
if exist ".venv" rmdir /s /q ".venv"
mkdir ".venv"
echo unfinished> ".venv\installing.txt"
python -m venv .venv || goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
del ".venv\installing.txt"

:run
".venv\Scripts\python.exe" -m streamlit run app.py --server.address localhost
pause
exit /b

:failed
echo.
echo The install did not finish. Check that you are online and have Python 3.11 or newer,
echo then double-click start.bat to try again.
pause
exit /b 1
