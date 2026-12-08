"""Text / identifier / date / quantity normalisation shared by every rule.

Rules of thumb (from 规则总则 3.0):
  * text      -> NFKC + strip, case preserved
  * model id  -> NFKC + strip, latin case-folded, half-width spaces and hyphens dropped
  * material  -> NFKC + strip only (case sensitive, hyphens significant)
"""
from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from typing import Optional, Tuple

_DASHES = {"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212"}
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
NUM_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(%|kg|g|ml|l|cm|mm|件|个|支|套)?")
#: 材料编号格式：QLAB- 加恰好 6 位数字（B001 / R013 / R049）
ID_RE = re.compile(r"^QLAB-\d{6}$")
#: 批次号格式：真实日期 YYYYMMDD + '-' + 3 位流水（R014）
BATCH_RE = re.compile(r"^(\d{8})-(\d{3})$")
#: 形态完整的日期串（是否真实存在由 parse_date 判断）
DATE_TEXT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def nfkc_strip(value) -> str:
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def norm_model(value) -> str:
    """Model comparison key: case-insensitive, no half-width space, no hyphen."""
    text = nfkc_strip(value).casefold()
    return text.replace(" ", "").replace("-", "")


def norm_id(value) -> str:
    return nfkc_strip(value)


def parse_date(value) -> Optional[_dt.date]:
    """Strict YYYY-MM-DD that exists in the Gregorian calendar."""
    if value is None or not isinstance(value, str):
        return None
    match = _DATE_RE.match(nfkc_strip(value))
    if not match:
        return None
    year, month, day = (int(x) for x in match.groups())
    try:
        return _dt.date(year, month, day)
    except ValueError:
        return None


def parse_ymd(value) -> Optional[_dt.date]:
    """Compact YYYYMMDD used by batch numbers."""
    if value is None:
        return None
    text = nfkc_strip(str(value))
    if not re.fullmatch(r"\d{8}", text):
        return None
    return parse_date(f"{text[:4]}-{text[4:6]}-{text[6:]}")


def number_of(value) -> Optional[float]:
    """First number in a string. Returns None when absent."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if value is None:
        return None
    match = NUM_RE.search(nfkc_strip(str(value)))
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def quantity(value) -> Optional[Tuple[float, str]]:
    """(number, unit) where unit is lower-cased, '' when absent."""
    if value is None:
        return None
    match = NUM_RE.search(nfkc_strip(str(value)))
    if not match:
        return None
    try:
        num = float(match.group(1))
    except ValueError:
        return None
    return num, (match.group(2) or "").lower()


def to_grams(num: float, unit: str) -> Optional[float]:
    unit = (unit or "").lower()
    if unit == "g":
        return num
    if unit == "kg":
        return num * 1000.0
    return None


def to_ml(num: float, unit: str) -> Optional[float]:
    unit = (unit or "").lower()
    if unit == "ml":
        return num
    if unit == "l":
        return num * 1000.0
    return None


def to_cm(num: float, unit: str) -> Optional[float]:
    unit = (unit or "").lower()
    if unit == "cm":
        return num
    if unit == "mm":
        return num / 10.0
    return None


def is_int_text(value) -> bool:
    text = nfkc_strip(value)
    return bool(re.fullmatch(r"[+-]?\d+", text))


def int_of(value) -> Optional[int]:
    text = nfkc_strip(value)
    if not re.fullmatch(r"[+-]?\d+", text):
        return None
    return int(text)


def contains_sequence(text: str, needles: list[str]) -> bool:
    """All needles appear in order (substring order), used for step sequences."""
    pos = 0
    for needle in needles:
        idx = text.find(needle, pos)
        if idx < 0:
            return False
        pos = idx + len(needle)
    return True
