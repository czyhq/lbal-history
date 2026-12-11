#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从本机安装的《Luck be a Landlord》里提取游戏图标，生成 app.png / app.ico。

用法：
    python 提取图标.py

说明：
    发布包里默认带的是**自制占位图标**（不包含游戏美术资源）。
    想用游戏原版图标，在你自己的机器上运行本脚本即可——图标只生成到本地，不会被上传。
"""

import io
import os
import struct
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def read_pck_index(pck_path):
    """返回 {资源路径: (offset, size)}。"""
    data = open(pck_path, "rb").read()
    if data[:4] != b"GDPC":
        raise ValueError("不是有效的 Godot pck 文件")
    pos = 4 + 16 + 64
    count, = struct.unpack_from("<I", data, pos)
    pos += 4
    files = {}
    for _ in range(count):
        ln, = struct.unpack_from("<I", data, pos)
        pos += 4
        path = data[pos:pos + ln].rstrip(b"\x00").decode("utf-8", "ignore")
        pos += ln
        off, size = struct.unpack_from("<QQ", data, pos)
        pos += 16 + 16
        files[path] = (off, size)
    return data, files


def bmp_frame(img):
    """ICO 里的 DIB 帧（BITMAPINFOHEADER + BGRA + AND 掩码）。"""
    w, h = img.size
    px = img.load()
    rows = []
    for y in range(h - 1, -1, -1):
        row = bytearray()
        for x in range(w):
            r, g, b, a = px[x, y]
            row += bytes((b, g, r, a))
        rows.append(bytes(row))
    xor = b"".join(rows)
    mask = b"\x00" * (((w + 31) // 32) * 4 * h)
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0)
    return header + xor + mask


def write_ico(path, image):
    """16~128 用 BMP 帧，256 用 PNG 帧（兼容性最好）。"""
    sizes_small = [16, 24, 32, 48, 64, 128]
    frames = [(s, bmp_frame(image.resize((s, s), Image.NEAREST))) for s in sizes_small]
    buf = io.BytesIO()
    image.resize((256, 256), Image.NEAREST).save(buf, format="PNG")
    frames.append((256, buf.getvalue()))

    out = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
    offset = 6 + 16 * len(frames)
    for s, data in frames:
        ww = 0 if s >= 256 else s
        out += struct.pack("<BBBBHHII", ww, ww, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _, data in frames:
        out += data
    open(path, "wb").write(out)


def main():
    import icons
    pck = icons.find_pck()
    if not pck:
        print("没找到游戏 pck。请确认游戏已安装，或在 config.json 里填 \"pck\": \"完整路径\"。")
        return 1

    print("pck:", pck)
    data, files = read_pck_index(pck)
    off, size = files["res://icon.png"]
    img = Image.open(io.BytesIO(data[off:off + size])).convert("RGBA")

    img.resize((256, 256), Image.NEAREST).save(os.path.join(HERE, "app.png"))
    write_ico(os.path.join(HERE, "app.ico"), img)
    print("已生成 app.png / app.ico（%dx%d）" % img.size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
