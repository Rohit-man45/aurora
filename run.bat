@echo off
REM Aurora on Windows. Double-click this, or run it from a terminal.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo ==^> Creating virtual environment ^(.venv^)
  python -m venv .venv || (echo !! Python 3 is required: https://www.python.org/downloads/ & pause & exit /b 1)
)

call ".venv\Scripts\activate.bat"

echo ==^> Installing dependencies
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

REM .env wins over the ambient environment, same as on Mac and Linux.
if exist ".env" (
  echo ==^> Loading configuration from .env
  for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
    if not "%%A"=="" set "%%A=%%B"
  )
)

if "%GEMINI_API_KEY%"=="" (
  echo !! GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.
  pause
  exit /b 1
)

echo ==^> Serving on http://localhost:8000
python -m uvicorn aurora.app:app --reload --port 8000
