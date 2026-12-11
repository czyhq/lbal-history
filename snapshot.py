#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
幸运房东 · 单局快照

两个数据源：
  1) run_logs/<时间戳>.log  —— 历史局也能读，但缺“牌库/楼层/永久移除”
  2) LBAL.save              —— 当前这局的完整状态，只在这一局进行时存在

用法：
    python snapshot.py --last        # 打印最近一局的快照（日志版，数据不全）
    python snapshot.py --live        # 打印当前进行中那局的实时状态
    python snapshot.py --watch       # 常驻采集：每局结束时把完整快照写进 history.json
"""

import os
import re
import sys
import json
import time
import glob

APP_DIR_NAME = "Luck be a Landlord"
HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY_PATH = os.path.join(HERE, "history.json")
LIVE_DIR = os.path.join(HERE, "live")
LIVE_PATH = os.path.join(LIVE_DIR, "last.json")
MAX_HISTORY = 200

RE_ITEMS = re.compile(r"^There are (\d+) items:$")
RE_DSYM = re.compile(r"^There are (\d+) destroyed symbols:$")
RE_DITM = re.compile(r"^There are (\d+) destroyed items:$")


def default_dir():
    appdata = os.environ.get("APPDATA", "")
    p = os.path.join(appdata, "Godot", "app_userdata", APP_DIR_NAME) if appdata else ""
    return p if p and os.path.isdir(p) else ""


def _strip_time(line):
    """去掉行首的 [12/11/2026 02:20:08] 时间戳。"""
    return line.split("] ", 1)[-1].strip()


def _parse_list(line):
    s = line.split("] ", 1)[-1].strip()
    if not (s.startswith("[") and s.endswith("]")):
        return []
    return [x.strip() for x in s[1:-1].split(",") if x.strip()]


def log_snapshot(path, stop_at_victory=False):
    """从一份日志还原这局的“能拿到的部分”。"""
    lines = open(path, "rb").read().decode("utf-8", "ignore").splitlines()
    if stop_at_victory:
        for i, ln in enumerate(lines):
            if ln.strip().endswith("VICTORY"):
                lines = lines[:i + 1]
                break
    run_no = None
    m = re.search(r"STARTING RUN #(\d+)", lines[0] if lines else "")
    if m:
        run_no = int(m.group(1))

    snap = {
        "run": run_no,
        "file": os.path.basename(path),
        "started_at": int(os.path.basename(path)[:-4]) if os.path.basename(path)[:-4].isdigit() else 0,
        "spins": 0,
        "result": None,
        "coins": None,
        "items": [],
        "destroyed_symbols": [],
        "destroyed_items": [],
        "last_board": [],
        "start_board": [],
        "added_symbols": [],
    }

    for i, raw in enumerate(lines):
        s = _strip_time(raw)
        if s.startswith("--- SPIN #"):
            snap["spins"] += 1
        elif s.startswith("Coin total is now "):
            try:
                snap["coins"] = int(s.split()[4])
            except (IndexError, ValueError):
                pass
        elif s.startswith("Added symbols:"):
            seg = s.split("[", 1)[-1].rsplit("]", 1)[0]
            snap["added_symbols"].extend([x.strip() for x in seg.split(",") if x.strip()])
        elif RE_ITEMS.match(s) and i + 1 < len(lines):
            snap["items"] = _parse_list(lines[i + 1])
        elif RE_DSYM.match(s) and i + 1 < len(lines):
            snap["destroyed_symbols"] = _parse_list(lines[i + 1])
        elif RE_DITM.match(s) and i + 1 < len(lines):
            snap["destroyed_items"] = _parse_list(lines[i + 1])
        elif s.endswith("VICTORY"):
            snap["result"] = "win"
        elif s.endswith("GAME OVER") or s.endswith("DEFEAT"):
            snap["result"] = "loss"

    for i in range(len(lines) - 1, -1, -1):
        if _strip_time(lines[i]) == "Spin layout after effects is:":
            for j in range(i + 1, min(i + 5, len(lines))):
                row = _strip_time(lines[j])
                if row.startswith("["):
                    snap["last_board"].append(row)
            break

    for i, raw in enumerate(lines):
        if _strip_time(raw) == "Spin layout before effects is:":
            for j in range(i + 1, min(i + 5, len(lines))):
                row = _strip_time(lines[j])
                if row.startswith("["):
                    snap["start_board"].append(row)
            break
    return snap


def latest_log(user_dir):
    logs = glob.glob(os.path.join(user_dir, "run_logs", "*.log"))
    return max(logs, key=os.path.getmtime) if logs else None


def live_state(user_dir):
    """读 LBAL.save（当前进行中那局），返回完整状态；读不到返回 None。"""
    p = os.path.join(user_dir, "LBAL.save")
    try:
        raw = open(p, encoding="utf-8").read().strip()
    except OSError:
        return None
    if not raw:
        return None

    state = {}
    try:
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            node = json.loads(line)
            path = node.get("path", "")
            if path.endswith("/Pop-up"):
                for k in ("current_floor", "spins", "times_rent_paid", "times_to_pay_rent", "rent_values",
                          "run_timestamp", "total_runs",
                          "removed_symbol_types", "destroyed_symbol_types", "taken",
                          "passed", "endless_mode", "doing_boss_fight", "queued_symbols",
                          "queued_items"):
                    if k in node:
                        state[k] = node[k]
            elif "/Reels/Reel" in path:
                icons = node.get("icon_types") or []
                datas = node.get("saved_icon_data") or []
                state.setdefault("deck", []).extend(icons)
                state.setdefault("icon_data", []).extend(datas)
                slots = state.setdefault("slots", [])
                for i, t in enumerate(icons[:4]):  # 只取游戏里可见的 4 行
                    d = datas[i] if i < len(datas) and isinstance(datas[i], dict) else {}
                    slots.append({
                        "type": t,
                        "times_displayed": d.get("times_displayed", 0),
                        "saved_value": d.get("saved_value", 0),
                        "permanent_bonus": d.get("permanent_bonus", 0),
                        "coins_earned": d.get("coins_earned", 0),
                    })
            elif path.endswith("/Items"):
                state["item_types"] = node.get("item_types", [])
                state["destroyed_item_types"] = node.get("destroyed_item_types", [])
            elif path.endswith("/Coins"):
                state["coins"] = node.get("coins")
    except (ValueError, KeyError):
        return None
    return state or None


def save_live(st):
    """按局号把当前局状态落盘，防止面板中途被关导致快照丢失。"""
    ts = st.get("run_timestamp")
    if not ts:
        return
    # 游戏结算后会把存档重置成空局；不要用这种空状态覆盖掉本局有价值的快照
    if not st.get("slots"):
        old_path = os.path.join(LIVE_DIR, f"{ts}.json")
        try:
            old = json.load(open(old_path, encoding="utf-8"))
            if old.get("slots"):
                return          # 已有有效快照，忽略这次空状态
        except (OSError, ValueError):
            pass
    try:
        os.makedirs(LIVE_DIR, exist_ok=True)
        tmp = os.path.join(LIVE_DIR, f"{ts}.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(LIVE_DIR, f"{ts}.json"))
        # 只保留最近 30 局的状态文件
        files = sorted(glob.glob(os.path.join(LIVE_DIR, "*.json")))
        for old in files[:-30]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def load_live(ts):
    """读取指定局（run_timestamp）的实时快照。"""
    try:
        with open(os.path.join(LIVE_DIR, f"{ts}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_history():
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_history(rows):
    data = json.dumps(rows[-MAX_HISTORY:], ensure_ascii=False, indent=1)
    tmp = HISTORY_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, HISTORY_PATH)
    except OSError:
        # 某些环境不允许 rename 覆盖，退化成直接写
        try:
            with open(HISTORY_PATH, "w", encoding="utf-8") as f:
                f.write(data)
        except OSError:
            pass
        try:
            os.remove(tmp)
        except OSError:
            pass


def cmd_last(user_dir):
    p = latest_log(user_dir)
    if not p:
        print("没找到日志")
        return
    s = log_snapshot(p)
    print(f"局号      : {s['run']}")
    print(f"结果      : {'胜利' if s['result'] == 'win' else '失败' if s['result'] == 'loss' else '未完成'}")
    print(f"转数      : {s['spins']}")
    print(f"结束金币  : {s['coins']}")
    print(f"道具({len(s['items'])})   : {', '.join(s['items'])}")
    print(f"摧毁符号  : {len(s['destroyed_symbols'])} 个")
    print(f"摧毁道具  : {', '.join(s['destroyed_items']) or '无'}")
    print("最后盘面  :")
    for row in s["last_board"]:
        print("   ", row)
    print()
    print("※ 日志版缺失：牌库、楼层、永久移除清单（只有实时抓存档才有）")


def cmd_live(user_dir):
    st = live_state(user_dir)
    if not st:
        print("没读到进行中的存档（游戏没开或不在局内）")
        return
    print(json.dumps(st, ensure_ascii=False, indent=1))


def cmd_watch(user_dir):
    """常驻采集：检测到一局结束，就把最后一次实时状态 + 日志快照合并写盘。"""
    print(f"监视中：{user_dir}")
    print(f"写入：{HISTORY_PATH}")
    last_snap = {}
    last_log_file = None
    while True:
        st = live_state(user_dir)
        if st:
            last_snap = st
        p = latest_log(user_dir)
        if p and p != last_log_file:
            last_log_file = p
            lg = log_snapshot(p)
            if lg["result"] in ("win", "loss"):
                rec = dict(lg)
                rec.update({k: v for k, v in last_snap.items() if v})
                rows = load_history()
                if not any(r.get("run") == rec.get("run") for r in rows):
                    rows.append(rec)
                    save_history(rows)
                    print(f"[{time.strftime('%H:%M:%S')}] 已记录第 {rec.get('run')} 局")
                last_snap = {}
        time.sleep(1.0)


def main():
    args = sys.argv[1:]
    user_dir = ""
    if "--dir" in args:
        i = args.index("--dir")
        if i + 1 < len(args):
            user_dir = args[i + 1]
    if not user_dir:
        user_dir = default_dir()
    if not user_dir:
        print("找不到游戏数据目录")
        return
    if "--live" in args:
        cmd_live(user_dir)
    elif "--watch" in args:
        cmd_watch(user_dir)
    else:
        cmd_last(user_dir)


if __name__ == "__main__":
    main()
