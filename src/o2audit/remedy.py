"""整改建议：把“不通过/不确定”翻译成可执行动作。

设计原则：
- 只做“确定性翻译”，不调用模型、不自由发挥；
- 每条建议都带依据（reason_code + 证据事实），可回查；
- 区分“商家能改的”和“规则要澄清的”：后者不写成整改项，单列 `clarify_rule`。

动作类型：
  resupply        补材料/补拍（缺字段、缺面、不可读）
  correct_field   改字段值（不一致、格式错误）
  replace_material 换证明文件（作废、版本不符、超期）
  fix_layout      改版式/图形位置（点标、三角、附签）
  clarify_rule    规则口径未定义，转人工/规则 owner
"""

from __future__ import annotations

import re

# (匹配 reason_code 的正则, 动作类型, 优先级, 建议模板)
RULES = [
    (r"^rule_not_applicable$", None, 9, ""),
    (r"^all_requirements_met$", None, 9, ""),
    (r"undefined|unclear|smaller|ambiguous", "clarify_rule", 5,
     "规则口径未定义（{reason_code}）：转规则 owner 澄清，不计入商家整改"),
    (r"withdrawn|withdrawal_before_issue", "replace_material", 1,
     "证明文件已作废或作废日早于签发日：请更换为有效版本的证明文件"),
    (r"cert_.*(expired|out_of_range)|validity|date_out", "replace_material", 1,
     "证明文件有效期不覆盖审核日：请更换覆盖 {review_date} 的证明文件"),
    (r"unreadable|insufficient|blur|unclear_|unknown", "resupply", 1,
     "关键信息不可读：请补拍清晰、无遮挡的原图（同一字段、同一材料）"),
    (r"missing|absent|not_found", "resupply", 1,
     "缺少必要字段或材料：请补录/补拍 {field_hint}"),
    (r"^requirement_not_met$", "correct_field", 2,
     "存在明确未满足项：请按证据逐条修正（{fact}），修正后重新提交"),
    (r"component_missing", "resupply", 1,
     "缺少组件对应关系：请补充完整组件表（组件编号 + 型号）"),
    (r"different_labels|split|two_labels", "fix_layout", 2,
     "两个字段不在同一标签：请改为同一标签内呈现，或按规则改用外包装标签"),
    (r"mismatch|inconsistent|not_match|different|only_compatible|pair_", "correct_field", 2,
     "字段不一致：请把 {field_hint} 改为申报值 {declared}"),
    (r"copy_(case|format)|batch_(date|structure)|weight_gap|percent|capacity|gross", "correct_field", 2,
     "格式/数值不符合：请按规则修正 {field_hint}（当前：{fact}）"),
    (r"dot_|triangle|mark_|star|hollow", "fix_layout", 2,
     "图形标记不符合：请按规则修正标记的位置/数量/形状"),
    (r"package_unreadable|main_model", "resupply", 1,
     "主视图不清晰：请补拍包装正面完整实拍图"),
]


def _declared(task: dict) -> dict:
    meta = task.get("metadata") or {}
    return {k: v for k, v in meta.items() if v not in (None, "", [], {})}


def _field_hint(pred: dict) -> str:
    facts = " ".join(str(e.get("fact") or "") for e in (pred.get("evidence") or []))
    for key in ("材料编号", "型号", "批次号", "有效期", "净重", "毛重", "容量", "高度", "件数", "网址"):
        if key in facts:
            return key
    return "相关字段"


def _pick_declared(task: dict) -> str:
    meta = _declared(task)
    for key in ("declared_model", "declared_material_number", "declared_capacity_ml",
                "declared_height_cm", "declared_quantity"):
        if meta.get(key) not in (None, ""):
            return str(meta[key])
    return "申报值"


def suggest(task: dict, pred: dict) -> list[dict]:
    """返回按优先级排序的整改动作；pass/not_applicable 返回空列表。"""
    label = pred.get("label")
    if pred.get("execution_status") == "error":
        return [{"priority": 1, "action_type": "resupply",
                 "text": "该单元执行失败（" + str(pred.get("error_code")) + "）：请修复读取/材料后重跑",
                 "basis": "error"}]
    if label not in ("reject", "ambiguous"):
        return []
    code = str(pred.get("reason_code") or "")
    facts = [str(e.get("fact") or "") for e in (pred.get("evidence") or [])]
    actions = []
    for pattern, action_type, priority, template in RULES:
        if action_type is None or not re.search(pattern, code, re.I):
            continue
        text = template.format(reason_code=code, field_hint=_field_hint(pred),
                               declared=_pick_declared(task),
                               fact=facts[0] if facts else "见证据",
                               review_date=(task.get("review_date") or ""))
        actions.append({"priority": priority, "action_type": action_type,
                        "text": text, "basis": code})
        break
    if not actions:
        actions.append({"priority": 4, "action_type": "clarify_rule",
                        "text": "未匹配到标准整改模板（" + code + "）：转人工复核",
                        "basis": code})
    if label == "ambiguous" and all(a["action_type"] == "clarify_rule" for a in actions):
        actions.append({"priority": 3, "action_type": "resupply",
                        "text": "若能补齐清晰材料/消除冲突，可重新提交；否则转人工",
                        "basis": code})
    return sorted(actions, key=lambda a: a["priority"])
