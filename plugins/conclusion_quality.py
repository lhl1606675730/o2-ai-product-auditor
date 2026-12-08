"""结论质量评估插件：直接复用协议 1.3.1 的公开口径（vendor/quality.py）。

指标口径与组织方评分器一致：重复/缺输出/多输出/非法结构都计入 invalid/missing/extraneous，
error 保留在分母但不计入正确数；空集合时 accuracy 等为 null 而不是 0。
"""
from __future__ import annotations

import os
import sys

_VENDOR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "vendor"))
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from quality import metric  # noqa: E402

PLUGIN_ID = "o2audit.conclusion_quality"
PLUGIN_VERSION = "1.3.0"
SCHEMA_VERSION = "1.3.1"


def evaluate(inputs, outputs, references, context):
    errors = []
    diagnostics = []
    if references is None:
        return {
            "plugin_id": PLUGIN_ID,
            "plugin_version": PLUGIN_VERSION,
            "input_schema_version": SCHEMA_VERSION,
            "metrics": {
                "accuracy": None,
                "machine_review_rate": None,
                "machine_accuracy": None,
                "applicability_accuracy": None,
                "label_only_accuracy": None,
                "quality": None,
            },
            "diagnostics": [],
            "errors": errors,
            "limitation": "references_required: 结论质量需要公开自评标签或组织方夹具，缺失时只报空值。",
        }
    report = metric(references, outputs, inputs)
    metrics = {
        "all": report["all"],
        "correct": report["correct"],
        "invalid": report["invalid"],
        "missing": report["missing"],
        "extraneous": report["extraneous"],
        "error": report["error"],
        "accuracy": report["accuracy"],
        "machine_review_rate": report["machine_review_rate"],
        "machine_accuracy": report["machine_accuracy"],
        "applicability_accuracy": report["applicability_accuracy"],
        "label_only_accuracy": report["label_only_accuracy"],
        "correct_decisive_coverage": report["correct_decisive_coverage"],
        "quality": report["quality"],
    }
    for unit_id, outcome in (report.get("outcomes") or {}).items():
        if outcome in ("invalid", "missing", "extraneous", "error"):
            diagnostics.append({"audit_unit_id": unit_id, "issue": outcome})
    if report.get("issues"):
        diagnostics.append({"issue": "input_issues", "detail": report["issues"]})
    return {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "input_schema_version": SCHEMA_VERSION,
        "metrics": metrics,
        "diagnostics": diagnostics,
        "errors": errors,
        "limitation": "只按协议标签与适用性联合判定；不评价理由文本的语义质量。",
    }
