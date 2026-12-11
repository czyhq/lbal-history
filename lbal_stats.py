#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
幸运房东 · 胜率面板（外挂版）

只读游戏日志，不修改游戏任何文件。数据来源：
    <用户数据目录>/run_logs/*.log
      - 文件名 = 开局时间戳
      - 首行   --- STARTING RUN #<编号> ---
      - 结尾   VICTORY / GAME OVER
    没有结局的日志 = 中途退出，默认按失败计（与游戏内统计口径一致）。

用法：
    python lbal_stats.py                 # 打开置顶小面板
    python lbal_stats.py --dump          # 命令行打印统计（自检）
    python lbal_stats.py --dir "路径"    # 指定 Godot 用户数据目录
"""

import os
import re
import sys
import json
import time
import glob
import tkinter as tk
from tkinter import font as tkfont

import snapshot
import icons
from collections import Counter

APP_DIR_NAME = "Luck be a Landlord"
WINDOWS = (10, 20, 50, 100, 300, 500)


# 每次交租的金额（第 1 次 25，第 2 次 50 …）
RENT_SCHEDULE = (25, 50, 100, 150, 225, 300, 375, 450, 600, 650, 700, 777, 1000, 1500)
POLL_MS = 2000
LIVE_GRACE = 600  # 最后一局 10 分钟内还在更新 → 视为进行中

# 高分屏下让字体清晰（不设置的话整窗会被系统位图放大，发虚）
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass


def default_dir():
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        p = os.path.join(appdata, "Godot", "app_userdata", APP_DIR_NAME)
        if os.path.isdir(p):
            return p
    return ""


_RE_WIN = re.compile(rb"(?m)\] VICTORY\r?$")
_RE_LOSS = re.compile(rb"(?m)\] (?:GAME OVER|DEFEAT)\r?$")


def parse_log(path):
    """返回 (局号, 开局时间戳, 胜利次数, 失败次数)。

    注意：一局里可能出现两次 VICTORY（打完房东后继续无尽/挑战又赢一次），
    游戏内「胜场」按次数累加，这里同样按次数统计，才能和游戏内数字对齐。
    """
    fn = os.path.basename(path)
    ts = int(fn[:-4]) if fn[:-4].isdigit() else 0
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    m = re.search(rb"STARTING RUN #(\d+)", data[:2000])
    run_no = int(m.group(1)) if m else None

    return run_no, ts, len(_RE_WIN.findall(data)), len(_RE_LOSS.findall(data))


_PARSE_CACHE = {}
_CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache.json")
_CACHE_DIRTY = False


def load_disk_cache():
    """把上次启动的解析结果读回内存，避免每次重扫全部日志。"""
    try:
        with open(_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    for name, row in (data.get("files") or {}).items():
        try:
            mtime_ns, size, run_no, wins, losses = row
        except (TypeError, ValueError):
            continue
        ts = int(name[:-4]) if name[:-4].isdigit() else 0
        _PARSE_CACHE[name] = ((mtime_ns, size), (run_no, ts, wins, losses))


def save_disk_cache():
    global _CACHE_DIRTY
    if not _CACHE_DIRTY:
        return
    files = {}
    for name, (key, parsed) in _PARSE_CACHE.items():
        if not parsed:
            continue
        run_no, ts, wins, losses = parsed
        files[name] = [key[0], key[1], run_no, wins, losses]
    tmp = _CACHE_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "files": files}, f, ensure_ascii=False)
        os.replace(tmp, _CACHE_PATH)
        _CACHE_DIRTY = False
    except OSError:
        pass


def collect(user_dir):
    global _CACHE_DIRTY
    log_dir = os.path.join(user_dir, "run_logs")
    runs = []
    if os.path.isdir(log_dir):
        for p in glob.glob(os.path.join(log_dir, "*.log")):
            try:
                st = os.stat(p)
            except OSError:
                continue
            key = (st.st_mtime_ns, st.st_size)
            name = os.path.basename(p)
            ent = _PARSE_CACHE.get(name)
            if ent and ent[0] == key:
                r = ent[1]
            else:
                r = parse_log(p)
                _PARSE_CACHE[name] = (key, r)
                _CACHE_DIRTY = True
            if not r:
                continue
            run_no, ts, wins, losses = r
            if run_no is None:
                # 2022 年老版本日志无局号，游戏自身统计也不含，跳过保持口径一致
                continue
            runs.append({"run": run_no, "ts": ts, "wins": wins, "losses": losses,
                         "file": p, "mtime": st.st_mtime})
    runs.sort(key=lambda x: (x["run"], x["ts"]))
    return runs


def read_save_totals(user_dir):
    """直接从游戏存档读「场数 / 胜场」，保证和游戏内数字完全一致。"""
    p = os.path.join(user_dir, "LBAL-Stats.save")
    try:
        with open(p, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        return None

    def total(key):
        v = j.get(key) or []
        return sum(x for x in v if isinstance(x, (int, float)))

    played, won = total("total_games_played"), total("total_games_won")
    if not played:
        return None
    return int(played), int(won)


def compute(runs, live_grace=LIVE_GRACE):
    seq = []          # 每局一个 0/1，用于连胜与窗口
    win_events = 0    # 胜利次数（一局可能两次，与游戏内「胜场」对齐）
    in_progress = False
    now = time.time()
    last = len(runs) - 1
    for i, r in enumerate(runs):
        w, l = r["wins"], r["losses"]
        win_events += w
        if w == 0 and l == 0:
            if i == last and now - r.get("mtime", 0) < live_grace:
                in_progress = True
                continue
            seq.append(0)
        else:
            seq.append(1 if w > 0 else 0)

    total = len(seq)
    wins = win_events
    cur_win = cur_loss = best = 0
    for v in seq:
        if v:
            cur_win += 1
            cur_loss = 0
            best = max(best, cur_win)
        else:
            cur_loss += 1
            cur_win = 0

    rates = {}
    for n in WINDOWS:
        rates[n] = (sum(seq[-n:]) / n) if total >= n else None

    return {
        "total": total, "wins": wins, "losses": total - wins,
        "win_rate": (wins / total) if total else None,
        "cur_win": cur_win, "cur_loss": cur_loss, "best": best,
        "rates": rates, "in_progress": in_progress,
    }


def fmt_pct(v):
    return "-" if v is None else f"{round(v * 100)}%"


def dump(user_dir):
    load_disk_cache()
    runs = collect(user_dir)
    save_disk_cache()
    s = compute(runs)
    totals = read_save_totals(user_dir) if user_dir else None
    if totals and totals[0] > 0:
        s["total"], s["wins"] = totals
        s["win_rate"] = totals[1] / totals[0]
    print(f"数据目录: {user_dir or '(未找到)'}")
    print(f"日志数  : {len(runs)}   口径: 全部（中途退出算负）")
    print(f"场数    : {s['total']}   (来自游戏存档)")
    print(f"胜场    : {s['wins']}   ({fmt_pct(s['win_rate'])})")
    print(f"当前连胜: {s['cur_win']}    当前连败: {s['cur_loss']}    最高连胜: {s['best']}")
    for n in WINDOWS:
        print(f"最近{n:>3}场: {fmt_pct(s['rates'][n])}")
    print(f"进行中  : {'是' if s['in_progress'] else '否'}")


class Panel:
    BG = "#191a1f"
    FG = "#ececf0"
    DIM = "#8f9098"
    GOOD = "#7fd37f"
    WARN = "#ffd166"
    BAD = "#e06c6c"
    ACCENT = "#ffd166"

    def __init__(self, user_dir):
        self.user_dir = user_dir
        self.runs = []
        self.sig = None
        self._live = None
        self._imgs = []
        self._icons = icons.IconStore()
        self._zoom = 1.0
        self._cur_ts = None
        self._cur_live = None
        self._recover_orphans()

        self.root = tk.Tk()
        self.root.title("幸运房东历史记录")
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            png = os.path.join(here, "app.png")
            if os.path.exists(png):
                self._icon_img = tk.PhotoImage(file=png)
                self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass

        self.root.overrideredirect(False)
        self.root.attributes("-topmost", False)
        self.root.attributes("-alpha", 1.0)
        self.root.configure(bg=self.BG)

        fam = "Microsoft YaHei UI"
        self.f_title = tkfont.Font(family=fam, size=10, weight="bold")
        self.f_main = tkfont.Font(family=fam, size=10, weight="bold")
        self.f_sub = tkfont.Font(family=fam, size=9)
        self.f_small = tkfont.Font(family=fam, size=8)
        self.d_title = self.f_title
        self.d_sub = self.f_sub
        self.d_small = self.f_small

        self._view = "stats"
        self._run_mode = "normal"
        self._endless_rec = None
        self._build()
        self.root.update_idletasks()
        self._strip_frame()
        self._ensure_taskbar()
        self.lbl_status.config(text="读取中…", fg=self.ACCENT)
        load_disk_cache()
        self._start_scan()
        self.root.after(POLL_MS, self._tick)

    def _strip_frame(self):
        """去掉标题栏与边框，但保持普通顶层窗口（任务栏/Alt+Tab 才会认）。"""
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

            GWL_STYLE = -16
            WS_CAPTION = 0x00C00000
            WS_THICKFRAME = 0x00040000
            WS_SYSMENU = 0x00080000
            WS_MINIMIZEBOX = 0x00020000
            WS_MAXIMIZEBOX = 0x00010000

            user32.GetWindowLongW.restype = ctypes.c_long
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetWindowLongW.restype = ctypes.c_long
            user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

            style = user32.GetWindowLongW(hwnd, GWL_STYLE)
            style &= ~(WS_CAPTION | WS_THICKFRAME)
            style |= WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
            user32.SetWindowLongW(hwnd, GWL_STYLE, style)

            SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x20
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
        except Exception:
            pass

    def _ensure_taskbar(self):
        """无边框窗口默认不进任务栏；加 WS_EX_APPWINDOW 让它显示。"""
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

            GWL_EXSTYLE = -20
            WS_EX_APPWINDOW = 0x00040000
            WS_EX_TOOLWINDOW = 0x00000080

            user32.GetWindowLongW.restype = ctypes.c_long
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetWindowLongW.restype = ctypes.c_long
            user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ex = (ex | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)

            # 让任务栏立刻感知样式变化
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED = 0x1, 0x2, 0x4, 0x20
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED)
            self._taskbar_hwnd = hwnd
        except Exception:
            self._taskbar_hwnd = None

    def _start_scan(self):
        """主线程里分批扫描，避免线程安全问题，也不卡界面。"""
        log_dir = os.path.join(self.user_dir or default_dir(), "run_logs")
        self._scan_files = glob.glob(os.path.join(log_dir, "*.log")) if os.path.isdir(log_dir) else []
        self._scan_i = 0
        self._scanning = True
        self.root.after(20, self._scan_step)

    def _scan_step(self):
        chunk = self._scan_files[self._scan_i:self._scan_i + 120]
        for p in chunk:
            try:
                st = os.stat(p)
            except OSError:
                continue
            key = (st.st_mtime_ns, st.st_size)
            name = os.path.basename(p)
            ent = _PARSE_CACHE.get(name)
            if not ent or ent[0] != key:
                _PARSE_CACHE[name] = (key, parse_log(p))
        self._scan_i += len(chunk)
        if self._scan_i < len(self._scan_files):
            self.lbl_status.config(text="读取中… %d/%d" % (self._scan_i, len(self._scan_files)),
                                   fg=self.ACCENT)
            self.root.after(20, self._scan_step)
        else:
            self._scanning = False
            self.refresh(force=True)
            save_disk_cache()

    # ---------------- UI ----------------
    def _build(self):
        outer = tk.Frame(self.root, bg=self.BG, highlightthickness=1,
                         highlightbackground="#3a3b44")
        outer.pack(fill="both", expand=True)

        head = tk.Frame(outer, bg=self.BG)
        head.pack(fill="x", padx=10, pady=(7, 0))
        title = tk.Label(head, text="幸运房东历史记录", font=self.f_title,
                         bg=self.BG, fg=self.ACCENT)
        title.pack(side="left")
        close = tk.Label(head, text="✕", font=self.f_sub, bg=self.BG,
                         fg=self.DIM, cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", self._close_app)

        mini = tk.Label(head, text="─", font=self.f_sub, bg=self.BG,
                        fg=self.DIM, cursor="hand2")
        mini.pack(side="right", padx=(0, 8))
        mini.bind("<Button-1>", self._minimize_app)

        tabs = tk.Frame(outer, bg=self.BG)
        tabs.pack(fill="x", padx=10, pady=(3, 0))
        self.tab_stats = tk.Label(tabs, text="胜率", font=self.f_sub, bg=self.BG,
                                  fg=self.ACCENT, cursor="hand2")
        self.tab_stats.pack(side="left")
        self.tab_hist = tk.Label(tabs, text="历史记录", font=self.f_sub, bg=self.BG,
                                 fg=self.DIM, cursor="hand2")
        self.tab_hist.pack(side="left", padx=(14, 0))
        self.tab_stats.bind("<Button-1>", lambda e: self._switch_view("stats"))
        self.tab_hist.bind("<Button-1>", lambda e: self._switch_view("history"))

        tk.Frame(outer, bg="#3a3b44", height=1).pack(fill="x", padx=10, pady=(3, 0))

        self.stats_frame = tk.Frame(outer, bg=self.BG)
        self.hist_frame = tk.Frame(outer, bg=self.BG)
        self.stats_frame.pack(fill="both", expand=True)

        # ---- 胜率页 ----
        foot = tk.Frame(self.stats_frame, bg=self.BG)
        foot.pack(side="bottom", fill="x", padx=16, pady=(1, 8))
        self.lbl_status = tk.Label(foot, text="", font=self.f_small, bg=self.BG,
                                   fg=self.DIM, anchor="w")
        self.lbl_status.pack(side="left")

        top = tk.Frame(self.stats_frame, bg=self.BG)
        top.pack(fill="x", padx=16, pady=(14, 2))
        for i in range(3):
            top.grid_columnconfigure(i, weight=1, uniform="kpi")

        def kpi(col, caption):
            box = tk.Frame(top, bg=self.BG)
            box.grid(row=0, column=col, sticky="w")
            tk.Label(box, text=caption, font=self.f_small, bg=self.BG,
                     fg=self.DIM, anchor="w").pack(anchor="w")
            v = tk.Label(box, text="-", font=(self.f_main.actual("family"), 22, "bold"),
                         bg=self.BG, fg=self.FG, anchor="w")
            v.pack(anchor="w")
            return v

        self.lbl_total = kpi(0, "场数")
        self.lbl_wins = kpi(1, "胜场")
        self.lbl_rate = kpi(2, "胜率")

        fam11 = (self.f_sub.actual("family"), 11)
        srow = tk.Frame(self.stats_frame, bg=self.BG)
        srow.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(srow, text="当前连胜:", font=fam11, bg=self.BG,
                 fg=self.ACCENT).pack(side="left")
        self.lbl_cur_val = tk.Label(srow, text="-", font=fam11, bg=self.BG, fg=self.FG)
        self.lbl_cur_val.pack(side="left", padx=(2, 18))
        tk.Label(srow, text="最高连胜:", font=fam11, bg=self.BG,
                 fg=self.ACCENT).pack(side="left")
        self.lbl_best_val = tk.Label(srow, text="-", font=fam11, bg=self.BG, fg=self.GOOD)
        self.lbl_best_val.pack(side="left", padx=(2, 0))

        tk.Frame(self.stats_frame, bg="#3a3b44", height=1).pack(fill="x", padx=16)

        body = tk.Frame(self.stats_frame, bg=self.BG)
        body.pack(fill="both", expand=True, padx=16, pady=(10, 4))
        body.grid_columnconfigure(0, weight=1)
        self.rate_labels = {}
        for i, n in enumerate(WINDOWS):
            tk.Label(body, text="最近 %d 场" % n, font=self.f_sub, bg=self.BG,
                     fg=self.DIM, anchor="w").grid(row=i, column=0, sticky="w", pady=3)
            v = tk.Label(body, text="-", font=self.f_sub, bg=self.BG,
                         fg=self.FG, anchor="e")
            v.grid(row=i, column=1, sticky="e")
            self.rate_labels[n] = v

        # ---- 历史页（懒加载）----
        self.hist_list = None
        self.hist_detail = None

        m = tk.Menu(self.root, tearoff=0)
        self.topmost_var = tk.BooleanVar(value=False)
        m.add_checkbutton(label="始终置顶", variable=self.topmost_var,
                          command=self._toggle_topmost)
        m.add_separator()
        self.alpha_var = tk.BooleanVar(value=False)
        m.add_checkbutton(label="半透明", variable=self.alpha_var,
                          command=self._toggle_alpha)
        m.add_command(label="刷新", command=lambda: self.refresh(force=True))
        m.add_separator()
        m.add_command(label="关闭", command=self.root.destroy)
        self.menu = m
        self.root.bind("<Button-3>", self._popup)

        self._drag = None
        head.bind("<Button-1>", self._drag_start)
        title.bind("<Button-1>", self._drag_start)
        self.root.bind("<B1-Motion>", self._drag_move)
        self.root.bind("<ButtonRelease-1>", self._drag_end)

    # ---------------- 页签 ----------------
    def _switch_view(self, view):
        if view == self._view:
            return
        self._view = view
        if view == "stats":
            self.hist_frame.pack_forget()
            self.stats_frame.pack(fill="both", expand=True)
            self.tab_stats.config(fg=self.ACCENT)
            self.tab_hist.config(fg=self.DIM)
        else:
            self.stats_frame.pack_forget()
            self.hist_frame.pack(fill="both", expand=True)
            self.tab_stats.config(fg=self.DIM)
            self.tab_hist.config(fg=self.ACCENT)
            self._render_history()
        self.root.geometry("630x480")

    def _ensure_history_ui(self):
        if self.hist_list is not None:
            return
        left = tk.Frame(self.hist_frame, bg=self.BG)
        left.pack(side="left", fill="y", padx=(10, 10), pady=8)

        self.list_canvas = tk.Canvas(left, bg=self.BG, highlightthickness=0,
                                     bd=0, width=120)
        self.list_canvas.pack(side="left", fill="y", expand=False)
        self.hist_list = tk.Frame(self.list_canvas, bg=self.BG)
        self._list_win = self.list_canvas.create_window((0, 0), window=self.hist_list,
                                                        anchor="nw")
        self.hist_list.bind("<Configure>", lambda e: self.list_canvas.configure(
            scrollregion=self.list_canvas.bbox("all")))
        self._hist_labels = []

        right = tk.Frame(self.hist_frame, bg=self.BG)
        right.pack(side="left", fill="both", expand=True, pady=6, padx=(0, 6))

        self.hist_canvas = tk.Canvas(right, bg=self.BG, highlightthickness=0, bd=0)
        self.hist_canvas.pack(fill="both", expand=True)

        self.hist_detail = tk.Frame(self.hist_canvas, bg=self.BG)
        self._hist_win = self.hist_canvas.create_window((0, 0), window=self.hist_detail, anchor="nw")
        self.hist_detail.bind("<Configure>", self._on_detail_resize)
        self.hist_canvas.bind("<Configure>", self._on_canvas_resize)
        self.root.bind("<MouseWheel>", self._on_wheel_any, add="+")

    def _on_detail_resize(self, _e=None):
        self.hist_canvas.configure(scrollregion=self.hist_canvas.bbox("all"))

    def _on_canvas_resize(self, e):
        self.hist_canvas.itemconfigure(self._hist_win, width=e.width)

    def _in_region(self, w, canvas, inner):
        while w is not None:
            if w is canvas or w is inner:
                return True
            if w is self.hist_frame:
                return False
            w = getattr(w, "master", None)
        return False

    def _on_wheel_any(self, e):
        if self._view != "history":
            return
        step = int(-1 * (e.delta / 120))
        try:
            if self._in_region(e.widget, self.list_canvas, self.hist_list):
                # 内容比可视区域短时，不滚动（避免滚进虚空）
                if self.hist_list.winfo_height() > self.list_canvas.winfo_height():
                    self.list_canvas.yview_scroll(step, "units")
                return
            if self._in_region(e.widget, self.hist_canvas, self.hist_detail):
                if self.hist_detail.winfo_height() > self.hist_canvas.winfo_height():
                    self.hist_canvas.yview_scroll(step, "units")
        except Exception:
            pass

    def _on_wheel(self, e):
        if self._view != "history":
            return
        try:
            self.hist_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        except Exception:
            pass

    def _render_history(self):
        self._ensure_history_ui()
        for w in self.hist_list.winfo_children():
            w.destroy()

        rows = sorted(snapshot.load_history(),
                      key=lambda r: r.get("run") or 0, reverse=True)[:40]

        # 当前进行中的那局（存档里有、但还没写进历史）
        live = snapshot.live_state(self.user_dir) if self.user_dir else None
        self._live_ts = live.get("run_timestamp") if live else None
        self._live_run = live.get("total_runs") if live else None
        self._live_has_slots = bool((live or {}).get("slots"))

        # 存档里的 run 序号包含 demo/未计入统计的局，显示时按游戏统计对齐
        self._run_offset = max(0, (self._live_run or 0) - (self._stats_total or 0))

        if live and self._live_run:
            if not any((r.get("run") == self._live_run) for r in rows):
                pseudo = {"run": self._live_run, "result": None, "source": "live"}
                pseudo.update(live)
                rows.insert(0, pseudo)
            else:
                for r in rows:
                    if r.get("run") == self._live_run:
                        r["_in_progress"] = True

        self._hist_rows = rows
        self._hist_labels = []
        for i, r in enumerate(rows):
            in_prog = self._is_live_run(r)
            res = r.get("result")
            run_no = r.get("run")
            shown = (run_no - self._run_offset) if run_no is not None else None
            if shown is not None and shown < 1:
                shown = run_no
            head = "第%s局" % (shown if shown is not None else "?")
            if in_prog:
                text = head
                color = self.ACCENT
            else:
                text = head + " · " + ("胜" if res == "win" else "败")
                color = self.GOOD if res == "win" else self.BAD
            lb = tk.Label(self.hist_list, text=text, font=self.d_small, bg=self.BG,
                          fg=color, anchor="w", padx=4, pady=2, cursor="hand2")
            lb.pack(fill="x")
            lb.bind("<Button-1>", lambda e, idx=i: self._pick(idx))
            self._hist_labels.append(lb)

        if rows:
            self._pick(0)

    def _pick(self, idx):
        if idx >= len(self._hist_rows):
            return
        self._run_mode = "normal"
        self._endless_rec = self._hist_rows[idx]
        for i, lb in enumerate(self._hist_labels):
            r = self._hist_rows[i] if i < len(self._hist_rows) else {}
            in_prog = self._is_live_run(r)
            if in_prog:
                color = self.ACCENT
            else:
                color = self.GOOD if r.get("result") == "win" else self.BAD
            lb.config(bg="#33343f" if i == idx else self.BG, fg=color)
        self._show_run(self._hist_rows[idx])

    def _pill_button(self, parent, text, command, pressed=False, w=62, h=24, r=11):
        """Canvas 画的圆角按钮：常态白底黑字，按下灰底浅字。"""
        cv = tk.Canvas(parent, width=w, height=h, bg=self.BG,
                       highlightthickness=0, bd=0, cursor="hand2")
        fill = "#3f404a" if pressed else "#ececf1"
        fg = "#c9c9d2" if pressed else "#15161a"
        pts = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h,
               w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        cv.create_polygon(pts, smooth=True, fill=fill, outline="")
        cv.create_text(w / 2, h / 2, text=text, fill=fg, font=self.d_small)
        cv.bind("<Button-1>", lambda e: command())
        return cv

    def _toggle_run_mode(self):
        self._run_mode = "endless" if self._run_mode == "normal" else "normal"
        if self._endless_rec:
            self._show_run(self._endless_rec)

    def _show_run(self, rec):
        for w in self.hist_detail.winfo_children():
            w.destroy()

        # 无尽局在「结算」模式下只显示打完 12 期房租时的状态
        endless = bool(rec.get("endless_mode"))
        display = rec
        if endless and self._run_mode == "normal":
            ts = rec.get("started_at") or rec.get("ts")
            log = os.path.join(self.user_dir, "run_logs", "%s.log" % ts) if ts else None
            if log and os.path.exists(log):
                lg = snapshot.log_snapshot(log, stop_at_victory=True)
                display = dict(rec)
                display.update({"slots": [], "last_board": lg.get("last_board") or [],
                                "items": lg.get("items") or [],
                                "destroyed_symbols": lg.get("destroyed_symbols") or [],
                                "destroyed_items": lg.get("destroyed_items") or [],
                                "spins": lg.get("spins"),
                                "coins": lg.get("coins")})
        rec = display
        fam = self.f_sub.actual("family")
        self._zoom = 1.0
        self.d_title = tkfont.Font(family=fam, size=10, weight="bold")
        self.d_sub = tkfont.Font(family=fam, size=9)
        self.d_small = tkfont.Font(family=fam, size=8)

        head = tk.Frame(self.hist_detail, bg=self.BG)
        head.pack(fill="x")
        res = rec.get("result")
        in_prog = self._is_live_run(rec)
        if in_prog:
            label = "进行中"
        else:
            label = "胜利" if res == "win" else ("失败" if res == "loss" else "未完成")
        tk.Label(head, text="难度 %s" % (rec.get("current_floor") or "-"), font=self.d_title,
                 bg=self.BG, fg=self.ACCENT).pack(side="left")
        tk.Label(head, text="· " + label, font=self.d_small, bg=self.BG,
                 fg=(self.ACCENT if in_prog else (self.GOOD if res == "win" else self.BAD))).pack(
                     side="left", anchor="s", padx=(6, 0), pady=(0, 2))

        endless = bool(rec.get("endless_mode"))
        if endless:
            pressed = self._run_mode != "normal"
            btn = self._pill_button(head, "无尽" if pressed else "正常",
                                    self._toggle_run_mode, pressed, w=66)
            btn.pack(side="right", padx=(0, 10), pady=(0, 1))

        info = tk.Frame(self.hist_detail, bg=self.BG)
        info.pack(fill="x", pady=(1, 2))
        paid, tot = rec.get("times_rent_paid"), rec.get("times_to_pay_rent")
        txt = "支付次数 %s/%s" % (paid, tot) if (paid is not None and tot) else "支付次数 -"
        if paid is not None and tot:
            idx = int(paid)
            by_paid = RENT_SCHEDULE[idx] if 0 <= idx < len(RENT_SCHEDULE) else RENT_SCHEDULE[-1]
            rv = rec.get("rent_values") or []
            nxt = by_paid
            # rent_values 可能是结算后被重置的旧值，只有和支付次数吻合才采信
            if rv and isinstance(rv[0], (int, float)) and rv[0] > 0:
                if abs(int(rv[0]) - by_paid) <= max(5, by_paid * 0.2):
                    nxt = int(rv[0])
            txt += "    下次租金: %s" % nxt
        tk.Label(info, text=txt, font=self.d_small, bg=self.BG, fg=self.DIM).pack(anchor="w")

        self._symbol_block(self.hist_detail, rec)
        self._section(self.hist_detail, "物品", rec.get("items") or rec.get("item_types") or [])
        self._section(self.hist_detail, "消除的符号", rec.get("destroyed_symbols") or
                      rec.get("destroyed_symbol_types") or [])
        self._section(self.hist_detail, "消除的物品", rec.get("destroyed_items") or
                      rec.get("destroyed_item_types") or [])
        self._section(self.hist_detail, "移除的符号", rec.get("removed_symbol_types") or [])

        self.hist_detail.update_idletasks()
        self.hist_canvas.configure(scrollregion=self.hist_canvas.bbox("all"))
        self.hist_canvas.yview_moveto(0)

    def _popup(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def _win_rect(self):
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetParent.restype = wintypes.HWND
            user32.GetParent.argtypes = [wintypes.HWND]
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
            r = RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            return hwnd, r.left, r.top, r.right - r.left, r.bottom - r.top
        except Exception:
            return None, self.root.winfo_x(), self.root.winfo_y(), \
                   self.root.winfo_width(), self.root.winfo_height()

    def _drag_start(self, e):
        hwnd, left, top, w, h = self._win_rect()
        self._drag = (e.x_root - left, e.y_root - top)

    def _drag_move(self, e):
        if not self._drag:
            return
        hwnd, left, top, w, h = self._win_rect()
        if not hwnd:
            return
        try:
            import ctypes
            SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x4, 0x10
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, e.x_root - self._drag[0], e.y_root - self._drag[1],
                0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass

    def _toggle_alpha(self):
        self.root.attributes("-alpha", 0.94 if self.alpha_var.get() else 1.0)

    def _toggle_topmost(self):
        self.root.attributes("-topmost", bool(self.topmost_var.get()))

    @staticmethod
    def _set_text(lbl, text):
        try:
            if lbl.cget("text") != text:
                lbl.config(text=text)
        except Exception:
            lbl.config(text=text)

    def _state_path(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

    def _load_state(self):
        try:
            with open(self._state_path(), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_state(self, data):
        try:
            with open(self._state_path(), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except OSError:
            pass

    def _sync_stats(self, played, won):
        """游戏统计每涨一局，就做一次对账（日志可能没写结局）。"""
        if played is None:
            return
        st = self._load_state()
        base = st.get("stats") or {}
        bp, bw = base.get("played"), base.get("won")
        if bp is None or bw is None:
            st["stats"] = {"played": played, "won": won}
            self._save_state(st)
            return
        if played > bp:
            self._reconcile_missing_runs(played, won, bp, bw)

    def _log_recent(self, rec, seconds=180):
        """这局的日志最近还在写吗（用来区分"进行中"和"已中断"）。"""
        ts = rec.get("started_at") or rec.get("ts")
        if not ts or not self.user_dir:
            return False
        log = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
        try:
            return (time.time() - os.path.getmtime(log)) < seconds
        except OSError:
            return False

    def _is_live_run(self, rec):
        """这一局是否还在进行：结果为空 + 存档就是这局 + 存档里有盘面。"""
        if not rec or rec.get("result"):
            return False
        if not getattr(self, "_live_has_slots", False):
            return False
        ts = rec.get("started_at") or rec.get("ts")
        if ts is not None and self._live_ts is not None and int(ts) != int(self._live_ts):
            return False
        return rec.get("run") == self._live_run

    def _rate_color(self, v):
        if v is None:
            return self.FG
        if v >= 0.70:
            return self.GOOD
        if v >= 0.40:
            return self.WARN
        return self.BAD

    def _minimize_app(self, _e=None):
        """最小化到任务栏（窗口现在是普通顶层窗口，任务栏可恢复）。"""
        try:
            import ctypes
            hwnd, *_ = self._win_rect()
            ctypes.windll.user32.ShowWindow(hwnd, 6)   # SW_MINIMIZE
        except Exception:
            try:
                self.root.iconify()
            except Exception:
                pass

    def _close_app(self, _e=None):
        try:
            snapshot.save_history(snapshot.load_history())
        except Exception:
            pass
        self.root.destroy()

    def _drag_end(self, _e=None):
        self._drag = None

    # ---------------- 数据 ----------------
    def _tick(self):
        if not self._scanning:
            self.refresh()
            self._poll_live()
        self.root.after(POLL_MS, self._tick)

    def _poll_live(self):
        """每 2 秒读一次当前局存档；换局时把上一局结掉。"""
        st = snapshot.live_state(self.user_dir) if self.user_dir else None
        if not st:
            return
        ts = st.get("run_timestamp")
        if ts and ts != self._cur_ts:
            if self._cur_ts:
                self._finalize(self._cur_ts, self._cur_live)
            self._cur_ts = ts
        self._cur_live = st
        sig = json.dumps(st, sort_keys=True, ensure_ascii=False)
        if sig != getattr(self, "_live_sig", None):
            self._live_sig = sig
            snapshot.save_live(st)

        # 兜底②：这局日志已经停写（>90 秒没更新），但历史里还没有 → 补记录
        run_no2 = st.get("total_runs")
        if run_no2 and ts:
            rows2 = snapshot.load_history()
            # 记录不存在，或存在但还没结算，都要处理
            need = True
            for r2 in rows2:
                if r2.get("run") == run_no2 and r2.get("result") is not None:
                    need = False
                    break
            if need:
                log2 = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
                try:
                    age = time.time() - os.path.getmtime(log2) if os.path.exists(log2) else 0
                    size = os.path.getsize(log2) if os.path.exists(log2) else 0
                except OSError:
                    age, size = 0, 0
                # 必须同时满足：日志有内容 + 已停写 30 秒 + 存档盘面清空（真的回主菜单了）
                # 只停写不算，因为局内思考也可能停写
                # 盘面清空 = 这局已作废；只留 3 秒缓冲，避免读到写一半的存档
                stopped = size > 2000 and age > 3 and not st.get("slots")
                if stopped:
                    self._finalize(ts, st, run_no=run_no2)
                    # 日志已停写且没有 VICTORY → 按失败记（赢了一定会写 VICTORY）
                    rows3 = snapshot.load_history()
                    for r3 in rows3:
                        if r3.get("run") == run_no2 and r3.get("result") is None:
                            r3["result"] = "loss"
                            r3["result_source"] = "inferred"
                            snapshot.save_history(rows3)
                            break

        # 兜底：这局日志已经写了结局，就别等下一局了
        run_no = st.get("total_runs")
        if run_no:
            rows = snapshot.load_history()
            if not any(r.get("run") == run_no for r in rows):
                log = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
                if os.path.exists(log):
                    snap = snapshot.log_snapshot(log)
                    if snap.get("result") in ("win", "loss"):
                        self._finalize(ts, st, run_no=run_no)

    def _recover_orphans(self):
        """面板上次被关时留下的 live 快照：只要不是当前局，就补记进历史。"""
        live_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live")
        rows = snapshot.load_history()
        known = {r.get("run") for r in rows}
        for path in (glob.glob(os.path.join(live_dir, "*.json")) if os.path.isdir(live_dir) else []):
            name = os.path.basename(path)[:-5]
            if not name.isdigit():
                continue
            ts = int(name)
            log = os.path.join(self.user_dir, "run_logs", f"{ts}.log") if self.user_dir else ""
            if not log or not os.path.exists(log):
                continue
            snap = snapshot.log_snapshot(log)
            if snap.get("run") in known:
                continue
            live = snapshot.load_live(ts)
            self._finalize(ts, live, run_no=snap.get("run"))

        # 按日志重建已有记录：牌库/物品/消除以日志为准（实时快照常常是开局状态）
        rows = snapshot.load_history()
        run_to_ts = {}
        try:
            for rr in collect(self.user_dir) if self.user_dir else []:
                if rr.get("run") is not None:
                    run_to_ts[rr["run"]] = rr.get("ts")
        except Exception:
            pass
        rebuilt = 0
        for r in rows:
            ts = r.get("started_at") or r.get("ts") or run_to_ts.get(r.get("run"))
            if not ts or not self.user_dir:
                continue
            log = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
            if not os.path.exists(log):
                continue
            snap = snapshot.log_snapshot(log)
            if snap.get("result") in ("win", "loss") and r.get("result") is None:
                r["result"] = snap["result"]
            elif (snap.get("result") is None
                  and r.get("run") == (snapshot.live_state(self.user_dir) or {}).get("total_runs")
                  and r.get("result") is not None
                  and r.get("result_source") == "stats"):
                r["result"] = None          # 正在打的局被误判了，撤销
                r.pop("result_source", None)
            for k in ("items", "destroyed_symbols", "destroyed_items",
                      "last_board", "spins", "coins"):
                if snap.get(k):
                    r[k] = snap[k]
            if r.get("last_board"):
                r["slots"] = self._slots_from_board(r["last_board"])
            # 日志里没有的字段（移除/支付次数等）从当时的实时快照补
            try:
                live = snapshot.load_live(ts)
            except Exception:
                live = None
            if live:
                for k in ("removed_symbol_types", "times_rent_paid",
                          "times_to_pay_rent", "rent_values", "current_floor",
                          "taken", "endless_mode", "deck", "icon_data",
                          "item_types", "destroyed_symbol_types",
                          "coins", "spins", "passed"):
                    if live.get(k) not in (None, "", [], {}):
                        r[k] = live[k]
            rebuilt += 1
        if rebuilt:
            snapshot.save_history(rows)

        # 启动补账：面板没开着的这段时间里打完的局，用游戏统计 + 日志补成记录
        self._reconcile_missing_runs()

    def _reconcile_missing_runs(self, played=None, won=None, bp=None, bw=None):
        """用游戏统计的增量，把"面板没看到"的局补进历史。"""
        try:
            stats_path = os.path.join(self.user_dir, "LBAL-Stats.save")
            data = json.load(open(stats_path, encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            return
        def _sum(key):
            v = data.get(key) or []
            return sum(x for x in v if isinstance(x, (int, float)))
        if played is None:
            played, won = _sum("total_games_played"), _sum("total_games_won")

        st = self._load_state()
        if bp is None or bw is None:
            base = st.get("stats") or {}
            bp, bw = base.get("played"), base.get("won")
        if bp is None or bw is None:
            st["stats"] = {"played": played, "won": won}
            self._save_state(st)
            return
        dp, dw = played - bp, won - bw
        if dp <= 0:
            return

        rows = snapshot.load_history()
        known = {r.get("run") for r in rows}
        live = snapshot.live_state(self.user_dir) or {}
        live_run = live.get("total_runs")
        live_active = bool(live.get("slots"))
        active_run = live_run if live_active else None

        wins = dw
        changed = False
        assigned = 0

        # ① 历史里已有、但还没结算的局（按局号从新到旧）
        pending = []
        for r in rows:
            if r.get("result") is not None:
                continue
            if active_run is not None and r.get("run") == active_run:
                continue          # 这局确实还在打
            ts = r.get("started_at") or r.get("ts")
            log = os.path.join(self.user_dir, "run_logs", f"{ts}.log") if (ts and self.user_dir) else ""
            try:
                if not log:
                    continue
                age = time.time() - os.path.getmtime(log)
                if 30 < age < 6 * 3600:      # 日志已停写（不是正在打），且不太旧
                    pending.append(r)
            except OSError:
                continue
        pending.sort(key=lambda r: r.get("run") or 0, reverse=True)
        for r in pending[:dp]:
            r["result"] = "win" if wins > 0 else "loss"
            r["result_source"] = "stats"
            if wins > 0:
                wins -= 1
            changed = True
            assigned += 1
            self._enrich_record(r)

        # ② 还差的，从日志里新建记录（只取比已有记录更新的局）
        remaining = dp - min(dp, len(pending))
        if remaining > 0:
            max_known = max([r for r in known if isinstance(r, int)] or [0])
            cut = time.time() - 24 * 3600
            cand = []
            for path in glob.glob(os.path.join(self.user_dir, "run_logs", "*.log")):
                try:
                    if os.path.getmtime(path) < cut:
                        continue
                except OSError:
                    continue
                if time.time() - os.path.getmtime(path) < 90:
                    continue            # 正在写 = 正在打，不能结算
                snap = snapshot.log_snapshot(path)
                run = snap.get("run")
                if run is None or run in known or run <= max_known:
                    continue
                if active_run is not None and run == active_run:
                    continue
                cand.append((run, snap))
            cand.sort(key=lambda x: x[0])
            for run, snap in cand[:remaining]:
                rec = dict(snap)
                rec["run"] = run
                rec["result"] = "win" if wins > 0 else "loss"
                rec["result_source"] = "stats"
                if wins > 0:
                    wins -= 1
                if rec.get("last_board"):
                    rec["slots"] = self._slots_from_board(rec["last_board"])
                self._enrich_record(rec)
                rows.append(rec)
                known.add(run)
                changed = True
                assigned += 1

        if changed:
            rows.sort(key=lambda r: r.get("run") or 0)
            snapshot.save_history(rows)
        # 只把处理过的局计入基线；没处理的（比如日志还在写）下次继续重试
        st["stats"] = {"played": bp + assigned, "won": bw + (dw - wins)}
        self._save_state(st)

    def _enrich_record(self, r):
        """给一条记录补全数据：日志（物品/消除/盘面）+ 实时快照（牌库/支付次数等）。"""
        ts = r.get("started_at") or r.get("ts")
        if not ts or not self.user_dir:
            return
        log = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
        if os.path.exists(log):
            snap = snapshot.log_snapshot(log)
            for k in ("items", "destroyed_symbols", "destroyed_items",
                      "last_board", "spins", "coins", "destroyed_symbol_types"):
                if snap.get(k):
                    r[k] = snap[k]
            if r.get("last_board"):
                r["slots"] = self._slots_from_board(r["last_board"])
        try:
            live = snapshot.load_live(ts)
        except Exception:
            live = None
        if live:
            for k in ("deck", "icon_data", "item_types", "times_rent_paid",
                      "times_to_pay_rent", "rent_values", "current_floor",
                      "removed_symbol_types", "taken", "endless_mode",
                      "passed", "coins", "spins"):
                v = live.get(k)
                if v not in (None, "", [], {}):
                    r[k] = v

    def _finalize(self, ts, live, run_no=None):
        """把某一局写进历史：日志打底 + 当时的实时快照补齐。"""
        if not ts:
            return
        log = os.path.join(self.user_dir, "run_logs", f"{ts}.log")
        if os.path.exists(log):
            rec = snapshot.log_snapshot(log)
        else:
            rec = {"run": None, "ts": ts, "result": None, "spins": None,
                   "coins": None, "items": [], "destroyed_symbols": [],
                   "destroyed_items": [], "last_board": []}
        if run_no is None:
            run_no = (live or {}).get("total_runs") or rec.get("run")
        rec["run"] = run_no if run_no is not None else rec.get("run")
        if rec["run"] is None:
            return  # 连局号都没有（空日志），没法归位，直接跳过
        # 优先用磁盘上的快照（它可能比内存里的这份更完整，含 removed_symbol_types）
        try:
            disk_live = snapshot.load_live(ts)
            if disk_live:
                merged = dict(disk_live)
                for k, v in (live or {}).items():
                    if v not in (None, "", [], {}) and v != 0:
                        merged[k] = v
                live = merged
        except Exception:
            pass
        LIVE_KEYS = ("times_rent_paid", "times_to_pay_rent", "rent_values",
                     "current_floor", "coins", "spins", "deck", "icon_data",
                     "item_types", "destroyed_symbol_types", "removed_symbol_types",
                     "taken", "endless_mode", "doing_boss_fight", "passed",
                     "queued_symbols", "queued_items")
        if live:
            # 日志里没有的字段一律用实时快照；实时字段强制覆盖（不要用旧值）
            for k, v in live.items():
                if k == "slots":
                    continue
                if v not in (None, "", [], {}):
                    rec.setdefault(k, v)
            for k in LIVE_KEYS:
                v = live.get(k)
                if v in (None, "", [], {}):
                    continue
                old = rec.get(k)
                if isinstance(v, (int, float)) and isinstance(old, (int, float)):
                    rec[k] = max(old, v)          # 支付次数/金币/转数：取大，避免被重置的 0 覆盖
                elif k == "rent_values":
                    if isinstance(old, list) and old:
                        pass                      # 已有租金序列，不覆盖（结算后可能是重置值）
                    else:
                        rec[k] = v
                elif isinstance(v, list) and isinstance(old, list):
                    if len(v) >= len(old):
                        rec[k] = v
                elif not old:
                    rec[k] = v
            rec["source"] = "log+live"
        else:
            rec["source"] = "log"
        # 牌库以日志终局盘面为准
        if rec.get("last_board"):
            rec["slots"] = self._slots_from_board(rec["last_board"])

        # 日志已停写、且没有 VICTORY → 判负（赢了一定会写 VICTORY）
        if rec.get("result") is None and os.path.exists(log):
            try:
                stopped = (time.time() - os.path.getmtime(log)) > 3
            except OSError:
                stopped = False
            # 还要确认这局确实不在进行中（否则局内思考 30 秒会被误判）
            try:
                cur = snapshot.live_state(self.user_dir) or {}
            except Exception:
                cur = {}
            idle = (cur.get("run_timestamp") != ts) or (not cur.get("slots"))
            if stopped and idle:
                rec["result"] = "loss"
                rec["result_source"] = "inferred"

        rows = snapshot.load_history()
        idx = next((i for i, r in enumerate(rows) if r.get("run") == rec["run"]), None)
        if idx is not None:
            old_rec = rows[idx]
            if old_rec.get("result") is None and rec.get("result") is not None:
                rec["started_at"] = old_rec.get("started_at") or old_rec.get("ts") or rec.get("started_at")
                rows[idx] = rec
                snapshot.save_history(rows)
            return
        rows.append(rec)
        rows.sort(key=lambda r: r.get("run") or 0)
        snapshot.save_history(rows)

    def refresh(self, force=False):
        if not self.user_dir:
            self.user_dir = default_dir()
        runs = collect(self.user_dir) if self.user_dir else []
        save_disk_cache()
        self._apply(runs, force)

    def _apply(self, runs, force=False):
        sig = (len(runs), runs[-1]["run"] if runs else None,
               runs[-1]["wins"] if runs else 0,
               runs[-1]["losses"] if runs else 0,
               runs[-1]["mtime"] if runs else 0)
        if not force and sig == self.sig:
            return
        self.sig = sig
        self.runs = runs
        s = compute(runs)

        # 场数/胜场直接取游戏存档，天然和游戏内一致
        totals = read_save_totals(self.user_dir) if self.user_dir else None
        if totals and totals[0] > 0:
                s["total"], s["wins"] = totals
                s["win_rate"] = totals[1] / totals[0]

        self._stats_total = s.get("total")
        try:
            self._sync_stats(s.get("total"), s.get("wins"))
        except Exception:
            pass
        self._set_text(self.lbl_total, str(s["total"]))
        self._set_text(self.lbl_wins, str(s["wins"]))
        rate_txt = fmt_pct(s["win_rate"])
        if self.lbl_rate.cget("text") != rate_txt:
            self.lbl_rate.config(text=rate_txt, fg=self._rate_color(s["win_rate"]))
        streak = s['cur_win'] if s['cur_win'] > 0 else (-s['cur_loss'] if s['cur_loss'] > 0 else 0)
        if streak > 0:
            cur_color = self.GOOD
        elif streak < 0:
            cur_color = self.BAD
        else:
            cur_color = self.DIM
        if self.lbl_cur_val.cget("text") != str(streak):
            self.lbl_cur_val.config(text=str(streak), fg=cur_color)
        if self.lbl_best_val.cget("text") != str(s['best']):
            self.lbl_best_val.config(text=str(s['best']), fg=self.GOOD)

        for n in WINDOWS:
            v = s["rates"][n]
            color = self.FG
            if v is not None:
                if v >= 0.70:
                    color = self.GOOD
                elif v >= 0.40:
                    color = self.WARN
                else:
                    color = self.BAD
            lab = self.rate_labels[n]
            txt = fmt_pct(v)
            if lab.cget("text") != txt:
                lab.config(text=txt, fg=color)

        if s["in_progress"]:
            self.lbl_status.config(text="● 进行中", fg=self.ACCENT)
        else:
            self.lbl_status.config(text=f"已同步 {time.strftime('%H:%M:%S')}", fg=self.DIM)

    def _icon(self, name):
        path = self._icons.png(name)
        if not path:
            return None
        try:
            from PIL import Image, ImageTk
            im = Image.open(path).convert("RGBA").resize((24, 24), Image.NEAREST)
            ph = ImageTk.PhotoImage(im)
        except Exception:
            try:
                ph = tk.PhotoImage(file=path)
            except Exception:
                return None
        self._imgs.append(ph)
        return ph

    def _slot_icon(self, name, counter=None):
        """取图标；有计数器就压到图标上沿。"""
        if name and name != "empty" and counter is not None:
            base = self._icons.png(name)
            if base:
                try:
                    from PIL import Image, ImageDraw, ImageFont, ImageTk
                    sz = int(24 * self._zoom)
                    canvas = Image.open(base).convert("RGBA").resize((sz, sz), Image.NEAREST)
                    try:
                        font = ImageFont.truetype("msyh.ttc", max(9, int(9 * self._zoom)))
                    except Exception:
                        font = ImageFont.load_default()
                    d = ImageDraw.Draw(canvas)
                    d.text((sz // 2, -1), str(counter), font=font, anchor="ma",
                           fill=(232, 168, 56, 255), stroke_width=1,
                           stroke_fill=(20, 20, 24, 230))
                    ph = ImageTk.PhotoImage(canvas)
                    self._imgs.append(ph)
                    return ph
                except Exception:
                    pass
        if name == "empty":
            path = self._icons.png("empty") or self._icons.empty_png()
            if not path:
                return None
            try:
                from PIL import Image, ImageTk
                sz = int(24 * self._zoom)
                im = Image.open(path).convert("RGBA").resize((sz, sz), Image.NEAREST)
                ph = ImageTk.PhotoImage(im)
            except Exception:
                return None
            self._imgs.append(ph)
            return ph
        return self._icon(name)

    @staticmethod
    def _board_names(rows):
        out = []
        for row in rows or []:
            for x in row.strip().strip("[]").split(","):
                x = x.strip()
                if not x or x == "empty":
                    continue
                out.append(x)
        return out

    @staticmethod
    def _split_counter(token):
        mm = re.match(r"^(.*?)\(([^)]*)\)$", str(token).strip())
        if mm:
            val = mm.group(2).strip()
            try:
                num = int(val.replace("+", ""))
            except ValueError:
                num = None
            return mm.group(1).strip(), num
        return str(token).strip(), None

    def _slots_from_board(self, rows):
        """把日志里的 4×5 盘面转成 slots（带计数器）。"""
        out = []
        for row in rows or []:
            for tok in str(row).strip().strip("[]").split(","):
                tok = tok.strip()
                if not tok:
                    continue
                nm, num = self._split_counter(tok)
                out.append({"type": nm or "empty", "counter": num})
        return out

    @staticmethod
    def _ordered_seq(names):
        """统一排序：empty 最前（有才排）→ dud → 其余按出现顺序。"""
        from collections import Counter as _C
        cnt = _C(names)
        order = {}
        for i, n in enumerate(names):
            order.setdefault(n, i)
        seq = []
        if "empty" in cnt:
            seq += ["empty"] * cnt.pop("empty")
        if "dud" in cnt:
            seq += ["dud"] * cnt.pop("dud")
        for n in sorted(cnt, key=lambda x: order.get(x, 0)):
            seq += [n] * cnt[n]
        return seq

    def _symbol_block(self, parent, rec):
        # 1) 优先用牌库 deck：口径和游戏内统计页一致（含不在场上的符号）
        deck = [n for n in (rec.get("deck") or []) if n and n != "empty"]
        if deck:
            # 原样按 deck 顺序；不足 20 个时用空位补足（空位排最前）
            seq = list(deck)
            pad = 20 - len(seq)
            if pad > 0:
                seq = ["empty"] * pad + seq

            counters = {}
            for sl in rec.get("slots") or []:
                t = sl.get("type")
                if t and sl.get("counter") is not None:
                    counters.setdefault(t, sl["counter"])

            title_n = len(deck)
            tk.Label(parent, text="符号（%d）" % title_n, font=self.d_sub,
                     bg=self.BG, fg=self.DIM, anchor="w").pack(fill="x", padx=12, pady=(6, 0))
            self._icon_grid(parent, seq, per_row=10, counters=counters)
            return

        slots = rec.get("slots") or []
        if slots:
            board = {}
            for tok in self._board_names(rec.get("last_board")):
                nm, c = self._split_counter(tok)
                if c is not None:
                    board[nm] = c

            taken_order = {}
            for i, t in enumerate(rec.get("taken") or []):
                nm, _ = self._split_counter(str(t))
                taken_order.setdefault(nm, i)

            raw = [sl.get("type") or "empty" for sl in slots]
            names = self._ordered_seq(raw)

            tk.Label(parent, text="符号（%d）" % len(slots), font=self.d_sub,
                     bg=self.BG, fg=self.DIM, anchor="w").pack(fill="x", padx=12, pady=(6, 0))
            self._icon_grid(parent, names, per_row=10, counters=board)
            return

        # 没有实时槽位时，退回日志盘面（保留空位）
        raw_board = []
        for row in rec.get("last_board") or []:
            for tok in str(row).strip().strip("[]").split(","):
                tok = tok.strip()
                if tok:
                    raw_board.append(self._split_counter(tok)[0] or "empty")
        if raw_board:
            names = self._ordered_seq(raw_board)
            tk.Label(parent, text="符号（%d）" % len(raw_board), font=self.d_sub,
                     bg=self.BG, fg=self.DIM, anchor="w").pack(fill="x", padx=12, pady=(6, 0))
            self._icon_grid(parent, names, per_row=10)
            return

        names = rec.get("items") or []
        if names:
            tk.Label(parent, text="符号（%d）" % len(names), font=self.d_sub,
                     bg=self.BG, fg=self.DIM, anchor="w").pack(fill="x", padx=12, pady=(6, 0))
            self._icon_grid(parent, names, per_row=10)

    def _icon_grid(self, parent, names, per_row=10, counters=None):
        """Canvas 绘制：图标固定在网格坐标，数字叠在上层，不参与排版。"""
        counters = counters or {}
        norm = []
        auto = {}
        for n in names:
            nm, c = self._split_counter(str(n))
            nm = nm or "empty"
            norm.append(nm)
            if c is not None:
                auto[nm] = c
        merged = dict(auto)
        merged.update(counters)

        cnt = Counter(norm)
        first = {}
        for i, n in enumerate(norm):
            first.setdefault(n, i)
        items = sorted(cnt.items(), key=lambda kv: first[kv[0]])

        CW, RH = 46, 32          # 单格宽 / 行高（图标 24 + 数字位 + 间距）
        rows = (len(items) + per_row - 1) // per_row
        width = per_row * CW + 12
        height = max(rows, 1) * RH + 4

        cv = tk.Canvas(parent, bg=self.BG, height=height, width=width,
                       highlightthickness=0, bd=0)
        cv.pack(fill="x", padx=12, pady=(2, 6))

        font = self.d_small
        for idx, (name, n) in enumerate(items):
            r, c = divmod(idx, per_row)
            x = 8 + c * CW + 16      # 每格左侧留出数字位
            y = 2 + r * RH
            ph = self._slot_icon(name, merged.get(name))
            if ph:
                cv.create_image(x, y, image=ph, anchor="nw")
            else:
                cv.create_text(x + 12, y + 12, text=name[:4], fill=self.DIM,
                               font=font, anchor="center")
            # 数字画在图标左侧，压在上一层；不占横向布局
            txt = str(n)
            tw = font.measure(txt)
            tx = x - 2
            cv.create_rectangle(tx - tw - 2, y + 2, tx + 1, y + 22,
                                fill=self.BG, outline="")
            cv.create_text(tx - 1, y + 12, text=txt, fill=self.FG,
                           font=font, anchor="e")

    def _section(self, parent, title, names, counters=None):
        if not names:
            return
        tk.Label(parent, text="%s（%d）" % (title, len(names)), font=self.d_sub,
                 bg=self.BG, fg=self.DIM, anchor="w").pack(fill="x", padx=12, pady=(6, 0))
        self._icon_grid(parent, names, counters=counters)

    def show_last_run(self):
        rows = snapshot.load_history()
        rec = max(rows, key=lambda r: r.get("run") or 0) if rows else None
        if rec is None:
            lg = snapshot.latest_log(self.user_dir) if self.user_dir else None
            rec = snapshot.log_snapshot(lg) if lg else None
        if not rec:
            return

        self._zoom = 1.45
        fam = self.f_sub.actual("family")
        self.d_title = tkfont.Font(family=fam, size=int(10 * self._zoom), weight="bold")
        self.d_sub = tkfont.Font(family=fam, size=int(9 * self._zoom))
        self.d_small = tkfont.Font(family=fam, size=int(8 * self._zoom))

        win = tk.Toplevel(self.root)
        win.title("上一局详情")
        win.configure(bg=self.BG)
        win.attributes("-topmost", True)

        head = tk.Frame(win, bg=self.BG)
        head.pack(fill="x", padx=12, pady=(10, 2))
        result = rec.get("result")
        label = "胜利" if result == "win" else ("失败" if result == "loss" else "未完成")
        floor = rec.get("current_floor")
        tk.Label(head, text="难度 %s" % floor if floor else "难度 -", font=self.d_title,
                 bg=self.BG, fg=self.ACCENT).pack(side="left")
        tk.Label(head, text="· " + label, font=self.d_small,
                 bg=self.BG, fg=self.DIM).pack(side="left", anchor="s", padx=(6, 0), pady=(0, 3))

        info = tk.Frame(win, bg=self.BG)
        info.pack(fill="x", padx=12, pady=(0, 4))
        paid = rec.get("times_rent_paid")
        total_rent = rec.get("times_to_pay_rent")
        if paid is not None and total_rent:
            info_text = "支付次数 %s/%s" % (paid, total_rent)
            rv = rec.get("rent_values") or []
            if rv and isinstance(rv[0], (int, float)) and rv[0] > 0:
                nxt = int(rv[0])          # 存档里的当前租金，最准
            else:
                idx = int(paid)
                nxt = RENT_SCHEDULE[idx] if 0 <= idx < len(RENT_SCHEDULE) else RENT_SCHEDULE[-1]
            info_text += "    下次租金: %s" % nxt
        else:
            info_text = "支付次数 -"
        tk.Label(info, text=info_text, font=self.d_small, bg=self.BG,
                 fg=self.DIM, anchor="w").pack(side="left")

        body = tk.Frame(win, bg=self.BG)
        body.pack(fill="both", expand=True)

        self._symbol_block(body, rec)
        self._section(body, "物品", rec.get("items") or rec.get("item_types") or [])
        self._section(body, "消除的符号", rec.get("destroyed_symbols") or
                      rec.get("destroyed_symbol_types") or [])
        self._section(body, "消除的物品", rec.get("destroyed_items") or
                      rec.get("destroyed_item_types") or [])
        self._section(body, "移除的符号", rec.get("removed_symbol_types") or [])

        # 底部说明与「拿过的奖励」按需求隐藏；数据仍保存在 history.json 里
        tk.Frame(win, bg=self.BG, height=6).pack()

        win.update_idletasks()
        w = max(win.winfo_reqwidth(), 520)
        win.geometry("%dx%d" % (w, win.winfo_reqheight()))

    def run(self):
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        self.root.geometry("630x480+%d+80" % (sw - 630 - 32))
        self.root.mainloop()


def main():
    args = sys.argv[1:]
    user_dir = ""
    if "--dir" in args:
        i = args.index("--dir")
        if i + 1 < len(args):
            user_dir = args[i + 1]
    if not user_dir:
        user_dir = default_dir()

    if "--dump" in args:
        dump(user_dir)
        return

    if not user_dir:
        print("找不到游戏数据目录，请用 --dir 指定")
        print(r"通常为 %APPDATA%\Godot\app_userdata\Luck be a Landlord")
        input("按回车退出...")
        return
    Panel(user_dir).run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback, os as _os
        try:
            with open(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "panel_error.log"),
                      "a", encoding="utf-8") as f:
                f.write("=" * 40 + "\n")
                traceback.print_exc(file=f)
        except OSError:
            pass
        raise
