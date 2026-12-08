"""Task -> prediction pipeline: perceive, decide, sanitise the protocol record."""
from __future__ import annotations

import os
import time
import traceback

from .engine import registry
from .engine.base import Ctx
from .facts import Facts


def _valid_bbox(bbox) -> bool:
    try:
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            return False
        x1, y1, x2, y2 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return False
    return 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0


class Pipeline:
    def __init__(self, reader, rule_meta: dict, artifact_version: str = "dev",
                 model_label: str = "o2audit-rules", cache=None):
        self.reader = reader
        self.rule_meta = rule_meta
        self.artifact_version = artifact_version
        self.model_label = model_label
        self.cache = cache

    # ------------------------------------------------------------------
    def perceive(self, task: dict) -> tuple[dict[str, Facts], list[str]]:
        """读取材料；读取失败的单元必须整体记为 error，不能拿空事实继续判。"""
        facts: dict[str, Facts] = {}
        errors: list[str] = []
        base_dir = getattr(self.reader, "base_dir", "") or ""
        for material in task.get("materials") or []:
            material_id = material["material_id"]
            key = None
            if self.cache is not None:
                rel = material.get("relative_path") or ""
                key = self.cache.key(os.path.join(base_dir, rel), material) if rel else None
                if key:
                    hit = self.cache.get(key)
                    if hit is not None:
                        self.cache.hits += 1
                        facts[material_id] = hit
                        continue
            try:
                facts[material_id] = self.reader.read(task, material)
                if key:
                    self.cache.put(key, facts[material_id])
            except Exception as exc:  # 工具失败是执行错误，不是“看不清”
                errors.append(f"{material_id}: {type(exc).__name__}: {exc}")
                facts[material_id] = Facts(material_id=material_id,
                                           notes=[f"reader_error: {type(exc).__name__}: {exc}"])
        return facts, errors

    def run(self, task: dict) -> dict:
        started = time.perf_counter()
        base = {
            "audit_unit_id": task.get("audit_unit_id"),
            "rule_id": task.get("rule_id"),
            "rule_version": task.get("rule_version"),
            "artifact_version": self.artifact_version,
            "trace_id": f"{task.get('audit_unit_id')}::{self.artifact_version}",
        }
        facts, reader_errors = self.perceive(task)
        if reader_errors:
            return {**base, "execution_status": "error", "label": None, "applicability": "unknown",
                    "reason_code": "reader_failed", "reason": "感知失败：" + "; ".join(reader_errors)[:500],
                    "evidence": [], "error_code": "reader_failed",
                    "latency_ms": int((time.perf_counter() - started) * 1000), "cost_units": None}
        meta = self.rule_meta.get(task.get("rule_id")) or {}
        try:
            verdict = registry.resolve(task["rule_id"])(Ctx(task, facts, meta))
        except KeyError as exc:
            return {**base, "execution_status": "error", "label": None, "applicability": "unknown",
                    "reason_code": "rule_not_implemented", "reason": str(exc),
                    "evidence": [], "error_code": "rule_not_implemented",
                    "latency_ms": int((time.perf_counter() - started) * 1000), "cost_units": None}
        except Exception as exc:
            return {**base, "execution_status": "error", "label": None, "applicability": "unknown",
                    "reason_code": "engine_exception", "reason": f"{type(exc).__name__}: {exc}",
                    "evidence": [], "error_code": "engine_exception",
                    "latency_ms": int((time.perf_counter() - started) * 1000), "cost_units": None}

        payload = verdict.to_dict()
        payload["evidence"] = self._sanitise_evidence(task, payload.get("evidence") or [])
        return {**base, "execution_status": "completed", **payload,
                "latency_ms": int((time.perf_counter() - started) * 1000), "cost_units": None}

    # ------------------------------------------------------------------
    @staticmethod
    def _sanitise_evidence(task: dict, evidence: list[dict]) -> list[dict]:
        pages = {m["material_id"]: int(m.get("page_index", 1)) for m in task.get("materials") or []}
        out: list[dict] = []
        seen = set()
        for item in evidence:
            material_id = item.get("material_id")
            if material_id not in pages:
                continue
            fact = (item.get("fact") or "").strip()
            if not fact:
                continue
            bbox = item.get("bbox")
            row = {"material_id": material_id, "page_index": pages[material_id], "fact": fact}
            if bbox and _valid_bbox(bbox):
                row["bbox"] = [round(float(v), 6) for v in bbox]
            key = (material_id, fact, tuple(row.get("bbox") or ()))
            if key in seen:
                continue
            seen.add(key)
            out.append(row)
            if len(out) >= 8:
                break
        return out
