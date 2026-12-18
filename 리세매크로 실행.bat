@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 컴프야 리세 매크로

where python >nul 2>nul
if errorlevel 1 (
  echo 파이썬이 설치돼 있지 않아요.
  echo python.org 에서 설치할 때 "Add python.exe to PATH" 를 꼭 체크해 주세요.
  pause
  exit /b
)

python -c "import cv2, numpy, easyocr" >nul 2>nul
if errorlevel 1 (
  echo 처음 실행이라 필요한 프로그램을 설치하고 있어요. 몇 분 걸릴 수 있어요...
  python -m pip install --upgrade pip
  python -m pip install opencv-python numpy easyocr
  if errorlevel 1 (
    echo 설치 중 오류가 났어요. 위 메시지를 복사해서 보여 주세요.
    pause
    exit /b
  )
)

start "" pythonw compya_gui.py
