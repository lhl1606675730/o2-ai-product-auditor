"""F10 条件适用与语义缺口：充电提示、内含物、编号载体、版本前缀、规则冲突、较小包装。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, same_id
from ..normalize import nfkc_strip, parse_date, is_int_text, int_of


def r055(ctx: Ctx) -> Verdict:
    category = ctx.meta.get("category")
    power = ctx.meta.get("power_mode")
    if category is None or power is None:
        return ambiguous("category 或 power_mode 缺失，无法判断本条适用性。")
    if category != "桌面灯" or power != "可充电":
        return na(f"类别「{category}」/供电「{power}」不属于桌面灯且可充电的组合，本条不适用。",
                  [ctx.ev(ctx.materials[0])] if ctx.materials else [])
    text = "\n".join(ctx.text(m) for m in ctx.materials)
    compact = re.sub(r"\s+", "", text)
    if "充电前阅读说明" in compact:
        return pass_("包装包含「充电前阅读说明」。", [ctx.ev(ctx.materials[0], fact="充电前阅读说明")])
    return reject("可充电桌面灯包装缺少「充电前阅读说明」。", [ctx.ev(ctx.materials[0])],
                  "charging_notice_missing")


def r056(ctx: Ctx) -> Verdict:
    quantity = ctx.meta.get("declared_quantity")
    if quantity is None:
        return ambiguous("declared_quantity 缺失，无法判断本条适用性。")
    if isinstance(quantity, bool):
        return ambiguous("declared_quantity 类型异常。")
    if isinstance(quantity, str) and not is_int_text(quantity):
        return ambiguous("declared_quantity 不是正整数。")
    value = int_of(str(quantity)) if not isinstance(quantity, int) else quantity
    if value is None or value <= 0:
        return ambiguous("declared_quantity 不是正整数。")
    if value == 1:
        return na("申报数量为 1，本条不适用。", [ctx.ev(ctx.materials[0])] if ctx.materials else [])
    text = "\n".join(ctx.text(m) for m in ctx.materials)
    compact = re.sub(r"\s+", "", text)
    if "内含物" in compact:
        return pass_("包装包含「内含物」清单。", [ctx.ev(ctx.materials[0], fact="内含物")])
    return reject("申报数量大于 1，但包装没有「内含物」清单。", [ctx.ev(ctx.materials[0])],
                  "contents_list_missing")


def r057(ctx: Ctx) -> Verdict:
    id_hit = None
    tag_hit = None
    for material in ctx.materials:
        hit = ctx.field(material, r"^材料编号$")
        if not hit:
            continue
        carrier = ctx.context(material).get("carrier") or ctx.scene_flag(material, "carrier")
        if carrier == "tag":
            tag_hit = (material, hit)
        else:
            id_hit = (material, hit)
    if id_hit and (id_hit[0], id_hit[1]):
        carrier = ctx.context(id_hit[0]).get("carrier") or ctx.scene_flag(id_hit[0], "carrier")
        if carrier in (None, "package", "unknown"):
            if carrier == "unknown":
                return ambiguous("无法确认材料编号是否直接位于包装上。", [ctx.ev(id_hit[0], id_hit[1].line)])
            return pass_("材料编号在包装上完整可见。", [ctx.ev(id_hit[0], id_hit[1].line)])
    if tag_hit:
        connected = ctx.scene_flag(tag_hit[0], "tag_connected")
        if connected is True:
            return pass_("材料编号位于固定附签，连接关系清晰。", [ctx.ev(tag_hit[0], tag_hit[1].line)])
        if connected is False:
            return reject("附签脱离载体，连接关系不成立。", [ctx.ev(tag_hit[0], tag_hit[1].line)],
                          "tag_not_fixed")
        return ambiguous("无法确认附签是否固定在包装上。", [ctx.ev(tag_hit[0], tag_hit[1].line)])
    return ambiguous("未读到材料编号，无法判断载体方案。", [ctx.ev(ctx.materials[0])] if ctx.materials else [])


def r058(ctx: Ctx) -> Verdict:
    production = ctx.meta.get("production_date")
    hit = ctx.first_field(r"^生产日期$")
    if not production and hit:
        production = hit.value
    produced = parse_date(production) if isinstance(production, str) else None
    if produced is None:
        return ambiguous("未读到合法生产日期，无法选择版本前缀。",
                         [ctx.ev(ctx.materials[0])] if ctx.materials else [])
    declared = ctx.declared_model()
    if not declared:
        return ambiguous("申报未声明型号。")
    want = "OLD-" if produced < parse_date("2026-01-01") else "NEW-"
    if declared.startswith(want):
        return pass_(f"生产日 {produced.isoformat()} 要求 {want} 前缀，申报型号符合。",
                     [ctx.ev(ctx.materials[0], fact=declared)])
    other = "NEW-" if want == "OLD-" else "OLD-"
    if declared.startswith(other):
        return reject(f"生产日 {produced.isoformat()} 要求 {want} 前缀，申报为 {other}。",
                      [ctx.ev(ctx.materials[0], fact=declared)], "version_prefix_mismatch")
    return reject(f"申报型号缺少 {want} 前缀。", [ctx.ev(ctx.materials[0], fact=declared)],
                  "version_prefix_mismatch")


def r059(ctx: Ctx) -> Verdict:
    text = "\n".join(ctx.text(m) for m in ctx.materials)
    is_practice = bool(ctx.scenario.get("is_practice_box")) or "练习盒" in text or "仅供练习" in text
    if not is_practice:
        return na("材料不是练习盒，本条不适用。", [ctx.ev(ctx.materials[0])] if ctx.materials else [])
    version = str(ctx.scenario.get("declared_color_version") or ctx.meta.get("declared_color_name") or "")
    material = ctx.package_photos[0] if ctx.package_photos else (ctx.materials[0] if ctx.materials else None)
    facts = ctx.facts_of(material) if material else None
    circles = [e for e in (facts.elements if facts else []) if e.kind == "circle"]
    has_circle = bool(circles)
    if "蓝" in version:
        return ambiguous("本条同时要求蓝色练习盒正面展示空心圆、又要求不得出现空心圆，"
                         "两条为同级要求且未指定优先级；" + ("画面存在空心圆。" if has_circle else "画面无空心圆。"),
                         [ctx.ev(material, fact="空心圆" if has_circle else "无空心圆")] if material else [],
                         "rule_internal_conflict")
    if has_circle:
        return pass_("练习盒正面展示空心圆。", [ctx.ev(material, fact="空心圆")])
    return reject("练习盒正面未展示空心圆。", [ctx.ev(material, fact="无空心圆")] if material else [],
                  "circle_missing")


def r060(ctx: Ctx) -> Verdict:
    materials = ctx.package_photos or ctx.materials
    if not materials:
        return ambiguous("未提交包装材料。")
    pkg_hit = None
    tag_hit = None
    for material in materials:
        hit = ctx.field(material, r"^型号$")
        if not hit:
            continue
        carrier = ctx.context(material).get("carrier") or ctx.scene_flag(material, "carrier")
        if carrier == "tag":
            tag_hit = (material, hit)
        else:
            pkg_hit = (material, hit)
    if pkg_hit:
        return pass_("型号直接位于外包装上，不依赖「较小」的定义。", [ctx.ev(pkg_hit[0], pkg_hit[1].line)])
    if tag_hit:
        return ambiguous("型号仅出现在附签上；规则与任务均未定义「较小」的尺寸范围，无法判定是否允许。",
                         [ctx.ev(tag_hit[0], tag_hit[1].line)], "smaller_undefined")
    unreadable = any(ctx.scene_flag(m, "unreadable") for m in materials)
    if unreadable:
        return ambiguous("包装型号区域不可读，无法确认型号所在位置。",
                         [ctx.ev(materials[0])], "package_unreadable")
    return reject("外包装与附签上均未读到型号。", [ctx.ev(materials[0])], "model_absent")
