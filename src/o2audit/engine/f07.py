"""F07 数值与日期：容量、净重/总重、可调高度、填充物百分比、正背面重量、30 天窗口。"""
from __future__ import annotations

import datetime as _dt
import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, parse_range
from ..normalize import number_of, quantity, to_grams, to_ml, parse_date


def _pkg_hit(ctx: Ctx, pattern: str, face: str | None = None):
    for material in ctx.package_photos or ctx.materials:
        if face and ctx.context(material).get("face_id") != face:
            continue
        hit = ctx.field(material, pattern)
        if hit:
            return material, hit
    return None, None


def r037(ctx: Ctx) -> Verdict:
    declared = ctx.meta.get("declared_capacity_ml")
    if declared is None:
        return ambiguous("申报未给出 declared_capacity_ml。")
    material, hit = _pkg_hit(ctx, r"^容量$")
    if hit is None:
        return ambiguous("未读到包装容量字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    parsed = quantity(hit.value)
    if not parsed:
        return ambiguous(f"容量「{hit.value}」不可解析。", [ctx.ev(material, hit.line)])
    num, unit = parsed
    ml = to_ml(num, unit)
    if ml is None:
        return reject(f"容量单位「{unit}」不允许，只允许 L 与 mL。", [ctx.ev(material, hit.line)],
                      "capacity_unit_invalid")
    if abs(ml - float(declared)) > 1e-9:
        return reject(f"包装容量 {ml:g}mL 与申报 {declared}mL 不一致。",
                      [ctx.ev(material, hit.line)], "capacity_mismatch")
    return pass_(f"包装容量与申报一致（{declared}mL）。", [ctx.ev(material, hit.line)])


def r038(ctx: Ctx) -> Verdict:
    material, net_hit = _pkg_hit(ctx, r"^净重$")
    _, gross_hit = _pkg_hit(ctx, r"^(总重|毛重)$")
    if net_hit is None or gross_hit is None:
        return ambiguous("未同时读到净重与总重字段。",
                         [ctx.ev(m) for m in ctx.package_photos[:1]])
    net = quantity(net_hit.value)
    gross = quantity(gross_hit.value)
    if not net or not gross:
        return ambiguous("净重或总重不可解析。", [ctx.ev(material, net_hit.line)])
    net_g = to_grams(*net)
    gross_g = to_grams(*gross)
    if net_g is None or gross_g is None:
        return reject("重量单位不允许，只允许 g 与 kg。", [ctx.ev(material, net_hit.line)],
                      "weight_unit_invalid")
    if net_g <= 0 or gross_g <= 0:
        return reject("净重与总重须为正数。", [ctx.ev(material, net_hit.line)], "weight_not_positive")
    if net_g > gross_g + 1e-9:
        return reject(f"净重 {net_g:g}g 大于总重 {gross_g:g}g。",
                      [ctx.ev(material, net_hit.line), ctx.ev(material, gross_hit.line)], "net_over_gross")
    return pass_(f"净重 {net_g:g}g 不大于总重 {gross_g:g}g。",
                 [ctx.ev(material, net_hit.line), ctx.ev(material, gross_hit.line)])


def r039(ctx: Ctx) -> Verdict:
    declared = ctx.meta.get("declared_height_cm")
    if declared is None:
        return ambiguous("申报未给出 declared_height_cm。")
    material, hit = _pkg_hit(ctx, r"^可调高度$")
    if hit is None:
        return ambiguous("未读到可调高度字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    span = parse_range(hit.value)
    if span is None:
        return ambiguous(f"可调高度「{hit.value}」无法解析为区间。", [ctx.ev(material, hit.line)])
    unit = "mm" if "mm" in hit.value.lower() else ("cm" if "cm" in hit.value.lower() else "")
    lo, hi = span
    if unit == "mm":
        lo, hi = lo / 10.0, hi / 10.0
    elif unit != "cm":
        return reject("可调高度单位不允许，只允许 cm 与 mm。", [ctx.ev(material, hit.line)],
                      "height_unit_invalid")
    if lo > hi:
        return reject("可调高度区间下界大于上界。", [ctx.ev(material, hit.line)], "range_inverted")
    if lo - 1e-9 <= float(declared) <= hi + 1e-9:
        return pass_(f"申报高度 {declared}cm 位于 {lo:g}–{hi:g}cm 区间内。", [ctx.ev(material, hit.line)])
    return reject(f"申报高度 {declared}cm 不在 {lo:g}–{hi:g}cm 区间内。",
                  [ctx.ev(material, hit.line)], "height_out_of_range")


def r040(ctx: Ctx) -> Verdict:
    material = None
    line = None
    for candidate in ctx.package_photos or ctx.materials:
        facts = ctx.facts_of(candidate)
        if not facts:
            continue
        for item in facts.lines:
            if "填充" in item.text and "%" in item.text:
                material, line = candidate, item
                break
        if line:
            break
    if line is None:
        return ambiguous("未读到练习填充物百分比说明。", [ctx.ev(ctx.materials[0])])
    values = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", line.text)]
    if not values:
        return ambiguous("填充物说明中未解析到百分比。", [ctx.ev(material, line)])
    if any(v < 0 or v > 100 for v in values):
        return reject("存在超出 0 至 100 范围的百分比。", [ctx.ev(material, line)], "percent_out_of_range")
    if len(values) < 3:
        return ambiguous(f"只读到 {len(values)} 个百分比，缺失值不能当作零。", [ctx.ev(material, line)])
    total = sum(values[:3])
    if abs(total - 100.0) > 1e-9:
        return reject(f"三类填充物百分比合计 {total:g}%，不等于 100%。",
                      [ctx.ev(material, line)], "percent_sum_invalid")
    return pass_(f"三类填充物百分比合计 100%（{total:g}%）。", [ctx.ev(material, line)])


def r041(ctx: Ctx) -> Verdict:
    def weight_for(face: str):
        for material in ctx.package_photos or ctx.materials:
            if ctx.context(material).get("face_id") != face:
                continue
            hit = ctx.field(material, r"^(标称重量|重量)$")
            if hit:
                return material, hit
        return None, None

    front_material, front = weight_for("front")
    back_material, back = weight_for("back")
    if front is None or back is None:
        missing_face = "背面" if back is None else "正面"
        return ambiguous(f"{missing_face}标称重量不可读，无法比较。",
                         [ctx.ev(front_material or ctx.materials[0])])
    f = quantity(front.value)
    b = quantity(back.value)
    if not f or not b:
        return ambiguous("标称重量不可解析。", [ctx.ev(front_material, front.line)])
    fg, bg = to_grams(*f), to_grams(*b)
    if fg is None or bg is None:
        return reject("标称重量单位不允许，只允许 g 与 kg。", [ctx.ev(front_material, front.line)],
                      "weight_unit_invalid")
    if fg <= 0 or bg <= 0:
        return reject("两个标称重量均须大于零。", [ctx.ev(front_material, front.line)], "weight_not_positive")
    larger = max(fg, bg)
    diff = abs(fg - bg)
    evidence = [ctx.ev(front_material, front.line), ctx.ev(back_material, back.line)]
    if diff <= larger * 0.01 + 1e-9:
        return pass_(f"正背面重量差 {diff:g}g 未超过较大值的 1%（{larger:g}g）。", evidence)
    return reject(f"正背面重量差 {diff:g}g 超过较大值 {larger:g}g 的 1%。", evidence, "weight_gap_exceeded")


def r042(ctx: Ctx) -> Verdict:
    production = ctx.meta.get("production_date")
    if not production:
        hit = ctx.first_field(r"^生产日期$")
        production = hit.value if hit else None
    produced = parse_date(production) if isinstance(production, str) else None
    if produced is None:
        return ambiguous("未读到合法生产日期，无法计算 30 天窗口。",
                         [ctx.ev(ctx.materials[0])], "production_date_unknown")
    if ctx.review_date is None:
        return ambiguous("缺少审核基准日期。")
    deadline = produced + _dt.timedelta(days=30)
    evidence = [ctx.ev(ctx.materials[0], fact=f"生产日 {produced.isoformat()}")] if ctx.materials else []
    if produced <= ctx.review_date <= deadline:
        return pass_(f"审核日 {ctx.review_date.isoformat()} 位于 {produced.isoformat()} 起 30 天内。",
                     evidence)
    return reject(f"审核日 {ctx.review_date.isoformat()} 不在生产日 {produced.isoformat()} 起 30 天内。",
                  evidence, "sampling_window_invalid")
