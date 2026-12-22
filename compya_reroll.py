"""
컴프야V26 리세 매크로 (LD플레이어 900x1600 세로 + ADB + OpenCV + EasyOCR)

한 판의 순서 (주인님이 직접 진행한 루트 그대로)
  1. 팀 선택: KIA → 주력 타자 나성범 → 주력 투수 네일 → 확인
  2. 튜토리얼 스킵
  3. 구단 관리 → 도감 들어갔다 나오기 → 도전 과제 → 업적 '받기' (일반 스카우트 티켓 5장)
  4. 스카우트 → 일반 스카우트 → 티켓 다 쓸 때까지 1회 구매하기
  5. 라인업: 나성범을 보관 선수와 교체 (조합 재료로 쓰려고)
  6. 조합: 선호 구단 제외 끄기 → 가장 낮은 카드 2장 + 나성범 → 임팩트 보호권 → 조합하기 → 카드 고르기
  7. 결과(가운데 큰 카드)에 노리는 선수 이름이 있으면 멈춤
  8. 없으면 게임 설정 → 계정 → 게임 초기화 → 1번부터 다시

안전장치
  - 매 판은 '팀 선택(TEAM SELECT)' 화면에서만 시작해요. 본계정 홈 화면에서 켜면 아무것도 안 누르고 멈춰요.
  - 어느 단계든 예상한 화면이 안 나오면 멈추고 그 화면을 results/ 에 저장해요.
  - 노리는 선수가 나오면 초기화하지 않고 바로 멈춰요.

사용법
  python compya_reroll.py --packages   # 컴프야 패키지 이름 찾기
  python compya_reroll.py --shot       # 현재 화면을 shots/ 에 저장
  python compya_reroll.py --check      # 현재 화면(조합 결과)으로 판정 테스트
  python compya_reroll.py              # 리세 시작 (Ctrl+C 로 중지)
"""

import argparse
import datetime
import difflib
import glob
import json
import os
import subprocess
import sys
import threading
import tempfile
import time
import warnings

# OCR(파이토치)이 띄우는 경고 문구들은 매크로와 상관없어서 숨김
warnings.filterwarnings("ignore")

import cv2
import numpy as np

# ===================== 설정 =====================
ADB = r"C:\LDPlayer\LDPlayer9\adb.exe"   # LD플레이어 설치 폴더의 adb.exe
DEVICE = "emulator-5554"                 # adb devices 로 확인
PACKAGE = ""                             # (참고용) 컴프야 패키지 이름
TEMPLATE_DIR = os.path.join("templates", "flow")
SCREEN = (900, 1600)                     # LD플레이어 해상도 (가로, 세로)
MAX_ROUNDS = 0                           # 0 = 무한 반복

# 조합 결과에서 노리는 카드. 한 줄에 '클래스 이름' 또는 '이름'
#   예) "베테랑 김승회", "안경 에이스 박용택", "김도영"(클래스 상관없음)
TARGETS = ["김도영"]
NAME_SIM = 0.75          # 이름: 자모 유사도 기준 (OCR이 '유먼'을 '유면/유민'으로 읽어도 통과)
CLASS_SIM = 0.6          # 클래스: 글자를 자모로 쪼개 비교한 유사도 기준 (OCR이 '베테랑'을 '메테랑'으로 읽어도 통과)
RESULT_CARD = (275, 215, 625, 765)       # 조합 결과 화면의 가운데 큰 카드 영역
NAME_BOX = (440, 698, 625, 755)          # 큰 카드의 이름 자리
CLASS_BOX = (470, 600, 625, 703)         # 큰 카드의 클래스 마크 + 클래스 이름 자리
GRADE_WORDS = {"골글", "골든글러브", "시그", "시그니처", "임팩트", "임팩"}  # 클래스가 아니라 무시
RESET_KEY = "COM2US PROBASEBALL"

THRESHOLD = 0.92
THRESHOLDS = {"impact_995": 0.97, "nasungbum_top": 0.9, "pref_on": 0.95, "pref_off": 0.95, "overlay_nav": 0.95,
              "nsb_label": 0.8, "nail_label": 0.8}
# ================================================

VERSION = "2.2.7"

STOP = threading.Event()   # GUI의 '중지' 버튼용
# 멈춤 감시: 화면이 넘어가는 진행이 STALL_LIMIT 초 동안 하나도 없으면 막힌 걸로 보고 수습
STALL_LIMIT = 300
MAX_FIXES = 5                  # 한 판에서 혼자 수습해 보는 횟수. 넘으면 멈추고 오류 소리
_fix_carry = 0
_last_progress = time.time()
_watch = False
_gen = 0                       # 창에서 '강제로 다시 시작'하면 올라감 → 예전 작업은 알아서 끝남
_tl = threading.local()


def mark_progress(extra=0.0):
    global _last_progress
    _last_progress = max(_last_progress, time.time() + extra)


def idle_seconds():
    return time.time() - _last_progress


def kill_shell():
    """터치용으로 열어 둔 adb 셸 닫기 (막혀 있던 터치도 풀림)"""
    global _shell
    try:
        if _shell is not None:
            _shell.kill()
    except Exception:
        pass
    _shell = None

# ---------- 자동 속도 조절 ----------
# 깔끔한 판이 이어지면 대기 시간을 조금씩 줄이고, 다시 누르기/엉뚱한 선수 선택/멈춤이 생기면 바로 늘린다.
AUTO_TUNE = True
TUNING_FILE = "tuning.json"
SPEED = 0.5              # 고정 대기 시간 배율 (작을수록 빠름). 0.5 = 화면에 보이는 'x1.0' (v1 기준 2배)
SPEED_BASE = 0.5         # 화면 표시 속도 = SPEED_BASE / SPEED
CAMERA_WAIT = 1.3        # 주력 선수 화면에서 카메라가 멈추길 기다리는 시간
SPEED_MIN, SPEED_MAX = 0.2, 1.6      # 최대 x5.0 빠르게 ~ x0.6 느리게
CAMERA_MIN, CAMERA_MAX = 0.6, 2.5
CLEAN_TO_SPEEDUP = 2     # 이만큼 연속으로 깔끔하면 한 단계 빠르게
_clean_streak = 0
_stats = {"retaps": 0, "wrong_pick": 0}


VERBOSE = False          # True면 단계마다 자세한 로그, False면 회차/선수/시간만
_last_card = ""          # 이번 판 결과 카드에서 읽은 이름 (로그용)


def dbg(*a, **k):
    if VERBOSE:
        print(*a, **k)


def fmt_time(sec):
    m, s_ = divmod(int(sec), 60)
    return f"{m}분 {s_:02d}초" if m else f"{s_}초"


def nap(sec, floor=0.0):
    time.sleep(max(floor, sec * SPEED))


def load_tuning():
    global SPEED, CAMERA_WAIT, _clean_streak
    try:
        with open(TUNING_FILE, encoding="utf-8") as fp:
            d = json.load(fp)
        SPEED = min(SPEED_MAX, max(SPEED_MIN, float(d.get("speed", SPEED))))
        CAMERA_WAIT = min(CAMERA_MAX, max(CAMERA_MIN, float(d.get("camera_wait", CAMERA_WAIT))))
        _clean_streak = int(d.get("clean_streak", 0))
        if not d.get("v2"):              # v2 첫 실행: 예전 기록보다 느리면 새 기본(옛 x2)으로
            SPEED = min(SPEED, SPEED_BASE)
    except Exception:
        pass


def save_tuning():
    try:
        with open(TUNING_FILE, "w", encoding="utf-8") as fp:
            json.dump({"speed": round(SPEED, 3), "camera_wait": round(CAMERA_WAIT, 2),
                       "clean_streak": _clean_streak, "v2": True}, fp, indent=2)
    except Exception:
        pass


def shown_speed(sp=None):
    return SPEED_BASE / (SPEED if sp is None else sp)


def tuning_text():
    return f"속도 x{shown_speed():.2f}, 카메라 대기 {CAMERA_WAIT:.1f}초"


def tune_after_round():
    """한 판이 끝날 때마다: 깔끔했으면 조금 빠르게, 문제가 있었으면 느리게"""
    global SPEED, CAMERA_WAIT, _clean_streak
    if not AUTO_TUNE:
        return
    r, w = _stats["retaps"], _stats["wrong_pick"]
    if r == 0 and w == 0:
        _clean_streak += 1
        if _clean_streak >= CLEAN_TO_SPEEDUP:
            _clean_streak = 0
            old = tuning_text()
            SPEED = max(SPEED_MIN, SPEED * 0.85)
            CAMERA_WAIT = max(CAMERA_MIN, CAMERA_WAIT - 0.1)
            if tuning_text() != old:
                dbg(f"  ⚡ {CLEAN_TO_SPEEDUP}판 연속 깔끔해서 더 빠르게: {tuning_text()}")
    else:
        _clean_streak = 0
        if r >= 3:
            SPEED = min(SPEED_MAX, SPEED * 1.1)
            dbg(f"  🐢 다시 누른 단계가 {r}번 있어서 조금 느리게: {tuning_text()}")
    save_tuning()


def tune_on_trouble(reason):
    """멈춤/튕김 같은 큰 문제가 생기면 확 느리게"""
    global SPEED, _clean_streak
    if not AUTO_TUNE:
        return
    _clean_streak = 0
    SPEED = min(SPEED_MAX, SPEED * 1.25)
    dbg(f"  🐢 {reason} → 느리게: {tuning_text()}")
    save_tuning()
RUN_DIR = "results"        # 리세를 시작할 때마다 results/날짜_시간 폴더로 바뀜 (예전 사진 안 덮어씀)
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class StepError(Exception):
    pass


class FatalStepError(StepError):
    """혼자 다시 시도하면 안 되는 멈춤 (성공 계정 보호, 조합 결과를 못 본 경우 등)"""
    pass


class GameCrashed(Exception):
    """게임이 꺼져서 LD플레이어 바탕화면이 보임"""
    pass


_combined = False          # 이번 판에서 조합까지 끝났는지 (그 뒤에 튕기면 초기화하면 안 됨)


# ---------- ADB ----------
def adb(*args, binary=False, timeout=30, device=True):
    cmd = [ADB, *(["-s", DEVICE] if device else []), *args]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW,
                       cwd=tempfile.gettempdir())   # adb 서버가 매크로 폴더를 붙잡아 폴더를 못 옮기는 일 방지
    return r.stdout if binary else r.stdout.decode(errors="ignore")


_raw_ok = True


_raw_mode = None      # 처음에 정함: "rgba"/"bgra"(빠름) / "png"(exec-out) / "shellpng" / "pull"(가장 느리지만 확실)


def _raw_grab(timeout=30):
    data = adb("exec-out", "screencap", binary=True, timeout=timeout)
    if len(data) > 16:
        w, h = int.from_bytes(data[0:4], "little"), int.from_bytes(data[4:8], "little")
        head = len(data) - w * h * 4
        if 0 < w < 5000 and 0 < h < 5000 and head in (12, 16):
            return np.frombuffer(data, np.uint8, offset=head).reshape(h, w, 4)
    return None


def _decode_png(data):
    if not data:
        return None
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None and b"\r\n" in data:            # 옛날 adb shell 은 줄바꿈을 바꿔 버림
        img = cv2.imdecode(np.frombuffer(data.replace(b"\r\n", b"\n"), np.uint8), cv2.IMREAD_COLOR)
    return img


def _png_grab(mode="png", timeout=30):
    if mode == "png":
        return _decode_png(adb("exec-out", "screencap", "-p", binary=True, timeout=timeout))
    if mode == "shellpng":
        return _decode_png(adb("shell", "screencap", "-p", binary=True, timeout=timeout))
    # pull: 기기 안에 파일로 저장한 뒤 가져오기
    adb("shell", "screencap", "-p", "/sdcard/compya_cap.png", timeout=timeout)
    tmp = os.path.join(tempfile.gettempdir(), "compya_cap.png")
    adb("pull", "/sdcard/compya_cap.png", tmp, timeout=timeout)
    return imread_unicode(tmp)


def _try(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        dbg(f"  캡처 방식 시험 실패: {e!r}")
        return None


def reset_adb():
    """멈춰 버린 adb.exe 를 전부 끄고 새로 켜기"""
    print("  멈춘 ADB 프로그램을 정리하고 다시 켤게요...")
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/IM", "adb.exe"], capture_output=True, timeout=20,
                       creationflags=_NO_WINDOW)
    time.sleep(2)
    try:
        adb("start-server", device=False, timeout=30)
        if DEVICE.startswith("127.0.0.1:"):
            adb("connect", DEVICE, device=False, timeout=10)
    except Exception:
        pass
    time.sleep(2)


def adb_devices():
    """adb devices. 멈춰 있으면 adb 를 정리하고 한 번 더."""
    for attempt in range(2):
        try:
            return adb("devices", device=False, timeout=15)
        except subprocess.TimeoutExpired:
            if attempt == 0:
                reset_adb()
    raise StepError("ADB 프로그램이 계속 멈춰요. 백신(V3, 알약 등)이 adb.exe 를 막고 있는지 확인하고, 컴퓨터를 재부팅한 뒤 LD플레이어만 켜고 다시 해 주세요.")


def diagnose_adb():
    """화면을 못 가져올 때 원인 짚기 → 고칠 방법을 알려 줌"""
    try:
        out = adb_devices()
    except StepError as e:
        return str(e)
    rows = [l.split() for l in out.splitlines()[1:] if l.strip()]
    print("  ADB 기기 목록:", ", ".join(" ".join(r) for r in rows) or "(없음)")
    me = [r for r in rows if r[0] == DEVICE]
    if not me:
        names = ", ".join(r[0] for r in rows if len(r) > 1 and r[1] == "device")
        return (f"'{DEVICE}' 기기가 없어요. " + (f"보이는 기기: {names}. 기타 설정 > 기기에서 이걸로 바꿔 주세요."
                if names else "LD플레이어 설정 > 기타 설정 > ADB 디버깅을 '로컬 연결 열기'로 하고 LD를 다시 켜 주세요."))
    if len(me[0]) > 1 and me[0][1] != "device":
        return f"기기 상태가 '{me[0][1]}'예요. LD플레이어를 껐다 켜 주세요."
    try:
        ok = adb("shell", "echo", "ok", timeout=8).strip() == "ok"
    except Exception:
        ok = False
    if not ok:
        return ("LD플레이어가 ADB 명령에 대답을 안 해요. LD를 완전히 껐다 켜 주세요. 그래도 안 되면 "
                "다른 adb 를 쓰는 프로그램(안드로이드 스튜디오, 다른 에뮬레이터, 폰 관리 프로그램)을 끄고 재부팅해 주세요.")
    return ("연결은 되는데 화면 캡처만 멈춰요. LD플레이어 설정 > 고급 설정(또는 기타 설정)의 "
            "'그래픽 렌더링 모드'를 다른 것(OpenGL ↔ DirectX/Vulkan)으로 바꾸고 LD를 다시 켜 주세요.")


def _pick_capture_mode():
    """처음 한 번: 되는 캡처 방식을 찾고 색 순서도 맞춤 (컴퓨터/LD 버전마다 다름)"""
    global _raw_mode
    ref, ref_mode = None, None
    for attempt in range(2):
        for mode in ("png", "shellpng", "pull"):
            ref = _try(_png_grab, mode, 10)
            if ref is not None:
                ref_mode = mode
                break
        if ref is not None:
            break
        if attempt == 0:
            print("화면을 못 가져와서 ADB 연결을 다시 할게요...")
            reset_adb()
    if ref is None:
        raise StepError(diagnose_adb())
    _raw_mode = ref_mode
    raw = _try(_raw_grab, 10)
    if raw is not None and raw.shape[:2] == ref.shape[:2]:
        best = None
        for mode, code in (("rgba", cv2.COLOR_RGBA2BGR), ("bgra", cv2.COLOR_BGRA2BGR)):
            diff = float(np.abs(cv2.cvtColor(raw, code).astype(np.int16) - ref.astype(np.int16)).mean())
            if best is None or diff < best[1]:
                best = (mode, diff)
        if best[1] < 8:
            _raw_mode = best[0]
    print(f"화면 캡처 방식: {_raw_mode}")


def screencap():
    """화면 캡처. 처음에 고른 방식으로."""
    global _raw_ok
    try:
        if _raw_mode is None:
            _pick_capture_mode()
        if _raw_ok and _raw_mode in ("rgba", "bgra"):
            raw = _raw_grab()
            if raw is not None:
                return cv2.cvtColor(raw, cv2.COLOR_RGBA2BGR if _raw_mode == "rgba" else cv2.COLOR_BGRA2BGR)
            _raw_ok = False
        return _png_grab(_raw_mode if _raw_mode in ("png", "shellpng", "pull") else "png")
    except StepError:
        raise
    except Exception as e:
        dbg("캡처 실패:", e)
        return None


_shell = None


def tap(x, y):
    """터치. adb 셸 하나를 계속 열어 두고 'input tap'을 기다리지 않고 보내서 빠르게 (안 되면 예전 방식)"""
    global _shell
    cmd = f"input tap {int(x)} {int(y)} &\n"
    for _ in range(2):
        try:
            if _shell is None or _shell.poll() is not None:
                _shell = subprocess.Popen([ADB, "-s", DEVICE, "shell"], stdin=subprocess.PIPE,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          creationflags=_NO_WINDOW, cwd=tempfile.gettempdir())
            _shell.stdin.write(cmd.encode())
            _shell.stdin.flush()
            return
        except Exception:
            _shell = None
    adb("shell", "input", "tap", str(int(x)), str(int(y)))


def type_text(text):
    adb("shell", "input", "text", text.replace(" ", "%s"))


# ---------- 이미지 ----------
def imread_unicode(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


_tpl = {}
_pos = {}          # 템플릿이 원래 있던 자리 → 그 근처만 찾아서 빠르게
MARGIN = 50


def load_templates():
    _tpl.clear()
    _pos.clear()
    try:
        with open(os.path.join(TEMPLATE_DIR, "positions.json"), encoding="utf-8") as fp:
            _pos.update(json.load(fp))
    except Exception:
        pass
    for f in glob.glob(os.path.join(TEMPLATE_DIR, "*.png")):
        t = imread_unicode(f)
        if t is not None:
            _tpl[os.path.splitext(os.path.basename(f))[0]] = t
    return len(_tpl)


def find(img, name):
    """템플릿이 보이면 중심 좌표, 없으면 None"""
    tpl = _tpl.get(name)
    if img is None or tpl is None:
        return None
    ox, oy = 0, 0
    area = img
    if name in _pos:
        x1, y1, x2, y2 = _pos[name]
        H, W = img.shape[:2]
        ox, oy = max(0, x1 - MARGIN), max(0, y1 - MARGIN)
        area = img[oy:min(H, y2 + MARGIN), ox:min(W, x2 + MARGIN)]
        if area.shape[0] < tpl.shape[0] or area.shape[1] < tpl.shape[1]:
            area, ox, oy = img, 0, 0
    res = cv2.matchTemplate(area, tpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(res)
    if score >= THRESHOLDS.get(name, THRESHOLD):
        h, w = tpl.shape[:2]
        return (ox + loc[0] + w // 2, oy + loc[1] + h // 2)
    return None


def on(img, names):
    if names is None:
        return False
    if isinstance(names, str):
        names = [names]
    return any(find(img, n) for n in names)


def save(img, folder, name):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    cv2.imencode(".png", img)[1].tofile(path)
    return path


SUCCESS_SOUND = ""        # 성공했을 때 틀 노래 파일 (mp3/wav). 비우면 폴더의 success.mp3, 그것도 없으면 짧은 멜로디
ERROR_SOUND = ""          # 오류로 멈췄을 때 틀 파일. 비우면 폴더의 error.mp3, 그것도 없으면 경고음
_sound_q = None


def _sound_worker():
    """노래 재생 전용 스레드. 1) 윈도우 MCI  2) 안 되면 윈도우 미디어 플레이어(PowerShell)  3) wav 는 winsound"""
    import ctypes
    try:
        ctypes.windll.ole32.CoInitialize(None)      # mp3 재생(DirectShow)은 스레드마다 이게 필요
    except Exception:
        pass
    mci = ctypes.windll.winmm.mciSendStringW
    err_buf = ctypes.create_unicode_buffer(256)
    opened, proc = False, None
    while True:
        cmd, arg = _sound_q.get()
        if opened:
            mci("stop compya_snd", None, 0, None)
            mci("close compya_snd", None, 0, None)
            opened = False
        if proc and proc.poll() is None:
            proc.kill()
        proc = None
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception:
            pass
        if cmd != "play":
            continue
        code = 0
        for typ in (" type mpegvideo", ""):
            code = mci(f'open "{arg}"{typ} alias compya_snd', None, 0, None)
            if code == 0:
                break
        if code == 0 and mci("play compya_snd", None, 0, None) == 0:
            opened = True
            continue
        if code == 0:
            mci("close compya_snd", None, 0, None)
        ctypes.windll.winmm.mciGetErrorStringW(code, err_buf, 256)
        dbg(f"  MCI 재생 실패 ({code}): {err_buf.value}")
        # 2) 윈도우 미디어 플레이어로
        uri = "file:///" + arg.replace("\\", "/").replace("'", "''")
        ps = ("Add-Type -AssemblyName PresentationCore; $p = New-Object System.Windows.Media.MediaPlayer; "
              f"$p.Open([uri]'{uri}'); $p.Volume = 1; $p.Play(); Start-Sleep -Seconds 1; "
              "$t = 0; while (-not $p.NaturalDuration.HasTimeSpan -and $t -lt 50) { Start-Sleep -Milliseconds 100; $t++ }; "
              "if ($p.NaturalDuration.HasTimeSpan) { Start-Sleep -Seconds ([math]::Ceiling($p.NaturalDuration.TimeSpan.TotalSeconds)) } "
              "else { Start-Sleep -Seconds 60 }")
        try:
            proc = subprocess.Popen(["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", ps],
                                    creationflags=0x08000000, cwd=tempfile.gettempdir())
            continue
        except Exception as e:
            dbg(f"  PowerShell 재생 실패: {e!r}")
        # 3) wav 면 winsound
        try:
            import winsound
            winsound.PlaySound(arg, winsound.SND_FILENAME | winsound.SND_ASYNC)
            continue
        except Exception:
            pass
        print(f"노래 파일을 못 틀었어요 ({err_buf.value}): {arg}")


def _send_sound(cmd, arg=None):
    global _sound_q
    if os.name != "nt":
        return False
    if _sound_q is None:
        import queue as _q
        _sound_q = _q.Queue()
        threading.Thread(target=_sound_worker, daemon=True).start()
    _sound_q.put((cmd, arg))
    return True


def sound_path(kind):
    names = (SUCCESS_SOUND, "success.mp3", "success.wav") if kind == "success" else (ERROR_SOUND, "error.mp3", "error.wav")
    for p in names:
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return ""


def success_sound_path():
    for p in (SUCCESS_SOUND, "success.mp3", "success.wav"):
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return ""


def stop_sound():
    if _sound_q is not None:
        _sound_q.put(("stop", None))


def play_success():
    """성공: 고른 노래 (없으면 밝은 멜로디)"""
    path = success_sound_path()
    if path and _send_sound("play", path):
        print("🎵 성공 노래를 틀었어요. '중지'를 누르면 꺼져요.")
        return
    try:
        import winsound
        for _ in range(2):
            for f, d in ((784, 140), (988, 140), (1175, 140), (1568, 380)):
                winsound.Beep(f, d)
            time.sleep(0.25)
    except Exception:
        print("\a")


def play_error():
    """오류로 멈춤: 고른 파일 (없으면 낮게 '뚜— 뚜—' 경고음)"""
    path = sound_path("error")
    if path and _send_sound("play", path):
        return
    try:
        import winsound
        for _ in range(3):
            winsound.Beep(440, 350)
            winsound.Beep(330, 600)
            time.sleep(0.3)
    except Exception:
        print("\a")


def alert():          # 예전 이름 (호환용)
    play_success()


# ---------- 단계 진행 ----------
def check_stop():
    if STOP.is_set():
        raise KeyboardInterrupt
    if getattr(_tl, "gen", _gen) != _gen:          # 창에서 새로 다시 시작함 → 이 작업은 조용히 끝
        raise KeyboardInterrupt
    if _watch and idle_seconds() > STALL_LIMIT:
        mark_progress()
        raise StepError(f"{STALL_LIMIT // 60}분 동안 화면이 안 넘어가서 멈춘 걸로 보고 수습할게요.")


def handle_interrupts(img):
    """튜토리얼 안내 오버레이, 계정 연동 안내, 라인업 저장 팝업 같은 끼어드는 화면 처리"""
    if find(img, "launcher"):
        raise GameCrashed()
    if find(img, "overlay_nav"):
        tap(838, 72)            # 오른쪽 위 X
        nap(0.7)
        return True
    if find(img, "webview_page"):
        tap(839, 107)           # 잘못 눌러서 열린 공식 카페/이벤트 페이지 → 오른쪽 위 X
        nap(1.0)
        return True
    if find(img, "event_popup"):
        tap(806, 1532)          # 이벤트/패키지 공지 → 오른쪽 아래 X
        nap(0.8)
        return True
    if find(img, "daily_reward_popup"):
        tap(450, 1497)          # 일일/주간 보상 안내 → 아래 X
        nap(0.8)
        return True
    if find(img, "guest_popup"):
        tap(450, 1175)          # 계정 연동 안내 → 게스트로 계속 플레이
        nap(0.8)
        return True
    if find(img, "save_dialog"):
        tap(594, 1003)          # 변경 사항 저장 → 확인
        nap(0.8)
        return True
    return False


def capture():
    for _ in range(5):
        check_stop()
        img = screencap()
        if img is not None:
            return img
        nap(1)
    raise StepError("화면 캡처가 계속 실패해요. ADB 연결을 확인해 주세요.")


_timing = {}       # 단계별 걸린 시간 (판마다 가장 오래 걸린 단계를 보여 주려고)


def settle():
    """튜토리얼 안내 같은 끼어드는 화면이 다 닫힐 때까지 처리하고 현재 화면 반환"""
    for _ in range(10):
        img = capture()
        if not handle_interrupts(img):
            return img
    return capture()


def step(label, target, expect=None, src=None, gone=None, timeout=30, every=3.5, once=False):
    """
    target 을 눌러서 expect 화면이 나올 때까지 기다린다.
      target : (x, y) / [(x, y), ...] 순서대로 누르기 / '템플릿이름' (화면에서 찾아서 누르기)
      expect : 다음에 나와야 할 화면 (템플릿 이름 또는 목록). None 이면 gone 이 사라지면 완료
      src    : 이 화면이 보일 때만 다시 누름 (엉뚱한 화면을 누르는 걸 막기)
      gone   : 이 화면이 사라져야 완료로 침
      once   : 딱 한 번만 누르고 기다리기 (두 번 누르면 큰일 나는 버튼용)
    """
    dbg(f"  ▶ {label}")
    end = time.time() + timeout
    last = 0.0
    taps = 0
    t0 = time.time()
    nap(0.25)            # 팝업이 뜨는 애니메이션 끝날 때까지 잠깐
    while time.time() < end:
        img = capture()
        if handle_interrupts(img):
            continue
        done_expect = on(img, expect) if expect else last > 0
        if done_expect and not on(img, gone):
            _timing[label] = _timing.get(label, 0) + time.time() - t0
            if src is not None and taps > 1:
                _stats["retaps"] += 1
            mark_progress()
            return img
        if (not once or last == 0) and time.time() - last >= every and (src is None or on(img, src)):
            if isinstance(target, str):
                pos = find(img, target)
                if pos:
                    tap(*pos)
                    taps += 1
                    last = time.time()
            else:
                pts = target if isinstance(target, list) else [target]
                for p in pts:
                    tap(*p)
                    nap(0.6, floor=0.45)        # 순서대로 들어가게 최소 간격은 유지
                taps += 1
                last = time.time()
            nap(0.3)
        else:
            nap(0.15)
    save(img, RUN_DIR, datetime.datetime.now().strftime("stuck_%H%M%S.png"))
    raise StepError(f"'{label}' 단계에서 다음 화면이 안 나왔어요.")


def wait_for(label, names, timeout=30):
    dbg(f"  … {label}")
    end = time.time() + timeout
    while time.time() < end:
        img = capture()
        if handle_interrupts(img):
            continue
        if on(img, names):
            mark_progress()
            return img
        nap(0.2)
    save(img, RUN_DIR, datetime.datetime.now().strftime("stuck_%H%M%S.png"))
    raise StepError(f"'{label}' 화면이 안 나왔어요.")


# ---------- OCR / 판정 ----------
_ocr = None


def _reader():
    global _ocr
    if _ocr is None:
        import easyocr
        dbg("OCR 모델 불러오는 중...")
        _ocr = easyocr.Reader(["ko", "en"], gpu=False, verbose=False)
    return _ocr


def ocr_lines(img, box=None, scale=1, white_text=False):
    if box:
        x1, y1, x2, y2 = box
        img = img[y1:y2, x1:x2]
    if scale != 1:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if white_text:
        # 빨간 띠 위 흰 글씨(클래스 이름)만 남겨서 검은 글씨로 바꾸기
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        m = ((hsv[..., 2] > 185) & (hsv[..., 1] < 70)).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
        img = cv2.copyMakeBorder(255 - m, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    return _reader().readtext(img, detail=0)


def jamo(text):
    """한글을 자모로 쪼개기: '베테랑' -> 'ㅂㅔㅌㅔㄹㅏㅇ'"""
    CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
    JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
    JONG = " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
    out = []
    for ch in text.replace(" ", "").lower():
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [CHO[c // 588], JUNG[(c % 588) // 28]]
            if c % 28:
                out.append(JONG[c % 28])
        else:
            out.append(ch)
    return "".join(out)


def class_score(lines, cls):
    return jamo_score(lines, cls)


def parse_target(t):
    """노리는 카드 하나 → (등급, 클래스, 이름)
       새 형식: {"grade": "임팩트"/"시그니처", "season": "가을사나이"/"", "name": "김도영"}
       예전 형식(글자): '가을사나이 김도영', '김도영'"""
    if isinstance(t, dict):
        name = str(t.get("name", "")).strip()
        if not name:
            return None
        grade = t.get("grade", "") if t.get("grade") in ("임팩트", "시그니처") else ""
        season = "" if grade == "시그니처" else str(t.get("season", "")).strip()
        return grade, season, name
    parts = str(t).split()
    if not parts:
        return None
    cls = " ".join(parts[:-1])
    grade = ""
    if cls in ("시그", "시그니처"):
        grade, cls = "시그니처", ""
    elif cls in GRADE_WORDS:
        cls = ""
    return grade, cls, parts[-1]


def target_text(t):
    p = parse_target(t)
    if not p:
        return ""
    grade, cls, name = p
    return " ".join(x for x in (grade, cls, name) if x)


def jamo_score(lines, target):
    """target 과 가장 비슷한 부분의 자모 유사도 (0~1)"""
    t = jamo(target)
    best = 0.0
    for line in lines:
        j = jamo(line)
        for i in range(max(1, len(j) - len(t) + 1)):
            best = max(best, difflib.SequenceMatcher(None, t, j[i:i + len(t)]).ratio())
    return best


def _parts(ch):
    c = ord(ch) - 0xAC00
    return (c // 588, (c % 588) // 28, c % 28) if 0 <= c < 11172 else None


def name_match(text, target):
    """글자(음절) 단위로 비교. 성 포함 모든 글자가 같아야 하고,
    OCR이 잘못 읽는 걸 감안해 딱 한 글자만, 그것도 자음/모음/받침 중 하나만 달라도 인정 (유먼→유민 OK).
    김영규 ≠ 김도영 (두 글자가 다름)."""
    s, t = text.replace(" ", ""), target.replace(" ", "")
    if not t:
        return False
    if t in s:
        return True
    n = len(t)
    if n < 2:
        return False
    for i in range(len(s) - n + 1):
        w = s[i:i + n]
        diff = [k for k in range(n) if w[k] != t[k]]
        if len(diff) != 1 or diff[0] == 0:          # 성(첫 글자)은 꼭 같아야 함
            continue
        a, b = _parts(w[diff[0]]), _parts(t[diff[0]])
        if a and b and sum(x != y for x, y in zip(a, b)) == 1:
            return True
    return False


def card_grade(img):
    """조합 결과 큰 카드의 등급. 임팩트 카드는 연두색 테두리/배경이 넓게 깔려 있어서 색으로 구분."""
    x1, y1, x2, y2 = RESULT_CARD
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    lime = ((hsv[..., 0] >= 28) & (hsv[..., 0] <= 45) & (hsv[..., 1] > 120) & (hsv[..., 2] > 120)).mean()
    return "임팩트" if lime > 0.08 else "시그니처"


IMPACT_SEASONS = ["가을사나이", "여름사나이", "얼리스타터", "슬로우스타터", "비FA계약", "빅게임헌터"]
KNOWN_CLASSES = IMPACT_SEASONS + ["베테랑", "안경 에이스", "FA선수", "라이징스타", "원투펀치", "프랜차이즈"]


def snap(lines, choices, min_sim):
    """OCR이 읽은 글자를 아는 이름 목록 중 가장 비슷한 것으로 맞추기 (없으면 None)"""
    best, best_sc = None, 0.0
    for c in choices:
        sc = jamo_score(lines, c)
        if sc > best_sc:
            best, best_sc = c, sc
    return best if best_sc >= min_sim else None


def judge(img):
    """조합 결과 화면의 가운데 큰 카드에서 노리는 선수(+클래스)를 찾는다"""
    # 이름: 보통 방식 + 흰 글씨만 남기는 방식 두 번 읽어서 하나라도 맞으면 인정
    name_lines = ocr_lines(img, NAME_BOX, scale=3) + ocr_lines(img, NAME_BOX, scale=3, white_text=True)
    if not any(l.strip() for l in name_lines):
        name_lines = ocr_lines(img, RESULT_CARD)
    # 클래스: 로그에 '베테랑 김승회'처럼 보여 주려고 매번 한 번 읽음
    class_lines = ocr_lines(img, CLASS_BOX, scale=4)
    dbg("  결과 카드 이름:", " | ".join(name_lines) or "(못 읽음)")
    dbg("  클래스 글자:", " | ".join(class_lines) or "(못 읽음)")

    targets = [(p, t) for t in TARGETS for p in [parse_target(t)] if p]
    named = [(g, c, n, t) for (g, c, n), t in targets if any(name_match(l, n) for l in name_lines)]

    # 로그에 보일 '클래스 이름'
    global _last_card
    grade = card_grade(img)
    target_classes = [c for (_, c, _), _ in targets if c]
    cls_txt = snap(class_lines, KNOWN_CLASSES + target_classes, CLASS_SIM)
    if not cls_txt:
        cls_txt = "시그니처" if grade == "시그니처" else (next((l.strip() for l in class_lines if l.strip()), "") or "?")
    name_txt = named[0][2] if named else next((l.strip() for l in name_lines if l.strip()), "(이름 못 읽음)")
    _last_card = f"{cls_txt} {name_txt}"

    # 등급(임팩트/시그니처)이 정해진 목표는 카드 등급도 맞아야 함
    named = [(g, c, n, t) for g, c, n, t in named if not g or g == grade]
    if not named:
        return []
    # 클래스까지 정해진 목표면, 한 번 읽은 걸로 부족할 때 흰 글씨 방식으로 한 번 더
    if any(c and class_score(class_lines, c) < CLASS_SIM for _, c, _, _ in named):
        class_lines = class_lines + ocr_lines(img, CLASS_BOX, scale=4, white_text=True)
    hits = []
    for _, cls, name, t in named:
        line = target_text(t)
        if cls:
            sc = class_score(class_lines, cls)
            dbg(f"  {name}: 클래스 '{cls}' 유사도 {sc:.2f}")
            if sc < CLASS_SIM:
                continue
            # 비슷한 이름 시즌(가을사나이/여름사나이 등)끼리 헷갈리지 않게: 가장 가까운 클래스가 이것이어야 함
            best = snap(class_lines, list(dict.fromkeys(KNOWN_CLASSES + [cls])), CLASS_SIM)
            if best and best != cls:
                dbg(f"  {name}: 클래스가 '{best}' 쪽에 더 가까워서 제외")
                continue
        hits.append(line)
    return hits


def _bump_camera():
    global CAMERA_WAIT, _clean_streak
    _stats["wrong_pick"] += 1
    if AUTO_TUNE:
        _clean_streak = 0
        CAMERA_WAIT = min(CAMERA_MAX, CAMERA_WAIT + 0.3)
        dbg(f"  🐢 카메라 대기를 늘릴게요: {tuning_text()}")
        save_tuning()


def wait_label_stable(tpl):
    """3D 화면에서 선수 이름표가 더 이상 안 움직이면(카메라가 멈추면) 그 위치를 돌려줌.
    고정으로 기다리던 것보다 빠름. 최소 CAMERA_WAIT*0.3초, 최대 CAMERA_WAIT초."""
    t0 = time.time()
    min_wait, max_wait = CAMERA_WAIT * 0.3, CAMERA_WAIT
    prev, still = None, 0
    while time.time() - t0 < max_wait:
        pos = find(capture(), tpl)
        if pos and prev and abs(pos[0] - prev[0]) <= 3 and abs(pos[1] - prev[1]) <= 3:
            still += 1
            if still >= 2 and time.time() - t0 >= min_wait:
                return pos
        else:
            still = 0
        prev = pos
        time.sleep(0.05)
    return find(capture(), tpl)


def wait_info_name(info_tpl, timeout=1.5):
    """선수 정보 화면에 원하는 이름이 뜨면 바로 True"""
    end = time.time() + timeout
    while time.time() < end:
        if find(capture(), info_tpl):
            return True
        time.sleep(0.05)
    return False


def pick_player(label, pick_screen, label_tpl, fallback, info_tpl):
    """주력 선수 고르기. 다른 선수가 눌리면 뒤로 가서 다시 고른다."""
    for attempt in range(4):
        img = wait_for(f"{label} 고르는 화면", [pick_screen, "player_info"])
        if not find(img, pick_screen):
            # 앞 단계 '선택'이 넘어오면서 다른 선수(전상현)가 이미 눌려 있는 경우
            if wait_info_name(info_tpl, 0.8):
                return
            dbg(f"  다른 선수 정보가 떠 있어요. 뒤로 가서 {label}을(를) 고를게요.")
            step("뒤로가기", (278, 1497), pick_screen, src="player_info", timeout=20)
        pos = wait_label_stable(label_tpl)  # 카메라가 움직이는 동안 누르면 엉뚱한 선수가 눌림
        dbg(f"  ▶ {label} 누르기 {'(이름표 찾음)' if pos else '(기본 위치)'}")
        tap(*(pos or fallback))
        wait_for(f"{label} 선수 정보", "player_info", timeout=15)
        if wait_info_name(info_tpl):
            return
        dbg(f"  다른 선수가 눌렸어요. 뒤로 가서 {label}을(를) 다시 고를게요.")
        _bump_camera()
        step("뒤로가기", (278, 1497), pick_screen, src="player_info")
    raise StepError(f"{label}을(를) 4번 시도했는데 못 골랐어요.")


# ---------- 한 판 ----------
# ---------- 진행 기록 (중지했다가 다시 시작하면 이어서 하기) ----------
PROGRESS_FILE = "progress.json"
PHASES = ["team", "tutorial", "tickets", "scout", "lineup", "combine", "judged"]
TEAM_SCREENS = ["team_select", "kia_name", "batter_pick", "pitcher_pick", "player_info", "team_confirm"]
RESET_SCREENS = ["settings", "reset_btn", "reset_c1", "reset_c2", "reset_key", "reset_done"]
_final_img = None


def load_progress():
    try:
        with open(PROGRESS_FILE, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return {}


def save_progress(rnd, done, doing=""):
    """done: 마지막으로 끝난 단계, doing: 지금 하고 있는 단계. 기록 내역도 progress_log.txt 에 한 줄씩."""
    mark_progress()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(PROGRESS_FILE, "w", encoding="utf-8") as fp:
            json.dump({"round": rnd, "done": done, "doing": doing, "time": now}, fp)
        with open("progress_log.txt", "a", encoding="utf-8") as fp:
            fp.write(f"{now} {rnd}회차 끝남={done or '-'} 진행중={doing or '-'}\n")
    except Exception:
        pass


def wait_any(names, timeout):
    """names 중 하나가 보이면 그 화면, 시간 안에 안 보이면 None (멈추지 않음)"""
    end = time.time() + timeout
    while time.time() < end:
        img = capture()
        if handle_interrupts(img):
            continue
        if on(img, names):
            return img
        nap(0.2)
    return None


def go_home(soft=False):
    """어느 메뉴에 있든 홈 화면으로 (아래 가운데 '뒤로가기'/'홈' 자리를 눌러서).
    soft=True: 팀 선택/튜토리얼/조합 결과/초기화 화면이면 건드리지 않고 그대로 둠 (거기서 이어 하는 게 맞아서)"""
    keep = TEAM_SCREENS + RESET_SCREENS + ["tut_skip", "skip_confirm", "final_ok", "reveal_touch",
                                           "pick_card", "pick_confirm"]
    for _ in range(8):
        img = settle()
        if find(img, "home"):
            return img
        if soft and on(img, keep):
            return img
        if find(img, "reward_popup"):
            tap(450, 1003)              # 아이템 획득 창 → 확인
        elif find(img, "scout_result"):
            tap(643, 1485)              # 스카우트 결과 → 확인
        elif find(img, "protect_popup"):
            tap(778, 360)               # 보호 아이템 창 X
        elif find(img, "settings") or find(img, "reset_btn"):
            tap(796, 172)               # 게임 설정 창 X
        else:
            tap(450, 1555)              # 뒤로가기 / 홈 탭 / 선수 교체 X
        nap(1.2)
    raise StepError("홈 화면으로 못 돌아갔어요.")


# ---------- 단계들 ----------
def phase_team(rnd):
    img = wait_for("팀 선택 화면 기다리기", TEAM_SCREENS, timeout=240)
    if find(img, "team_confirm") and not find(img, "confirm_nail"):
        step("취소", (300, 1150), None, src="team_confirm", gone="team_confirm", once=True, timeout=15)
        nap(1.5)
        img = capture()
    if find(img, "team_confirm"):
        step("감독 시작 확인", (599, 1150), "tut_skip", src="team_confirm", timeout=90, every=1.5)
        return
    pitcher_side = find(img, "pitcher_pick") or (find(img, "player_info") and not find(img, "nsb_info")
                                                 and not find(img, "team_select"))
    if not pitcher_side:
        if find(img, "team_select") or find(img, "kia_name"):
            step("KIA 고르기", (410, 1193), "kia_name", src="team_select")
            step("팀 선택", (619, 1400), "batter_pick", src="kia_name")
        pick_player("나성범", "batter_pick", "nsb_label", (145, 900), "nsb_info")
        # 한 번만 누르고, 나성범 정보가 사라지면 다음으로 (투수 화면이든 전상현 정보든 pick_player가 처리)
        step("나성범 선택", (490, 1497), None, src="player_info", gone="nsb_info", once=True, timeout=25)
    for attempt in range(3):
        pick_player("네일", "pitcher_pick", "nail_label", (130, 900), "nail_info")
        step("네일 선택", (619, 1497), "team_confirm", src="player_info", once=True, timeout=25)
        nap(1.0)
        if find(capture(), "confirm_nail"):
            break
        # 전상현 같은 다른 투수가 들어감 → 취소하고 투수 고르는 화면으로 돌아가기
        dbg("  감독 시작 창의 주력 투수가 네일이 아니에요. 취소하고 다시 고를게요.")
        step("취소", (300, 1150), None, src="team_confirm", gone="team_confirm", once=True, timeout=15)
        nap(1.5)
        img = capture()
        if not find(img, "pitcher_pick"):
            step("뒤로가기", (278, 1497), "pitcher_pick", src="player_info", timeout=20)
    else:
        raise StepError("네일을 3번 시도했는데 못 골랐어요.")
    step("감독 시작 확인", (599, 1150), "tut_skip", src="team_confirm", timeout=90, every=1.5)


def phase_tutorial(rnd):
    img = wait_for("튜토리얼", ["tut_skip", "skip_confirm", "home"], timeout=60)
    if find(img, "tut_skip"):
        # 대사 창이 뜨는 연출 중에 누르면 씹혀서, 안 넘어가면 1.2초마다 다시 누름 (스킵 버튼이 보일 때만)
        step("튜토리얼 스킵", "tut_skip", "skip_confirm", src="tut_skip", every=1.2)
    if not find(capture(), "home") or find(capture(), "skip_confirm"):
        step("스킵 확인", (594, 1005), "home", src="skip_confirm", gone="skip_confirm", timeout=40, every=1.2)


_tickets_claimed = False   # 이번 판에서 티켓 보상을 받았는지 (받았으면 스카우트를 절대 건너뛰면 안 됨)


def phase_tickets(rnd):
    global _tickets_claimed
    go_home()
    step("구단 관리", (810, 1555), "club", src="home")
    step("도감 들어가기", (450, 535), "dex", src="club")
    step("도감 나오기", (450, 1563), "club", src="dex", gone="dex")
    step("홈으로", (450, 1550), "home", src="club", gone="club")
    step("도전 과제", (843, 330), "challenge_daily", src="home", every=6)
    tap(337, 202)                                   # 업적 탭
    if wait_any(["ach_claim"], 8) is None:
        dbg("  받을 업적이 없어요 (이미 받은 듯). 다음으로 넘어갈게요.")
    else:
        step("업적 받기", "ach_claim", "reward_popup", src="ach_claim")
        step("보상 확인", (450, 1003), None, src="reward_popup", gone="reward_popup")
        _tickets_claimed = True
    go_home()


def open_general_scout():
    """홈 → 스카우트 → 일반 스카우트. 티켓 숫자가 늦게 뜨는 경우가 있어서 최대 6초 기다림. 티켓 있으면 True."""
    go_home()
    step("스카우트", (230, 1285), ["scout_pickup", "gen_scout"], src="home")
    step("일반 스카우트 탭", (750, 200), "gen_scout", src="scout_pickup")
    return wait_any(["gen_buy_ticket"], 6) is not None


def phase_scout(rnd, force=False):
    has_ticket = open_general_scout()
    if not has_ticket and (force or _tickets_claimed):
        # 티켓을 받았는데 안 보이면 한 번 나갔다 다시 들어와 보기
        dbg("  티켓이 안 보여요. 스카우트 화면을 다시 열어 볼게요.")
        has_ticket = open_general_scout()
        if not has_ticket and not force:
            raise StepError("티켓을 받았는데 일반 스카우트에 티켓이 안 보여요.")
    if not has_ticket:
        dbg("  일반 스카우트 티켓이 없어요 (이미 쓴 듯). 다음으로 넘어갈게요.")
        go_home()
        return
    step("1회 구매하기", (206, 745), "scout_result", src="gen_scout", gone="gen_scout")
    pulls = 1
    t0 = time.time()
    for _ in range(10):
        # 아래 버튼(1회 구매하기/확인)이 보이면 카드 연출이 끝난 것
        img = wait_for("스카우트 결과", ["result_buy_ticket", "result_ok"], timeout=20)
        nap(0.2)
        img = capture()
        if not find(img, "result_buy_ticket"):
            break
        before = img[110:160, 700:840].copy()        # 오른쪽 위 'n/200' 숫자
        tap(266, 1485)          # 티켓으로 1회 더
        pulls += 1
        end = time.time() + 8
        while time.time() < end:                     # 숫자가 바뀌면 다음 뽑기가 시작된 것
            nap(0.15)
            d = cv2.absdiff(capture()[110:160, 700:840], before)
            if (d.max(axis=2) > 60).sum() > 40:      # 숫자 한 글자만 바뀌어도 잡히게 (바뀐 점 개수로 판단)
                break
    _timing["스카우트"] = time.time() - t0
    dbg(f"  스카우트 {pulls}번 완료")
    step("스카우트 결과 확인", (643, 1485), "gen_scout", src="scout_result")
    go_home()


def phase_lineup(rnd):
    go_home()
    img = step("라인업", (268, 1550), "lineup_batter", src="home")
    img = settle()
    if not find(img, "nsb_lineup"):
        dbg("  라인업 RF에 나성범이 없어요 (이미 뺀 듯). 다음으로 넘어갈게요.")
        go_home()
        return
    step("나성범 카드(RF)", (690, 425), "lineup_panel", src="lineup_batter")
    step("교체 버튼", (778, 1445), "swap_screen", src="lineup_panel")
    step("보관 선수와 교체", [(88, 990), (450, 1448)], "lineup_batter",
         src="swap_screen", gone="swap_screen")
    go_home()


def phase_combine(rnd):
    global _combined, _final_img
    img = capture()
    if not on(img, ["reveal_touch", "pick_card", "pick_confirm", "final_ok"]):
        go_home()
        step("구단 관리", (810, 1555), "club", src="home")
        step("조합", (740, 1250), "combine_screen", src="club", gone="club")
        img = settle()
        if find(img, "pref_on"):
            img = step("선호 구단 제외 끄기", (248, 934), "pref_off", src="pref_on")
        nap(0.6)
        if not select_materials(rnd):
            # 재료가 3장이 안 됨 → 스카우트가 덜 됐을 수 있으니 남은 티켓 쓰고 와서 다시
            print("  조합 재료가 모자라서 스카우트를 확인하고 올게요.")
            phase_scout(rnd, force=True)
            go_home()
            step("구단 관리", (810, 1555), "club", src="home")
            step("조합", (740, 1250), "combine_screen", src="club", gone="club")
            img = settle()
            if find(img, "pref_on"):
                step("선호 구단 제외 끄기", (248, 934), "pref_off", src="pref_on")
            nap(0.6)
            if not select_materials(rnd):
                save(capture(), RUN_DIR, f"stuck_{rnd:04d}.png")
                raise StepError("조합 재료를 3장 못 골랐어요.")
        step("보호 아이템", (735, 737), "protect_popup", src="combine_screen")
        step("임팩트 보호권", [(450, 540), (450, 1215)], "impact_995",
             src="protect_popup", gone="protect_popup")
        step("조합하기", (667, 1490), "reveal_touch", src="impact_995", timeout=40)
        img = capture()
    _combined = True
    if find(img, "reveal_touch"):
        step("화면 터치", (450, 800), "pick_card", src="reveal_touch")
        img = capture()
    if find(img, "pick_card"):
        step("카드 고르기", (450, 745), "pick_confirm", src="pick_card")
        img = capture()
    if find(img, "pick_confirm"):
        step("선택하기", "pick_confirm", "final_ok", src="pick_confirm", timeout=30)
    wait_for("조합 결과", "final_ok", timeout=30)
    time.sleep(1.5)             # 카드 공개 연출이 끝나야 이름을 제대로 읽음 (속도 조절 안 함)
    _final_img = capture()


MATERIAL_SLOTS = [(x, y) for y in (1095, 1350) for x in (92, 271, 450, 629, 808)]


def slot_selected(img, c):
    """선택된 카드는 테두리가 노랗게 됨. 카드 그림 안의 노란색(두산 모자 등)에 속지 않게 왼쪽·오른쪽 테두리만 봄"""
    x, y = c
    hsv = cv2.cvtColor(img[y - 100:y + 100, x - 84:x + 85], cv2.COLOR_BGR2HSV)
    yel = (hsv[..., 0] >= 20) & (hsv[..., 0] <= 32) & (hsv[..., 1] > 150) & (hsv[..., 2] > 200)
    return min(yel[:, :10].mean(), yel[:, -10:].mean()) > 0.12


def slot_has_card(img, c):
    x, y = c
    return img[y - 60:y + 40, x - 60:x + 60].std() > 20      # 빈 자리는 어두운 단색


def select_materials(rnd):
    """나성범 + 나성범이 아닌 맨 앞 카드 2장 선택. 이미 선택된 건 다시 안 누름(누르면 풀림). 3장 되면 True."""
    bad = set()
    for attempt in range(3):
        img = settle()
        # 카드 윗부분(숫자/별/로고)으로 찾기: 선택돼서 노란 체크가 덮여 있어도 찾을 수 있음
        top = find(img, "nasungbum_top")
        pos = (top[0], top[1] + 80) if top else find(img, "nasungbum")
        if not pos:
            save(img, RUN_DIR, f"stuck_{rnd:04d}.png")
            raise StepError("조합 목록에서 나성범 카드를 못 찾았어요.")
        nsb = min(MATERIAL_SLOTS, key=lambda c: abs(c[0] - pos[0]) + abs(c[1] - pos[1]))
        if not slot_selected(img, nsb):
            tap(*pos)
            time.sleep(0.6)                     # 연속 탭이 씹히지 않게 (속도 조절 안 함)
        others = [c for c in MATERIAL_SLOTS if c != nsb]
        img = capture()
        need = 2 - sum(slot_selected(img, c) for c in others)
        for c in others:                        # 한 장씩 눌러 보고 진짜 선택됐는지 확인, 안 되면 다음 카드
            if need <= 0:
                break
            if c in bad or slot_selected(img, c) or not slot_has_card(img, c):
                continue
            tap(*c)
            time.sleep(0.7)
            img = settle()
            if slot_selected(img, c):
                need -= 1
            else:
                dbg(f"  {c} 카드는 눌러도 선택이 안 돼요. 다음 카드로 할게요.")
                bad.add(c)
        time.sleep(0.5)
        if not find(capture(), "slot3_empty"):
            return True
        dbg(f"  조합 재료가 3장이 안 돼요. 다시 골라 볼게요 ({attempt + 1}/3)")
    return False


def phase_judged(rnd):
    img = _final_img if _final_img is not None else capture()
    if not find(img, "final_ok"):
        print(f"[{datetime.datetime.now():%H:%M}] ⚠ 조합 결과 화면을 못 봐서 판정 못 했어요. 이 판은 넘어가요.")
        save(img, RUN_DIR, f"noresult_{rnd:04d}.png")
        return False
    hits = judge(img)
    if hits:
        save_progress(rnd, "success")
        print(f"*** 성공! {hits} → {save(img, RUN_DIR, f'SUCCESS_{rnd:04d}.png')}")
        return True
    save(img, RUN_DIR, f"fail_{rnd:04d}.png")
    return False


def phase_reset(rnd):
    img = settle()
    if not on(img, RESET_SCREENS + ["club"]):
        if find(img, "final_ok"):
            step("결과 확인", (553, 1497), "combine_screen", src="final_ok")
        go_home()
        step("구단 관리", (810, 1555), "club", src="home")
    reset_account()


PHASE_FUNCS = {"team": phase_team, "tutorial": phase_tutorial, "tickets": phase_tickets,
               "scout": phase_scout, "lineup": phase_lineup, "combine": phase_combine,
               "judged": phase_judged}


def one_round(rnd, start=0):
    """start 번째 단계부터 진행. 성공이면 True."""
    prev = PHASES[start - 1] if start > 0 else ""
    for name in PHASES[start:]:
        save_progress(rnd, prev, doing=name)
        r = PHASE_FUNCS[name](rnd)
        if name == "judged" and r:
            return True
        prev = name
    save_progress(rnd, "judged", doing="reset")
    phase_reset(rnd)
    save_progress(rnd + 1, "", doing="team")
    return False


def reset_account():
    """게임 설정 → 계정 → 게임 초기화. 중간 단계 화면에서 불려도 거기서부터 이어서."""
    img = settle()
    stage = 0
    for i, name in enumerate(["club", "settings", "reset_btn", "reset_c1", "reset_c2", "reset_key", "reset_done"]):
        if find(img, name):
            stage = i
    if stage <= 0:
        step("게임 설정", (775, 1400), "settings", src="club")
    if stage <= 1:
        step("계정 탭", (760, 255), "reset_btn", src="settings")
    if stage <= 2:
        step("게임 초기화", (327, 1178), "reset_c1", src="reset_btn")
    if stage <= 3:
        step("초기화 확인 1", (599, 1047), "reset_c2", src="reset_c1")
    if stage <= 4:
        step("초기화 확인 2", (599, 1047), "reset_key", src="reset_c2")
    if stage <= 5:
        tap(450, 757)
        time.sleep(1.2)
        type_text(RESET_KEY)
        time.sleep(1.0)
        tap(795, 1535)              # 키보드 입력창의 확인
        time.sleep(1.0)
        step("초기화 실행", (599, 1047), "reset_done", every=4)
    step("초기화 완료 확인", (450, 1003), None, src="reset_done", gone="reset_done")


def recheck_success(img):
    """지난번 '성공' 판정을 지금 규칙으로 다시 확인. 진짜 성공이거나 확인할 수 없으면 True (안전하게)."""
    if find(img, "final_ok"):
        return bool(judge(img))
    import glob
    shots = sorted(glob.glob(os.path.join("results", "*", "SUCCESS_*.png")), key=os.path.getmtime)
    if not shots:
        return True
    old = imread_unicode(shots[-1])
    if old is None:
        return True
    still = bool(judge(old))
    if not still:
        os.replace(shots[-1], shots[-1].replace("SUCCESS_", "wrong_success_"))
    return still


def resume_point():
    """지금 화면 + 진행 기록을 보고 몇 번째 단계부터 할지 정하기. (단계 번호, 회차)"""
    prog = load_progress()
    rnd = int(prog.get("round") or 1)
    done = prog.get("done", "")
    img = settle()
    if done == "success" and not find(img, "team_select") and not recheck_success(img):
        print(f"[{datetime.datetime.now():%H:%M}] 다시 보니 지난번 '성공'은 노리던 카드가 아니었어요. 이 계정은 초기화하고 계속할게요.")
        if find(img, "final_ok"):
            return PHASES.index("combine"), rnd
        save_progress(rnd, "judged", doing="reset")
        return len(PHASES), rnd
    if done == "success" and not find(img, "team_select"):
        raise FatalStepError("지난번에 노리던 카드가 나온 계정이라 건드리지 않았어요. "
                        "새로 돌리려면 게임에서 직접 초기화해서 팀 선택 화면을 띄운 뒤 시작해 주세요.")
    if on(img, TEAM_SCREENS):
        return 0, (rnd + 1 if done == "success" else rnd)
    if find(img, "final_ok"):
        return PHASES.index("combine"), rnd                      # 결과 화면 → 판정부터
    if on(img, ["reveal_touch", "pick_card", "pick_confirm"]):
        return PHASES.index("combine"), rnd                      # 조합 끝부분 이어서
    if on(img, RESET_SCREENS):
        return len(PHASES), rnd                                  # 초기화 이어서
    if on(img, ["tut_skip", "skip_confirm"]):
        return PHASES.index("tutorial"), rnd
    if prog.get("doing") == "reset":
        return len(PHASES), rnd                                  # 초기화하던 중이었으면 초기화부터
    if done in PHASES and done != "judged":
        return PHASES.index(done) + 1, rnd
    # 기록이 없거나 애매하면: 홈에서 처음 루트 그대로 (티켓 → 스카우트 → 라인업 → 조합).
    # 이미 끝난 일은 각 단계가 알아서 건너뜀 (받은 티켓, 쓴 티켓, 이미 뺀 나성범).
    if not on(img, ["home", "club"]):
        go_home()
    print(f"[{datetime.datetime.now():%H:%M}] 진행 기록이 없어서 홈에서 처음 루트대로 진행해요.")
    return PHASES.index("tutorial"), rnd


# ---------- 튕김 방지: 주기적으로 다시 켜기 ----------
RESTART_GAME_EVERY = 4     # 이 판수마다 게임을 껐다 켬 (게임 메모리 비우기). 0 = 안 함
RESTART_LD_EVERY = 12      # 이 판수마다 LD플레이어를 껐다 켬 (LD 메모리 비우기). 0 = 안 함


def ld_index():
    try:
        if DEVICE.startswith("emulator-"):
            return (int(DEVICE.split("-")[1]) - 5554) // 2
        if DEVICE.startswith("127.0.0.1:"):
            return (int(DEVICE.split(":")[1]) - 5555) // 2
    except ValueError:
        pass
    return None


def wait_game_ready():
    """게임이 켜져서 팀 선택 화면(초기화 직후 상태)이 나올 때까지"""
    for _ in range(60):                         # 바탕화면이 사라질 때까지 (최대 30초)
        nap(0.5)
        try:
            if not find(capture(), "launcher"):
                break
        except GameCrashed:
            pass
    wait_for("게임 로딩", TEAM_SCREENS + ["home", "tut_skip", "club"], timeout=240)


def restart_game():
    """게임만 껐다 켜기 (10~30초)"""
    kill_shell()
    mark_progress(240)                              # 로딩(최대 4분) 기다리는 동안은 감시 쉬기
    dbg("  튕김 방지: 게임을 껐다 켤게요")
    if PACKAGE:
        adb("shell", "am", "force-stop", PACKAGE)
    else:
        adb("shell", "input", "keyevent", "KEYCODE_HOME")
    time.sleep(2)
    launch_game()
    wait_game_ready()


def restart_ld():
    """LD플레이어 자체를 껐다 켜기 (1분 안팎). ldconsole 이 없으면 게임만 다시 켬."""
    global _shell
    kill_shell()
    mark_progress(480)                              # 부팅 + 로딩
    idx = ld_index()
    ldc = os.path.join(os.path.dirname(ADB), "ldconsole.exe")
    if idx is None or not os.path.exists(ldc):
        restart_game()
        return
    dbg("  튕김 방지: LD플레이어를 껐다 켤게요")
    subprocess.run([ldc, "quit", "--index", str(idx)], capture_output=True, timeout=60, creationflags=_NO_WINDOW,
                   cwd=tempfile.gettempdir())
    time.sleep(6)
    subprocess.run([ldc, "launch", "--index", str(idx)], capture_output=True, timeout=60, creationflags=_NO_WINDOW,
                   cwd=tempfile.gettempdir())
    _shell = None                               # 예전 adb 연결은 버리고 새로
    for _ in range(80):                         # 최대 4분 부팅 대기
        check_stop()
        time.sleep(3)
        if DEVICE.startswith("127.0.0.1:"):
            adb("connect", DEVICE, device=False, timeout=10)
        try:
            if adb("shell", "getprop", "sys.boot_completed", timeout=10).strip() == "1":
                break
        except Exception:
            pass
    else:
        raise StepError("LD플레이어를 다시 켰는데 부팅이 안 끝나요.")
    time.sleep(5)
    launch_game()
    wait_game_ready()


def launch_game():
    if PACKAGE:
        adb("shell", "monkey", "-p", PACKAGE, "-c", "android.intent.category.LAUNCHER", "1")
        return
    img = capture()
    pos = find(img, "app_icon")
    if not pos:
        raise StepError("바탕화면에서 컴프야 아이콘을 못 찾았어요. 창에서 '연결 확인'을 눌러 게임 패키지를 채워 주세요.")
    tap(*pos)


def relaunch_game():
    """게임이 튕겼을 때 다시 켜고 로딩이 끝날 때까지 기다리기"""
    kill_shell()
    mark_progress(240)
    global _combined
    if _combined:
        # 조합 결과를 보기 전에 튕김 (아주 드묾). 밤새 돌리려고 멈추지 않고, 사진만 남기고 계속.
        print(f"[{datetime.datetime.now():%H:%M}] ⚠ 조합 직후에 튕겨서 결과 카드를 못 봤어요. 이 판은 넘어가요.")
        _combined = False
    for attempt in range(3):
        dbg(f"  게임이 꺼졌어요. 다시 켤게요 ({attempt + 1}번째)")
        try:
            launch_game()
            for _ in range(60):                 # 바탕화면이 사라질 때까지 (최대 30초)
                nap(0.5)
                if not find(capture(), "launcher"):
                    break
            wait_for("게임 로딩", TEAM_SCREENS + ["home", "tut_skip", "club"], timeout=240)
            return
        except GameCrashed:
            continue
    raise StepError("게임을 3번 다시 켰는데 계속 꺼져요.")


def run():
    STOP.clear()                # 전에 '중지'를 눌렀던 표시 지우기 (캡처보다 먼저)
    n = load_templates()
    if n < 30:
        sys.exit(f"{TEMPLATE_DIR} 폴더의 화면 템플릿이 부족해요 ({n}개). 압축을 통째로 푼 폴더에서 실행해 주세요.")
    if not [t for t in TARGETS if parse_target(t)]:
        sys.exit("노리는 선수 이름을 먼저 적어 주세요.")
    img = capture()
    if (img.shape[1], img.shape[0]) != SCREEN:
        sys.exit(f"LD플레이어 해상도가 {img.shape[1]}x{img.shape[0]} 이에요. 900x1600 세로로 맞춰 주세요.")
    try:
        dens = adb("shell", "wm", "density", timeout=10).strip().split()[-1]
        print(f"LD 화면: {img.shape[1]}x{img.shape[0]}, DPI {dens}")
    except Exception:
        pass

    global RUN_DIR, _combined, _last_card, _final_img, _clean_streak, _tickets_claimed, SPEED
    RUN_DIR = os.path.join("results", datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(RUN_DIR, exist_ok=True)
    dbg("결과 사진 폴더:", RUN_DIR)
    # 여러 기기 버전(v1.6.x)에서 쓰던 기록이 더 최신이면 이어받기
    import shutil
    for name in ("progress", "tuning"):
        per = f"{name}_{DEVICE.replace(':', '_')}.json"
        one = f"{name}.json"
        if os.path.exists(per) and (not os.path.exists(one) or os.path.getmtime(per) > os.path.getmtime(one)):
            shutil.copy(per, one)
    global _watch
    _tl.gen = _gen
    kill_shell()
    mark_progress()
    _watch = True
    load_tuning()
    dbg(f"버전 {VERSION} / 자동 속도 조절 {'켜짐' if AUTO_TUNE else '꺼짐'} ({tuning_text()})")
    STOP.clear()
    print(f"리세 시작 (v{VERSION}) / 노리는 카드: {', '.join(target_text(t) for t in TARGETS)}")
    start = time.time()
    done_rounds = 0
    global _fix_carry
    fix_count, _fix_carry = _fix_carry, 0      # 창이 대신 다시 시작한 경우엔 횟수 이어서
    resume = True
    rnd = 0
    cur_rnd, cur_start = None, time.time()   # 회차 시간은 중간에 수습/튕김이 있어도 그 회차 처음부터 잼
    try:
        while MAX_ROUNDS == 0 or done_rounds < MAX_ROUNDS:
            try:
                round_start = time.time()
                try:
                    if resume:
                        try:
                            first, rnd = resume_point()
                        except GameCrashed:
                            relaunch_game()
                            continue
                        if first > 0:
                            where = PHASE_NAMES_KO.get(PHASES[first] if first < len(PHASES) else "reset", "")
                            print(f"[{datetime.datetime.now():%H:%M}] {rnd}회차 이어서 시작 ({where}부터)")
                        resume = False
                    else:
                        first = 0
                    if rnd != cur_rnd:
                        cur_rnd, cur_start = rnd, round_start
                    dbg(f"\n[{datetime.datetime.now():%H:%M:%S}] ===== {rnd}회차 =====")
                    _last_card = ""
                    _combined = False            # 조합 화면(카드 공개 이후)에 들어가면 phase_combine 이 True 로
                    _final_img = None
                    _tickets_claimed = False
                    _timing.clear()
                    _stats.update(retaps=0, wrong_pick=0)
                    if first >= len(PHASES):
                        phase_reset(rnd)
                        save_progress(rnd + 1, "")
                        ok = False
                    else:
                        ok = one_round(rnd, first)
                except GameCrashed:
                    # LD플레이어가 튕기는 건 속도 탓이 아니라서 느리게 하지는 않고, 연속 기록만 끊음
                    _clean_streak = 0
                    relaunch_game()
                    print(f"[{datetime.datetime.now():%H:%M}] {rnd}회차 | 게임 튕김 → 이어서 진행 | {fmt_time(time.time() - round_start)}")
                    resume = True
                    continue
                took = time.time() - cur_start
                cur_rnd = None
                done_rounds += 1
                slow = sorted(_timing.items(), key=lambda kv: -kv[1])[:3]
                dbg(f"  오래 걸린 단계: " + ", ".join(f"{k} {v:.1f}초" for k, v in slow))
                mark = "★ " if ok else ""
                print(f"[{datetime.datetime.now():%H:%M}] {mark}{rnd}회차 | {_last_card or '-'} | {fmt_time(took)} | x{shown_speed():.1f}")
                if ok:
                    play_success()
                    print(f"\n성공! 노리던 카드가 나왔어요. {rnd}회차, 이번 실행 {fmt_time(time.time() - start)}")
                    print("※ 계정 연동(구글/하이브)을 꼭 해 두세요. 게스트 상태로 두면 날아갈 수 있어요.")
                    return
                dbg(f"  {rnd}회차 실패, 초기화 완료")
                tune_after_round()
                # 튕김 방지: 판 사이(초기화 직후)에 주기적으로 다시 켜기
                try:
                    if RESTART_LD_EVERY and done_rounds % RESTART_LD_EVERY == 0:
                        t0 = time.time()
                        restart_ld()
                        print(f"[{datetime.datetime.now():%H:%M}] 튕김 방지: LD플레이어 다시 켬 ({fmt_time(time.time() - t0)})")
                    elif RESTART_GAME_EVERY and done_rounds % RESTART_GAME_EVERY == 0:
                        t0 = time.time()
                        restart_game()
                        print(f"[{datetime.datetime.now():%H:%M}] 튕김 방지: 게임 다시 켬 ({fmt_time(time.time() - t0)})")
                except GameCrashed:
                    relaunch_game()
                rnd += 1
                if _last_card:                  # 카드까지 제대로 뽑은 판이면 수습 횟수 초기화 (버린 판은 이어서 셈)
                    fix_count = 0
            except FatalStepError:
                raise
            except KeyboardInterrupt:
                raise
            except Exception as e:
                # 밤새 돌리기: 절대 그냥 멈추지 않음. 쉬고 → 홈으로 → 기록 보고 그 단계부터 다시.
                # 계속 막히면 게임 재시작 → LD 재시작 → 잠깐 쉬기 순서로 점점 세게 수습.
                fix_count += 1
                if fix_count > MAX_FIXES:
                    raise StepError(f"혼자서 {MAX_FIXES}번 수습해 봤는데 안 돼요. 마지막 문제: {e}")
                reason = str(e) if isinstance(e, StepError) else f"예상 못 한 오류 {e!r}"
                if AUTO_TUNE:                   # 막혔으면 살짝만 느리게 (10%)
                    _clean_streak = 0
                    SPEED = min(SPEED_MAX, SPEED * 1.1)
                    save_tuning()
                level = ("홈으로 돌아가서" if fix_count <= 2 else
                         "게임을 다시 켜서" if fix_count <= 4 else "LD플레이어를 다시 켜서")
                print(f"[{datetime.datetime.now():%H:%M}] 🔧 막혀서 {level} 다시 시도해요 ({fix_count}/{MAX_FIXES}): {reason}")
                try:
                    save(capture(), RUN_DIR, datetime.datetime.now().strftime("stuck_%H%M%S.png"))
                except Exception:
                    pass
                if fix_count == 3:
                    # 같은 판에서 4번이나 막힘 → 이 계정은 버리고 초기화해서 새 판으로 (목표 카드 안 나온 계정이라 안전)
                    print(f"[{datetime.datetime.now():%H:%M}] 이 판은 계속 같은 데서 막혀서, 계정을 초기화하고 새로 시작할게요.")
                    save_progress(rnd, "judged", doing="reset")
                time.sleep(3)
                lvl = fix_count
                for attempt in range(3):            # 수습 자체가 또 막히면 한 단계 더 세게 (횟수는 안 셈)
                    try:
                        if lvl <= 2:
                            try:
                                go_home(soft=True)
                            except StepError:
                                restart_game()
                        elif lvl <= 4:
                            restart_game()
                        else:
                            restart_ld()
                        break
                    except KeyboardInterrupt:
                        raise
                    except GameCrashed:
                        try:
                            relaunch_game()
                            break
                        except Exception:
                            pass
                    except Exception as e2:
                        dbg(f"  수습 중 또 막힘: {e2!r}")
                        lvl += 2
                resume = True
    except StepError as e:
        tune_on_trouble("단계가 막혀서 멈췄어요")
        play_error()
        print(f"\n멈췄어요: {e}\n그때 화면은 {RUN_DIR} 폴더에 저장했어요.")
    except KeyboardInterrupt:
        if getattr(_tl, "gen", _gen) == _gen:      # 창이 새로 다시 시작한 경우엔 조용히 끝
            print("\n중지했어요. 다시 '리세 시작'을 누르면 멈춘 단계부터 이어서 해요.")
    except Exception as e:
        play_error()
        print(f"\n예상 못 한 오류로 멈췄어요: {e!r}")
    finally:
        if getattr(_tl, "gen", _gen) == _gen:
            _watch = False


PHASE_NAMES_KO = {"team": "팀 선택", "tutorial": "튜토리얼", "tickets": "티켓 받기", "scout": "스카우트",
                  "lineup": "라인업", "combine": "조합", "judged": "판정", "reset": "초기화"}


# ---------- 보조 기능 ----------
def list_packages():
    return [l.replace("package:", "").strip()
            for l in adb("shell", "pm", "list", "packages").splitlines()
            if "com2us" in l.lower()]


def list_devices():
    out = adb_devices()
    return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]


def take_shot():
    img = screencap()
    if img is None:
        print("화면을 못 가져왔어요. ADB 연결을 확인해 주세요.")
        return None
    p = save(img, "shots", datetime.datetime.now().strftime("shot_%H%M%S.png"))
    print(f"저장: {p}  ({img.shape[1]}x{img.shape[0]})")
    return p


def check_current(image_path=None):
    img = imread_unicode(image_path) if image_path else screencap()
    if img is None:
        print("화면을 못 가져왔어요.")
        return
    print("판정 결과:", judge(img) or "노리는 선수 없음")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot", action="store_true")
    ap.add_argument("--packages", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--image")
    a = ap.parse_args()
    if a.packages:
        print("\n".join(list_packages()) or "컴투스 게임을 못 찾았어요.")
    elif a.shot:
        take_shot()
    elif a.check:
        check_current(a.image)
    else:
        run()


if __name__ == "__main__":
    main()
