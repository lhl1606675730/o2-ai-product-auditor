"""F01 证据完整性：主面、检查面、证明页、附签连接、遮挡补图、来源类型。"""
from __future__ import annotations

from .base import (
    Ctx, Verdict, pass_, reject, ambiguous, na, unknown_app,
    same_id, same_model, merge_evidence,
)


def _faces(ctx: Ctx) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for material in ctx.materials:
        face = ctx.context(material).get("face_id")
        if face:
            out.setdefault(face, []).append(material)
    return out


def r001(ctx: Ctx) -> Verdict:
    if ctx.scenario.get("has_outer_package") is False:
        return na("申报明确没有外包装，本规则不适用。")
    materials = ctx.package_photos or ctx.materials
    if not materials:
        return ambiguous("未提交包装材料。")
    unreadable = []
    for material in materials:
        flag = ctx.scene_flag(material, "borders_visible")
        if flag is False:
            return reject("主视图明确裁去了包装主面的边界。", [ctx.ev(material)], "boundary_cropped")
        if flag is None:
            unreadable.append(material)
    if unreadable and len(unreadable) == len(materials):
        return ambiguous("无法确认包装主面四边是否完整可见。", [ctx.ev(m) for m in unreadable],
                         "boundary_unconfirmed")
    return pass_("包装主面四个边界均可见。", [ctx.ev(materials[0], fact="主视图四边完整可见")])


def r002(ctx: Ctx) -> Verdict:
    required = ctx.meta.get("required_faces")
    if not required:
        return ambiguous("任务未给出 required_faces，无法核对检查面覆盖。")
    faces = _faces(ctx)
    if not faces:
        return ambiguous("材料未标注检查面，无法核对是否覆盖 required_faces。")
    missing = [f for f in required if f not in faces]
    if missing:
        unknown_materials = [m for m in ctx.materials if not ctx.context(m).get("face_id")]
        evidence = [ctx.ev(m) for m in unknown_materials[:2]] or [ctx.ev(ctx.materials[0])]
        if unknown_materials:
            return ambiguous(f"检查面 {','.join(missing)} 未见，且存在未标注面的材料，无法排除。", evidence,
                             "face_identity_unknown")
        return reject(f"缺少检查面 {','.join(missing)} 的实拍图。", evidence, "required_face_missing")
    first = faces[required[0]][0]
    return pass_(f"required_faces 全部覆盖：{','.join(required)}。",
                 [ctx.ev(faces[f][0], fact=f"已提交检查面 {f}") for f in required[:3]])


def r003(ctx: Ctx) -> Verdict:
    total = ctx.meta.get("expected_page_count")
    pages = ctx.cert_pages
    if not pages:
        return ambiguous("未提交可核对的证明文件页。")
    if not total:
        return ambiguous("任务未给出证明文件总页数，无法核对是否缺页。", [ctx.ev(pages[0])])
    indices = [ctx.page(p) for p in pages]
    if any(i > int(total) for i in indices):
        return reject(f"证明文件页码超出总页数 {total}。", [ctx.ev(p) for p in pages], "page_out_of_range")
    missing = [i for i in range(1, int(total) + 1) if i not in indices]
    if missing:
        return reject(f"证明文件缺第 {','.join(map(str, missing))} 页。", [ctx.ev(p) for p in pages],
                      "page_missing")
    unreadable = [p for p in pages if ctx.scene_flag(p, "page_number_visible") is None]
    if unreadable:
        return ambiguous("部分证明页页码不可读，无法核对页码。", [ctx.ev(p) for p in unreadable],
                         "page_number_unreadable")
    return pass_(f"证明文件共 {total} 页且页码齐全可核对。", [ctx.ev(p) for p in pages[:3]])


def r004(ctx: Ctx) -> Verdict:
    materials = ctx.materials
    carriers = [(m, ctx.context(m).get("carrier") or ctx.scene_flag(m, "carrier")) for m in materials]
    tag_materials = [m for m, c in carriers if c == "tag"]
    if not tag_materials:
        if all(c in (None, "unknown") for _, c in carriers):
            return ambiguous("无法确认审核字段由外包装还是附签承载。", [ctx.ev(materials[0])])
        return na("审核字段由外包装直接承载，未使用附签。", [ctx.ev(materials[0])])
    for material in tag_materials:
        connected = ctx.scene_flag(material, "tag_connected")
        if connected is True:
            return pass_("照片同时显示附签、连接件与相连包装。",
                         [ctx.ev(material, fact="附签、连接件、包装同框可见")])
        if connected is False:
            return reject("仅有脱离载体的附签照片，未显示连接关系。", [ctx.ev(material)],
                          "tag_detached_photo")
    return ambiguous("无法确认附签与包装的连接关系。", [ctx.ev(m) for m in tag_materials])


def r005(ctx: Ctx) -> Verdict:
    target = ctx.meta.get("target_field") or "型号"
    pattern = r"^材料编号$" if "材料编号" in target else r"^型号$"
    materials = ctx.package_photos or ctx.materials
    if not materials:
        return ambiguous("未提交包装材料。")
    occluded = []
    for material in materials:
        facts = ctx.facts_of(material)
        if facts and (facts.masked_lines or facts.scene.get("occluders")):
            occluded.append(material)
    if not occluded:
        return pass_("目标字段在主视图中没有被遮挡。", [ctx.ev(materials[0], fact="目标字段无遮挡")],
                     "no_occlusion")
    main = occluded[0]
    others = [m for m in materials if m["material_id"] != main["material_id"]]
    if not others:
        return reject("目标字段被可见遮挡物覆盖，且未提供无遮挡补充视图。",
                      [ctx.ev(main)], "occluded_no_supplement")
    supplement = next((m for m in others if ctx.scene_flag(m, "supplement_for")
                       or ctx.scene_flag(m, "unoccluded_view")), others[0])

    def key_of(material):
        return ctx.field(material, r"^材料编号$") or ctx.field(material, r"^型号$")

    main_key, sup_key = key_of(main), key_of(supplement)
    if main_key is None or sup_key is None:
        return ambiguous("补充视图的关联键（编号/型号）不可读，无法确认与主视图同属一件商品。",
                         [ctx.ev(main), ctx.ev(supplement)], "supplement_identity_unknown")
    same_kind = ("编号" in main_key.line.text) == ("编号" in sup_key.line.text)
    if same_kind and "编号" in main_key.line.text:
        same = same_id(main_key.value, sup_key.value)
    elif same_kind:
        same = same_model(main_key.value, sup_key.value)
    else:
        return ambiguous("主视图与补充视图给出的关联键类型不同，无法确认同一性。",
                         [ctx.ev(main), ctx.ev(supplement)], "supplement_identity_unknown")
    if not same:
        return reject("补充视图的标识与主视图不一致，属于其他标签。",
                      [ctx.ev(main), ctx.ev(supplement)], "supplement_other_label")
    hit = ctx.field(supplement, pattern)
    if hit:
        return pass_("补充视图展示了同一标签目标字段的无遮挡内容。",
                     [ctx.ev(main), ctx.ev(supplement, hit.line)], "supplement_verified")
    return ambiguous("补充视图与主视图同属一件商品，但目标字段仍不可读。",
                     [ctx.ev(main), ctx.ev(supplement)], "supplement_field_unreadable")


def r006(ctx: Ctx) -> Verdict:
    has_serial = any(ctx.field(m, r"^批次号$") or ctx.field(m, r"^序列号$") for m in ctx.materials)
    if not has_serial:
        return na("材料未标注批次号或序列号，本规则不适用。")
    sources = {m["material_id"]: ctx.context(m).get("source_type") for m in ctx.materials}
    known = [s for s in sources.values() if s]
    if not known:
        return ambiguous("文件来源类型未知，无法确认批次/序列号来自实拍。",
                         [ctx.ev(ctx.materials[0])], "source_type_unknown")
    if all(s in ("design", "render") for s in known):
        return reject("批次/序列号仅出现在标为设计稿或渲染图的文件中。",
                      [ctx.ev(ctx.materials[0])], "not_photo_evidence")
    return pass_("批次/序列号来自实拍材料。", [ctx.ev(ctx.materials[0])])
