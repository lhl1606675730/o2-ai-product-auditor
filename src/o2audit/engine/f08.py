"""F08 证明文件：首页编号、有效期、覆盖型号、作废、版本、撤回日期。"""
from __future__ import annotations

import re

from .base import Ctx, Verdict, pass_, reject, ambiguous, na, same_model, merge_evidence
from ..normalize import parse_date, nfkc_strip

WILDCARD = ("*", "＊", "系列", "全系", "全部型号", "所有型号", "各型号", "all", "any", "等")


def cert_first(ctx: Ctx):
    pages = ctx.cert_pages
    if not pages:
        return None
    for page in pages:
        if ctx.page(page) == 1:
            return page
    return pages[0]


def r043(ctx: Ctx) -> Verdict:
    page = cert_first(ctx)
    if page is None:
        return ambiguous("未提交证明文件首页。")
    hit = ctx.field(page, r"^材料编号$")
    if hit is None:
        return reject("证明文件首页没有材料编号字段。", [ctx.ev(page)], "cert_id_missing")
    if not nfkc_strip(hit.value):
        return reject("证明文件首页材料编号字段为空。", [ctx.ev(page, hit.line)], "cert_id_empty")
    if re.search(r"\.(png|jpg|jpeg|pdf)$", hit.value, re.I) or "http" in hit.value.lower():
        return reject("材料编号字段疑似填入了文件名或链接。", [ctx.ev(page, hit.line)],
                      "cert_id_not_field")
    return pass_(f"证明文件首页材料编号非空（{hit.value}）。", [ctx.ev(page, hit.line)])


def r044(ctx: Ctx) -> Verdict:
    page = cert_first(ctx)
    if page is None:
        return ambiguous("未提交证明文件。")
    start_hit = ctx.field(page, r"^有效起始日$")
    end_hit = ctx.field(page, r"^有效截止日$")
    if start_hit is None or end_hit is None:
        return reject("证明文件缺少有效起始日或有效截止日。", [ctx.ev(page)], "cert_validity_missing")
    start = parse_date(start_hit.value)
    end = parse_date(end_hit.value)
    if start is None or end is None:
        return reject("证明文件有效期不是合法公历日期。",
                      [ctx.ev(page, start_hit.line), ctx.ev(page, end_hit.line)], "cert_date_invalid")
    if start > end:
        return reject("证明文件有效起始日晚于截止日。",
                      [ctx.ev(page, start_hit.line), ctx.ev(page, end_hit.line)], "cert_date_order_invalid")
    if ctx.review_date is None:
        return ambiguous("缺少审核基准日期。")
    if not (start <= ctx.review_date <= end):
        return reject(f"审核日 {ctx.review_date.isoformat()} 不在有效期 {start.isoformat()} 至 {end.isoformat()} 内。",
                      [ctx.ev(page, start_hit.line), ctx.ev(page, end_hit.line)], "cert_expired")
    return pass_(f"审核日位于有效期闭区间内（{start.isoformat()} 至 {end.isoformat()}）。",
                 [ctx.ev(page, start_hit.line), ctx.ev(page, end_hit.line)])


def r045(ctx: Ctx) -> Verdict:
    page = cert_first(ctx)
    if page is None:
        return ambiguous("未提交证明文件。")
    hit = ctx.field(page, r"^覆盖型号$")
    declared = ctx.declared_model()
    if hit is None:
        return ambiguous("未读到覆盖型号字段。", [ctx.ev(page)])
    text = hit.value
    if any(w.lower() in text.lower() for w in WILDCARD):
        return reject("覆盖型号使用通配符、系列名或「全部型号」表述。", [ctx.ev(page, hit.line)],
                      "coverage_wildcard")
    listed = [x for x in re.split(r"[、,，;；/\s]+", text) if x]
    if not declared:
        return ambiguous("申报未声明型号。", [ctx.ev(page, hit.line)])
    if not any(same_model(declared, m) for m in listed):
        return reject(f"覆盖型号清单未包含申报型号「{declared}」。", [ctx.ev(page, hit.line)],
                      "coverage_missing_model")
    return pass_(f"覆盖型号逐项列出且包含 {declared}。", [ctx.ev(page, hit.line)])


def r046(ctx: Ctx) -> Verdict:
    pages = ctx.cert_pages
    if not pages:
        return ambiguous("未提交证明文件。")
    fuzzy = False
    for page in pages:
        flag = ctx.scene_flag(page, "void")
        if flag is True:
            return reject("证明文件带清晰的「作废」标记。", [ctx.ev(page, fact="文件标注作废")],
                          "cert_void")
        if flag is None:
            fuzzy = True
        if flag is False:
            continue
        facts = ctx.facts_of(page)
        if facts and facts.has("作废"):
            return reject("证明文件文字中出现「作废」。", [ctx.ev(page, fact="作废")], "cert_void")
    if fuzzy:
        return ambiguous("作废标记模糊，无法确认是否为作废。", [ctx.ev(pages[0])], "void_unclear")
    return pass_("证明文件未见作废标记。", [ctx.ev(pages[0])])


def r047(ctx: Ctx) -> Verdict:
    required = ctx.meta.get("required_document_version")
    if not required:
        return ambiguous("任务未给出 required_document_version。")
    page = cert_first(ctx)
    if page is None:
        return ambiguous("未提交证明文件。")
    hit = ctx.field(page, r"^版本$")
    if hit is None:
        return ambiguous("证明文件未读到版本字段。", [ctx.ev(page)])
    if nfkc_strip(hit.value) != nfkc_strip(required):
        return reject(f"证明文件版本「{hit.value}」与指定版本「{required}」不一致。",
                      [ctx.ev(page, hit.line)], "cert_version_mismatch")
    return pass_(f"证明文件版本与指定版本一致（{required}）。", [ctx.ev(page, hit.line)])


def r048(ctx: Ctx) -> Verdict:
    withdrawal = ctx.meta.get("withdrawal_date")
    if not withdrawal:
        return naive_validity(ctx)
    page = cert_first(ctx)
    if page is None:
        return ambiguous("未提交证明文件。")
    withdraw = parse_date(withdrawal)
    if withdraw is None:
        return ambiguous("撤回日期不可解析。", [ctx.ev(page)])
    issued_hit = ctx.field(page, r"^签发日$")
    issued = parse_date(issued_hit.value) if issued_hit else None
    if issued and withdraw < issued:
        return ambiguous("撤回日期早于签发日，规则定义的时间矛盾。",
                         [ctx.ev(page, issued_hit.line)], "withdrawal_before_issue")
    if ctx.review_date is None:
        return ambiguous("缺少审核基准日期。")
    if ctx.review_date >= withdraw:
        return reject(f"审核日 {ctx.review_date.isoformat()} 不早于撤回日 {withdraw.isoformat()}。",
                      [ctx.ev(page, fact=f"撤回日 {withdraw.isoformat()}")], "cert_withdrawn")
    return naive_validity(ctx, prefix="审核日早于撤回日；")


def naive_validity(ctx: Ctx, prefix: str = "") -> Verdict:
    verdict = r044(ctx)
    if verdict.label == "pass":
        verdict.reason = prefix + verdict.reason
    return verdict
