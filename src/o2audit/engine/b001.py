"""B001 包装与证明一致性（复合规则，3.0 与 3.1 两版同时支持）。"""
from __future__ import annotations

from .base import (
    Ctx, Verdict, pass_, reject, ambiguous, na,
    same_model, same_id, value_present, date_or_none,
)

ID_RE = __import__("re").compile(r"^QLAB-\d{6}$")
MODEL_WILDCARD = ("*", "＊", "系列", "全系", "所有", "各型号", "等型号", "all", "any")


def _threshold(version: str) -> int:
    return 80 if version.startswith("3.1") else 100


def _date_state(value: str):
    """('ok', date) / ('invalid', None) for a full but impossible date / ('unreadable', None)."""
    from ..normalize import DATE_TEXT_RE, nfkc_strip, parse_date
    text = nfkc_strip(value)
    if DATE_TEXT_RE.match(text):
        parsed = parse_date(text)
        return ("ok", parsed) if parsed else ("invalid", None)
    return ("unreadable", None)


class Issue:
    def __init__(self, kind: str, text: str, evidence=()):
        self.kind = kind          # fail | unknown | conflict | ok
        self.text = text
        self.evidence = list(evidence)


def _package_label(ctx: Ctx):
    """Return (model_hit, id_hit, shared_box, material) for the package label."""
    for material in ctx.package_photos:
        facts = ctx.facts_of(material)
        if facts is None:
            continue
        boxes = {b.box_id: b for b in facts.boxes if not b.void}
        model = ctx.field(material, r"^型号$")
        mid = ctx.field(material, r"^材料编号$")
        if model is None and mid is None:
            continue
        shared = None
        if model is not None and mid is not None and model.box_id and model.box_id == mid.box_id:
            shared = boxes.get(model.box_id)
        return model, mid, shared, material
    return None, None, None, (ctx.package_photos[0] if ctx.package_photos else None)


def _cert_fields(ctx: Ctx):
    out = {}
    for page in ctx.cert_pages:
        fields = {}
        for key, pattern in (
            ("id", r"^材料编号$"),
            ("models", r"^覆盖型号$"),
            ("start", r"^有效起始日$"),
            ("end", r"^有效截止日$"),
        ):
            hit = ctx.field(page, pattern)
            if hit:
                fields[key] = hit
        if fields:
            out[page["material_id"]] = (page, fields)
    return out


def _split_models(value: str) -> list[str]:
    import re
    parts = re.split(r"[、,，;；/\s]+", value)
    return [p for p in (x.strip() for x in parts) if p]


def _applicability(ctx: Ctx):
    market = ctx.meta.get("market")
    category = ctx.meta.get("category")
    power = ctx.meta.get("power_mode")
    missing = [k for k, v in (("market", market), ("category", category), ("power_mode", power)) if v is None]
    if missing:
        return Verdict("ambiguous", "unknown", "applicability_unknown",
                       "申报缺少 " + "、".join(missing) + "，无法判断 B001 是否适用。", [])
    if market != "Q" or category != "桌面灯" or power != "可充电":
        return na(f"申报为市场「{market}」/类目「{category}」/供电「{power}」，"
                  f"不属于 Q 市场桌面灯可充电单件商品，B001 不适用。")
    quantity = ctx.meta.get("declared_quantity")
    if isinstance(quantity, int) and quantity > 1:
        return na("申报为多件商品，B001 只适用于单件商品。")
    return None


def evaluate(ctx: Ctx) -> Verdict:
    scope = _applicability(ctx)
    if scope is not None:
        return scope

    issues: list[Issue] = []
    ev_pool = []

    model_hit, id_hit, shared_box, pkg = _package_label(ctx)
    declared = ctx.declared_model()

    # ---- requirement 1: model + material id, model equals declaration ----
    if pkg is None:
        issues.append(Issue("unknown", "未提供包装材料，无法核对包装标注。"))
    else:
        if model_hit is None:
            if ctx.scene_flag(pkg, "unreadable") or ctx.scene_flag(pkg, "label_incomplete"):
                issues.append(Issue("unknown", "型号区域不可读或被遮挡，不能确认包装是否标注型号。", [ctx.ev(pkg)]))
            else:
                issues.append(Issue("fail", "包装上未见型号标注。", [ctx.ev(pkg)]))
        else:
            ev_pool.append(ctx.ev(pkg, model_hit.line))
            if not declared:
                issues.append(Issue("unknown", "申报信息未给出型号，无法比对。", [ctx.ev(pkg, model_hit.line)]))
            elif not same_model(declared, model_hit.value):
                issues.append(Issue("fail", f"包装型号「{model_hit.value}」与申报「{declared}」不一致。",
                                    [ctx.ev(pkg, model_hit.line)]))
        if id_hit is None:
            if ctx.scene_flag(pkg, "unreadable") or ctx.scene_flag(pkg, "label_incomplete"):
                issues.append(Issue("unknown", "材料编号区域不可读，不能确认包装是否标注编号。", [ctx.ev(pkg)]))
            else:
                issues.append(Issue("fail", "包装上未见材料编号标注。", [ctx.ev(pkg)]))
        else:
            ev_pool.append(ctx.ev(pkg, id_hit.line))
            if not ID_RE.match(id_hit.value.strip()):
                issues.append(Issue("fail", f"材料编号「{id_hit.value}」不符合 QLAB- 加 6 位数字格式。",
                                    [ctx.ev(pkg, id_hit.line)]))

    # ---- requirement 2: same label + carrier rule ----
    if pkg is not None and model_hit is not None and id_hit is not None:
        if model_hit.box_id and model_hit.box_id == id_hit.box_id:
            ev_pool.append(ctx.ev(pkg, model_hit.line, "型号与材料编号位于同一标签框内。"))
        elif model_hit.box_id and id_hit.box_id:
            issues.append(Issue("fail", "型号与材料编号不在同一标签上（分处两个标签框）。",
                                [ctx.ev(pkg, model_hit.line), ctx.ev(pkg, id_hit.line)]))
        else:
            issues.append(Issue("unknown", "无法确认型号与材料编号是否属于同一标签。",
                                [ctx.ev(pkg, model_hit.line), ctx.ev(pkg, id_hit.line)]))

    size = ctx.meta.get("package_longest_edge_mm")
    threshold = _threshold(ctx.rule_version)
    carrier = None
    if pkg is not None:
        carrier = ctx.context(pkg).get("carrier") or ctx.scene_flag(pkg, "carrier")
    if size is None:
        issues.append(Issue("unknown", "申报未给出包装最长边尺寸，无法判断应使用外包装还是固定吊牌。", [ctx.ev(pkg)] if pkg else []))
    else:
        try:
            size_value = float(size)
        except (TypeError, ValueError):
            size_value = None
        if size_value is None:
            issues.append(Issue("unknown", "包装最长边尺寸不可解析。", [ctx.ev(pkg)] if pkg else []))
        elif size_value >= threshold:
            if carrier == "tag":
                issues.append(Issue("fail", f"包装最长边 {size_value:g}mm 达到 {threshold}mm，标注须直接印贴在外包装上。",
                                    [ctx.ev(pkg)] if pkg else []))
            elif carrier in (None, "unknown"):
                issues.append(Issue("unknown", f"无法确认 {threshold}mm 以上包装的标注是否直接印贴在外包装上。",
                                    [ctx.ev(pkg)] if pkg else []))
        else:
            # small package: a fixed tag is allowed, the connection must be photographed
            if carrier == "tag":
                connected = ctx.scene_flag(pkg, "tag_connected")
                if connected is False:
                    issues.append(Issue("fail", "吊牌与包装的连接关系未在照片中体现（仅有独立吊牌照）。",
                                        [ctx.ev(pkg)]))
                elif connected is None:
                    issues.append(Issue("unknown", "无法确认吊牌是否固定在包装上。", [ctx.ev(pkg)]))

    # ---- requirement 3: certificate fields and coverage ----
    certs = _cert_fields(ctx)
    if not certs:
        issues.append(Issue("unknown", "未提供可读的证明文件字段。"))
    for material_id, (page, fields) in certs.items():
        for key, label in (("id", "材料编号"), ("models", "覆盖型号"), ("start", "有效起始日"), ("end", "有效截止日")):
            if key not in fields:
                issues.append(Issue("fail", f"证明文件缺少{label}。", [ctx.ev(page)]))
            else:
                ev_pool.append(ctx.ev(page, fields[key].line))
        cert_id = fields.get("id")
        if cert_id is not None and id_hit is not None and not same_id(cert_id.value, id_hit.value):
            issues.append(Issue("fail", f"证明文件材料编号「{cert_id.value}」与包装「{id_hit.value}」不一致。",
                                [ctx.ev(page, cert_id.line), ctx.ev(pkg, id_hit.line) if pkg else ctx.ev(page)]))
        models = fields.get("models")
        if models is not None and declared:
            listed = _split_models(models.value)
            wildcard = any(w.lower() in models.value.lower() for w in MODEL_WILDCARD)
            if wildcard:
                issues.append(Issue("fail", "覆盖型号使用通配或系列表述，未给出完整型号清单。",
                                    [ctx.ev(page, models.line)]))
            elif not any(same_model(declared, m) for m in listed):
                issues.append(Issue("fail", f"覆盖型号清单未包含申报型号「{declared}」。",
                                    [ctx.ev(page, models.line)]))
        # ---- requirement 4: validity window ----
        start, end = None, None
        for key, label in (("start", "有效起始日"), ("end", "有效截止日")):
            if key not in fields:
                continue
            state, value = _date_state(fields[key].value)
            if state == "invalid":
                issues.append(Issue("fail", f"证明文件{label}「{fields[key].value}」不是合法公历日期。",
                                    [ctx.ev(page, fields[key].line)]))
            elif state == "unreadable":
                issues.append(Issue("unknown", f"证明文件{label}不可读或格式无法识别。",
                                    [ctx.ev(page, fields[key].line)]))
            elif key == "start":
                start = value
            else:
                end = value
        if start and end and start > end:
            issues.append(Issue("fail", "证明文件有效起始日晚于有效截止日。",
                                [ctx.ev(page, fields["start"].line), ctx.ev(page, fields["end"].line)]))
        if start and end and ctx.review_date:
            if not (start <= ctx.review_date <= end):
                issues.append(Issue("fail",
                                    f"审核日 {ctx.review_date.isoformat()} 不在证明文件有效期 {start.isoformat()} 至 {end.isoformat()} 内。",
                                    [ctx.ev(page, fields["start"].line), ctx.ev(page, fields["end"].line)]))

    # ---- requirement 5: duplicates / conflicts ----
    id_values = set()
    for material in ctx.package_photos:
        facts = ctx.facts_of(material)
        if not facts:
            continue
        for box in facts.boxes:
            if box.void:
                continue
        hits = ctx.all_fields(r"^材料编号$", material)
        live = [h for h in hits if not _in_void(facts, h)]
        if len({h.value.strip() for h in live}) > 1:
            issues.append(Issue("conflict", "同一包装上存在多个未作废标签，材料编号互相冲突。",
                                [Evidence_of(ctx, h) for h in live]))
        for h in live:
            id_values.add(h.value.strip())

    cert_by_id: dict[str, list] = {}
    for page in ctx.cert_pages:
        facts = ctx.facts_of(page)
        if facts and facts.scene.get("void"):
            continue
        hit = ctx.field(page, r"^材料编号$")
        if hit:
            cert_by_id.setdefault(hit.value.strip(), []).append(page)
    for cid, pages in cert_by_id.items():
        if len(pages) > 1:
            windows = set()
            for page in pages:
                s = ctx.field(page, r"^有效起始日$")
                e = ctx.field(page, r"^有效截止日$")
                windows.add(((s.value if s else ""), (e.value if e else "")))
            if len(windows) > 1:
                issues.append(Issue("conflict", f"材料编号 {cid} 存在多份未作废但有效期不同的证明文件。",
                                    [ctx.ev(p) for p in pages]))

    # ---- requirement 6: decision order ----
    conflicts = [i for i in issues if i.kind == "conflict"]
    fails = [i for i in issues if i.kind == "fail"]
    unknowns = [i for i in issues if i.kind == "unknown"]

    if conflicts:
        return ambiguous("；".join(i.text for i in conflicts), _merge(conflicts), "conflict_between_valid_materials")
    if fails:
        return reject("；".join(i.text for i in fails), _merge(fails), "requirement_not_met")
    if unknowns:
        return ambiguous("；".join(i.text for i in unknowns), _merge(unknowns) or ev_pool[:2], "evidence_insufficient")
    return pass_("包装标注、标签载体、证明文件字段、覆盖型号与有效期均满足 B001。", ev_pool[:4])


def _in_void(facts, hit) -> bool:
    for box in facts.boxes:
        if box.box_id and box.box_id == hit.box_id:
            return box.void
    return False


def Evidence_of(ctx, hit):
    from .base import Evidence
    return Evidence(hit.material_id, ctx._page_of(hit.material_id), hit.line.text, list(hit.line.bbox))


def _merge(issues):
    from .base import merge_evidence
    return merge_evidence(*[i.evidence for i in issues])
