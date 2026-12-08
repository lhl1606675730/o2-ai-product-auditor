"""结论自检插件：不重新判案，只检查“结论本身是否自洽、证据是否站得住”。

这是给每条结论附的体检单，全部是确定性检查，毫秒级、零模型调用：

1. 必填字段齐全、枚举合法；
2. `error` 必须是 label=null 且带 error_code，`completed` 不能是 null；
3. `reject` 必须至少有一条证据；`pass` 在需要视觉证据的规则上也必须有证据；
4. `ambiguous` 必须给出 reason_code，且不能是占位值；
5. 证据项必须指向本任务真实存在的材料，页码、bbox、事实文本合法；
6. 同一单元不能重复输出。

输出里既给总通过率，也给每一类检查的失败数与示例，方便直接定位。
"""

from __future__ import annotations

LABELS = {"pass", "reject", "ambiguous"}
APPLICABILITY = {"applicable", "not_applicable", "unknown"}
REQUIRED = ("audit_unit_id", "rule_id", "rule_version", "execution_status", "label",
            "applicability", "reason_code", "reason", "evidence", "artifact_version",
            "trace_id", "latency_ms", "cost_units")
# 这些规则允许“没有视觉证据”：适用性未知/不适用、没有材料，或规则本身就是“缺什么”。
NO_VISUAL_EVIDENCE_RULES = {"R002", "R006", "R019", "R022", "R024", "R030", "R059"}


def _bbox_ok(value) -> bool:
    try:
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            return False
        x1, y1, x2, y2 = (float(v) for v in value)
    except (TypeError, ValueError):
        return False
    return 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0


def evaluate(inputs, outputs, references=None, context=None):
    tasks = {t.get("audit_unit_id"): t for t in (inputs or [])}
    violations = []
    checks = {"required_fields": 0, "enums": 0, "error_shape": 0, "reject_evidence": 0,
              "pass_evidence": 0, "ambiguous_reason": 0, "evidence_shape": 0, "unique": 0}
    seen = set()

    def bad(kind, uid, detail):
        checks[kind] = checks.get(kind, 0) + 1
        violations.append({"check": kind, "audit_unit_id": uid, "detail": detail})

    for row in outputs or []:
        uid = row.get("audit_unit_id")
        missing = [key for key in REQUIRED if key not in row]
        if missing:
            bad("required_fields", uid, "缺少字段：" + ",".join(missing))
            continue
        if uid in seen:
            bad("unique", uid, "同一单元重复输出")
        seen.add(uid)

        label = row.get("label")
        status = row.get("execution_status")
        applicability = row.get("applicability")
        if label not in LABELS and label is not None:
            bad("enums", uid, f"非法 label={label!r}")
        if applicability not in APPLICABILITY:
            bad("enums", uid, f"非法 applicability={applicability!r}")

        if status == "error":
            if label is not None or not row.get("error_code"):
                bad("error_shape", uid, "error 必须 label=null 且带 error_code")
            continue
        if status != "completed":
            bad("error_shape", uid, f"未知 execution_status={status!r}")
            continue
        if label is None:
            bad("error_shape", uid, "completed 但 label=null")
            continue

        evidence = row.get("evidence") or []
        task = tasks.get(uid) or {}
        materials = {m.get("material_id") for m in (task.get("materials") or [])}

        if label == "reject" and not evidence:
            bad("reject_evidence", uid, "reject 没有任何证据")
        if label == "pass" and applicability == "applicable" and not evidence:
            if row.get("rule_id") not in NO_VISUAL_EVIDENCE_RULES:
                bad("pass_evidence", uid, "pass 缺少证据")
        if label == "ambiguous":
            code = (row.get("reason_code") or "").strip()
            if not code or code in {"reference", "unknown", "none"}:
                bad("ambiguous_reason", uid, f"ambiguous 的 reason_code 不具体：{code!r}")

        for item in evidence:
            if not isinstance(item, dict):
                bad("evidence_shape", uid, "证据项不是对象")
                continue
            mid = item.get("material_id")
            if mid not in materials:
                bad("evidence_shape", uid, f"证据引用了不存在的材料 {mid!r}")
            page = item.get("page_index")
            if not isinstance(page, int) or page < 1:
                bad("evidence_shape", uid, f"page_index 非法：{page!r}")
            if not str(item.get("fact") or "").strip():
                bad("evidence_shape", uid, "fact 为空")
            if "bbox" in item and item["bbox"] is not None and not _bbox_ok(item["bbox"]):
                bad("evidence_shape", uid, f"bbox 非法：{item['bbox']!r}")

    total = len(outputs or [])
    bad_units = len({v["audit_unit_id"] for v in violations})
    metrics = {
        "units": total,
        "clean_units": total - bad_units,
        "clean_rate": round((total - bad_units) / total, 4) if total else 0.0,
        "violations": len(violations),
    }
    diagnostics = [{"code": "check_failed", "count": n, "check": k}
                   for k, n in checks.items() if n]
    return {"metrics": metrics, "diagnostics": diagnostics, "violations": violations[:200]}
