"""Windows OCR reader: turns a photographed page into :class:`Facts` without a model API.

The reader shells out to ``tools/winocr.ps1`` (Windows.Media.Ocr, zh-Hans-CN), then
rebuilds readable lines: OCR splits CJK into single characters and often puts the
label and its value on separate lines, so the post-processing joins characters,
merges "label only" lines with the following value line and repairs the separator
glyphs this renderer produces ("．" for "-").

Geometry (label boxes, shapes, matrix) is intentionally left empty: rules that need
it fall back to ``ambiguous`` instead of guessing.  Fill it in once a geometry
detector is calibrated; the Facts schema does not change.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unicodedata
from typing import Optional

from ..facts import Box, Element, Facts, TextLine
from .geometry import attach as attach_shapes

_PS1 = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))), "tools", "winocr.ps1")
SCRIPT = _PS1

_JUNK_PREFIX = ("档案", "运输记录", "批次备注", "练习资料", "证明文件", "包装资料", "第", "共")

_HEADER_SOURCE = [
    ("包装资料", "photo"), ("证明文件", "certificate"), ("附签", "tag"),
    ("实拍", "photo"), ("产品实拍", "photo"),
]
_FACE = [("正面", "front"), ("背面", "back"), ("侧面", "side"),
         ("顶部", "top"), ("底部", "bottom"), ("开口面", "opening")]

# labels that the renderer puts on their own line, with the value on the next line
_KEY_WORDS = (
    "型号", "主型号", "兼容型号", "覆盖型号", "材料编号", "批次号", "批号", "序列号",
    "有效起始日", "有效截止日", "有效期", "生产日期", "标称重量", "净含量", "毛重",
    "容量", "额定容量", "申报型号", "版本", "文件版本", "组件编号", "组件", "数量",
    "件数", "地址", "网址", "产品名称", "品名", "执行标准", "生产商", "委托方",
)


def _join_words(words: list[dict]) -> str:
    """Join OCR words: no space inside CJK runs, a space between Latin words."""
    out = ""
    for word in words:
        text = word.get("text", "")
        if not text:
            continue
        if not out:
            out = text
            continue
        prev = out[-1]
        cjk_prev = "\u4e00" <= prev <= "\u9fff"
        cjk_cur = "\u4e00" <= text[0] <= "\u9fff"
        need_space = not (cjk_prev or cjk_cur) and prev not in "：:（(【[、，,"
        out += (" " if need_space else "") + text
    return out


def _clean(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("\u3000", " ").strip()
    s = re.sub(r"^[。·•\.\s]+", "", s)
    # this renderer's hyphen is read back as a full-width period, usually padded with spaces
    s = re.sub(r"\s*[.．·]\s*", ".", s)
    s = re.sub(r"(?<=\d)\s+(?=\d)", "", s)          # "1 2" -> "12"
    s = re.sub(r"(?<=[A-Za-z])\s+(?=\d)", "", s)    # "KI 1" -> "KI1"
    s = re.sub(r"(?<=\d)\s+(?=(?:kg|g|ml|mL|L|cm|mm|件|个|套)\b)", "", s)
    s = re.sub(r"\b(\d{4})\.(\d{2})\.(\d{2})\b", r"\1-\2-\3", s)   # dates
    s = re.sub(r"\b([A-Z]{2,})\.(?=\d)", r"\1-", s)                # QLAB.753826
    s = re.sub(r"\b(\d{6,})\.(?=\d)", r"\1-", s)                   # 20320229.753
    # OCR sometimes renders the key/value colon as a middle dot at 2x
    s = re.sub(r"^([\u4e00-\u9fff]{1,14})[·•．]\s*(.+)$", r"\1：\2", s)
    # ... or as an ASCII/full-width period straight after the CJK key ("主型号.EDU-753")
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s*[.．。]\s*(?=[A-Za-z0-9])", "：", s)
    s = re.sub(r"(?<=[A-Za-z])\s+(?=[A-Za-z]{1,2}\b)", "", s)   # "Keep d ry" -> "Keep dry"
    s = re.sub(r"\s*([：:])\s*", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _bbox(words: list[dict]) -> list[float]:
    xs1 = [w["x1"] for w in words]
    ys1 = [w["y1"] for w in words]
    xs2 = [w["x2"] for w in words]
    ys2 = [w["y2"] for w in words]
    return [min(xs1), min(ys1), max(xs2), max(ys2)]


def _looks_like_key(text: str) -> bool:
    bare = re.sub(r"[：:\s]", "", text)
    if not bare or len(bare) > 10:
        return False
    if not any(k in bare for k in _KEY_WORDS):
        return False
    return not re.search(r"[0-9A-Za-z]", bare)


def _row_pair(lines: list[dict]) -> list[dict]:
    """Pair a bare label with the value printed to its right on the same row.

    Two-column certificates are read by OCR as "材料编号 / 覆盖型号 / ..." then the
    values, so sequential merging cannot recover the pairs; the word boxes can.
    """
    keys = [i for i, line in enumerate(lines) if _looks_like_key(line["text"])]
    paired: dict[int, int] = {}
    used: set[int] = set()
    for i in keys:
        k = lines[i]
        kx2, ky1, ky2 = k["bbox"][2], k["bbox"][1], k["bbox"][3]
        best: tuple[float, int] | None = None
        for j, line in enumerate(lines):
            if j == i or j in used or _looks_like_key(line["text"]):
                continue
            x1, y1, x2, y2 = line["bbox"]
            if x1 < kx2 - 0.01:
                continue
            overlap = min(ky2, y2) - max(ky1, y1)
            height = min(ky2 - ky1, y2 - y1)
            if height <= 0 or overlap < 0.6 * height:
                continue
            gap = x1 - kx2
            if best is None or gap < best[0]:
                best = (gap, j)
        if best is not None:
            paired[i] = best[1]
            used.add(best[1])
    out: list[dict] = []
    for i, line in enumerate(lines):
        if i in used:
            continue
        j = paired.get(i)
        if j is None:
            out.append(line)
            continue
        v = lines[j]
        bbox = [min(line["bbox"][0], v["bbox"][0]), min(line["bbox"][1], v["bbox"][1]),
                max(line["bbox"][2], v["bbox"][2]), max(line["bbox"][3], v["bbox"][3])]
        out.append({"text": f"{line['text'].rstrip('：:')}：{v['text']}", "bbox": bbox})
    return out


def ocr_page(path: str) -> list[dict]:
    out = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _PS1, "-Path", path, "-Scale", "2"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "").strip().splitlines()[0][:300] if out.stderr else "winocr failed")
    payload = json.loads(out.stdout)
    lines = []
    for raw in payload.get("lines", []):
        words = raw.get("words") or []
        text = _clean(_join_words(words))
        if not text:
            continue
        bbox = _bbox(words) if words else [0.0, 0.0, 0.0, 0.0]
        lines.append({"text": text, "bbox": bbox})
    lines = _row_pair(lines)
    # fallback: a bare label followed by its value on the next readable line
    merged: list[dict] = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        nxt = None
        if _looks_like_key(cur["text"]):
            for j in range(i + 1, min(i + 4, len(lines))):
                cand = lines[j]
                if any(cand["text"].startswith(junk) for junk in _JUNK_PREFIX):
                    continue
                nxt = cand
                break
        if nxt is not None:
            value = re.sub(r"^[：:]+", "", nxt["text"]).strip()
            if value and not _looks_like_key(value) and len(value) <= 48:
                b = [min(cur["bbox"][0], nxt["bbox"][0]), min(cur["bbox"][1], nxt["bbox"][1]),
                     max(cur["bbox"][2], nxt["bbox"][2]), max(cur["bbox"][3], nxt["bbox"][3])]
                merged.append({"text": f"{cur['text'].rstrip('：:')}：{value}", "bbox": b})
                i = j + 1
                continue
        merged.append(cur)
        i += 1
    return merged


class WinOcrReader:
    name = "winocr"
    base_dir: Optional[str] = None

    def __init__(self) -> None:
        self._cache: dict[str, list[dict]] = {}
        self._warned = False

    @classmethod
    def available(cls) -> bool:
        """本机能不能用 Windows.Media.Ocr：脚本在、且在 Windows 上。"""
        return sys.platform == "win32" and os.path.exists(SCRIPT)

    def _path(self, material: dict) -> str:
        rel = str(material.get("relative_path") or "").replace("/", os.sep)
        if self.base_dir:
            return os.path.normpath(os.path.join(self.base_dir, rel))
        return rel

    def read(self, task: dict, material: dict) -> Facts:
        material_id = material["material_id"]
        path = self._path(material)
        if not os.path.exists(path):
            raise FileNotFoundError(f"材料缺失：{material.get('relative_path')}")
        if path not in self._cache:
            self._cache[path] = ocr_page(path)
        facts = Facts(material_id=material_id)
        facts.lines = [TextLine(text=row["text"], bbox=row["bbox"], confidence=0.9) for row in self._cache[path]]
        facts.notes.append("reader=winocr")
        attach_shapes(path, facts)
        if len(facts.boxes) > 1:
            for line in facts.lines:
                cx = (line.bbox[0] + line.bbox[2]) / 2
                cy = (line.bbox[1] + line.bbox[3]) / 2
                inside = [b for b in facts.boxes
                          if b.bbox[0] <= cx <= b.bbox[2] and b.bbox[1] <= cy <= b.bbox[3]]
                if inside:
                    line.box_id = inside[0].box_id
        scene: dict = {}
        for text, source in _HEADER_SOURCE:
            if any(text in line.text for line in facts.lines[:4]):
                scene["source_type"] = source
                break
        for text, face in _FACE:
            if any(text in line.text for line in facts.lines[:4]):
                scene["face_id"] = face
                break
        if scene.get("source_type") == "certificate":
            for line in facts.lines:
                m = re.search(r"第\s*(\d+)\s*页", line.text)
                if m:
                    scene["page_no"] = int(m.group(1))
        facts.scene = scene
        return facts
