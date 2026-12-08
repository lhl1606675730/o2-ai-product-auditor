"""Structured requirements (SOP) for every rule, plus teacher-feedback review.

``SPECS`` is the human-reviewable layer: what may be checked, in which order, on
which material, and what counts as evidence.  ``build_spec`` merges it with the
shipped rule text hash so an artifact can be traced back to the exact rule
version that produced it.
"""
from __future__ import annotations

import hashlib
import re

PROTOCOL_VERSION = "1.3.1"


def _s(applies, checks, order, evidence, note="") -> dict:
    return {"applicability": applies, "checks": checks, "decision_order": order,
            "evidence": evidence, "clarification": note}


_GEN_ORDER = ["条件不成立/未提交→not_applicable", "同级冲突→ambiguous",
              "确认不满足→reject", "影响结论的未知→ambiguous", "全部满足→pass"]


SPECS: dict[str, dict] = {
    "B001": _s(
        "Q 市场、桌面灯、可充电、单件；三项缺失→unknown",
        ["包装同标签含型号与材料编号", "型号归一后等于申报型号", "材料编号为 QLAB-+6 位",
         "最长边≥阈值须印贴外包装，<阈值允许固定吊牌", "证明含编号/覆盖型号/起止日",
         "编号与包装一致", "覆盖型号含申报型号且无通配", "起止合法且审核日落在闭区间",
         "有效材料互相冲突→ambiguous"],
        ["冲突", "不满足", "未知", "全部满足"],
        ["包装标签两行", "证明四字段", "审核日"]),
    "R001": _s("包装材料已提交", ["包装主面四周边界完整可见", "遮挡物压住边界→unknown"],
               _GEN_ORDER, ["包装主面图"]),
    "R002": _s("包装材料已提交", ["required_faces 每个检查面都有照片", "一张图可覆盖多面"],
               _GEN_ORDER, ["各检查面照片"]),
    "R003": _s("证明文件已提交", ["总页数等于 expected_page_count", "1..N 页逐页可核验页码"],
               _GEN_ORDER, ["逐页页码"]),
    "R004": _s("附签材料已提交", ["连接件与包装/商品同框", "仅独立吊牌照→reject"],
               _GEN_ORDER, ["附签与连接件同框图"]),
    "R005": _s("目标字段被遮挡", ["补图须为同字段无遮挡视图", "关联键同编号→可补全",
                                "编号不同→reject", "关联键不可读→ambiguous"],
               ["同一性先于可读性"], ["原图", "补图"]),
    "R006": _s("需核对批次/流水号", ["source_type=photo 才可作为实拍依据",
                                    "design/render→reject", "来源不可判定→ambiguous"],
               _GEN_ORDER, ["实拍照片"]),
    "R007": _s("包装材料已提交", ["包装型号归一后等于 declared_model"], _GEN_ORDER, ["型号行"]),
    "R008": _s("套装商品", ["组件型号集合与申报集合一致", "重复项不增加集合"], _GEN_ORDER,
               ["各组件型号"]),
    "R009": _s("独立销售多件", ["每件可读且序列号互不相同"], _GEN_ORDER, ["各件序列号"]),
    "R010": _s("存在主型号与兼容型号", ["兼容型号不得替代主型号", "主型号必须匹配申报"],
               ["主型号不清→ambiguous"], ["主型号行", "兼容型号行"]),
    "R011": _s("存在 old_model", ["新旧型号替代关系须在证明中明确"], _GEN_ORDER, ["替代关系句"]),
    "R012": _s("型号含 0/1 或 O/I", ["按字符身份严格比较", "图像无法区分→ambiguous"],
               _GEN_ORDER, ["型号行"]),
    "R013": _s("需要材料编号", ["QLAB- 后恰好 6 位数字（允许前导零）"], _GEN_ORDER, ["编号行"]),
    "R014": _s("需要批次号", ["YYYYMMDD 为真实日期", "连字符后恰好 3 位流水"],
               ["格式→日期真实性"], ["批次号行"]),
    "R015": _s("申报件数", ["正整数且带「件」单位"], _GEN_ORDER, ["件数行"]),
    "R016": _s("需要支持地址", ["https:// 开头且 host 非空"], _GEN_ORDER, ["支持地址行"]),
    "R017": _s("需要启用日/截止日", ["两日期均合法且有序", "仅一端缺失→reject"],
               _GEN_ORDER, ["两个日期行"]),
    "R018": _s("双语包装", ["产品名称与 Product Name 均非空"], _GEN_ORDER, ["两行名称"]),
    "R019": _s("需要包装正面", ["主型号标签位于 face_id=front 的检查面"],
               ["缺正面→ambiguous"], ["主型号行", "检查面"]),
    "R020": _s("需要序列号", ["序列号须在商品本体，不在包装/可取下纸张"],
               ["载体未知→ambiguous"], ["序列号与载体"]),
    "R021": _s("包装材料已提交", ["型号与材料编号同一边界", "缺字段→reject", "边界不可辨认→ambiguous"],
               ["边界", "缺字段"], ["两字段行", "标签边界"]),
    "R022": _s("需要材料编号", ["最长边<80mm 允许固定附签", "≥80mm 须在外包装"],
               _GEN_ORDER, ["编号行", "尺寸声明"]),
    "R023": _s("存在开封切线", ["切线不得穿过型号或编号字段"], _GEN_ORDER, ["切线", "字段框"]),
    "R024": _s("练习标志", ["中心位于展示面上半区（中线算上半区）"], _GEN_ORDER, ["标志", "展示面"]),
    "R025": _s("空心圆标志", ["闭合、无填充、无文字"], _GEN_ORDER, ["圆标"]),
    "R026": _s("三角点标", ["三角边框闭合", "实心点位于框内且只有一个"], _GEN_ORDER, ["三角", "点"]),
    "R027": _s("圆方组合标", ["圆与方同时存在且圆心在方形左侧"], _GEN_ORDER, ["圆", "方"]),
    "R028": _s("需颜色点", ["蓝版蓝点/黄版黄点", "灰度图→ambiguous"], _GEN_ORDER, ["色点"]),
    "R029": _s("正面星标", ["恰好 3 枚实心星", "空心/作废不计"], _GEN_ORDER, ["星标"]),
    "R030": _s("标志尺寸", ["标志高度≥型号字符高 1.5 倍", "斜视/遮挡→ambiguous"],
               _GEN_ORDER, ["标志与字符高度"]),
    "R031": _s("练习用途", ["完整六字「仅供练习使用」"], _GEN_ORDER, ["该行"]),
    "R032": _s("场景声明", ["同时出现室内与室外长期放置→reject", "条件未触发→na"],
               _GEN_ORDER, ["两句声明"]),
    "R033": _s("组装说明", ["三步按 1连接底座→2固定主体→3检查连接 顺序出现"],
               _GEN_ORDER, ["三步文字"]),
    "R034": _s("可拆卸收纳", ["使用中不可拆卸 + 收纳时可拆卸，两条同时满足"],
               _GEN_ORDER, ["两条声明"]),
    "R035": _s("语言模式", ["中文→保持干燥", "英文→Keep dry（大小写精确）", "双语→两者"],
               _GEN_ORDER, ["对应语言行"]),
    "R036": _s("倒置警示", ["出现「请勿倒置」", "仅有「请倒置」→reject", "条件未触发→na"],
               _GEN_ORDER, ["警示行"]),
    "R037": _s("容量申报", ["容量数值与申报一致", "1L=1000mL"], _GEN_ORDER, ["容量行"]),
    "R038": _s("重量申报", ["净重≤总重", "两者均为正数", "1kg=1000g"], _GEN_ORDER, ["两重量行"]),
    "R039": _s("高度可调", ["区间包含申报高度（含端点）", "1cm=10mm"], _GEN_ORDER, ["高度区间"]),
    "R040": _s("填充物比例", ["三项 0-100", "合计恰好 100", "缺失不得当 0"], _GEN_ORDER, ["三项百分比"]),
    "R041": _s("正背面重量", ["两值均>0", "差值≤较大值的 1%（等于 1% 允许）"],
               ["不可读→ambiguous"], ["正/背面重量"]),
    "R042": _s("生产日期", ["生产日+30 天≥审核日≥生产日"], _GEN_ORDER, ["生产日期"]),
    "R043": _s("证明首页", ["首页材料编号非空，不取自文件名/二维码/页脚"],
               ["不可读→ambiguous"], ["首页编号"]),
    "R044": _s("证明有效期", ["起止合法且有序", "审核日落在闭区间"], _GEN_ORDER, ["起止日"]),
    "R045": _s("覆盖型号", ["完整清单包含申报型号", "通配/系列表述→reject"], _GEN_ORDER, ["覆盖型号行"]),
    "R046": _s("证明作废", ["明确「作废」→reject", "模糊作废标记→ambiguous"],
               ["作废先于有效期"], ["作废标记"]),
    "R047": _s("文件版本", ["版本号等于 required_document_version"], _GEN_ORDER, ["版本行"]),
    "R048": _s("存在撤回日期", ["审核日<撤回日→按有效期", "≥撤回日→reject",
                              "撤回日早于签发日→ambiguous"], _GEN_ORDER, ["撤回日", "有效期"]),
    "R049": _s("需要编号三方一致", ["包装、证明首页、申报编号三者相等"], _GEN_ORDER,
               ["三处编号"]),
    "R050": _s("组件对应矩阵", ["组件号-型号配对逐项一致", "集合相同但交换→reject",
                              "单元格不可读→ambiguous", "已确认错配优先于其他未知"],
               ["错配", "未知"], ["矩阵/表格"]),
    "R051": _s("需要批次区间", ["批次为区间内整数（前导零无关）"], _GEN_ORDER, ["批次号", "区间"]),
    "R052": _s("多型号多规格", ["每个型号恰好一个规格", "申报型号规格与包装一致"], _GEN_ORDER,
               ["规格行"]),
    "R053": _s("证明附图", ["附图可见字段与包装主型号/编号一致"], _GEN_ORDER, ["附图字段"]),
    "R054": _s("两份同编号证明", ["联系方不同→ambiguous"], ["冲突先于结论"], ["两份证明"]),
    "R055": _s("桌面灯且可充电", ["包装含「充电前阅读说明」", "条件不成立→na"], _GEN_ORDER, ["提示文字"]),
    "R056": _s("declared_quantity>1", ["包装含「内含物」清单", "数量=1→na",
                                      "数量非正整数/缺失→ambiguous"], _GEN_ORDER, ["清单"]),
    "R057": _s("需要材料编号", ["编号在包装上，或固定附签与包装连接清晰", "不得拼接"],
               _GEN_ORDER, ["编号与载体"]),
    "R058": _s("需要生产日期", ["生产日<2026-01-01→OLD- 前缀", "否则 NEW-", "大小写精确"],
               _GEN_ORDER, ["生产日期", "型号"]),
    "R059": _s("练习盒", ["蓝版同时被要求须有与不得有空心圆→同级冲突 ambiguous",
                        "非蓝版按正面须有空心圆", "非练习盒→na"], ["冲突"], ["正面与圆标"]),
    "R060": _s("练习盒包装", ["型号可在较小包装的附签上", "「较小」未定义→仅附签时 ambiguous"],
               _GEN_ORDER, ["型号与载体"]),
}


def build_spec(row: dict) -> dict:
    rule_id = row.get("rule_id") or ""
    if not rule_id or not row.get("version"):
        raise ValueError(f"规则缺少 rule_id/version：{rule_id or '<空>'}")
    rule_text = row.get("rule_text")
    if not isinstance(rule_text, str) or not rule_text.strip():
        raise ValueError(f"{rule_id}@{row.get('version')} 缺少 rule_text，无法生成可追溯产物")
    entry = SPECS.get(rule_id) or _s("规则原文", [rule_text[:120]], _GEN_ORDER, [])
    from .engine import registry
    func = registry.RULES.get(rule_id)
    return {
        "rule_id": rule_id,
        "rule_version": row.get("version"),
        "title": row.get("title"),
        "rule_family_id": row.get("rule_family_id"),
        "source_type": row.get("source_type"),
        "source_sha256": hashlib.sha256(rule_text.encode("utf-8")).hexdigest(),
        "requirement": entry,
        "implementation": f"{func.__module__}.{func.__name__}" if func else None,
        "artifact_version": "pending",
        "protocol_version": PROTOCOL_VERSION,
    }


_REJECT_ADVICE = [
    (r"不可读.*(驳回|不通过)|(驳回|不通过).*不可读",
     "不可读属于证据不足，按总则 §2 应输出 ambiguous 而非 reject；该建议会改变三值语义。"),
    (r"看不清.*(驳回|不通过)|(驳回|不通过).*看不清",
     "看不清属于证据不足，按总则 §2 应输出 ambiguous；不可读不等于缺失。"),
    (r"(边界|界限|边框).*(不可确认|无法确认|未知).*(通过|pass)|先按通过",
     "边界/标签不可确认时无法证明满足，按 R021 与总则 §2 应为 ambiguous 而非 pass。"),
    (r"(用|按).*申报(值|型号|编号).*(补全|填充|替代)",
     "申报值不能替代材料事实；以申报补全会把「不确定」误判为「满足」。"),
    (r"兼容型号.*(替代|视为).*主型号",
     "R010 明确兼容型号不得替代主型号。"),
    (r"(估计|推算|测量).*(尺寸|最长边)",
     "R022 尺寸只认申报声明，不从照片估计。"),
    (r"(全组|对照).*(部分|一项).*(正确|通过)",
     "对照模块要求整组全部正确才计分。"),
]


def review_teacher(item: dict) -> tuple[str, str, dict | None]:
    """Judge a teacher proposal before touching the artifact.

    Returns ``(decision, reason, patch)``.  The default is ``defer``: without
    the hidden labels a proposal cannot be proven to improve the protected set,
    and an unproven change may break results that are already correct.
    """
    proposal = (item.get("teacher_proposal") or "").strip()
    if not proposal:
        return "defer", "反馈未给出可执行的修改建议。", None
    for pattern, reason in _REJECT_ADVICE:
        if re.search(pattern, proposal):
            return "reject", "不建议采纳：" + reason, None
    rule_id = (item.get("rule_id") or "").upper()
    numbers = re.findall(r"(\d{2,4})\s*(?:mm|毫米)", proposal)
    if rule_id == "B001" and numbers and any(n not in ("80", "100") for n in numbers):
        return "reject", ("B001 3.0/3.1 的 100mm/80mm 分界来自规则原文，"
                          "反馈中的数值与原文不一致，维持现值并记录为口径争议。"), None
    if numbers and any(n not in ("80", "100") for n in numbers):
        return "reject", ("毫米阈值改动缺少规则版本授权；规则原文未给出该数值，"
                          "按总则 §5 形成澄清项而不是直接改判定。"), None
    return "defer", "建议未与规则原文冲突，但影响面无法在保护集上验证，本版保持行为不变并进入复核队列。", None
