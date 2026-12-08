"""F03 字段格式：材料编号、批次号、件数、支持地址、启用/截止日、双语名称。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na
from ..normalize import nfkc_strip, parse_date, int_of

ID_RE = re.compile(r"^QLAB-\d{6}$")
BATCH_RE = re.compile(r"^(\d{8})-(\d{3})$")
URL_RE = re.compile(r"^https://(?P<host>[^/\s:]+)(:\d+)?(/\S*)?$")


def _pkg_field(ctx: Ctx, pattern: str):
    for material in ctx.package_photos or ctx.materials:
        hit = ctx.field(material, pattern)
        if hit:
            return material, hit
    return None, None


def _occluded(ctx, material, hit) -> bool:
    facts = ctx.facts_of(material)
    if not facts:
        return False
    for box in facts.scene.get("occluders") or []:
        if isinstance(box, (list, tuple)) and len(box) == 4:
            if not (box[2] <= hit.line.bbox[0] or box[0] >= hit.line.bbox[2]
                    or box[3] <= hit.line.bbox[1] or box[1] >= hit.line.bbox[3]):
                return True
    return False


def r013(ctx: Ctx) -> Verdict:
    material, hit = _pkg_field(ctx, r"^材料编号$")
    if hit is None:
        return ambiguous("未读到包装材料编号字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    if not hit.value:
        return ambiguous("材料编号字段内容不可读。", [ctx.ev(material, hit.line)])
    if not ID_RE.match(hit.value):
        return reject(f"材料编号「{hit.value}」不符合大写 QLAB- 加恰好 6 位数字的格式。",
                      [ctx.ev(material, hit.line)], "id_format_invalid")
    return pass_(f"材料编号格式正确（{hit.value}）。", [ctx.ev(material, hit.line)])


def r014(ctx: Ctx) -> Verdict:
    material, hit = _pkg_field(ctx, r"^批次号$")
    if hit is None:
        return ambiguous("未读到包装批次号字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    if _occluded(ctx, material, hit):
        return ambiguous("批次号区域被遮挡，目标不可读。", [ctx.ev(material, hit.line)], "batch_unreadable")
    if not hit.value:
        return ambiguous("批次号字段内容不可读。", [ctx.ev(material, hit.line)], "batch_unreadable")
    match = BATCH_RE.match(hit.value)
    if not match:
        return reject(f"批次号「{hit.value}」不是 YYYYMMDD-三位流水号 结构。",
                      [ctx.ev(material, hit.line)], "batch_structure_invalid")
    if parse_date(f"{match.group(1)[:4]}-{match.group(1)[4:6]}-{match.group(1)[6:]}") is None:
        return reject(f"批次号日期段「{match.group(1)}」不是真实公历日期。",
                      [ctx.ev(material, hit.line)], "batch_date_invalid")
    return pass_(f"批次号结构合法（{hit.value}）。", [ctx.ev(material, hit.line)])


def r015(ctx: Ctx) -> Verdict:
    material, hit = _pkg_field(ctx, r"^件数$")
    if hit is None:
        return ambiguous("未读到件数字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    value = nfkc_strip(hit.value)
    match = re.fullmatch(r"(\d+)\s*件", value)
    if not match:
        return reject(f"件数「{value}」不是「正整数+件」格式。", [ctx.ev(material, hit.line)],
                      "quantity_format_invalid")
    if int(match.group(1)) <= 0:
        return reject("件数必须为正整数。", [ctx.ev(material, hit.line)], "quantity_not_positive")
    return pass_(f"件数格式正确（{value}）。", [ctx.ev(material, hit.line)])


def r016(ctx: Ctx) -> Verdict:
    material, hit = _pkg_field(ctx, r"^(支持地址|地址)$")
    if hit is None:
        for m in ctx.package_photos or ctx.materials:
            facts = ctx.facts_of(m)
            if facts and (facts.scene.get("has_qr") or any("二维码" in l.text for l in facts.lines)):
                return reject("包装只印二维码，没有可见的地址文字。", [ctx.ev(m)], "url_absent")
        return ambiguous("未读到支持地址字段。", [ctx.ev(m) for m in ctx.package_photos[:1]])
    value = nfkc_strip(hit.value)
    match = URL_RE.match(value)
    if not match or not match.group("host"):
        return reject(f"支持地址「{value}」未以 https:// 开头或缺少主机名。",
                      [ctx.ev(material, hit.line)], "url_invalid")
    return pass_(f"支持地址格式正确（{value}）。", [ctx.ev(material, hit.line)])


def r017(ctx: Ctx) -> Verdict:
    start = ctx.first_field(r"^启用日$")
    end = ctx.first_field(r"^截止日$")
    if start is None or end is None:
        present = start or end
        if present is None:
            return ambiguous("未读到启用日/截止日字段。", [ctx.ev(ctx.materials[0])])
        material = next(m for m in ctx.materials if m["material_id"] == present.material_id)
        return reject("标签只给出一端日期，缺少另一端。", [ctx.ev(material, present.line)],
                      "date_pair_incomplete")
    material = next(m for m in ctx.materials if m["material_id"] == start.material_id)
    s = parse_date(start.value)
    e = parse_date(end.value)
    if s is None or e is None:
        return ambiguous("启用日或截止日不是合法日期/不可读。", [ctx.ev(material, start.line),
                                                              ctx.ev(material, end.line)])
    if s > e:
        return reject("启用日晚于截止日。", [ctx.ev(material, start.line), ctx.ev(material, end.line)],
                      "date_order_invalid")
    return pass_("启用日与截止日均合法且顺序正确。", [ctx.ev(material, start.line), ctx.ev(material, end.line)])


def r018(ctx: Ctx) -> Verdict:
    if ctx.meta.get("language_mode") != "双语":
        return na("language_mode 不是双语，本规则不适用。")
    cn = ctx.first_field(r"^产品名称$")
    en = ctx.first_field(r"^Product\s*Name$", )
    missing = [name for name, hit in (("产品名称", cn), ("Product Name", en)) if hit is None or not hit.value]
    if missing:
        material = (cn or en)
        return reject("双语包装缺少非空字段：" + "、".join(missing) + "。",
                      [ctx.ev(next(m for m in ctx.materials if m["material_id"] == material.material_id),
                              material.line)] if material else [ctx.ev(ctx.materials[0])],
                      "bilingual_name_missing")
    return pass_("产品名称与 Product Name 两个字段均非空。", [ctx.ev(ctx.materials[0], cn.line)])
