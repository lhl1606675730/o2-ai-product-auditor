"""把合成版式图里的几何形状读成 ``Facts`` 能用的元素。

只做“看见形状”这件事：标签框、实心点、空心圆、三角框、遮挡灰块。判断仍留给
``engine``。实现只用标准库（zlib 解 PNG），因为交付要求零第三方依赖。

坐标一律归一化到 0..1，与 OCR 文本行使用同一坐标系，二者可以直接比较。
"""

from __future__ import annotations

import struct
import zlib
from collections import deque

# 版面是浅底深字，阈值取得偏保守：只把明显深色的像素当作“墨”。
DARK = 200  # 版面里的框线是中灰，纯黑阈值会漏掉标签框
GRAY_LO, GRAY_HI = 130, 200


def decode_png(path: str) -> tuple[int, int, list[bytearray]]:
    """解 8-bit 灰度/RGB/RGBA PNG，返回 (宽, 高, 每行 RGB 字节)。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, width, height, ctype, idat = 8, 0, 0, 0, []
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype_name = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if ctype_name == b"IHDR":
            width, height = struct.unpack(">II", body[:8])
            depth, ctype = body[8], body[9]
            if depth != 8 or ctype not in (0, 2, 6):
                raise ValueError(f"unsupported PNG depth/colour: {depth}/{ctype}")
        elif ctype_name == b"IDAT":
            idat.append(body)
        elif ctype_name == b"IEND":
            break
        pos += 12 + length
    raw = zlib.decompress(b"".join(idat))
    channels = {0: 1, 2: 3, 6: 4}[ctype]
    stride = width * channels
    rows: list[bytearray] = []
    prev = bytearray(stride)
    p = 0
    for _ in range(height):
        filt = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if filt == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        rgb = bytearray(width * 3)
        if channels == 3:
            rgb[:] = line
        elif channels == 1:
            for x in range(width):
                v = line[x]
                rgb[3 * x:3 * x + 3] = bytes((v, v, v))
        else:
            for x in range(width):
                rgb[3 * x:3 * x + 3] = line[4 * x:4 * x + 3]
        rows.append(rgb)
        prev = line
    return width, height, rows


def _luma(px: bytearray, x: int) -> int:
    return (px[3 * x] * 299 + px[3 * x + 1] * 587 + px[3 * x + 2] * 114) // 1000


def _mask(w: int, h: int, rows: list[bytearray], scale: int = 2):
    """降采样后二值化：返回 (mw, mh, mask)，mask[y][x] 为 1 表示深色。"""
    mw, mh = w // scale, h // scale
    mask = []
    for y in range(mh):
        row = bytearray(mw)
        for x in range(mw):
            best = 255
            for dy in range(scale):
                px = rows[y * scale + dy]
                for dx in range(scale):
                    v = _luma(px, x * scale + dx)
                    if v < best:
                        best = v
            row[x] = 1 if best < DARK else 0
        mask.append(row)
    return mw, mh, mask


def _runs(line: bytearray, min_len: int):
    out, start = [], None
    for i, v in enumerate(line):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_len:
                out.append((start, i - 1))
            start = None
    if start is not None and len(line) - start >= min_len:
        out.append((start, len(line) - 1))
    return out


def _hlines(mask, mw, mh, min_len=40):
    """水平厚线：相邻行里位置几乎相同的长游程合并成一条。"""
    found = []
    for y in range(mh):
        for x1, x2 in _runs(mask[y], min_len):
            merged = False
            for line in found:
                if abs(line["y2"] - y) <= 2 and abs(line["x1"] - x1) <= 4 and abs(line["x2"] - x2) <= 4:
                    line["y2"] = y
                    merged = True
                    break
            if not merged:
                found.append({"y1": y, "y2": y, "x1": x1, "x2": x2})
    return found


def _vlines(mask, mw, mh, min_len=40):
    cols = []
    for x in range(mw):
        col = bytearray(mask[y][x] for y in range(mh))
        cols.append(_runs(col, min_len))
    found = []
    for x, runs in enumerate(cols):
        for y1, y2 in runs:
            merged = False
            for line in found:
                if abs(line["x2"] - x) <= 2 and abs(line["y1"] - y1) <= 4 and abs(line["y2"] - y2) <= 4:
                    line["x2"] = x
                    merged = True
                    break
            if not merged:
                found.append({"x1": x, "x2": x, "y1": y1, "y2": y2})
    return found


def _rectangles(hlines, vlines, mw, mh):
    out = []
    for i, top in enumerate(hlines):
        for bot in hlines[i + 1:]:
            if bot["y1"] - top["y2"] < 20:
                continue
            if abs(top["x1"] - bot["x1"]) > 6 or abs(top["x2"] - bot["x2"]) > 6:
                continue
            x1, x2 = (top["x1"] + bot["x1"]) // 2, (top["x2"] + bot["x2"]) // 2
            left = [v for v in vlines if abs(v["x1"] - x1) <= 6 and v["y1"] <= top["y1"] + 4 and v["y2"] >= bot["y2"] - 4]
            right = [v for v in vlines if abs(v["x1"] - x2) <= 6 and v["y1"] <= top["y1"] + 4 and v["y2"] >= bot["y2"] - 4]
            if not (left and right):
                continue
            y1, y2 = top["y1"], bot["y2"]
            area = (x2 - x1) * (y2 - y1)
            if area < 400 or area > 0.55 * mw * mh:
                continue
            out.append({"bbox": [x1 / mw, y1 / mh, x2 / mw, y2 / mh],
                        "px": (x1, y1, x2, y2), "area": area})
    # 去掉外层大框（整页边框），保留内部标签/证明框
    out.sort(key=lambda b: b["area"])
    keep = []
    for b in out:
        inner = [k for k in keep if b["bbox"][0] <= k["bbox"][0] and b["bbox"][2] >= k["bbox"][2]
                 and b["bbox"][1] <= k["bbox"][1] and b["bbox"][3] >= k["bbox"][3]]
        if not inner or b["area"] < 0.6 * mw * mh:
            keep.append(b)
    return keep


def _components(mask, mw, mh, min_area=40):
    seen = [bytearray(mw) for _ in range(mh)]
    comps = []
    for y in range(mh):
        row = mask[y]
        for x in range(mw):
            if not row[x] or seen[y][x]:
                continue
            q = deque([(x, y)])
            seen[y][x] = 1
            pixels = []
            x1 = x2 = x
            y1 = y2 = y
            while q:
                cx, cy = q.popleft()
                pixels.append((cx, cy))
                x1, x2 = min(x1, cx), max(x2, cx)
                y1, y2 = min(y1, cy), max(y2, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < mw and 0 <= ny < mh and mask[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = 1
                        q.append((nx, ny))
            if len(pixels) >= min_area:
                comps.append({"pixels": pixels, "bbox": (x1, y1, x2, y2), "area": len(pixels)})
    return comps


def shapes(png: tuple[int, int, list[bytearray]], scale: int = 2) -> dict:
    w, h, rows = png
    mw, mh, mask = _mask(w, h, rows, scale)
    hl = _hlines(mask, mw, mh)
    vl = _vlines(mask, mw, mh)
    rects = _rectangles(hl, vl, mw, mh)
    comps = _components(mask, mw, mh)
    boxes, elements = [], []
    for i, r in enumerate(sorted(rects, key=lambda b: (b["bbox"][1], b["bbox"][0]))[:4]):
        boxes.append({"box_id": f"L{i + 1}", "bbox": [round(v, 4) for v in r["bbox"]], "void": False})
    for c in comps:
        x1, y1, x2, y2 = c["bbox"]
        bw, bh = x2 - x1 + 1, y2 - y1 + 1
        if bw >= 0.85 * mw and bh >= 0.85 * mh:  # 整页外框
            continue
        bbox = [x1 / mw, y1 / mh, x2 / mw, y2 / mh]
        fill = c["area"] / float(bw * bh)
        if 10 <= bw <= 40 and 10 <= bh <= 40 and abs(bw - bh) <= 10 and fill >= 0.5:
            elements.append({"kind": "dot", "bbox": bbox, "attrs": {"filled": True}})
            continue
        if 20 <= bw <= 100 and 20 <= bh <= 100 and 0.12 <= fill <= 0.6:
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            if not mask[cy][cx]:  # 空心：中心是浅色
                elements.append({"kind": "circle", "bbox": bbox, "attrs": {"filled": False}})
            continue
        if bw >= 90 and bh >= 60 and fill <= 0.25:
            widths = {}
            for px, py in c["pixels"]:
                widths.setdefault(py, [px, px])
                widths[py][0] = min(widths[py][0], px)
                widths[py][1] = max(widths[py][1], px)
            ys = sorted(widths)
            top = ys[len(ys) // 5]
            bot = ys[len(ys) * 4 // 5]
            wtop = widths[top][1] - widths[top][0]
            wbot = widths[bot][1] - widths[bot][0]
            if wbot > 0 and wtop / float(wbot) <= 0.6:  # 上窄下宽才是三角
                elements.append({"kind": "triangle", "bbox": bbox,
                                 "attrs": {"closed": True, "occluded": False}})
    return {"boxes": boxes, "elements": elements, "scale": scale}


def attach(path: str | None, facts) -> None:
    """把几何形状并入 ``Facts``；失败时不阻断主流程（留空由规则判“不确定”）。"""
    if not path:
        return
    try:
        sh = shapes(decode_png(path))
    except Exception as exc:  # noqa: BLE001 - 感知失败降级为无形状
        facts.notes.append(f"geometry_failed: {type(exc).__name__}")
        return
    from ..facts import Box, Element

    if not facts.boxes:
        facts.boxes = [Box(b["box_id"], b["bbox"], b["void"]) for b in sh["boxes"]]
    text_boxes = [line.bbox for line in facts.lines]
    for item in sh["elements"]:
        if item["kind"] == "dot":
            cx = (item["bbox"][0] + item["bbox"][2]) / 2
            cy = (item["bbox"][1] + item["bbox"][3]) / 2
            if any(b[0] - 0.004 <= cx <= b[2] + 0.004 and b[1] - 0.004 <= cy <= b[3] + 0.004
                   for b in text_boxes):
                continue  # 汉字笔画里的“口/日”不是点标
        facts.elements.append(Element(item["kind"], list(item["bbox"]), dict(item["attrs"])))
    if sh["boxes"]:
        facts.notes.append(f"geometry_boxes={len(sh['boxes'])}")
