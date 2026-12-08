"""F09 跨材料一致性：三方编号、组件配对、批次区间、规格、附图、双文件联系方。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, same_id, same_model
from ..normalize import norm_model, nfkc_strip


def r049(ctx: Ctx) -> Verdict:
    declared = ctx.meta.get("declared_material_number")
    pkg_hit = None
    for material in ctx.package_photos or ctx.materials:
        pkg_hit = ctx.field(material, r"^材料编号$")
        if pkg_hit:
            pkg_material = material
            break
    page = ctx.cert_pages[0] if ctx.cert_pages else None
    cert_hit = ctx.field(page, r"^材料编号$") if page else None
    if not pkg_hit and not cert_hit and not declared:
        return ambiguous("三处材料编号均未取得。")
    missing = [name for name, value in (("包装", pkg_hit), ("证明首页", cert_hit), ("申报", declared)) if not value]
    if missing:
        return ambiguous("缺少" + "、".join(missing) + "的材料编号，无法三方比对。",
                         [ctx.ev(m) for m in ctx.materials[:2]])
    values = [pkg_hit.value, cert_hit.value, nfkc_strip(str(declared))]
    if len({norm_id_simple(v) for v in values}) == 1:
        return pass_("包装、证明首页与申报的材料编号三方一致。",
                     [ctx.ev(next(m for m in ctx.materials if m["material_id"] == pkg_hit.material_id),
                             pkg_hit.line),
                      ctx.ev(page, cert_hit.line)])
    return reject(f"三方材料编号不一致：包装 {values[0]} / 证明 {values[1]} / 申报 {values[2]}。",
                  [ctx.ev(next(m for m in ctx.materials if m["material_id"] == pkg_hit.material_id),
                          pkg_hit.line), ctx.ev(page, cert_hit.line)], "id_three_way_mismatch")


def norm_id_simple(value: str) -> str:
    return nfkc_strip(value).upper()


def _cert_pairs(ctx: Ctx, page) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (pairs, unreadable_pairs) from a component table or matrix."""
    facts = ctx.facts_of(page)
    pairs: list[tuple[str, str]] = []
    unreadable: list[str] = []
    matrix = (facts.scene.get("matrix") if facts else None) or {}
    if matrix.get("rows") and matrix.get("cols"):
        cells = matrix.get("cells") or {}
        for row in matrix["rows"]:
            for col in cells.get(row, []) or []:
                pairs.append((str(row), str(col)))
        for cell in matrix.get("unreadable") or []:
            unreadable.append(str(cell))
        return pairs, unreadable
    if facts:
        for line in facts.lines:
            match = re.match(r"^\s*([A-Za-z]\w*)\s*(?:→|->|:|：)\s*(\S+)\s*$", line.text)
            if match:
                pairs.append((match.group(1), match.group(2)))
                continue
            match = re.match(r"^\s*([A-Za-z]\w*)\s+(\S+)\s*$", line.text)
            if match and not match.group(1).isdigit():
                pairs.append((match.group(1), match.group(2)))
        for line in facts.masked_lines:
            match = re.match(r"^\s*([A-Za-z]\w*)\s*(?:→|->|:|：)?\s*$", line.text)
            if match:
                unreadable.append(match.group(1))
    return pairs, unreadable


def r050(ctx: Ctx) -> Verdict:
    declared = ctx.meta.get("declared_components")
    if not declared:
        return ambiguous("申报未给出 declared_components 清单。")
    page = ctx.cert_pages[0] if ctx.cert_pages else None
    if page is None:
        return ambiguous("未提交证明文件。")
    pairs, unreadable = _cert_pairs(ctx, page)
    if not pairs and not unreadable:
        return ambiguous("未能从证明文件恢复组件—型号配对。", [ctx.ev(page)])
    want = {str(c["component_id"]): norm_model(c["model"]) for c in declared}
    got = {}
    for cid, model in pairs:
        got.setdefault(str(cid), []).append(norm_model(model))
    wrong = []
    for cid, models in got.items():
        if cid in want and want[cid] not in models:
            wrong.append(cid)
    missing = [cid for cid in want if cid not in got]
    extras = [cid for cid in got if cid not in want]
    if wrong:
        detail = "；".join(f"组件 {cid} 应为 {want[cid]}，实际 {','.join(got[cid])}" for cid in wrong)
        return reject("组件—型号配对与申报不一致：" + detail + "。", [ctx.ev(page)], "component_pair_mismatch")
    unreadable_ids = {cell.split("\t")[0].strip() for cell in unreadable}
    if unreadable and (missing or extras):
        return ambiguous("部分组件单元格不可读，不能补全：" + "、".join(unreadable) + "。",
                         [ctx.ev(page)], "component_unreadable")
    if missing or extras:
        detail = []
        if missing:
            detail.append("缺 " + "、".join(missing))
        if extras:
            detail.append("多 " + "、".join(extras))
        return reject("组件清单与申报不一致：" + "；".join(detail) + "。", [ctx.ev(page)],
                      "component_missing")
    if unreadable:
        return ambiguous("部分组件单元格不可读，不能补全：" + "、".join(unreadable) + "。",
                         [ctx.ev(page)], "component_unreadable")
    return pass_("组件编号与型号逐项配对且与申报一致。", [ctx.ev(page)])


def r051(ctx: Ctx) -> Verdict:
    page = ctx.cert_pages[0] if ctx.cert_pages else None
    if page is None:
        return ambiguous("未提交证明文件。")
    hit = ctx.field(page, r"^(批次范围|批次区间|数字批次)$")
    pkg_hit = ctx.first_field(r"^批次号$")
    if hit is None or pkg_hit is None:
        return ambiguous("未同时取得证明批次区间与包装批次号。", [ctx.ev(page)] if page else [])
    batch_text = nfkc_strip(pkg_hit.value)
    match = re.fullmatch(r"(\d+)-(\d{3})", batch_text) or re.fullmatch(r"(\d+)", batch_text)
    if not match:
        return ambiguous(f"包装批次号「{batch_text}」无法转为非负整数。", [ctx.ev(page)])
    batch = int(match.group(1))
    span = re.findall(r"\d+", hit.value)
    if len(span) < 2:
        return ambiguous("证明批次区间无法解析为两个整数端点。", [ctx.ev(page, hit.line)])
    lo, hi = int(span[0]), int(span[1])
    if lo > hi or lo < 0 or hi < 0:
        return reject("证明给出的批次区间非法。", [ctx.ev(page, hit.line)], "batch_range_invalid")
    if lo <= batch <= hi:
        return pass_(f"批次号 {batch} 位于证明区间 [{lo}, {hi}] 内。", [ctx.ev(page, hit.line)])
    return reject(f"批次号 {batch} 不在证明区间 [{lo}, {hi}] 内。", [ctx.ev(page, hit.line)],
                  "batch_out_of_range")


def r052(ctx: Ctx) -> Verdict:
    declared = ctx.declared_model()
    page = ctx.cert_pages[0] if ctx.cert_pages else None
    if page is None:
        return ambiguous("未提交证明文件。")
    if not declared:
        return ambiguous("申报未声明型号。")
    facts = ctx.facts_of(page)
    specs: dict[str, list[str]] = {}
    if facts:
        for line in facts.lines:
            match = re.match(r"^\s*(EDU-[A-Za-z0-9]+)\s*(?:→|->|:|：|\s)\s*(\S+)\s*$", line.text)
            if match:
                specs.setdefault(norm_model(match.group(1)), []).append(match.group(2))
            match2 = re.match(r"^\s*(?:规格|规格型号)\s*[:：]\s*([A-Za-z0-9\-]+)\s*[:：]\s*(\S+)", line.text)
            if match2:
                specs.setdefault(norm_model(match2.group(1)), []).append(match2.group(2))
    if not specs:
        return ambiguous("证明文件未给出可读的型号—规格对应。", [ctx.ev(page)])
    dup = [m for m, values in specs.items() if len(values) > 1]
    if dup:
        return reject("证明文件同一型号对应多个规格：" + "、".join(dup) + "。", [ctx.ev(page)],
                      "model_multi_spec")
    cert_spec = specs.get(norm_model(declared))
    if cert_spec is None:
        return ambiguous("证明文件中没有申报型号的规格记录。", [ctx.ev(page)])
    pkg_hit = ctx.first_field(r"^规格$")
    if pkg_hit is None:
        return ambiguous("包装未给出规格，无法比对。", [ctx.ev(page)])
    if nfkc_strip(cert_spec[0]) != nfkc_strip(pkg_hit.value):
        return reject(f"申报型号规格不一致：证明 {cert_spec[0]} / 包装 {pkg_hit.value}。",
                      [ctx.ev(page), ctx.ev(next(m for m in ctx.materials
                                                if m["material_id"] == pkg_hit.material_id), pkg_hit.line)],
                      "spec_mismatch")
    return pass_(f"申报型号规格一致（{pkg_hit.value}）。", [ctx.ev(page)])


def r053(ctx: Ctx) -> Verdict:
    pkg = ctx.package_photos[0] if ctx.package_photos else None
    page = ctx.cert_pages[0] if ctx.cert_pages else None
    if pkg is None or page is None:
        return ambiguous("包装实拍图或证明附图缺失。")
    model_hit = ctx.field(pkg, r"^型号$")
    id_hit = ctx.field(pkg, r"^材料编号$")
    attached = ctx.field(page, r"^(附图|附件图|样品图)$")
    if model_hit is None or id_hit is None:
        return ambiguous("包装实拍图上的型号或材料编号不可读。", [ctx.ev(pkg)])
    if attached is None:
        return ambiguous("证明文件未提供可读的附图字段。", [ctx.ev(page)])
    text = attached.value
    ok_model = norm_model(model_hit.value) in norm_model(text)
    ok_id = norm_id_simple(id_hit.value) in norm_id_simple(text)
    if ok_model and ok_id:
        return pass_("包装实拍图的主型号与材料编号均与证明附图一致。",
                     [ctx.ev(pkg, model_hit.line), ctx.ev(page, attached.line)])
    return reject("包装实拍图字段与证明附图可见字段不匹配。",
                  [ctx.ev(pkg, model_hit.line), ctx.ev(page, attached.line)], "attached_image_mismatch")


def r054(ctx: Ctx) -> Verdict:
    by_id: dict[str, list] = {}
    for page in ctx.cert_pages:
        facts = ctx.facts_of(page)
        if facts and facts.scene.get("void"):
            continue
        hit = ctx.field(page, r"^材料编号$")
        if hit:
            by_id.setdefault(norm_id_simple(hit.value), []).append((page, hit))
    for cid, items in by_id.items():
        if len(items) < 2:
            continue
        parties = []
        for page, _ in items:
            hit = ctx.field(page, r"^(联系方|联系单位|申请方)$")
            parties.append(nfkc_strip(hit.value) if hit else None)
        if any(p is None for p in parties):
            return ambiguous("多份同编号证明文件的联系方不可读。",
                             [ctx.ev(page) for page, _ in items])
        if len(set(parties)) > 1:
            return ambiguous(f"同编号 {cid} 的多份未作废证明文件联系方不同：" + "、".join(parties) + "。",
                             [ctx.ev(page) for page, _ in items], "conflicting_contact_party")
    return pass_("未发现同编号但联系方冲突的证明文件。", [ctx.ev(ctx.cert_pages[0])] if ctx.cert_pages else [])
