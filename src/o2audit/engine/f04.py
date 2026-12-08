"""F04 位置与载体：主型号位置、序列号位置、同标签、附签尺寸阈值、切线、练习标志位置。"""
from __future__ import annotations

from .base import (
    Ctx, Verdict, pass_, reject, ambiguous, na, same_id,
)

MARK_KIND = {"圆标": "circle", "三角点标": "triangle", "方标": "square"}


def _seg_hits_box(p, q, box) -> bool:
    """Axis-aligned approximation: does segment (p,q) intersect rectangle?"""
    x1, y1, x2, y2 = box
    px, py = p
    qx, qy = q
    # sample the segment densely; good enough for synthetic cut lines
    steps = 200
    for i in range(steps + 1):
        t = i / steps
        x = px + (qx - px) * t
        y = py + (qy - py) * t
        if x1 <= x <= x2 and y1 <= y <= y2:
            return True
    return False


def r019(ctx: Ctx) -> Verdict:
    front = [m for m in ctx.materials if ctx.context(m).get("face_id") == "front"]
    hit = None
    for material in ctx.materials:
        hit = ctx.field(material, r"^(主型号|型号)$")
        if hit:
            break
    if not front:
        return ambiguous("未提交包装正面视图，主型号位置无法判定。", [ctx.ev(ctx.materials[0])],
                         "front_view_missing")
    if hit is None:
        return ambiguous("未读到型号标签，无法判断其所在面。", [ctx.ev(front[0])])
    face = ctx.context(next(m for m in ctx.materials if m["material_id"] == hit.material_id)).get("face_id")
    if face == "front":
        return pass_("主型号标签位于指定正面。", [ctx.ev(front[0], hit.line)])
    if face:
        return reject(f"主型号标签出现在「{face}」面，未位于指定正面。", [ctx.ev(front[0], hit.line)],
                      "label_not_on_front")
    return ambiguous("无法确认主型号标签所在检查面。", [ctx.ev(front[0], hit.line)])


def r020(ctx: Ctx) -> Verdict:
    carrier = None
    material = None
    for m in ctx.materials:
        value = ctx.scene_flag(m, "serial_carrier")
        if value:
            carrier, material = value, m
            break
    if carrier is None:
        return ambiguous("无法确认序列号载体（商品本体/外包装/说明纸）。",
                         [ctx.ev(ctx.materials[0])], "serial_carrier_unknown")
    if carrier == "product":
        return pass_("序列号直接标记在商品本体上。", [ctx.ev(material, fact="序列号位于商品本体")])
    return reject(f"序列号仅出现在{ {'package': '外包装', 'paper': '可自由取下的说明纸'}.get(carrier, carrier)}上。",
                  [ctx.ev(material)], "serial_on_wrong_carrier")


def r021(ctx: Ctx) -> Verdict:
    materials = ctx.package_photos or ctx.materials
    for material in materials:
        if ctx.scene_flag(material, "label_boundary_unknown"):
            return ambiguous("遮挡物压住标签边界，无法确认界限是否属于同一标签。",
                             [ctx.ev(material)], "label_boundary_unknown")
    model = None
    ident = None
    for material in materials:
        model = model or ctx.field(material, r"^型号$")
        ident = ident or ctx.field(material, r"^材料编号$")
        if model and ident:
            break
    if model is None and ident is None:
        return ambiguous("未读到型号与材料编号字段。", [ctx.ev(materials[0])] if materials else [])
    if model is None or ident is None:
        present = model or ident
        mat = next(m for m in materials if m["material_id"] == present.material_id)
        complete = ctx.scene_flag(mat, "label_complete")
        if complete is False:
            return ambiguous("标签未完整可见，无法判断另一字段是否缺失。", [ctx.ev(mat, present.line)])
        return reject(f"完整标签中缺少{'材料编号' if ident is None else '型号'}字段。",
                      [ctx.ev(mat, present.line)], "required_field_missing")
    if model.material_id != ident.material_id:
        return reject("型号与材料编号分散在不同材料的标签上。", [ctx.ev(
            next(m for m in materials if m["material_id"] == model.material_id), model.line)])
    if not model.box_id or not ident.box_id:
        return ambiguous("无法确认两个字段是否位于同一标签边界内。", [ctx.ev(
            next(m for m in materials if m["material_id"] == model.material_id), model.line)])
    if model.box_id != ident.box_id:
        return reject("型号与材料编号分处两个独立标签框。", [ctx.ev(
            next(m for m in materials if m["material_id"] == model.material_id), model.line),
            ctx.ev(next(m for m in materials if m["material_id"] == ident.material_id), ident.line)],
            "fields_on_different_labels")
    mat = next(m for m in materials if m["material_id"] == model.material_id)
    return pass_("型号与材料编号位于同一可辨认标签内。", [ctx.ev(mat, model.line),
                                                        ctx.ev(mat, ident.line)])


def r022(ctx: Ctx) -> Verdict:
    size = ctx.meta.get("package_longest_edge_mm")
    if size is None:
        return ambiguous("package_longest_edge_mm 缺失，不从照片估计尺寸。", [ctx.ev(ctx.materials[0])],
                         "size_unknown")
    try:
        size_value = float(size)
    except (TypeError, ValueError):
        return ambiguous("package_longest_edge_mm 不可解析。", [ctx.ev(ctx.materials[0])])
    carrier = None
    material = None
    for m in ctx.materials:
        value = ctx.context(m).get("carrier") or ctx.scene_flag(m, "carrier")
        if value:
            carrier, material = value, m
            break
    if carrier in (None, "unknown"):
        return ambiguous("无法确认材料编号位于外包装还是固定附签。", [ctx.ev(ctx.materials[0])])
    if size_value < 80:
        if carrier == "tag":
            connected = ctx.scene_flag(material, "tag_connected") if material else None
            if connected is False:
                return reject("附签与包装的连接关系不可见。", [ctx.ev(material)], "tag_connection_missing")
            if connected is None:
                return ambiguous("无法确认附签是否固定在包装上。", [ctx.ev(material)])
            return pass_(f"最长边 {size_value:g}mm 低于 80mm，允许固定附签。", [ctx.ev(material)])
        return pass_(f"最长边 {size_value:g}mm 低于 80mm，外包装标注亦可。", [ctx.ev(material)])
    if carrier == "tag":
        return reject(f"最长边 {size_value:g}mm 达到 80mm，材料编号不得只出现在附签上。",
                      [ctx.ev(material)], "tag_not_allowed")
    return pass_(f"最长边 {size_value:g}mm 达到 80mm，材料编号位于外包装。", [ctx.ev(material)])


def r023(ctx: Ctx) -> Verdict:
    materials = ctx.package_photos or ctx.materials
    model = ident = None
    for material in materials:
        model = model or ctx.field(material, r"^型号$")
        ident = ident or ctx.field(material, r"^材料编号$")
        if model and ident:
            break
    if model is None or ident is None:
        return ambiguous("型号或材料编号不可读，无法核对切线。", [ctx.ev(materials[0])] if materials else [])
    material = next(m for m in materials if m["material_id"] == model.material_id)
    segments = []
    for item in ctx.cut_lines(material):
        if "points" in item:
            pts = item["points"]
        else:
            pts = [item.get("start") or item.get("p1"), item.get("end") or item.get("p2")]
        if len(pts) == 2 and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in pts):
            segments.append(pts)
    facts = ctx.facts_of(material)
    if facts:
        for element in facts.elements:
            if element.kind == "line" and element.attrs.get("role") == "cut_line":
                segments.append([[element.bbox[0], element.bbox[1]], [element.bbox[2], element.bbox[3]]])
    if not segments:
        return ambiguous("未提供开封切线位置，无法核对。", [ctx.ev(material, model.line)])
    for pts in segments:
        for hit in (model, ident):
            if _seg_hits_box(pts[0], pts[1], hit.line.bbox):
                return reject("开封切线穿过了型号或材料编号字段。", [ctx.ev(material, hit.line)],
                              "cut_line_through_field")
    return pass_("开封切线未穿过型号与材料编号字段。", [ctx.ev(material, model.line)])


def r024(ctx: Ctx) -> Verdict:
    kind = MARK_KIND.get(ctx.scenario.get("declared_mark_type", ""), None)
    materials = ctx.package_photos or ctx.materials
    standard = [m for m in materials if ctx.context(m).get("is_standard_front_view")]
    if not standard:
        if any(ctx.context(m).get("is_standard_front_view") is None for m in materials):
            return ambiguous("缺乏是否标准正视视图的信息，无法判定比例/位置。",
                             [ctx.ev(materials[0])])
        return ambiguous("未提交标准正视视图，无法判定练习标志位置。", [ctx.ev(materials[0])])
    material = standard[0]
    facts = ctx.facts_of(material)
    if facts is None:
        return ambiguous("未取得该视图的感知结果。", [ctx.ev(material)])
    marks = [e for e in facts.elements if e.kind == kind] if kind else [
        e for e in facts.elements if e.kind in ("circle", "triangle", "square")]
    if not marks:
        return ambiguous("未识别到练习标志。", [ctx.ev(material)])
    mark = marks[0]
    region = ctx.region(material, "display_face") or ctx.region(material, "展示面") or [0.0, 0.0, 1.0, 1.0]
    mid = (region[1] + region[3]) / 2
    if region[1] <= mark.cy <= mid:
        return pass_("练习标志中心位于展示面上半区（中线算上半区）。",
                     [ctx.ev(material, fact="练习标志中心在展示面上半区")])
    return reject("练习标志中心位于展示面下半区。",
                  [ctx.ev(material, fact="练习标志中心在展示面下半区")], "mark_in_lower_half")
