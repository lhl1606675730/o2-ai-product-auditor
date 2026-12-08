"""证据依据评估插件：结构可回查 + 内容可支撑（grounded）两层分开报告。

- 结构层：材料/页码是否存在于输入、bbox 是否为合法归一化框、是否重复、fact 是否为空。
- 内容层：fact 是否能在该材料的可见内容（references 的 visible_facts）中找到支撑；
  只报告分项，不因文件存在就宣称 grounded。
"""
from __future__ import annotations

import json
import os
import sys
import unicodedata

_VENDOR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "vendor"))
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from contracts import bbox_ok  # noqa: E402

PLUGIN_ID = "o2audit.evidence_grounding"
PLUGIN_VERSION = "1.3.0"
SCHEMA_VERSION = "1.3.1"

LABELS = ("pass", "reject", "ambiguous")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def _squash(text: str) -> str:
    return "".join(ch for ch in _norm(text).lower() if ch.isalnum())


_TOKENS = __import__("re").compile(r"[a-z0-9][a-z0-9\-]{2,}|\d{4}-\d{2}-\d{2}")


def _supported(needle: str, corpus: list[str]) -> bool:
    """一条 fact 是否被该材料的可见内容支撑：整句包含、或其中全部标识性 token 可见。"""
    if not corpus:
        return False
    nm = _squash(needle)
    if not nm:
        return False
    for text in corpus:
        cm = _squash(text)
        if nm in cm or cm in nm:
            return True
    tokens = _TOKENS.findall(_norm(needle).lower())
    tokens = [t for t in tokens if t not in {"editable", "visible"}]
    if not tokens:
        return False
    joined = " ".join(_squash(t) for t in corpus)
    return all(_TOKENS.search(t) and _squash(t) in joined for t in tokens)


def _index(inputs):
    return {t["audit_unit_id"]: t for t in inputs or [] if isinstance(t, dict)}


def _visible(references):
    """unit -> material -> list[normalized visible fact text]."""
    table = {}
    for row in references or []:
        if not isinstance(row, dict):
            continue
        per = table.setdefault(row.get("audit_unit_id"), {})
        for item in row.get("evidence") or []:
            bucket = per.setdefault(item.get("material_id"), [])
            for fact in item.get("visible_facts") or []:
                if fact.get("text") and fact.get("readable") is not False:
                    bucket.append(_norm(fact["text"]))
    return table


def evaluate(inputs, outputs, references, context):
    tasks = _index(inputs)
    visible = _visible(references)
    errors = []
    diagnostics = []
    total = valid = 0
    missing_ref = bad_bbox = duplicate = blank_fact = 0
    facts_total = facts_grounded = assertions = 0
    units_without = []
    seen_global = set()
    for row in outputs or []:
        if not isinstance(row, dict):
            continue
        unit_id = row.get("audit_unit_id")
        task = tasks.get(unit_id)
        if task is None:
            continue
        pages = {(m["material_id"], int(m.get("page_index", 1))) for m in task.get("materials") or []}
        evidence = row.get("evidence") or []
        if not evidence:
            units_without.append(unit_id)
            continue
        seen = set()
        for ref in evidence:
            total += 1
            ok = True
            if not isinstance(ref, dict):
                missing_ref += 1
                continue
            material_id = ref.get("material_id")
            page = ref.get("page_index")
            fact = ref.get("fact")
            if (material_id, page) not in pages:
                missing_ref += 1
                ok = False
                diagnostics.append({"audit_unit_id": unit_id, "issue": "ref_not_in_input",
                                    "material_id": material_id, "page_index": page})
            if "bbox" in ref and not bbox_ok(ref.get("bbox")):
                bad_bbox += 1
                ok = False
                diagnostics.append({"audit_unit_id": unit_id, "issue": "bad_bbox",
                                    "material_id": material_id, "bbox": ref.get("bbox")})
            if not isinstance(fact, str) or not fact.strip():
                blank_fact += 1
                ok = False
            encoded = json.dumps(ref, sort_keys=True, ensure_ascii=False)
            if encoded in seen:
                duplicate += 1
                ok = False
            seen.add(encoded)
            seen_global.add(encoded)
            if ok:
                valid += 1
            if isinstance(fact, str) and fact.strip():
                if not _TOKENS.search(_norm(fact).lower()):
                    assertions += 1
                    continue
                facts_total += 1
                corpus = visible.get(unit_id, {}).get(material_id) or []
                if _supported(fact, corpus):
                    facts_grounded += 1
                else:
                    diagnostics.append({"audit_unit_id": unit_id, "issue": "fact_not_supported",
                                        "material_id": material_id, "fact": fact})
    metrics = {
        "evidence_refs": total,
        "evidence_refs_valid": valid,
        "evidence_refs_missing_material": missing_ref,
        "evidence_refs_bad_bbox": bad_bbox,
        "evidence_refs_duplicate": duplicate,
        "evidence_facts": facts_total,
        "evidence_facts_grounded": facts_grounded,
        "conclusion_assertions": assertions,
        "grounded_rate": (facts_grounded / facts_total) if facts_total else None,
        "units_without_evidence": len(units_without),
    }
    if references is None:
        metrics["grounded_rate"] = None
        metrics["evidence_facts_grounded"] = None
        diagnostics.append({"issue": "content_check_skipped",
                            "detail": "未提供 references：只做结构可回查，不做内容支撑判定。"})
    return {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "input_schema_version": SCHEMA_VERSION,
        "metrics": metrics,
        "diagnostics": diagnostics,
        "errors": errors,
        "limitation": "内容层只做可见文本匹配，不判断证据是否足以支撑结论（充分性仍由结论插件与人工复核负责）。",
    }
