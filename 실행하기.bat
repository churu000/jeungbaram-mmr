@echo off
chcp 65001 >nul
cd /d "%~dp0"

python --version >nul 2>&1
if errorlevel 1 (
  echo.
  echo [안내] 파이썬이 설치되어 있지 않아요.
  echo  1. https://www.python.org/downloads/ 에서 Python 을 내려받아 설치하세요.
  echo  2. 설치 첫 화면 아래쪽 "Add python.exe to PATH" 를 꼭 체크하세요.
  echo  3. 설치가 끝나면 이 파일을 다시 더블클릭하세요.
  echo.
  pause
  exit /b
)

python -c "import webview" >nul 2>&1
if errorlevel 1 (
  echo 처음 한 번만 필요한 구성요소를 설치하고 있어요. 잠시만 기다려 주세요...
  python -m pip install --upgrade pywebview
  if errorlevel 1 (
    echo.
    echo [안내] 설치에 실패했어요. 인터넷 연결을 확인한 뒤 다시 실행해 주세요.
    pause
    exit /b
  )
)

set "PYW="
for /f "delims=" %%P in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%P"

rem 바탕화면 바로가기를 항상 이 폴더 기준으로 다시 만들기 (폴더를 옮겨도 OK)
if defined PYW (
  set "APPDIR=%~dp0"
  set "SCNAME=증바람 MMR.lnk"
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$l=Join-Path ([Environment]::GetFolderPath('Desktop')) $env:SCNAME; $s=(New-Object -ComObject WScript.Shell).CreateShortcut($l); $s.TargetPath=$env:PYW; $s.Arguments=[char]34+$env:APPDIR+'app.py'+[char]34; $s.WorkingDirectory=$env:APPDIR; $s.IconLocation=$env:APPDIR+'icon.ico'; $s.Save()" >nul 2>&1
  start "" "%PYW%" "%~dp0app.py"
) else (
  start "" /min python "%~dp0app.py"
)
