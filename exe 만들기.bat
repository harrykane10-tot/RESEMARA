@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo exe 로 만드는 중이에요. OCR 모델 때문에 시간이 좀 걸리고 용량도 커요 (1GB 안팎).
python -m pip install pyinstaller opencv-python numpy easyocr
python -m PyInstaller --noconfirm --windowed --name CompyaReroll --collect-all easyocr compya_gui.py
if errorlevel 1 (
  echo 만들기 실패. 위 메시지를 복사해서 보여 주세요.
) else (
  xcopy templates dist\CompyaReroll\templates /E /I /Y >nul
  echo 완료! dist\CompyaReroll\CompyaReroll.exe 를 실행하면 돼요.
  echo dist\CompyaReroll 폴더를 통째로 원하는 곳에 옮겨서 써도 돼요.
)
pause
