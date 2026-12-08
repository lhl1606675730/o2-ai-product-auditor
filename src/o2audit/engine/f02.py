"""F02 身份与型号：型号匹配、套装组件、序列号、主/兼容型号、替代关系、0/1 字符身份。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, same_model, merge_evidence
from ..normalize import nfkc_strip, norm_model


def _pkg(ctx):
    return ctx.package_photos or ctx.materials


def _occluded(ctx, material, line) -> bool:
    facts = ctx.facts_of(material)
    if not facts:
        return False
    for box in facts.scene.get("occluders") or []:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        if not (box[2] <= line.bbox[0] or box[0] >= line.bbox[2] or box[3] <= line.bbox[1] or box[1] >= line.bbox[3]):
            return True
    return False


def r007(ctx: Ctx) -> Verdict:
    materials = _pkg(ctx)
    if not materials:
        return ambiguous("未提交包装材料，无法核对型号。")
    declared = ctx.declared_model()
    hits = [h for h in (ctx.field(m, r"^型号$") for m in materials) if h]
    if not hits:
        complete = any(ctx.scene_flag(m, "label_complete") is not False for m in materials)
        if complete:
            return reject("包装标签完整可见区域内没有型号字段。", [ctx.ev(m) for m in materials[:1]],
                          "model_field_missing")
        return ambiguous("无法确认包装标签是否完整，型号字段可能被裁切。", [ctx.ev(materials[0])])
    hit = hits[0]
    material = next(m for m in materials if m["material_id"] == hit.material_id)
    if not hit.value:
        return ambiguous("型号字段存在但内容不可读。", [ctx.ev(material, hit.line)], "model_unreadable")
    if not declared:
        return ambiguous("申报未声明型号，无法比对。", [ctx.ev(material, hit.line)])
    if _occluded(ctx, material, hit.line):
        return ambiguous("型号区域被遮挡，无法确认完整型号。", [ctx.ev(material, hit.line)])
    if not same_model(hit.value, declared):
        return reject(f"包装型号「{hit.value}」与申报型号「{declared}」不一致。",
                      [ctx.ev(material, hit.line)], "model_mismatch")
    return pass_(f"包装型号与申报一致（{declared}）。", [ctx.ev(material, hit.line)])


def r008(ctx: Ctx) -> Verdict:
    declared = ctx.meta.get("declared_component_models")
    if not declared:
        return ambiguous("申报未给出套装组件型号清单。")
    materials = _pkg(ctx)
    listed: list[str] = []
    source = None
    for material in materials:
        facts = ctx.facts_of(material)
        if not facts:
            continue
        for line in facts.lines:
            match = re.match(r"^\s*(组件型号|套装型号|内含型号|组件)\s*[:：]\s*(.+)$", line.text)
            if match:
                listed = [x for x in re.split(r"[、,，;；/\s]+", match.group(2)) if x]
                source = (material, line)
                break
        if listed:
            break
    if not listed:
        return ambiguous("包装未给出可读的组件型号列表。", [ctx.ev(materials[0])] if materials else [])
    material, line = source
    declared_keys = {norm_model(x) for x in declared}
    listed_keys = {norm_model(x) for x in listed}
    missing = declared_keys - listed_keys
    extra = listed_keys - declared_keys
    if missing or extra:
        detail = []
        if missing:
            detail.append("缺少 " + "、".join(sorted(missing)))
        if extra:
            detail.append("多出 " + "、".join(sorted(extra)))
        return reject("套装组件型号集合与申报不一致：" + "；".join(detail) + "。",
                      [ctx.ev(material, line)], "component_set_mismatch")
    return pass_("套装组件型号集合与申报一致。", [ctx.ev(material, line)])


def r009(ctx: Ctx) -> Verdict:
    if not ctx.scenario.get("independent_sale"):
        return na("申报不是独立销售的多件商品，本规则不适用。")
    serials: list[tuple[str, object]] = []
    for material in ctx.materials:
        hit = ctx.field(material, r"^序列号$")
        if hit:
            serials.append((hit.value, ctx.ev(material, hit.line)))
    if not serials:
        return ambiguous("未读到任何序列号，无法核对独立销售商品。", [ctx.ev(ctx.materials[0])])
    values = [s for s, _ in serials]
    if any(not v for v in values):
        return ambiguous("存在不可读的序列号。", [e for _, e in serials])
    if len(set(values)) != len(values):
        return reject("多件商品的序列号存在重复。", [e for _, e in serials], "serial_duplicate")
    quantity = ctx.meta.get("declared_quantity")
    if isinstance(quantity, int) and len(values) < quantity:
        return reject(f"申报 {quantity} 件，仅读到 {len(values)} 个序列号。", [e for _, e in serials],
                      "serial_missing")
    return pass_("各件商品序列号可读且互不相同。", [e for _, e in serials])


def r010(ctx: Ctx) -> Verdict:
    declared = ctx.declared_model()
    materials = _pkg(ctx)
    if not materials:
        return ambiguous("未提交包装材料。")
    main = None
    compat = None
    for material in materials:
        main = main or ctx.field(material, r"^主型号$")
        compat = compat or ctx.field(material, r"^兼容型号$")
        if main:
            break
    if main is None:
        if compat is not None:
            return ambiguous("包装只有兼容型号字段，主型号不清，不能用兼容型号补全。",
                             [ctx.ev(next(m for m in materials if m["material_id"] == compat.material_id),
                                     compat.line)], "main_model_unclear")
        return ambiguous("包装未给出可读的主型号字段。", [ctx.ev(materials[0])])
    material = next(m for m in materials if m["material_id"] == main.material_id)
    if not main.value:
        return ambiguous("主型号字段内容不可读。", [ctx.ev(material, main.line)])
    if not declared:
        return ambiguous("申报未声明型号。", [ctx.ev(material, main.line)])
    if not same_model(main.value, declared):
        return reject(f"申报型号「{declared}」只出现在兼容型号列表，与主型号「{main.value}」不匹配。",
                      [ctx.ev(material, main.line)], "declared_is_only_compatible")
    return pass_(f"申报型号与主型号一致（{declared}）。", [ctx.ev(material, main.line)])


def r011(ctx: Ctx) -> Verdict:
    old = nfkc_strip(ctx.meta.get("old_model") or "")
    declared = ctx.declared_model()
    if not old:
        return na("申报未使用 old_model，本规则不适用。")
    if not declared:
        return ambiguous("申报未声明新型号，无法核对替代关系。")
    for material in ctx.cert_pages:
        facts = ctx.facts_of(material)
        if not facts:
            continue
        for line in facts.lines:
            text = line.text
            if old.casefold() in text.casefold() and declared.casefold() in text.casefold():
                marker = any(k in text for k in ("→", "->", "替代", "取代", "替换", "变更为"))
                if marker:
                    return pass_(f"证明文件写明 {old} → {declared} 的替代关系。", [ctx.ev(material, line)],
                                 "replacement_verified")
    for material in ctx.cert_pages:
        facts = ctx.facts_of(material)
        if facts and facts.has(old) and facts.has(declared):
            return reject("证明文件同时列出两个型号，但未写明一对一替代关系。",
                          [ctx.ev(material)], "replacement_not_stated")
    return ambiguous("无法在证明文件中确认 old_model 到新型号的替代关系。",
                     [ctx.ev(m) for m in ctx.cert_pages[:1]])


def r012(ctx: Ctx) -> Verdict:
    declared = ctx.declared_model()
    if not declared or not re.search(r"[01]", declared):
        return na("申报型号不含数字 0 或 1，本规则不适用。")
    materials = _pkg(ctx)
    hit = next((h for h in (ctx.field(m, r"^型号$") for m in materials) if h), None)
    if hit is None:
        return ambiguous("未读到包装型号，无法核对字符身份。", [ctx.ev(materials[0])] if materials else [])
    material = next(m for m in materials if m["material_id"] == hit.material_id)
    if ctx.scene_flag(material, "ambiguous_glyphs") or ctx.scene_flag(material, "unreadable"):
        return ambiguous("图像无法区分 0/O 或 1/I，不能按字符身份核对。", [ctx.ev(material, hit.line)])
    got = hit.value
    if len(got) == len(declared):
        for a, b in zip(declared, got):
            if a in "01" and b in "OI":
                return reject(f"型号将数字 {a} 写成字母 {b}，不接受字母替代数字。",
                              [ctx.ev(material, hit.line)], "glyph_substitution")
    if not same_model(got, declared):
        return reject(f"包装型号「{got}」与申报「{declared}」字符不一致。",
                      [ctx.ev(material, hit.line)], "model_mismatch")
    return pass_("型号字符身份与申报一致。", [ctx.ev(material, hit.line)])
