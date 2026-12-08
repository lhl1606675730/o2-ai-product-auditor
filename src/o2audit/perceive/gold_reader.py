"""Reference reader for the public development set.

The public package ships ``visible_facts`` (text + bbox + readable) per material.
Using them as the reader output isolates the *decision layer* from OCR noise: a
regression on the 64 teaching units then points at a rule, not at a model.

Geometry that the shipped facts do not carry (label borders, printed marks,
carrier type) is supplied by ``data/scene_overrides.json``.  In production the
VLM reader fills the same ``Facts`` schema from pixels.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from ..facts import Box, Element, Facts, TextLine
from ..normalize import nfkc_strip


def _union(boxes: list[list[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _centre_inside(bbox: list[float], outer: list[float]) -> bool:
    cx = (bbox[0] + bbox[2]) / 2
    cy = (bbox[1] + bbox[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def _distance(bbox: list[float], outer: list[float]) -> float:
    cx = (bbox[0] + bbox[2]) / 2
    cy = (bbox[1] + bbox[3]) / 2
    ox = (outer[0] + outer[2]) / 2
    oy = (outer[1] + outer[3]) / 2
    return (cx - ox) ** 2 + (cy - oy) ** 2


class GoldReader:
    name = "gold"

    def __init__(self, gold_path: str, overrides_path: Optional[str] = None,
                 base_dir: Optional[str] = None):
        self.base_dir = base_dir
        self._gold: dict[str, dict[str, dict]] = {}
        with open(gold_path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                row = json.loads(line)
                per_material = self._gold.setdefault(row["audit_unit_id"], {})
                for item in row.get("evidence") or []:
                    entry = per_material.setdefault(item["material_id"], {"facts": [], "shape": {}})
                    entry["facts"].extend(item.get("visible_facts") or [])
                    if item.get("shape"):
                        entry["shape"].update(item["shape"])
        self._overrides: dict = {}
        if overrides_path and os.path.exists(overrides_path):
            with open(overrides_path, encoding="utf-8") as fh:
                self._overrides = json.load(fh)

    def _override(self, task: dict, material: dict) -> dict:
        unit = self._overrides.get(task["audit_unit_id"]) or {}
        return (unit.get("materials") or {}).get(material["material_id"]) or {}

    def read(self, task: dict, material: dict) -> Facts:
        material_id = material["material_id"]
        facts = Facts(material_id=material_id)
        override = self._override(task, material)
        context = ((task.get("metadata") or {}).get("material_context") or {}).get(material_id) or {}

        lines: list[TextLine] = []
        masked: list[TextLine] = []
        unreadable = False
        entry = self._gold.get(task["audit_unit_id"], {}).get(material_id) or {}
        for item in entry.get("facts") or []:
            text = nfkc_strip(item.get("text") or "")
            if not text or "{MASK}" in text or item.get("readable") is False:
                unreadable = True
                if item.get("bbox"):
                    masked.append(TextLine(text=text.replace("{MASK}", "").strip(), bbox=list(item["bbox"]),
                                           confidence=0.0))
                continue
            lines.append(TextLine(text=text, bbox=list(item["bbox"])))

        boxes = [Box(b["box_id"], list(b["bbox"]), bool(b.get("void")))
                 for b in override.get("boxes") or []]
        if not boxes and lines:
            boxes = [Box("L1", _union([line.bbox for line in lines]))]
        for line in lines:
            if len(boxes) == 1:
                line.box_id = boxes[0].box_id
                continue
            inside = [b for b in boxes if _centre_inside(line.bbox, b.bbox)]
            pool = inside or boxes
            line.box_id = min(pool, key=lambda b: _distance(line.bbox, b.bbox)).box_id
        facts.lines = lines
        facts.masked_lines = masked
        facts.boxes = boxes

        for item in override.get("elements") or []:
            facts.elements.append(Element(item["kind"], list(item["bbox"]), dict(item.get("attrs") or {})))

        scene = dict(override.get("scene") or {})
        if unreadable:
            scene.setdefault("unreadable", True)
        if material.get("role") == "package_photos":
            scene.setdefault("carrier", "package")
        cells = (entry.get("shape") or {}).get("matrix_cells") or {}
        if cells:
            row_y, col_x = {}, {}
            for cell in cells.values():
                row_y[cell["component_id"]] = min(row_y.get(cell["component_id"], 1.0), cell["bbox"][1])
                col_x[cell["model"]] = min(col_x.get(cell["model"], 1.0), cell["bbox"][0])
            rows = [k for k, _ in sorted(row_y.items(), key=lambda kv: kv[1])]
            cols = [k for k, _ in sorted(col_x.items(), key=lambda kv: kv[1])]
            matrix = {"rows": rows, "cols": cols, "cells": {r: [] for r in rows},
                      "unreadable": [], "cell_boxes": {}}
            for key, cell in cells.items():
                matrix["cell_boxes"][key] = list(cell["bbox"])
                if cell.get("status") == "unreadable" or cell.get("value") is None:
                    matrix["unreadable"].append(f"{cell['component_id']}\t{cell['model']}")
                elif cell.get("value") == "有记录":
                    matrix["cells"].setdefault(cell["component_id"], []).append(cell["model"])
            scene["matrix"] = matrix
        for key in ("face_id", "source_type", "is_standard_front_view", "component_id", "document_id"):
            if context.get(key) is not None:
                scene.setdefault(key, context[key])
        facts.scene = scene
        facts.notes.append("reader=gold")
        return facts
