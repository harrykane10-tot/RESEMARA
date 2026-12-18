"""
컴프야V26 리세 매크로 - 클릭용 창 (compya_reroll.py 와 같은 폴더에 두기)
"""

import json
import os
import queue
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
    "targets": "\n".join(core.TARGETS),
    "hotkey": "F8",
    "hotkey_mods": [],
    "update_repo": "harrykane10-tot/RESEMARA",
    "auto_tune": True,
    "verbose": False,
    "restart_game_every": 4,
    "restart_ld_every": 12,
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


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.cmds = queue.Queue()   # 단축키 스레드 → 창으로 보내는 명령
        sys.stdout = sys.stderr = LogWriter(self.q)
        self.busy = False

        root.title(f"컴프야 리세 매크로 v{core.VERSION}")
        root.geometry("540x780")
        cfg = self.load_config()

        pad = {"padx": 6, "pady": 3}
        f = ttk.LabelFrame(root, text="연결 설정")
        f.pack(fill="x", **pad)
        f.columnconfigure(1, weight=1)

        self.adb = tk.StringVar(value=cfg["adb"])
        self.device = tk.StringVar(value=cfg["device"])
        self.package = tk.StringVar(value=cfg["package"])

        ttk.Label(f, text="adb.exe").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.adb).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(f, text="찾기", command=self.browse_adb).grid(row=0, column=2, **pad)

        ttk.Label(f, text="기기").grid(row=1, column=0, sticky="w", **pad)
        self.device_box = ttk.Combobox(f, textvariable=self.device)
        self.device_box.grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(f, text="연결 확인", command=lambda: self.task(self.check_devices)).grid(row=1, column=2, **pad)

        ttk.Label(f, text="게임 패키지").grid(row=2, column=0, sticky="w", **pad)
        self.package_box = ttk.Combobox(f, textvariable=self.package)
        self.package_box.grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(f, text="불러오기", command=lambda: self.task(self.find_packages)).grid(row=2, column=2, **pad)

        t = ttk.LabelFrame(root, text="노리는 카드 (한 줄에 '클래스 이름' 또는 '이름'. 예: 베테랑 김승회)")
        t.pack(fill="x", **pad)
        self.targets = tk.Text(t, height=4)
        self.targets.insert("1.0", cfg["targets"])
        self.targets.pack(fill="x", **pad)

        b = ttk.Frame(root)
        b.pack(fill="x", **pad)
        for i in range(3):
            b.columnconfigure(i, weight=1)
        ttk.Button(b, text="스샷 찍기", command=self.shot).grid(row=0, column=0, sticky="ew", **pad)
        ttk.Button(b, text="스샷 폴더 열기", command=lambda: self.open_folder("shots")).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(b, text="결과 폴더 열기", command=lambda: self.open_folder("results")).grid(row=0, column=2, sticky="ew", **pad)
        ttk.Button(b, text="결과 판정 테스트", command=lambda: self.task(core.check_current)).grid(row=1, column=0, sticky="ew", **pad)
        ttk.Button(b, text="리세 시작", command=lambda: self.task(core.run)).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(b, text="중지", command=self.stop).grid(row=1, column=2, sticky="ew", **pad)

        h = ttk.LabelFrame(root, text="스샷 단축키 (게임 보면서 눌러도 돼요)")
        h.pack(fill="x", **pad)
        self.hk_mods = {m: tk.BooleanVar(value=m in cfg["hotkey_mods"]) for m in MODS}
        for m in ("Ctrl", "Alt", "Shift"):
            ttk.Checkbutton(h, text=m, variable=self.hk_mods[m]).pack(side="left", **pad)
        self.hk_key = tk.StringVar(value=cfg["hotkey"] if cfg["hotkey"] in KEYS else "F8")
        ttk.Combobox(h, textvariable=self.hk_key, values=list(KEYS), width=10,
                     state="readonly").pack(side="left", **pad)
        ttk.Button(h, text="적용", command=self.apply_hotkey).pack(side="left", **pad)
        self.hotkey = GlobalHotkey(lambda: self.cmds.put("shot"))

        u = ttk.LabelFrame(root, text=f"속도 / 업데이트 (지금 버전 {core.VERSION})")
        u.pack(fill="x", **pad)
        u.columnconfigure(1, weight=1)
        self.auto_tune = tk.BooleanVar(value=bool(cfg.get("auto_tune", True)))
        sp = ttk.Frame(u)
        sp.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(sp, text="자동 속도 조절", variable=self.auto_tune).pack(side="left", **pad)
        self.speed_label = ttk.Label(sp, text="", foreground="#0a6")
        self.speed_label.pack(side="left", **pad)
        core.load_tuning()                      # 저장된 속도를 창에 바로 보여 주려고
        ttk.Button(u, text="속도 초기화", command=self.reset_speed).grid(row=0, column=2, **pad)
        st = ttk.Frame(u)
        st.grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Label(st, text="속도 직접 정하기  x").pack(side="left", padx=(6, 0), pady=3)
        self.start_speed = tk.StringVar(value=f"{1 / core.SPEED:.1f}")
        ttk.Spinbox(st, from_=0.7, to=5.0, increment=0.1, width=5, format="%.1f",
                    textvariable=self.start_speed).pack(side="left", pady=3)
        ttk.Button(st, text="이 속도로 맞추기", command=self.set_speed).pack(side="left", **pad)
        ttk.Label(st, text="(그다음은 자동 조절이 알아서)", foreground="#666").pack(side="left")
        rs = ttk.Frame(u)
        rs.grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(rs, text="튕김 방지: 게임").pack(side="left", padx=(6, 0), pady=3)
        self.rg_every = tk.StringVar(value=str(cfg.get("restart_game_every", 4)))
        ttk.Spinbox(rs, from_=0, to=50, width=4, textvariable=self.rg_every).pack(side="left")
        ttk.Label(rs, text="판마다, LD").pack(side="left", padx=4)
        self.rl_every = tk.StringVar(value=str(cfg.get("restart_ld_every", 12)))
        ttk.Spinbox(rs, from_=0, to=100, width=4, textvariable=self.rl_every).pack(side="left")
        ttk.Label(rs, text="판마다 다시 켜기 (0 = 안 함)").pack(side="left", padx=4)
        self.verbose = tk.BooleanVar(value=bool(cfg.get("verbose", False)))
        ttk.Checkbutton(u, text="자세한 로그 (단계마다 표시, 문제 생겼을 때만 켜기)",
                        variable=self.verbose).grid(row=2, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(u, text="GitHub 저장소").grid(row=1, column=0, sticky="w", **pad)
        self.repo = tk.StringVar(value=cfg.get("update_repo") or DEFAULTS["update_repo"])
        ttk.Entry(u, textvariable=self.repo).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(u, text="업데이트", command=self.update_clicked).grid(row=1, column=2, **pad)

        self.topmost = tk.BooleanVar(value=True)
        ttk.Checkbutton(root, text="창을 항상 위에", variable=self.topmost,
                        command=lambda: root.attributes("-topmost", self.topmost.get())).pack(anchor="w", padx=8)
        root.attributes("-topmost", True)

        self.log = tk.Text(root, height=14, state="disabled", bg="#111", fg="#ddd")
        self.log.pack(fill="both", expand=True, **pad)

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        for d in ("shots", "results"):
            os.makedirs(d, exist_ok=True)
        self.poll()
        print(f"준비 완료 (v{core.VERSION}). 먼저 '연결 확인'을 눌러 주세요.")
        self.apply_hotkey(save=False)
        if self.repo.get().strip():
            threading.Thread(target=self.check_update_quiet, daemon=True).start()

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
        """창에 입력된 값을 매크로에 적용하고 저장"""
        targets = [line.strip() for line in self.targets.get("1.0", "end").splitlines() if line.strip()]

        core.ADB = self.adb.get().strip()
        core.DEVICE = self.device.get().strip()
        core.PACKAGE = self.package.get().strip()
        core.TARGETS = targets
        core.AUTO_TUNE = bool(self.auto_tune.get())
        core.VERBOSE = bool(self.verbose.get())
        core.RESTART_GAME_EVERY = max(0, int(float(self.rg_every.get() or 0)))
        core.RESTART_LD_EVERY = max(0, int(float(self.rl_every.get() or 0)))

        with open(CONFIG, "w", encoding="utf-8") as fp:
            json.dump({
                "adb": core.ADB, "device": core.DEVICE, "package": core.PACKAGE,
                "targets": self.targets.get("1.0", "end").strip(),
                "hotkey": self.hk_key.get(),
                "hotkey_mods": [m for m in ("Ctrl", "Alt", "Shift") if self.hk_mods[m].get()],
                "update_repo": self.repo.get().strip(),
                "auto_tune": core.AUTO_TUNE,
                "verbose": core.VERBOSE,
                "restart_game_every": core.RESTART_GAME_EVERY,
                "restart_ld_every": core.RESTART_LD_EVERY,
            }, fp, ensure_ascii=False, indent=2)

    # ---------- 속도 ----------
    def reset_speed(self):
        if self.busy:
            print("리세가 도는 중에는 초기화할 수 없어요. '중지' 후 눌러 주세요.")
            return
        try:
            os.remove(os.path.join(BASE, core.TUNING_FILE))
        except FileNotFoundError:
            pass
        core.SPEED, core.CAMERA_WAIT, core._clean_streak = 1.0, 1.3, 0
        print("속도를 처음 값으로 되돌렸어요:", core.tuning_text())

    def set_speed(self):
        try:
            x = float(self.start_speed.get())
        except ValueError:
            print("속도는 1.3 처럼 숫자로 적어 주세요.")
            return
        x = min(5.0, max(0.7, x))
        core.SPEED = min(core.SPEED_MAX, max(core.SPEED_MIN, 1 / x))
        core._clean_streak = 0
        core.save_tuning()
        self.start_speed.set(f"{x:.1f}")
        print(f"속도를 x{x:.1f}로 맞췄어요. 여기서부터 자동 조절이 알아서 올리고 내려요.")

    # ---------- 업데이트 ----------
    def check_update_quiet(self):
        try:
            info = updater.remote_info(self.repo.get())
            if updater.is_newer(info["version"], core.VERSION):
                print(f"새 버전 {info['version']} 이 있어요! '업데이트' 버튼을 눌러 주세요.")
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
        try:
            self.apply()
        except Exception as e:
            print("설정 오류:", e)
            return

        def worker():
            self.busy = True
            try:
                info = updater.remote_info(repo)
                new = info["version"]
                if not updater.is_newer(new, core.VERSION):
                    print(f"이미 최신 버전이에요 (v{core.VERSION}).")
                    return
                self.root.after(0, lambda: self.confirm_update(repo, info))
            except Exception as e:
                print("업데이트 확인 실패:", e)
            finally:
                self.busy = False
        threading.Thread(target=worker, daemon=True).start()

    def confirm_update(self, repo, info):
        notes = info.get("notes", "")
        if not messagebox.askyesno("업데이트",
                                   f"새 버전 v{info['version']} 이 있어요 (지금 v{core.VERSION}).\n\n{notes}\n\n업데이트할까요?"):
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
        mods = [m for m in ("Ctrl", "Alt", "Shift") if self.hk_mods[m].get()]
        self.hotkey.set(self.hk_key.get(), mods)
        if save:
            try:
                self.apply()
            except Exception as e:
                print("설정 오류:", e)

    # ---------- 동작 ----------
    def task(self, fn):
        if self.busy:
            print("다른 작업이 아직 돌고 있어요. 끝나거나 '중지'를 누른 뒤 다시 눌러 주세요.")
            return
        try:
            self.apply()
        except Exception as e:
            print("설정 오류:", e)
            return

        def worker():
            self.busy = True
            try:
                fn()
            except SystemExit as e:
                print(e)
            except Exception as e:
                print("오류:", repr(e))
            finally:
                self.busy = False
        threading.Thread(target=worker, daemon=True).start()

    def shot(self):
        # 스샷은 리세 도는 중에도 찍을 수 있게 따로
        try:
            self.apply()
        except Exception as e:
            print("설정 오류:", e)
            return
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
        if len(pk) > 1:
            print("여러 개가 나오면 '게임 패키지' 칸에서 컴프야를 골라 주세요.")

    def stop(self):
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

    # ---------- 로그 ----------
    def speed_text(self):
        # 대기 배율이 0.8이면 기다리는 시간이 80% → 체감 속도는 1/0.8 = 1.25배
        return f"현재 속도 x{1 / core.SPEED:.2f} (카메라 대기 {core.CAMERA_WAIT:.1f}초)"

    def poll(self):
        if hasattr(self, "speed_label"):
            t = self.speed_text()
            if self.speed_label.cget("text") != t:
                self.speed_label.configure(text=t)
        while not self.cmds.empty():
            if self.cmds.get_nowait() == "shot":
                self.shot()
        chunks = []
        while not self.q.empty():
            chunks.append(self.q.get_nowait())
        if chunks:
            self.log.configure(state="normal")
            self.log.insert("end", "".join(chunks))
            self.log.see("end")
            self.log.configure(state="disabled")
        self.root.after(100, self.poll)

    def on_close(self):
        core.STOP.set()
        self.hotkey.clear()
        try:
            self.apply()
        except Exception:
            pass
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
