@echo off
rem Double-click: starts the website (8080) and the owner dashboard (8000), then opens the website.
rem Close the two black windows to stop them.
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo First run: creating .venv and installing requirements...
  python -m venv .venv || (echo Python topilmadi. python.org dan Python 3.11+ o'rnating. & pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (pause & exit /b 1)
)
if not exist ".env" copy ".env.example" ".env" >nul

start "Axon website :8080" cmd /k ".venv\Scripts\python.exe -m factory.site_app"
start "Axon dashboard :8000" cmd /k ".venv\Scripts\python.exe -m factory.main"

rem wait until the website answers (max ~30 s), then open it
powershell -NoProfile -Command "for($i=0;$i -lt 60;$i++){try{(New-Object Net.Sockets.TcpClient('127.0.0.1',8080)).Close();break}catch{Start-Sleep -Milliseconds 500}}"
start "" http://127.0.0.1:8080
