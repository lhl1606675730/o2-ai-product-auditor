"""F05 图形标志：圆标、三角点标、圆/方相对位置、颜色、星标数量、标志高度。"""
from __future__ import annotations

from .base import Ctx, Verdict, pass_, reject, ambiguous, na
from ..facts import contains


def _front(ctx: Ctx):
    materials = ctx.package_photos or ctx.materials
    front = [m for m in materials if ctx.context(m).get("face_id") == "front"] or materials
    return front[0] if front else None


def _elements(ctx: Ctx, material, kind: str):
    facts = ctx.facts_of(material)
    if facts is None:
        return None
    return [e for e in facts.elements if e.kind == kind]


def r025(ctx: Ctx) -> Verdict:
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    circles = _elements(ctx, material, "circle")
    if circles is None:
        return ambiguous("未取得感知结果。", [ctx.ev(material)])
    if not circles:
        return ambiguous("未识别到圆标，可能被遮挡。", [ctx.ev(material)])
    circle = circles[0]
    if circle.attrs.get("occluded"):
        return ambiguous("圆标被遮挡，无法确认是否闭合空心。", [ctx.ev(material)])
    if circle.attrs.get("filled"):
        return reject("圆标为实心圆，不符合空心圆要求。", [ctx.ev(material, fact="实心圆标")],
                      "circle_filled")
    if circle.attrs.get("closed") is False:
        return reject("圆标明显未闭合。", [ctx.ev(material, fact="未闭合圆弧")], "circle_not_closed")
    if circle.attrs.get("has_text"):
        return reject("圆内出现文字，不符合空心圆要求。", [ctx.ev(material, fact="圆内有文字")],
                      "text_inside_circle")
    if circle.attrs.get("closed") is None:
        return ambiguous("无法确认圆是否闭合。", [ctx.ev(material)])
    return pass_("圆标为闭合空心圆且圆内无文字。", [ctx.ev(material, fact="闭合空心圆，圆内无文字")])


def r026(ctx: Ctx) -> Verdict:
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    triangles = _elements(ctx, material, "triangle")
    dots = _elements(ctx, material, "dot")
    if triangles is None or dots is None:
        return ambiguous("未取得感知结果。", [ctx.ev(material)])
    if not triangles:
        return ambiguous("未识别到三角边框，可能被遮挡。", [ctx.ev(material)])
    triangle = triangles[0]
    if triangle.attrs.get("closed") is False:
        return reject("三角边框未闭合。", [ctx.ev(material)], "triangle_not_closed")
    if triangle.attrs.get("occluded"):
        return ambiguous("三角边框被遮挡，无法确认结构。", [ctx.ev(material)])
    if not dots:
        return reject("三角点标缺少框内实心点。", [ctx.ev(material, fact="三角形内无实心点")], "dot_missing")
    if len(dots) > 1:
        return reject(f"画面中有 {len(dots)} 个点，三角点标只允许一个点。",
                      [ctx.ev(material, fact=f"{len(dots)} 个点")], "multiple_dots")
    dot = dots[0]
    if not dot.attrs.get("filled", True):
        return reject("点的样式不是实心点。", [ctx.ev(material)], "dot_not_filled")
    if not contains(triangle, dot):
        return reject("实心点位于三角框外。", [ctx.ev(material, fact="点在三角框外")], "dot_outside")
    return pass_("闭合三角边框内有且仅有一个实心点。",
                 [ctx.ev(material, fact="闭合三角+框内单点")])


def r027(ctx: Ctx) -> Verdict:
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    circles = _elements(ctx, material, "circle")
    squares = _elements(ctx, material, "square")
    if circles is None or squares is None:
        return ambiguous("未取得感知结果。", [ctx.ev(material)])
    if not circles or not squares:
        return ambiguous("未同时识别到圆标与方标。", [ctx.ev(material)])
    if circles[0].cx < squares[0].cx - 1e-6:
        return pass_("圆标中心位于方标中心左侧。", [ctx.ev(material, fact="圆在方左侧")])
    return reject("圆标中心未位于方标中心左侧（可能上下排列或左右颠倒）。",
                  [ctx.ev(material, fact="圆不在方左侧")], "relative_position_invalid")


def r028(ctx: Ctx) -> Verdict:
    version = ctx.scenario.get("declared_color_version") or ctx.meta.get("declared_color_name")
    if not version:
        return ambiguous("未声明颜色版本（蓝版/黄版）。")
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    if ctx.scene_flag(material, "grayscale") or ctx.scene_flag(material, "color_mode") == "grayscale":
        return ambiguous("黑白照片无法判断颜色。", [ctx.ev(material)], "color_unknown")
    dots = _elements(ctx, material, "dot")
    if dots is None:
        return ambiguous("未取得感知结果。", [ctx.ev(material)])
    want = "blue" if "蓝" in str(version) else ("yellow" if "黄" in str(version) else None)
    if want is None:
        return ambiguous(f"无法识别的颜色版本「{version}」。")
    if not dots:
        return ambiguous("未识别到圆点，无法判断颜色。", [ctx.ev(material)])
    color = (dots[0].attrs.get("color") or "").lower()
    if color in ("blue", "yellow"):
        if color == want:
            return pass_(f"标识区包含{'蓝' if want == 'blue' else '黄'}色圆点。",
                         [ctx.ev(material, fact=f"{color} dot")])
        return reject(f"声明{'蓝' if want == 'blue' else '黄'}版，但圆点颜色为 {color}。",
                      [ctx.ev(material, fact=f"{color} dot")], "mark_color_mismatch")
    return ambiguous("圆点颜色无法确认。", [ctx.ev(material)], "color_unknown")


def r029(ctx: Ctx) -> Verdict:
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    if ctx.scene_flag(material, "borders_visible") is False:
        return ambiguous("主面未完整展示，不能认定星标数量。", [ctx.ev(material)], "front_incomplete")
    stars = _elements(ctx, material, "star")
    if stars is None:
        return ambiguous("未取得感知结果。", [ctx.ev(material)])
    live = [s for s in stars if not s.attrs.get("void")]
    filled = [s for s in live if s.attrs.get("filled", True)]
    if len(filled) == 3:
        return pass_("正面恰好三个未作废实心星标。", [ctx.ev(material, fact="三个实心星标")])
    return reject(f"正面实心星标为 {len(filled)} 枚，不是恰好三枚。",
                  [ctx.ev(material, fact=f"{len(filled)} 枚星标")], "star_count_invalid")


def r030(ctx: Ctx) -> Verdict:
    material = _front(ctx)
    if material is None:
        return ambiguous("未提交包装材料。")
    if not ctx.context(material).get("is_standard_front_view"):
        return ambiguous("非标准正视图，透视/遮挡影响测量。", [ctx.ev(material)], "non_standard_view")
    kind = {"圆标": "circle", "三角点标": "triangle", "方标": "square"}.get(
        ctx.scenario.get("declared_mark_type", ""), "circle")
    marks = _elements(ctx, material, kind)
    if not marks:
        return ambiguous("未识别到练习标志，无法测量。", [ctx.ev(material)])
    hit = ctx.field(material, r"^型号$")
    if hit is None:
        return ambiguous("未读到同组型号文字，无法比较高度。", [ctx.ev(material)])
    mark_h = marks[0].bbox[3] - marks[0].bbox[1]
    text_h = hit.line.bbox[3] - hit.line.bbox[1]
    if text_h <= 0:
        return ambiguous("型号文字高度不可测。", [ctx.ev(material, hit.line)])
    ratio = mark_h / text_h
    if ratio >= 1.5 - 1e-9:
        return pass_(f"练习标志高度为型号字符高度的 {ratio:.2f} 倍（≥1.5）。",
                     [ctx.ev(material, fact=f"标志/字高={ratio:.2f}")])
    return reject(f"练习标志高度仅为型号字符高度的 {ratio:.2f} 倍，小于 1.5 倍。",
                  [ctx.ev(material, fact=f"标志/字高={ratio:.2f}")], "mark_too_small")
