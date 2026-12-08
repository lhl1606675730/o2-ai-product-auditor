"""Perception result schema.

A ``Facts`` object is what the perception layer hands to the rule engine.  It is
deliberately *dumb data*: text lines with boxes, geometric elements and a small
set of scene flags.  No rule logic lives here, which keeps the reader swappable
(a VLM today, an OCR pipeline or a fixture tomorrow) and makes every verdict
reproducible from the recorded facts.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .normalize import nfkc_strip

FIELD_RE = re.compile(r"^\s*(?P<key>[^:：]{1,14}?)\s*[:：]\s*(?P<value>.+?)\s*$")


@dataclass
class TextLine:
    text: str
    bbox: list[float]
    box_id: Optional[str] = None
    # 0.0-1.0; readers that cannot score confidence use 1.0 for transcribed text.
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"text": self.text, "bbox": list(self.bbox), "box_id": self.box_id,
                "confidence": self.confidence}


@dataclass
class Element:
    kind: str                       # circle | triangle | square | star | dot | line | sticker
    bbox: list[float]
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "bbox": list(self.bbox), "attrs": dict(self.attrs)}

    @property
    def cx(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def cy(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2


@dataclass
class Box:
    """A label / panel with a recognisable border.  ``void`` marks 作废."""
    box_id: str
    bbox: list[float]
    void: bool = False

    def to_dict(self) -> dict:
        return {"box_id": self.box_id, "bbox": list(self.bbox), "void": self.void}


@dataclass
class Facts:
    material_id: str
    lines: list[TextLine] = field(default_factory=list)
    elements: list[Element] = field(default_factory=list)
    boxes: list[Box] = field(default_factory=list)
    scene: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Regions whose text exists but cannot be read (occluded / blurred).  They
    # are kept out of ``lines`` so rules never parse a placeholder as a value,
    # but annotation still needs their box to evidence "unreadable".
    masked_lines: list[TextLine] = field(default_factory=list)

    # -- serialisation ---------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "material_id": self.material_id,
            "lines": [x.to_dict() for x in self.lines],
            "elements": [x.to_dict() for x in self.elements],
            "boxes": [x.to_dict() for x in self.boxes],
            "scene": dict(self.scene),
            "notes": list(self.notes),
            "masked_lines": [x.to_dict() for x in self.masked_lines],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Facts":
        return cls(
            material_id=data["material_id"],
            lines=[TextLine(**x) for x in data.get("lines", [])],
            elements=[Element(**x) for x in data.get("elements", [])],
            boxes=[Box(**x) for x in data.get("boxes", [])],
            scene=dict(data.get("scene", {})),
            notes=list(data.get("notes", [])),
            masked_lines=[TextLine(**x) for x in data.get("masked_lines", [])],
        )

    # -- text helpers ----------------------------------------------------
    def text(self, separator: str = "\n") -> str:
        return separator.join(line.text for line in self.lines)

    def find(self, pattern: str, flags: int = 0) -> list[TextLine]:
        rx = re.compile(pattern, flags)
        return [line for line in self.lines if rx.search(line.text)]

    def field(self, key_pattern: str, flags: int = 0) -> Optional[tuple[str, TextLine]]:
        """Return (value, line) for the first field whose label matches."""
        rx = re.compile(key_pattern, flags)
        for line in self.lines:
            match = FIELD_RE.match(line.text)
            if not match:
                continue
            key = nfkc_strip(match.group("key"))
            if rx.search(key):
                return nfkc_strip(match.group("value")), line
        return None

    def fields(self) -> dict[str, tuple[str, TextLine]]:
        out: dict[str, tuple[str, TextLine]] = {}
        for line in self.lines:
            match = FIELD_RE.match(line.text)
            if not match:
                continue
            key = nfkc_strip(match.group("key"))
            if key and key not in out:
                out[key] = (nfkc_strip(match.group("value")), line)
        return out

    def has(self, needle: str) -> bool:
        return any(needle in line.text for line in self.lines)

    def line_at(self, bbox: list[float]) -> Optional[TextLine]:
        for line in self.lines:
            if line.bbox == list(bbox):
                return line
        return None


def elements_of(facts: Facts, kind: str) -> list[Element]:
    return [el for el in facts.elements if el.kind == kind]


def contains(outer: Element, point: Element) -> bool:
    return outer.bbox[0] <= point.cx <= outer.bbox[2] and outer.bbox[1] <= point.cy <= outer.bbox[3]


def dump_many(items: Iterable[Facts]) -> list[dict]:
    return [f.to_dict() for f in items]


def load_many(path) -> dict[str, Facts]:
    out: dict[str, Facts] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                obj = Facts.from_dict(json.loads(line))
                out[obj.material_id] = obj
    return out
