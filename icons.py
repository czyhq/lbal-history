#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从游戏 pck 里抠出符号/道具图标（游戏内贴图是 WebP 包在 .stex 里）。

用法：
    from icons import IconStore
    store = IconStore()          # 自动找 pck
    store.png("cat")             # 返回缓存好的 png 路径，没有则 None
    store.png("swear_jar")
"""

import os
import io
import struct
import json

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "icons")

def _steam_roots():
    """依次返回可能的 Steam 根目录。"""
    roots = []

    # 1) 环境变量直接指定 pck
    env = os.environ.get("LBAL_PCK")
    if env and os.path.isfile(env):
        yield ("__pck__", env)

    # 2) 本地 config.json 里的 pck
    cfg_path = os.path.join(HERE, "config.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            p = (cfg.get("pck") or "").strip()
            if p and os.path.isfile(p):
                yield ("__pck__", p)
        except Exception:
            pass

    # 3) 注册表里的 Steam 安装路径
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            p = winreg.QueryValueEx(k, "SteamPath")[0]
            if p:
                roots.append(p.replace("/", "\\"))
    except Exception:
        pass

    # 4) 常见安装位置
    roots += [
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\Steam",
        r"D:\SteamLibrary",
        r"E:\Steam",
        r"E:\SteamLibrary",
        r"F:\SteamLibrary",
    ]
    for r in roots:
        yield ("__root__", r)


def find_pck():
    """找游戏 pck：环境变量 → config.json → Steam 注册表/库目录 → 常见路径。"""
    import re
    for kind, value in _steam_roots():
        if kind == "__pck__":
            return value
        root = value
        candidates = [os.path.join(root, "steamapps", "common",
                                   "Luck be a Landlord", "Luck be a Landlord.pck")]
        vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                txt = open(vdf, encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lib = m.group(1).replace("\\\\", "\\")
                    candidates.append(os.path.join(lib, "steamapps", "common",
                                                   "Luck be a Landlord", "Luck be a Landlord.pck"))
            except Exception:
                pass
        for c in candidates:
            if os.path.isfile(c):
                return c
    return None


class IconStore:
    """把 pck 里的 .stex（WebP）转成 png 缓存，按类型名取。"""

    def __init__(self, pck_path=None):
        self.pck_path = pck_path or find_pck()
        self._index = None      # name -> (offset, size)
        self._blobs = None
        self._data = None

    # ---------- pck ----------
    def _load_index(self):
        if self._index is not None:
            return
        self._index = {}
        if not self.pck_path or not os.path.isfile(self.pck_path):
            return
        data = open(self.pck_path, "rb").read()
        self._data = data
        pos = 4 + 16 + 64
        count, = struct.unpack_from("<I", data, pos)
        pos += 4
        for _ in range(count):
            ln, = struct.unpack_from("<I", data, pos)
            pos += 4
            path = data[pos:pos + ln].rstrip(b"\x00").decode("utf-8", "ignore")
            pos += ln
            off, size = struct.unpack_from("<QQ", data, pos)
            pos += 16 + 16
            if not path.endswith(".stex") or "/.import/" not in path:
                continue
            base = path.rsplit("/", 1)[-1]
            if "-L." in base:      # 有些是低分辨率变体，跳过
                continue
            name = base.split(".png-")[0]
            self._index.setdefault(name, (off, size))

    def _webp_bytes(self, name):
        self._load_index()
        if name not in self._index:
            return None
        off, size = self._index[name]
        blob = self._data[off:off + size]
        i = blob.find(b"RIFF")
        if i < 0:
            return None
        return blob[i:]

    # ---------- png ----------
    def png(self, name, size=None):
        """返回 png 缓存路径。size 只影响缓存文件名，不缩放内容。"""
        if not name:
            return None
        os.makedirs(CACHE_DIR, exist_ok=True)
        target = os.path.join(CACHE_DIR, f"{name}.png")
        if os.path.isfile(target):
            return target
        raw = self._webp_bytes(name)
        if not raw:
            return None
        try:
            from PIL import Image
        except ImportError:
            return None
        try:
            img = Image.open(io.BytesIO(raw))
            img = img.convert("RGBA")
            img.save(target)
            return target
        except Exception:
            return None

    def empty_png(self):
        """24x24 的空位图：一个空心圆，尺寸和符号图标一致，保证基线对齐。"""
        target = os.path.join(CACHE_DIR, "__empty_v5__.png")
        if os.path.isfile(target):
            return target
        os.makedirs(CACHE_DIR, exist_ok=True)
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            return None
        img = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([7, 7, 17, 17], outline=(150, 150, 162, 255), width=2)
        img.save(target)
        return target

    def prebuild(self, names, progress=None):
        """批量生成，返回 成功数。"""
        ok = 0
        for i, n in enumerate(names):
            if self.png(n):
                ok += 1
            if progress and i % 20 == 0:
                progress(i, len(names))
        return ok


if __name__ == "__main__":
    store = IconStore()
    print("pck:", store.pck_path)
    store._load_index()
    print("图标数:", len(store._index))
    for n in ("coin", "cat", "sun", "swear_jar", "pearl", "cherry"):
        print(" ", n, "->", store.png(n))
