"""
컴프야V26 리세 매크로 v2 - 클릭용 창 (compya_reroll.py 와 같은 폴더에 두기)
"""

import json
import os
import queue
import re
import time
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# exe 로 만들었을 때도, 그냥 실행할 때도 파일이 있는 폴더를 기준으로
BASE = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
os.chdir(BASE)

import compya_reroll as core  # noqa: E402
import updater  # noqa: E402

CONFIG = os.path.join(BASE, "config.json")
DEFAULTS = {
    "adb": core.ADB,
    "device": core.DEVICE,
    "package": core.PACKAGE,
    "targets": [],
    "hotkey": "F8",
    "hotkey_mods": [],
    "update_repo": "harrykane10-tot/RESEMARA",
    "auto_tune": True,
    "verbose": False,
    "restart_game_every": 4,
    "restart_ld_every": 12,
    "success_sound": "",
    "error_sound": "",
}


class LogWriter:
    """print 결과를 창 아래 로그로 보내기"""
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(s)

    def flush(self):
        pass


# ---------- 전역 단축키 (윈도우 RegisterHotKey, 추가 설치 필요 없음) ----------
KEYS = {}
KEYS.update({f"F{i}": 0x6F + i for i in range(1, 13)})            # F1~F12
KEYS.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})   # A~Z
KEYS.update({str(i): 0x30 + i for i in range(10)})                # 0~9
KEYS.update({f"Num{i}": 0x60 + i for i in range(10)})             # 숫자패드
KEYS.update({"Insert": 0x2D, "Home": 0x24, "End": 0x23, "PageUp": 0x21,
             "PageDown": 0x22, "Pause": 0x13, "ScrollLock": 0x91, "`": 0xC0})
MODS = {"Alt": 0x1, "Ctrl": 0x2, "Shift": 0x4}
MOD_NOREPEAT = 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012


class GlobalHotkey:
    """어느 창을 보고 있어도 눌리는 단축키. 누르면 callback() 호출 (별도 스레드에서)"""
    def __init__(self, callback):
        self.callback = callback
        self.thread = None
        self.tid = None

    def set(self, key, mods):
        self.clear()
        if os.name != "nt":
            print("전역 단축키는 윈도우에서만 돼요.")
            return
        ready = threading.Event()
        result = {}

        def loop():
            import ctypes
            from ctypes import wintypes
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            self.tid = kernel32.GetCurrentThreadId()
            flags = MOD_NOREPEAT
            for m in mods:
                flags |= MODS[m]
            result["ok"] = bool(user32.RegisterHotKey(None, 1, flags, KEYS[key]))
            ready.set()
            if not result["ok"]:
                return
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.callback()
            user32.UnregisterHotKey(None, 1)

        self.thread = threading.Thread(target=loop, daemon=True)
        self.thread.start()
        ready.wait(2)
        name = "+".join([*mods, key])
        if result.get("ok"):
            print(f"스샷 단축키: {name} (어느 창에서든 눌러도 돼요)")
        else:
            print(f"{name} 는 다른 프로그램이 이미 쓰고 있어서 등록이 안 됐어요. 다른 키로 바꿔 주세요.")

    def clear(self):
        if self.thread and self.thread.is_alive() and self.tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
            self.thread.join(1)
        self.thread = self.tid = None



# ---------- 색 ----------
BG, CARD, LINE = "#14161c", "#1d2029", "#2a2e3a"
FG, SUB, ACCENT = "#e8eaf0", "#8b90a0", "#ff4d6d"
GOOD, WARN = "#4ade80", "#fbbf24"
FONT = "Malgun Gothic" if os.name == "nt" else "DejaVu Sans"
ROUND_RE = re.compile(r"\[(\d\d:\d\d)\] (★ )?(\d+)회차 \| (.+?) \| (.+?) \| x")
SEASON_ANY = "상관없음"


def secs(txt):
    m = re.match(r"(?:(\d+)분 )?(\d+)초", txt.strip())
    return int(m.group(1) or 0) * 60 + int(m.group(2)) if m else None


def to_targets(raw):
    """config 의 targets → [{"grade","season","name"}] (예전 글자 형식도 바꿔 줌)"""
    if isinstance(raw, str):
        raw = [l for l in raw.splitlines() if l.strip()]
    out = []
    for t in raw or []:
        p = core.parse_target(t)
        if not p:
            continue
        g, c, n = p
        if not g:
            g = "임팩트" if c else ""
        out.append({"grade": g, "season": c, "name": n})
    return out


def target_label(t):
    g = t.get("grade") or "아무 등급"
    if g == "임팩트":
        return f"임팩트 · {t.get('season') or '시즌 상관없음'} · {t['name']}"
    return f"{g} · {t['name']}"


class App:
    def __init__(self, root):
        self.root = root
        self.busy = False
        self.started = None
        self.rounds, self.done = 0, 0
        self.q = queue.Queue()
        self.cmds = queue.Queue()
        sys.stdout = sys.stderr = LogWriter(self.q)
        self.cfg = self.load_config()
        self.targets_list = to_targets(self.cfg["targets"])
        core.load_tuning()

        root.title(f"컴프야 리세 매크로 v{core.VERSION}")
        root.configure(bg=BG)
        root.minsize(560, 640)
        self.style()

        wrap = tk.Frame(root, bg=BG)
        wrap.pack(fill="both", expand=True, padx=16, pady=14)

        # ── 머리말
        top = tk.Frame(wrap, bg=BG)
        top.pack(fill="x")
        tk.Label(top, text="COMPYA RESEMARA", bg=BG, fg=ACCENT, font=(FONT, 9, "bold")).pack(anchor="w")
        row = tk.Frame(top, bg=BG)
        row.pack(fill="x")
        tk.Label(row, text="컴프야V26 리세 매크로", bg=BG, fg=FG, font=(FONT, 17, "bold")).pack(side="left")
        self.state_pill = tk.Label(row, text="● 대기 중", bg=CARD, fg=SUB, font=(FONT, 9, "bold"), padx=10, pady=3)
        self.state_pill.pack(side="right")

        # ── 상태 카드
        stats = tk.Frame(wrap, bg=BG)
        stats.pack(fill="x", pady=(12, 4))
        self.stat = {}
        for i, (key, title) in enumerate([("round", "회차"), ("avg", "판당 평균"), ("elapsed", "경과"), ("speed", "속도")]):
            c = tk.Frame(stats, bg=CARD, highlightbackground=LINE, highlightthickness=1)
            c.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            stats.columnconfigure(i, weight=1)
            tk.Label(c, text=title, bg=CARD, fg=SUB, font=(FONT, 8)).pack(anchor="w", padx=10, pady=(8, 0))
            v = tk.Label(c, text="-", bg=CARD, fg=FG, font=(FONT, 15, "bold"))
            v.pack(anchor="w", padx=10, pady=(0, 8))
            self.stat[key] = v
        last = tk.Frame(wrap, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        last.pack(fill="x", pady=(6, 0))
        tk.Label(last, text="마지막 카드", bg=CARD, fg=SUB, font=(FONT, 8)).pack(side="left", padx=10, pady=8)
        self.stat["last"] = tk.Label(last, text="아직 없어요", bg=CARD, fg=FG, font=(FONT, 11, "bold"))
        self.stat["last"].pack(side="left", pady=8)

        # ── 노리는 카드
        sec = self.section(wrap, "노리는 카드")
        form = tk.Frame(sec, bg=CARD)
        form.pack(fill="x", padx=12, pady=(4, 6))
        self.grade = tk.StringVar(value="임팩트")
        seg = tk.Frame(form, bg=CARD)
        seg.grid(row=0, column=0, sticky="w")
        self.grade_btn = {}
        for g in ("임팩트", "시그니처"):
            b = tk.Label(seg, text=g, font=(FONT, 10, "bold"), padx=14, pady=5, cursor="hand2")
            b.pack(side="left", padx=(0, 4))
            b.bind("<Button-1>", lambda e, g=g: self.pick_grade(g))
            self.grade_btn[g] = b
        self.season = tk.StringVar(value=core.IMPACT_SEASONS[0])
        self.season_box = ttk.Combobox(form, textvariable=self.season, width=12, state="readonly",
                                       values=core.IMPACT_SEASONS + [SEASON_ANY])
        self.season_box.grid(row=0, column=1, padx=6)
        self.name = tk.StringVar()
        ent = ttk.Entry(form, textvariable=self.name, width=12)
        ent.grid(row=0, column=2, padx=(0, 6), sticky="ew")
        ent.bind("<Return>", lambda e: self.add_target())
        self.placeholder(ent, "선수 이름")
        ttk.Button(form, text="추가", style="Accent.TButton", command=self.add_target).grid(row=0, column=3)
        form.columnconfigure(2, weight=1)
        self.pick_grade("임팩트")

        self.tlist = tk.Frame(sec, bg=CARD)
        self.tlist.pack(fill="x", padx=12, pady=(0, 10))
        self.draw_targets()

        # ── 속도
        sp = self.section(wrap, "속도")
        r = tk.Frame(sp, bg=CARD)
        r.pack(fill="x", padx=12, pady=(2, 10))
        ttk.Button(r, text="－", width=3, command=lambda: self.nudge_speed(-0.1)).pack(side="left")
        self.speed_big = tk.Label(r, text="x1.00", bg=CARD, fg=FG, font=(FONT, 14, "bold"), width=6)
        self.speed_big.pack(side="left", padx=6)
        ttk.Button(r, text="＋", width=3, command=lambda: self.nudge_speed(0.1)).pack(side="left")
        self.auto_tune = tk.BooleanVar(value=self.cfg["auto_tune"])
        ttk.Checkbutton(r, text="막히면 알아서 늦추고, 잘 되면 올리기", variable=self.auto_tune,
                        style="Card.TCheckbutton").pack(side="left", padx=14)
        ttk.Button(r, text="기본값", command=self.reset_speed).pack(side="right")

        # ── 큰 버튼 3개
        btns = tk.Frame(wrap, bg=BG)
        btns.pack(fill="x", pady=(12, 0))
        for i in range(3):
            btns.columnconfigure(i, weight=1)
        ttk.Button(btns, text="▶  리세 시작", style="Big.TButton", command=self.start).grid(row=0, column=0, sticky="ew")
        ttk.Button(btns, text="■  중지", style="Stop.TButton", command=self.stop).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(btns, text="결과 폴더 열기", style="Plain.TButton",
                   command=lambda: self.open_folder("results")).grid(row=0, column=2, sticky="ew")

        # ── 기타 (접기)
        self.more_open = False
        self.more_btn = tk.Label(wrap, text="▸ 기타 설정", bg=BG, fg=SUB, font=(FONT, 9, "bold"), cursor="hand2")
        self.more_btn.pack(anchor="w", pady=(12, 0))
        self.more_btn.bind("<Button-1>", lambda e: self.toggle_more())
        self.more = tk.Frame(wrap, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        self.build_more(self.more)
        self.more_anchor = tk.Frame(wrap, bg=BG)
        self.more_anchor.pack(fill="x")

        # ── 로그
        lf = tk.Frame(wrap, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        lf.pack(fill="both", expand=True, pady=(10, 0))
        self.log = tk.Text(lf, height=10, bg=CARD, fg="#c9ccd6", insertbackground=FG, relief="flat",
                           font=("Consolas" if os.name == "nt" else "DejaVu Sans Mono", 9), wrap="word",
                           state="disabled", padx=10, pady=8)
        self.log.tag_configure("hit", foreground=GOOD, font=(FONT, 9, "bold"))
        self.log.tag_configure("fix", foreground=WARN)
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)

        self.hotkey = GlobalHotkey(lambda: self.cmds.put("shot"))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.apply_hotkey(save=False)
        print(f"v{core.VERSION} 준비됐어요. 노리는 카드를 넣고 '리세 시작'을 눌러 주세요.")
        print("중요: 본계정(윤석민 계정)이 로그인된 LD에서는 절대 돌리지 마세요.")
        threading.Thread(target=self.check_update_quiet, daemon=True).start()
        self.poll()
        self.tick()

    # ---------- 꾸미기 ----------
    def style(self):
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=CARD, foreground=FG, fieldbackground="#262a35", bordercolor=LINE,
                    lightcolor=LINE, darkcolor=LINE, font=(FONT, 9))
        s.configure("TButton", background="#2a2f3c", foreground=FG, padding=(10, 5), borderwidth=0)
        s.map("TButton", background=[("active", "#353b4b")])
        s.configure("Accent.TButton", background=ACCENT, foreground="white")
        s.map("Accent.TButton", background=[("active", "#ff6b85")])
        s.configure("Big.TButton", background=ACCENT, foreground="white", font=(FONT, 11, "bold"), padding=(10, 11))
        s.map("Big.TButton", background=[("active", "#ff6b85")])
        s.configure("Stop.TButton", background="#3a3f4f", foreground=FG, font=(FONT, 11, "bold"), padding=(10, 11))
        s.map("Stop.TButton", background=[("active", "#4a5063")])
        s.configure("Plain.TButton", background="#262a35", foreground=FG, font=(FONT, 10), padding=(10, 11))
        s.configure("Card.TCheckbutton", background=CARD, foreground=SUB)
        s.map("Card.TCheckbutton", background=[("active", CARD)])
        s.configure("TEntry", foreground=FG, insertcolor=FG, padding=4)
        s.configure("TCombobox", foreground=FG, arrowcolor=FG, padding=3)
        s.map("TCombobox", fieldbackground=[("readonly", "#262a35"), ("disabled", "#1d2029")],
              foreground=[("disabled", "#555a68")])
        s.configure("TSpinbox", foreground=FG, arrowcolor=FG)
        self.root.option_add("*TCombobox*Listbox.background", "#262a35")
        self.root.option_add("*TCombobox*Listbox.foreground", FG)

    def section(self, parent, title):
        f = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        f.pack(fill="x", pady=(10, 0))
        tk.Label(f, text=title, bg=CARD, fg=SUB, font=(FONT, 9, "bold")).pack(anchor="w", padx=12, pady=(8, 2))
        return f

    def placeholder(self, ent, text):
        def show(_=None):
            if not self.name.get():
                ent.configure(foreground=SUB)
                self.name.set(text)
                self._ph = True

        def hide(_=None):
            if getattr(self, "_ph", False):
                self.name.set("")
                ent.configure(foreground=FG)
                self._ph = False
        self._ph = False
        ent.bind("<FocusIn>", hide)
        ent.bind("<FocusOut>", show)
        show()

    # ---------- 노리는 카드 ----------
    def pick_grade(self, g):
        self.grade.set(g)
        for k, b in self.grade_btn.items():
            on = k == g
            b.configure(bg=ACCENT if on else "#262a35", fg="white" if on else SUB)
        self.season_box.configure(state="readonly" if g == "임팩트" else "disabled")

    def add_target(self):
        n = "" if getattr(self, "_ph", False) else self.name.get().strip()
        if not n:
            print("선수 이름을 적어 주세요.")
            return
        g = self.grade.get()
        season = self.season.get() if g == "임팩트" and self.season.get() != SEASON_ANY else ""
        t = {"grade": g, "season": season, "name": n}
        if t in self.targets_list:
            print("이미 들어 있는 카드예요.")
            return
        self.targets_list.append(t)
        self.name.set("")
        self.draw_targets()
        self.save_quiet()

    def remove_target(self, i):
        del self.targets_list[i]
        self.draw_targets()
        self.save_quiet()

    def draw_targets(self):
        for w in self.tlist.winfo_children():
            w.destroy()
        if not self.targets_list:
            tk.Label(self.tlist, text="아직 노리는 카드가 없어요. 위에서 골라서 추가해 주세요.",
                     bg=CARD, fg=SUB, font=(FONT, 9)).pack(anchor="w", pady=2)
            return
        for i, t in enumerate(self.targets_list):
            row = tk.Frame(self.tlist, bg="#262a35")
            row.pack(fill="x", pady=2)
            color = "#a3e635" if t.get("grade") == "임팩트" else "#c084fc"
            tk.Label(row, text="▌", bg="#262a35", fg=color, font=(FONT, 11)).pack(side="left", padx=(4, 2))
            tk.Label(row, text=target_label(t), bg="#262a35", fg=FG, font=(FONT, 10)).pack(side="left", pady=4)
            x = tk.Label(row, text="✕", bg="#262a35", fg=SUB, cursor="hand2", font=(FONT, 10), padx=10)
            x.pack(side="right")
            x.bind("<Button-1>", lambda e, i=i: self.remove_target(i))

    # ---------- 기타 ----------
    def toggle_more(self):
        self.more_open = not self.more_open
        if self.more_open:
            self.more.pack(fill="x", pady=(6, 0), after=self.more_btn)
            self.more_btn.configure(text="▾ 기타 설정")
        else:
            self.more.pack_forget()
            self.more_btn.configure(text="▸ 기타 설정")

    def build_more(self, m):
        pad = dict(padx=6, pady=3)
        lab = lambda p, t: tk.Label(p, text=t, bg=CARD, fg=SUB, font=(FONT, 9))

        c = tk.Frame(m, bg=CARD)
        c.pack(fill="x", padx=8, pady=(8, 2))
        c.columnconfigure(1, weight=1)
        self.adb = tk.StringVar(value=self.cfg["adb"])
        self.device = tk.StringVar(value=self.cfg["device"])
        self.package = tk.StringVar(value=self.cfg["package"])
        lab(c, "adb.exe").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(c, textvariable=self.adb).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(c, text="찾기", command=self.browse_adb).grid(row=0, column=2, sticky="ew", **pad)
        lab(c, "기기").grid(row=1, column=0, sticky="w", **pad)
        self.device_box = ttk.Combobox(c, textvariable=self.device)
        self.device_box.grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(c, text="연결 확인", command=lambda: self.task(self.check_devices)).grid(row=1, column=2, sticky="ew", **pad)
        lab(c, "게임 패키지").grid(row=2, column=0, sticky="w", **pad)
        self.package_box = ttk.Combobox(c, textvariable=self.package)
        self.package_box.grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(c, text="불러오기", command=lambda: self.task(self.find_packages)).grid(row=2, column=2, sticky="ew", **pad)

        b = tk.Frame(m, bg=CARD)
        b.pack(fill="x", padx=8, pady=2)
        for i, (t, fn) in enumerate([("스샷 찍기", self.shot),
                                     ("스샷 폴더", lambda: self.open_folder("shots")),
                                     ("결과 판정 테스트", lambda: self.task(core.check_current))]):
            b.columnconfigure(i, weight=1)
            ttk.Button(b, text=t, command=fn).grid(row=0, column=i, sticky="ew", **pad)

        h = tk.Frame(m, bg=CARD)
        h.pack(fill="x", padx=8, pady=2)
        lab(h, "스샷 단축키").pack(side="left", **pad)
        self.hk_mods = {k: tk.BooleanVar(value=k in self.cfg["hotkey_mods"]) for k in ("Ctrl", "Alt", "Shift")}
        for k, v in self.hk_mods.items():
            ttk.Checkbutton(h, text=k, variable=v, style="Card.TCheckbutton").pack(side="left")
        self.hk_key = tk.StringVar(value=self.cfg["hotkey"])
        ttk.Combobox(h, textvariable=self.hk_key, values=list(KEYS), width=8, state="readonly").pack(side="left", **pad)
        ttk.Button(h, text="적용", command=self.apply_hotkey).pack(side="left", **pad)

        r = tk.Frame(m, bg=CARD)
        r.pack(fill="x", padx=8, pady=2)
        lab(r, "튕김 방지: 게임 다시 켜기").pack(side="left", **pad)
        self.rg_every = tk.StringVar(value=str(self.cfg["restart_game_every"]))
        ttk.Spinbox(r, from_=0, to=50, textvariable=self.rg_every, width=4).pack(side="left")
        lab(r, "판마다 · LD 다시 켜기").pack(side="left", **pad)
        self.rl_every = tk.StringVar(value=str(self.cfg["restart_ld_every"]))
        ttk.Spinbox(r, from_=0, to=100, textvariable=self.rl_every, width=4).pack(side="left")
        lab(r, "판마다 (0 = 안 함)").pack(side="left", **pad)

        u = tk.Frame(m, bg=CARD)
        u.pack(fill="x", padx=8, pady=2)
        u.columnconfigure(1, weight=1)
        self.repo = tk.StringVar(value=self.cfg["update_repo"])
        lab(u, "GitHub 저장소").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(u, textvariable=self.repo).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(u, text="업데이트", command=self.update_clicked).grid(row=0, column=2, **pad)

        snd = tk.Frame(m, bg=CARD)
        snd.pack(fill="x", padx=8, pady=2)
        snd.columnconfigure(1, weight=1)
        self.sound = tk.StringVar(value=self.cfg["success_sound"])
        lab(snd, "성공 노래").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(snd, textvariable=self.sound).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(snd, text="찾기", command=self.browse_sound).grid(row=0, column=2, **pad)
        ttk.Button(snd, text="미리 듣기", command=self.preview_sound).grid(row=0, column=3, **pad)
        ttk.Button(snd, text="끄기", command=core.stop_sound).grid(row=0, column=4, **pad)
        self.esound = tk.StringVar(value=self.cfg["error_sound"])
        lab(snd, "오류 소리").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(snd, textvariable=self.esound).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(snd, text="찾기", command=lambda: self.browse_sound(self.esound)).grid(row=1, column=2, **pad)
        ttk.Button(snd, text="미리 듣기",
                   command=lambda: self.preview_sound(core.play_error)).grid(row=1, column=3, **pad)
        ttk.Button(snd, text="끄기", command=core.stop_sound).grid(row=1, column=4, **pad)

        o = tk.Frame(m, bg=CARD)
        o.pack(fill="x", padx=8, pady=(2, 8))
        self.verbose = tk.BooleanVar(value=self.cfg["verbose"])
        ttk.Checkbutton(o, text="자세한 로그", variable=self.verbose, style="Card.TCheckbutton").pack(side="left", **pad)
        self.topmost = tk.BooleanVar(value=False)
        ttk.Checkbutton(o, text="창을 항상 위에", variable=self.topmost, style="Card.TCheckbutton",
                        command=lambda: self.root.attributes("-topmost", self.topmost.get())).pack(side="left", **pad)

    # ---------- 설정 ----------
    def load_config(self):
        cfg = dict(DEFAULTS)
        try:
            with open(CONFIG, encoding="utf-8") as fp:
                cfg.update(json.load(fp))
        except Exception:
            pass
        return cfg

    def apply(self):
        core.ADB = self.adb.get().strip()
        core.DEVICE = self.device.get().strip()
        core.PACKAGE = self.package.get().strip()
        core.TARGETS = [dict(t) for t in self.targets_list]
        core.AUTO_TUNE = bool(self.auto_tune.get())
        core.VERBOSE = bool(self.verbose.get())
        core.RESTART_GAME_EVERY = max(0, int(float(self.rg_every.get() or 0)))
        core.RESTART_LD_EVERY = max(0, int(float(self.rl_every.get() or 0)))
        core.SUCCESS_SOUND = self.sound.get().strip()
        core.ERROR_SOUND = self.esound.get().strip()
        with open(CONFIG, "w", encoding="utf-8") as fp:
            json.dump({
                "adb": core.ADB, "device": core.DEVICE, "package": core.PACKAGE,
                "targets": self.targets_list,
                "hotkey": self.hk_key.get(),
                "hotkey_mods": [m for m in ("Ctrl", "Alt", "Shift") if self.hk_mods[m].get()],
                "update_repo": self.repo.get().strip(),
                "auto_tune": core.AUTO_TUNE, "verbose": core.VERBOSE,
                "restart_game_every": core.RESTART_GAME_EVERY,
                "restart_ld_every": core.RESTART_LD_EVERY,
                "success_sound": core.SUCCESS_SOUND,
                "error_sound": core.ERROR_SOUND,
            }, fp, ensure_ascii=False, indent=2)

    def save_quiet(self):
        try:
            self.apply()
        except Exception:
            pass

    # ---------- 속도 ----------
    def nudge_speed(self, d):
        x = round(core.shown_speed() + d, 1)
        sp = min(core.SPEED_MAX, max(core.SPEED_MIN, core.SPEED_BASE / max(0.1, x)))
        core.SPEED, core._clean_streak = sp, 0
        core.save_tuning()

    def reset_speed(self):
        core.SPEED, core.CAMERA_WAIT, core._clean_streak = core.SPEED_BASE, 1.3, 0
        core.save_tuning()
        print("속도를 기본값 x1.0 으로 되돌렸어요.")

    # ---------- 업데이트 ----------
    def check_update_quiet(self):
        try:
            info = updater.remote_info(self.repo.get())
            if updater.is_newer(info["version"], core.VERSION):
                print(f"새 버전 {info['version']} 이 있어요! '기타 설정 > 업데이트'를 눌러 주세요.")
        except Exception:
            pass

    def update_clicked(self):
        if self.busy:
            print("리세가 도는 중에는 업데이트할 수 없어요. '중지' 후 눌러 주세요.")
            return
        if getattr(sys, "frozen", False):
            print("exe 버전은 자동 업데이트가 안 돼요. '리세매크로 실행.bat'으로 켜서 업데이트해 주세요.")
            return
        repo = self.repo.get().strip()
        if not repo:
            print("GitHub 저장소 칸에 '아이디/저장소이름'을 먼저 적어 주세요.")
            return
        self.save_quiet()

        def worker():
            self.busy = True
            try:
                info = updater.remote_info(repo)
                if not updater.is_newer(info["version"], core.VERSION):
                    print(f"이미 최신 버전이에요 (v{core.VERSION}).")
                    return
                self.root.after(0, lambda: self.confirm_update(repo, info))
            except Exception as e:
                print("업데이트 확인 실패:", e)
            finally:
                self.busy = False
        threading.Thread(target=worker, daemon=True).start()

    def confirm_update(self, repo, info):
        if not messagebox.askyesno("업데이트", f"새 버전 v{info['version']} 이 있어요 (지금 v{core.VERSION}).\n\n"
                                              f"{info.get('notes', '')}\n\n업데이트할까요?"):
            return

        def worker():
            self.busy = True
            try:
                updater.install(repo, BASE, core.VERSION, log=print)
                print("업데이트 완료! 창을 다시 켤게요.")
                self.root.after(1200, self.restart)
            except Exception as e:
                print("업데이트 실패 (지금 버전은 그대로예요):", e)
            finally:
                self.busy = False
        threading.Thread(target=worker, daemon=True).start()

    def restart(self):
        self.on_close()
        exe = sys.executable
        if exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
            exe = exe[:-10] + "pythonw.exe"
        subprocess.Popen([exe, os.path.join(BASE, "compya_gui.py")], cwd=BASE)

    def apply_hotkey(self, save=True):
        self.hotkey.set(self.hk_key.get(), [m for m in ("Ctrl", "Alt", "Shift") if self.hk_mods[m].get()])
        if save:
            self.save_quiet()

    # ---------- 동작 ----------
    def start(self):
        if not self.targets_list:
            print("노리는 카드를 하나 이상 추가해 주세요.")
            return
        self.started, self.rounds, self.done = time.time(), 0, 0
        self.task(core.run, running=True)

    def task(self, fn, running=False):
        if self.busy:
            print("다른 작업이 아직 돌고 있어요. 끝나거나 '중지'를 누른 뒤 다시 눌러 주세요.")
            return
        try:
            self.apply()
        except Exception as e:
            print("설정 오류:", e)
            return

        token = object()
        self.task_token = token

        def worker():
            self.busy = True
            self.running = running
            try:
                fn()
            except SystemExit as e:
                print(e)
            except KeyboardInterrupt:
                print("중지했어요.")
            except Exception as e:
                print("오류:", repr(e))
            finally:
                if self.task_token is token:      # 강제로 다시 시작한 뒤 예전 작업이 끝난 거면 무시
                    self.busy = self.running = False
        threading.Thread(target=worker, daemon=True).start()

    def hard_restart(self):
        """매크로가 완전히 굳어서 스스로 못 빠져나올 때: 주인님이 '중지 → 리세 시작' 하던 걸 대신"""
        print(f"[{time.strftime('%H:%M')}] 🔧 너무 오래 그대로라서 '중지 → 리세 시작'을 대신 눌렀어요.")
        core._gen += 1                 # 굳어 있던 작업은 풀리는 대로 조용히 끝남
        core._fix_carry = getattr(self, "fixes_seen", 0) + 1
        core.kill_shell()
        core.mark_progress()
        self.busy = self.running = False
        self.task(core.run, running=True)

    def shot(self):
        self.save_quiet()
        threading.Thread(target=core.take_shot, daemon=True).start()

    def check_devices(self):
        if not os.path.isfile(core.ADB):
            print(f"adb.exe 를 못 찾았어요: {core.ADB}\n'찾기'로 LD플레이어 폴더의 adb.exe 를 골라 주세요.")
            return
        devs = core.list_devices()
        self.root.after(0, lambda: self.device_box.configure(values=devs))
        if not devs:
            print("연결된 기기가 없어요. LD플레이어를 켜고 설정 > 기타 설정 > ADB 디버깅을 '로컬 연결 열기'로 해 주세요.")
            return
        if core.DEVICE not in devs:
            self.root.after(0, lambda: self.device.set(devs[0]))
            core.DEVICE = devs[0]
        print("연결된 기기:", ", ".join(devs), f"→ {core.DEVICE} 사용")
        self.find_packages()

    def find_packages(self):
        pk = core.list_packages()
        self.root.after(0, lambda: self.package_box.configure(values=pk))
        if not pk:
            print("컴투스 게임을 못 찾았어요. 컴프야가 설치된 LD플레이어인지 확인해 주세요.")
            return
        if core.PACKAGE not in pk:
            self.root.after(0, lambda: self.package.set(pk[0]))
        print("컴투스 게임:", ", ".join(pk))

    def browse_sound(self, var=None):
        var = var or self.sound
        p = filedialog.askopenfilename(title="틀 노래 파일 고르기",
                                       filetypes=[("노래 파일", "*.mp3 *.wav *.m4a *.wma"), ("모든 파일", "*.*")])
        if p:
            var.set(os.path.normpath(p))
            self.save_quiet()
            print("소리 파일로 정했어요:", os.path.basename(p))

    def preview_sound(self, fn=None):
        self.save_quiet()
        threading.Thread(target=fn or core.play_success, daemon=True).start()

    def stop(self):
        core.stop_sound()
        core.STOP.set()
        print("중지 요청했어요. 지금 하던 동작이 끝나면 멈춰요.")

    def browse_adb(self):
        p = filedialog.askopenfilename(title="adb.exe 선택", filetypes=[("adb", "adb.exe"), ("모든 파일", "*.*")])
        if p:
            self.adb.set(os.path.normpath(p))

    def open_folder(self, d):
        os.makedirs(d, exist_ok=True)
        path = os.path.abspath(d)
        if os.name == "nt":
            os.startfile(path)
        else:
            subprocess.Popen(["xdg-open", path])

    # ---------- 화면 갱신 ----------
    def read_line(self, line):
        m = ROUND_RE.search(line)
        if not m:
            return None
        self.rounds = int(m.group(3))
        self.stat["round"].configure(text=f"{self.rounds}회")
        self.stat["last"].configure(text=m.group(4), fg=GOOD if m.group(2) else FG)
        # 판당 평균 = 이번에 시작한 뒤 실제로 흐른 시간 ÷ 끝낸 판 수 (수습·재시작 시간까지 다 포함한 진짜 속도)
        self.done += 1
        if self.started and self.done:
            self.stat["avg"].configure(text=core.fmt_time((time.time() - self.started) / self.done))
        return "hit" if m.group(2) else None

    def tick(self):
        if (getattr(self, "running", False) and not core.STOP.is_set()
                and core.idle_seconds() > core.STALL_LIMIT + 180):
            self.hard_restart()
        if getattr(self, "running", False) and self.started:
            self.stat["elapsed"].configure(text=time.strftime("%H:%M:%S", time.gmtime(time.time() - self.started)))
            self.state_pill.configure(text="● 리세 중", fg=GOOD)
        else:
            self.state_pill.configure(text="● 대기 중", fg=SUB)
        x = f"x{core.shown_speed():.2f}"
        self.stat["speed"].configure(text=x)
        self.speed_big.configure(text=x)
        self.root.after(500, self.tick)

    def poll(self):
        while not self.cmds.empty():
            if self.cmds.get_nowait() == "shot":
                self.shot()
        chunks = []
        while not self.q.empty():
            chunks.append(self.q.get_nowait())
        if chunks:
            self.log.configure(state="normal")
            for line in "".join(chunks).splitlines(keepends=True):
                m = re.search(r"\((\d+)/\d+\)", line) if "🔧" in line else None
                if m:
                    self.fixes_seen = int(m.group(1))
                if ROUND_RE.search(line):
                    self.fixes_seen = 0
                tag = self.read_line(line) or ("fix" if "🔧" in line or "⚠" in line else None)
                self.log.insert("end", line, tag or ())
            if int(self.log.index("end-1c").split(".")[0]) > 3000:   # 밤새 돌아도 창이 무거워지지 않게
                self.log.delete("1.0", "1000.0")
            self.log.see("end")
            self.log.configure(state="disabled")
        self.root.after(100, self.poll)

    def on_close(self):
        core.stop_sound()
        core.STOP.set()
        self.hotkey.clear()
        self.save_quiet()
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        App(root)
    except Exception as e:
        messagebox.showerror("실행 오류", repr(e))
        raise
    root.mainloop()


if __name__ == "__main__":
    main()
