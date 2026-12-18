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
import time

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
THRESHOLDS = {"impact_995": 0.97, "pref_on": 0.95, "pref_off": 0.95, "overlay_nav": 0.95,
              "nsb_label": 0.8, "nail_label": 0.8}
# ================================================

VERSION = "1.2.2"

STOP = threading.Event()   # GUI의 '중지' 버튼용

# ---------- 자동 속도 조절 ----------
# 깔끔한 판이 이어지면 대기 시간을 조금씩 줄이고, 다시 누르기/엉뚱한 선수 선택/멈춤이 생기면 바로 늘린다.
AUTO_TUNE = True
TUNING_FILE = "tuning.json"
SPEED = 1.0              # 고정 대기 시간 배율 (작을수록 빠름)
CAMERA_WAIT = 1.3        # 주력 선수 화면에서 카메라가 멈추길 기다리는 시간
SPEED_MIN, SPEED_MAX = 0.5, 1.6
CAMERA_MIN, CAMERA_MAX = 0.6, 2.5
CLEAN_TO_SPEEDUP = 3     # 이만큼 연속으로 깔끔하면 한 단계 빠르게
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
    except Exception:
        pass


def save_tuning():
    try:
        with open(TUNING_FILE, "w", encoding="utf-8") as fp:
            json.dump({"speed": round(SPEED, 3), "camera_wait": round(CAMERA_WAIT, 2),
                       "clean_streak": _clean_streak}, fp, indent=2)
    except Exception:
        pass


def tuning_text():
    return f"대기 배율 x{SPEED:.2f}, 카메라 대기 {CAMERA_WAIT:.1f}초"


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
            SPEED = max(SPEED_MIN, SPEED * 0.9)
            CAMERA_WAIT = max(CAMERA_MIN, CAMERA_WAIT - 0.1)
            if tuning_text() != old:
                dbg(f"  ⚡ {CLEAN_TO_SPEEDUP}판 연속 깔끔해서 더 빠르게: {tuning_text()}")
    else:
        _clean_streak = 0
        if r >= 2:
            SPEED = min(SPEED_MAX, SPEED * 1.15)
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


class GameCrashed(Exception):
    """게임이 꺼져서 LD플레이어 바탕화면이 보임"""
    pass


_combined = False          # 이번 판에서 조합까지 끝났는지 (그 뒤에 튕기면 초기화하면 안 됨)


# ---------- ADB ----------
def adb(*args, binary=False, timeout=30, device=True):
    cmd = [ADB, *(["-s", DEVICE] if device else []), *args]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
    return r.stdout if binary else r.stdout.decode(errors="ignore")


_raw_ok = True


def screencap():
    """화면 캡처. PNG 압축을 안 하는 raw 방식이 훨씬 빨라서 먼저 써 보고, 안 되면 PNG로."""
    global _raw_ok
    try:
        if _raw_ok:
            data = adb("exec-out", "screencap", binary=True)
            if len(data) > 16:
                w, h = int.from_bytes(data[0:4], "little"), int.from_bytes(data[4:8], "little")
                head = len(data) - w * h * 4
                if 0 < w < 5000 and 0 < h < 5000 and head in (12, 16):
                    rgba = np.frombuffer(data, np.uint8, offset=head).reshape(h, w, 4)
                    return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
            _raw_ok = False
        data = adb("exec-out", "screencap", "-p", binary=True)
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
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
                                          creationflags=_NO_WINDOW)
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


def alert():
    try:
        import winsound
        for _ in range(5):
            winsound.Beep(1200, 300)
            time.sleep(0.15)
    except Exception:
        print("\a")


# ---------- 단계 진행 ----------
def check_stop():
    if STOP.is_set():
        raise KeyboardInterrupt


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
        _ocr = easyocr.Reader(["ko", "en"], gpu=False)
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


def parse_target(line):
    """'안경 에이스 박용택' -> ('안경 에이스', '박용택'), '김도영' -> ('', '김도영')"""
    parts = line.split()
    if not parts:
        return None
    cls = " ".join(parts[:-1])
    if cls in GRADE_WORDS:
        cls = ""
    return cls, parts[-1]


def jamo_score(lines, target):
    """target 과 가장 비슷한 부분의 자모 유사도 (0~1)"""
    t = jamo(target)
    best = 0.0
    for line in lines:
        j = jamo(line)
        for i in range(max(1, len(j) - len(t) + 1)):
            best = max(best, difflib.SequenceMatcher(None, t, j[i:i + len(t)]).ratio())
    return best


def name_match(text, target):
    if target in text.replace(" ", ""):
        return True
    return jamo_score([text], target) >= NAME_SIM


def card_grade(img):
    """조합 결과 큰 카드의 등급. 임팩트 카드는 연두색 테두리/배경이 넓게 깔려 있어서 색으로 구분."""
    x1, y1, x2, y2 = RESULT_CARD
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    lime = ((hsv[..., 0] >= 28) & (hsv[..., 0] <= 45) & (hsv[..., 1] > 120) & (hsv[..., 2] > 120)).mean()
    return "임팩트" if lime > 0.08 else "시그니처"


KNOWN_CLASSES = ["베테랑", "안경 에이스", "FA선수", "여름사나이", "가을사나이", "라이징스타", "원투펀치", "프랜차이즈"]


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

    targets = [(t, line) for line in TARGETS for t in [parse_target(line)] if t]
    named = [(c, n, line) for (c, n), line in targets if any(name_match(l, n) for l in name_lines)]

    # 로그에 보일 '클래스 이름'
    global _last_card
    grade = card_grade(img)
    target_classes = [c for (c, _), _ in targets if c]
    cls_txt = snap(class_lines, KNOWN_CLASSES + target_classes, CLASS_SIM)
    if not cls_txt:
        cls_txt = "시그니처" if grade == "시그니처" else (next((l.strip() for l in class_lines if l.strip()), "") or "?")
    name_txt = named[0][1] if named else next((l.strip() for l in name_lines if l.strip()), "(이름 못 읽음)")
    _last_card = f"{cls_txt} {name_txt}"

    if not named:
        return []
    # 클래스까지 적힌 목표면, 한 번 읽은 걸로 부족할 때 흰 글씨 방식으로 한 번 더
    if any(c for c, _, _ in named):
        if any(c and class_score(class_lines, c) < CLASS_SIM for c, _, _ in named):
            class_lines = class_lines + ocr_lines(img, CLASS_BOX, scale=4, white_text=True)
    hits = []
    for cls, name, line in named:
        if cls:
            sc = class_score(class_lines, cls)
            dbg(f"  {name}: 클래스 '{cls}' 유사도 {sc:.2f}")
            if sc < CLASS_SIM:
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


def pick_player(label, pick_screen, label_tpl, fallback, info_tpl):
    """주력 선수 고르기. 다른 선수가 눌리면 뒤로 가서 다시 고른다."""
    for attempt in range(4):
        img = wait_for(f"{label} 고르는 화면", [pick_screen, "player_info"])
        if not find(img, pick_screen):
            # 앞 단계 '선택'이 넘어오면서 다른 선수(전상현)가 이미 눌려 있는 경우
            nap(0.6)
            if find(capture(), info_tpl):
                return
            dbg(f"  다른 선수 정보가 떠 있어요. 뒤로 가서 {label}을(를) 고를게요.")
            step("뒤로가기", (278, 1497), pick_screen, src="player_info", timeout=20)
        time.sleep(CAMERA_WAIT)             # 카메라가 움직이는 동안 누르면 엉뚱한 선수가 눌림 (자동 조절됨)
        img = capture()
        pos = find(img, label_tpl)
        dbg(f"  ▶ {label} 누르기 {'(이름표 찾음)' if pos else '(기본 위치)'}")
        tap(*(pos or fallback))
        wait_for(f"{label} 선수 정보", "player_info", timeout=15)
        nap(0.6)
        if find(capture(), info_tpl):
            return
        dbg(f"  다른 선수가 눌렸어요. 뒤로 가서 {label}을(를) 다시 고를게요.")
        _bump_camera()
        step("뒤로가기", (278, 1497), pick_screen, src="player_info")
    raise StepError(f"{label}을(를) 4번 시도했는데 못 골랐어요.")


# ---------- 한 판 ----------
def one_round(rnd):
    # 1. 팀 선택 (초기화된 새 계정에서만 시작)
    wait_for("팀 선택 화면 기다리기", "team_select", timeout=240)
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
    step("감독 시작 확인", (599, 1150), "tut_skip", src="team_confirm", timeout=90)

    # 2. 튜토리얼 스킵
    step("튜토리얼 스킵", "tut_skip", "skip_confirm", src="tut_skip")
    step("스킵 확인", (594, 1005), "home", src="skip_confirm", gone="skip_confirm", timeout=40)

    # 3. 도감 업적으로 티켓 받기
    step("구단 관리", (810, 1555), "club", src="home")
    step("도감 들어가기", (450, 535), "dex", src="club")
    step("도감 나오기", (450, 1563), "club", src="dex", gone="dex")
    step("홈으로", (450, 1550), "home", src="club", gone="club")
    step("도전 과제", (843, 330), "challenge_daily", src="home", every=6)
    step("업적 탭", (337, 202), "ach_claim", src="challenge_daily", timeout=20)
    step("업적 받기", "ach_claim", "reward_popup", src="ach_claim")
    step("보상 확인", (450, 1003), None, src="reward_popup", gone="reward_popup")
    step("홈으로", (450, 1563), "home", every=4)

    # 4. 일반 스카우트 (티켓 다 쓰기)
    step("스카우트", (230, 1285), ["scout_pickup", "gen_scout"], src="home")
    img = step("일반 스카우트 탭", (750, 200), "gen_scout", src="scout_pickup")
    if not find(img, "gen_buy_ticket"):
        raise StepError("일반 스카우트 티켓이 없어요.")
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
    step("홈으로", (450, 1563), "home", src="gen_scout")

    # 5. 라인업에서 나성범 빼기
    step("라인업", (268, 1550), "lineup_batter", src="home")
    step("나성범 카드(RF)", (690, 425), "lineup_panel", src="lineup_batter")
    step("교체 버튼", (778, 1445), "swap_screen", src="lineup_panel")
    step("보관 선수와 교체", [(88, 990), (450, 1448)], "lineup_batter",
         src="swap_screen", gone="swap_screen")

    # 6. 조합
    step("구단 관리", (810, 1555), "club", src="lineup_batter")
    img = step("조합", (740, 1250), "combine_screen", src="club", gone="club")
    img = settle()
    if find(img, "pref_on"):
        img = step("선호 구단 제외 끄기", (248, 934), "pref_off", src="pref_on")
    nap(0.6)
    settle()
    tap(92, 1095)
    nap(0.5)
    tap(271, 1095)
    nap(0.5)
    img = capture()
    pos = find(img, "nasungbum")
    if not pos:
        save(img, RUN_DIR, f"stuck_{rnd:04d}.png")
        raise StepError("조합 목록에서 나성범 카드를 못 찾았어요.")
    tap(*pos)
    nap(1.0)
    step("보호 아이템", (735, 737), "protect_popup", src="combine_screen")
    step("임팩트 보호권", [(450, 540), (450, 1215)], "impact_995",
         src="protect_popup", gone="protect_popup")
    step("조합하기", (667, 1490), "reveal_touch", src="impact_995", timeout=40)
    step("화면 터치", (450, 800), "pick_card", src="reveal_touch")
    step("카드 고르기", (450, 745), "pick_confirm", src="pick_card")
    global _combined
    _combined = True
    img = step("선택하기", "pick_confirm", "final_ok", src="pick_confirm", timeout=30)
    time.sleep(1.5)             # 카드 공개 연출이 끝나야 이름을 제대로 읽음 (속도 조절 안 함)
    img = capture()

    # 7. 판정
    hits = judge(img)
    if hits:
        print(f"*** 성공! {hits} → {save(img, RUN_DIR, f'SUCCESS_{rnd:04d}.png')}")
        return True
    save(img, RUN_DIR, f"fail_{rnd:04d}.png")

    # 8. 초기화
    step("결과 확인", (553, 1497), "combine_screen", src="final_ok")
    step("구단 관리로", (450, 1563), "club", src="combine_screen", gone="combine_screen")
    reset_account()
    return False


def reset_account():
    """구단 관리 화면에서 게임 초기화까지"""
    step("게임 설정", (775, 1400), "settings", src="club")
    step("계정 탭", (760, 255), "reset_btn", src="settings")
    step("게임 초기화", (327, 1178), "reset_c1", src="reset_btn")
    step("초기화 확인 1", (599, 1047), "reset_c2", src="reset_c1")
    step("초기화 확인 2", (599, 1047), "reset_key", src="reset_c2")
    tap(450, 757)
    time.sleep(1.2)
    type_text(RESET_KEY)
    time.sleep(1.0)
    tap(795, 1535)              # 키보드 입력창의 확인
    time.sleep(1.0)
    step("초기화 실행", (599, 1047), "reset_done", every=4)
    step("초기화 완료 확인", (450, 1003), None, src="reset_done", gone="reset_done")


def launch_game():
    if PACKAGE:
        adb("shell", "monkey", "-p", PACKAGE, "-c", "android.intent.category.LAUNCHER", "1")
        return
    img = capture()
    pos = find(img, "app_icon")
    if not pos:
        raise StepError("바탕화면에서 컴프야 아이콘을 못 찾았어요. 창에서 '연결 확인'을 눌러 게임 패키지를 채워 주세요.")
    tap(*pos)


def recover_after_crash():
    """게임이 튕겼을 때: 다시 켜고, 새 판을 시작할 수 있는 상태로 만들기"""
    if _combined:
        raise StepError("조합까지 끝난 뒤에 게임이 꺼졌어요. 결과 카드가 보관함에 있을 수 있으니 직접 확인해 주세요 (초기화 안 했어요).")
    for attempt in range(3):
        dbg(f"  게임이 꺼졌어요. 다시 켤게요 ({attempt + 1}번째)")
        try:
            launch_game()
            for _ in range(60):                 # 바탕화면이 사라질 때까지 (최대 30초)
                nap(0.5)
                img = capture()
                if not find(img, "launcher"):
                    break
            img = wait_for("게임 로딩", ["team_select", "home", "tut_skip", "club"], timeout=240)
            if find(img, "team_select"):
                return                          # 아직 팀 선택 전 → 그냥 새 판
            if find(img, "tut_skip"):
                step("튜토리얼 스킵", "tut_skip", "skip_confirm", src="tut_skip")
                step("스킵 확인", (594, 1005), "home", src="skip_confirm", gone="skip_confirm", timeout=40)
                img = capture()
            if not find(img, "club"):
                step("구단 관리", (810, 1555), "club", src="home")
            dbg("  진행 중이던 판은 버리고 초기화할게요.")
            reset_account()
            return
        except GameCrashed:
            continue
    raise StepError("게임을 3번 다시 켰는데 계속 꺼져요.")


def run():
    n = load_templates()
    if n < 30:
        sys.exit(f"{TEMPLATE_DIR} 폴더의 화면 템플릿이 부족해요 ({n}개). 압축을 통째로 푼 폴더에서 실행해 주세요.")
    if not [t for t in TARGETS if parse_target(t)]:
        sys.exit("노리는 선수 이름을 먼저 적어 주세요.")
    img = capture()
    if (img.shape[1], img.shape[0]) != SCREEN:
        sys.exit(f"LD플레이어 해상도가 {img.shape[1]}x{img.shape[0]} 이에요. 900x1600 세로로 맞춰 주세요.")

    global RUN_DIR
    RUN_DIR = os.path.join("results", datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    os.makedirs(RUN_DIR, exist_ok=True)
    dbg("결과 사진 폴더:", RUN_DIR)
    load_tuning()
    dbg(f"버전 {VERSION} / 자동 속도 조절 {'켜짐' if AUTO_TUNE else '꺼짐'} ({tuning_text()})")
    dbg("노리는 선수:", ", ".join(TARGETS))
    dbg("※ 팀 선택(TEAM SELECT) 화면에서 시작해요. 다른 화면이면 그 화면이 될 때까지 기다려요.")
    STOP.clear()
    print(f"리세 시작 (v{VERSION}) / 노리는 카드: {', '.join(TARGETS)}")
    rnd = 0
    start = time.time()
    try:
        while MAX_ROUNDS == 0 or rnd < MAX_ROUNDS:
            rnd += 1
            dbg(f"\n[{datetime.datetime.now():%H:%M:%S}] ===== {rnd}회차 =====")
            global _combined, _last_card
            _last_card = ""
            _combined = False
            _timing.clear()
            _stats.update(retaps=0, wrong_pick=0)
            round_start = time.time()
            try:
                ok = one_round(rnd)
            except GameCrashed:
                # LD플레이어가 튕기는 건 속도 탓이 아니라서 느리게 하지는 않고, 연속 기록만 끊음
                global _clean_streak
                _clean_streak = 0
                recover_after_crash()
                print(f"[{datetime.datetime.now():%H:%M}] {rnd}회차 | 게임 튕김 → 다시 시작 | {fmt_time(time.time() - round_start)}")
                continue
            took = time.time() - round_start
            slow = sorted(_timing.items(), key=lambda kv: -kv[1])[:3]
            dbg(f"  오래 걸린 단계: " + ", ".join(f"{k} {v:.1f}초" for k, v in slow))
            mark = "★ " if ok else ""
            print(f"[{datetime.datetime.now():%H:%M}] {mark}{rnd}회차 | {_last_card or '(이름 못 읽음)'} | {fmt_time(took)}")
            if ok:
                alert()
                print(f"\n성공! 노리던 카드가 나왔어요. 총 {rnd}회차, {fmt_time(time.time() - start)}")
                print("※ 계정 연동(구글/하이브)을 꼭 해 두세요. 게스트 상태로 두면 날아갈 수 있어요.")
                return
            dbg(f"  {rnd}회차 실패, 초기화 완료")
            tune_after_round()
    except StepError as e:
        tune_on_trouble("단계가 막혀서 멈췄어요")
        alert()
        print(f"\n멈췄어요: {e}\n그때 화면은 {RUN_DIR} 폴더에 저장했어요.")
    except KeyboardInterrupt:
        print("\n중지했어요.")


# ---------- 보조 기능 ----------
def list_packages():
    return [l.replace("package:", "").strip()
            for l in adb("shell", "pm", "list", "packages").splitlines()
            if "com2us" in l.lower()]


def list_devices():
    out = adb("devices", device=False)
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
