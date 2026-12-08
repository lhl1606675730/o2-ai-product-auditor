"""按规则族路由的本机 OCR / VLM 读取器。

同一张材料，不同规则需要的事实粒度不同：
- 版式与几何类（覆盖面、标签框、附签连接线、图形、矩阵）信任本机检测；
- 文本与语义类（型号、日期、数值、固定文案、证书字段）信任 VLM。

路由只按 `rule_id`（规则语义）决定，不看金标、不按单元调参，因此换对象/版式仍然成立。
"""
from __future__ import annotations

from ..facts import Facts

# 文本/语义类：主型号与兼容型号、固定文案、数值与日期、证书字段、申报条件。
_TEXT_PREFIXES = [
    ("B001", None),      # B001 复合规则单独决定，见下
]

_TEXT_RULES = {
    # F02 身份/型号与字段比对
    "R007", "R008", "R009", "R012", "R013", "R015", "R016", "R017", "R018",
    # F04 固定文案
    "R031", "R032", "R033", "R034", "R035", "R036",
    # F05 数值/日期
    "R037", "R038", "R039", "R040", "R041", "R042",
    # F06 证明文件字段
    "R043", "R044", "R045", "R046", "R047", "R048", "R049",
    # F08/F09 条件与文案冲突
    "R055", "R056", "R057", "R058",
}

# 版式/几何类：封面与页序、遮挡、附签、主视区标记、图形、矩阵、载体。
_OCR_RULES = {
    "R001", "R002", "R003", "R004", "R005", "R006",
    "R010",  # 实测 VLM 在“主型号/兼容型号”分离上更稳，见下方覆盖
    "R019", "R020", "R021", "R022", "R023", "R024", "R025", "R026", "R027",
    "R028", "R029", "R030",
    "R050", "R051", "R052", "R053", "R054",
    "R059", "R060",
}

# 与“族默认”不同的实测覆盖：R010 是纯文本字段比对，VLM 明显更好。
_OVERRIDES = {"R010": "vlm"}


def route_for(rule_id: str) -> str:
    """返回 'vlm' 或 'winocr'。未知规则按复合规则处理（本机 OCR 更全）。"""
    if rule_id in _OVERRIDES:
        return _OVERRIDES[rule_id]
    if rule_id in _TEXT_RULES:
        return "vlm"
    return "winocr"


class RouterReader:
    name = "router"

    def __init__(self, readers: dict | None = None):
        self.readers = readers or {}
        self._base_dir = ""

    # CLI 用 hasattr(reader, "base_dir") 判断是否注入输入目录；属性必须真实存在。
    @property
    def base_dir(self) -> str:
        return self._base_dir

    @base_dir.setter
    def base_dir(self, value: str) -> None:
        self._base_dir = value
        for reader in self.readers.values():
            if hasattr(reader, "base_dir"):
                reader.base_dir = value

    def read(self, task: dict, material: dict) -> Facts:
        kind = route_for(str(task.get("rule_id") or ""))
        reader = self.readers.get(kind)
        if reader is None:  # 某种读取器不可用时退回另一种，而不是整单失败
            reader = next(iter(self.readers.values()))
        return reader.read(task, material)
