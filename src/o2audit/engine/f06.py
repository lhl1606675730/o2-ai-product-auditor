"""F06 固定文案：练习声明、室内/室外冲突、组装步骤、可拆卸条件、干燥提示、倒置提示。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, has_any


def _all_text(ctx: Ctx, role: str | None = None) -> str:
    mats = ctx.materials_with_role(role) if role else ctx.materials
    return "\n".join(ctx.text(m) for m in mats)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def r031(ctx: Ctx) -> Verdict:
    text = _compact(_all_text(ctx))
    if "仅供练习使用" in text:
        return pass_("包装完整出现「仅供练习使用」。", [ctx.ev(ctx.materials[0], fact="仅供练习使用")])
    if "练习用" in text or "练习使用" in text:
        return reject("包装只写「练习用/练习使用」，缺少完整六字声明。",
                      [ctx.ev(ctx.materials[0], fact="练习用")], "declaration_incomplete")
    return reject("包装未出现「仅供练习使用」六字声明。", [ctx.ev(ctx.materials[0])],
                  "declaration_missing")


def r032(ctx: Ctx) -> Verdict:
    text = _compact(_all_text(ctx))
    indoor = "仅供室内使用" in text
    outdoor = "适合室外长期放置" in text
    if not indoor:
        return na("包装未出现「仅供室内使用」，本条不施加约束。", [ctx.ev(ctx.materials[0])])
    if outdoor:
        return reject("同一包装同时出现「仅供室内使用」与「适合室外长期放置」。",
                      [ctx.ev(ctx.materials[0], fact="两句同时可见")], "conflicting_usage_copy")
    return pass_("仅有「仅供室内使用」，未出现室外长期放置表述。", [ctx.ev(ctx.materials[0])])


def r033(ctx: Ctx) -> Verdict:
    text = _compact(_all_text(ctx))
    steps = ["连接底座", "固定主体", "检查连接"]
    if not any(step in text for step in steps):
        return ambiguous("未读到组装说明。", [ctx.ev(ctx.materials[0])])
    positions = []
    for index, step in enumerate(steps, start=1):
        pattern = rf"{index}\s*[\.、:：]?\s*{step}"
        match = re.search(pattern, text)
        if not match:
            if step in text:
                return reject(f"步骤「{step}」缺少正确编号或顺序。", [ctx.ev(ctx.materials[0])],
                              "step_order_invalid")
            return reject(f"组装说明缺少步骤「{index} {step}」。", [ctx.ev(ctx.materials[0])],
                          "step_missing")
        positions.append(match.start())
    if positions != sorted(positions) or len(set(positions)) != 3:
        return reject("组装步骤次序颠倒或编号重复。", [ctx.ev(ctx.materials[0])], "step_order_invalid")
    return pass_("组装说明按 1→2→3 顺序列出三个步骤。", [ctx.ev(ctx.materials[0])])


def r034(ctx: Ctx) -> Verdict:
    if not (ctx.scenario.get("can_disassemble_in_storage") or ctx.meta.get("declared_detachable")):
        return na("申报未声明可在收纳状态拆卸，本规则不适用。")
    text = _compact(_all_text(ctx))
    a = "使用时不可拆卸" in text
    b = "收纳时可拆卸" in text
    if a and b:
        return pass_("同时给出「使用时不可拆卸」与「收纳时可拆卸」。", [ctx.ev(ctx.materials[0])])
    missing = [x for x, ok in (("使用时不可拆卸", a), ("收纳时可拆卸", b)) if not ok]
    return reject("缺少条件：" + "、".join(missing) + "。", [ctx.ev(ctx.materials[0])],
                  "detach_condition_missing")


def r035(ctx: Ctx) -> Verdict:
    mode = ctx.meta.get("language_mode")
    if mode not in ("中文", "英文", "双语"):
        return ambiguous("language_mode 未给出或无法识别，无法核对固定警示语。")
    text = "\n".join(ctx.text(m) for m in ctx.materials)
    compact = _compact(text)
    need = []
    if mode in ("中文", "双语"):
        need.append(("保持干燥", "保持干燥" in compact))
    if mode in ("英文", "双语"):
        # 允许排版空白差异，大小写必须精确（R035）
        need.append(("Keep dry", re.search(r"Keep[ \t]*dry", text) is not None))
    missing = [x for x, ok in need if not ok]
    if missing:
        if "Keep dry" in missing and re.search(r"keep[ \t]*dry", text):
            return reject("英文警示语大小写与指定文案不一致（须精确匹配 Keep dry）。",
                          [ctx.ev(ctx.materials[0])], "copy_case_mismatch")
        return reject("缺少指定警示语：" + "、".join(missing) + "。", [ctx.ev(ctx.materials[0])],
                      "copy_missing")
    return pass_(f"{mode}模式下指定警示语齐全。", [ctx.ev(ctx.materials[0])])


def r036(ctx: Ctx) -> Verdict:
    text = _compact(_all_text(ctx))
    if "请勿倒置" in text:
        return pass_("包装出现「请勿倒置」。", [ctx.ev(ctx.materials[0], fact="请勿倒置")])
    if "倒置" in text:
        return reject("只出现「请倒置/倒置」，缺少否定词「勿」。", [ctx.ev(ctx.materials[0])],
                      "negation_missing")
    if ctx.scene_flag(ctx.materials[0] if ctx.materials else None, "unreadable"):
        return ambiguous("倒置提示区域不可辨，无法确认否定词。", [ctx.ev(ctx.materials[0])],
                         "copy_unreadable")
    return na("包装未出现倒置提示，本条不施加约束。", [ctx.ev(ctx.materials[0])])
