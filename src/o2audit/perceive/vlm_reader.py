"""视觉事实读取器：调用 OpenAI 兼容的多模态接口，把一张图读成 Facts。

设计约束：
- 只产出事实（文本行 + 框 + 图形 + 场景标志），不做规则判断；
- 输出必须过 schema 校验，坏 JSON 直接抛错而不是猜；
- 端点、模型、超时来自配置/环境变量，便于替换模型；
- 失败重试后抛 ReaderError，由流水线转成 error 输出（绝不伪装成 ambiguous）。
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.request

from ..facts import Box, Element, Facts, TextLine


class ReaderError(RuntimeError):
    pass


PROMPT = """你是商品合规审核的读图器。只做“读出事实”，不做任何通过/驳回判断。

对这张图片输出一个 JSON 对象：
{
  "face": "正面/背面/侧面/内页/附签/其他",
  "lines": [{"text": "图片中的一行原文", "bbox": [x1,y1,x2,y2], "confidence": 0.0-1.0}],
  "boxes": [{"bbox": [x1,y1,x2,y2], "void": false}],
  "elements": [{"kind": "hollow_circle|solid_dot|triangle|square|matrix|arrow|cut_line|occluder|connector", "bbox": [...], "attrs": {}}],
  "scene": {"source_type": "photo|design|render|unknown", "is_standard_front_view": true,
            "fully_visible": true, "occluded": false, "opening_line_crosses_label": false,
            "tag_connected": true, "bilingual": false, "color_mode": "color|grayscale|unknown"},
  "notes": "无法结构化但影响审核的观察，例如被遮挡、边界不清、页面编号"
}

要求：
1. bbox 用归一化坐标 [x1,y1,x2,y2]，原点左上，紧贴文字墨迹或图形外接框，不要框整页。
2. 一行文字一个条目，保留原文（含标点、大小写、全半角），不翻译、不补全。
3. 看不清的字照实写“（不可读）”并降低 confidence；不要猜测。
4. 作废标签/文件在 boxes.void 标 true。
5. 灰色/白色遮盖条、贴纸、手指等挡住文字时，`occluded=true`，在 `notes` 写清被挡的是哪个字段；**不要**用上下文补出被挡的字。
6. 区分“外包装”与“附签/贴纸”：附签是独立小片，可能有一条细线连到包装；用 `elements` 的 `connector` 记录连线，并在 `notes` 说明是否可见连接。
7. 斜纹填充的单元格或区域不可读：在 `elements` 里用 `kind="matrix"`、`attrs.cell_readable=false` 标出，不要臆测其记录。
8. 同一字段出现多次就逐条列出（不要合并）；被裁掉边缘、只有局部文字时在 `notes` 写“边界不可见”。
9. 只输出 JSON，不要解释。"""


def _endpoint(config: dict) -> tuple[str, str, str]:
    base = (config.get("base_url") or os.environ.get("OPENAI_BASE_URL")
            or "https://api.openai.com/v1").rstrip("/")
    key = config.get("api_key") or os.environ.get("OPENAI_API_KEY") or ""
    model = config.get("model") or os.environ.get("O2_MODEL") or "gpt-4o-mini"
    if not key:
        raise ReaderError("未配置 OPENAI_API_KEY / config.api_key，无法调用视觉模型")
    return base + "/chat/completions", key, model


def _image_part(path: str) -> dict:
    with open(path, "rb") as fh:
        raw = fh.read()
    return {"type": "image_url",
            "image_url": {"url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii")}}


def _post(url: str, key: str, payload: dict, timeout: int) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ReaderError("模型未返回 JSON 对象")
    return json.loads(text[start:end + 1])


def _bbox(value) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if not all(0.0 <= v <= 1.0 for v in (x1, y1, x2, y2)) or x1 >= x2 or y1 >= y2:
        return None
    return [x1, y1, x2, y2]


class VlmReader:
    name = "vlm"

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.timeout = int(self.config.get("timeout_seconds", 90))
        self.retries = int(self.config.get("max_retries", 2))
        self.base_dir: str = ""  # 由 CLI 设为输入 JSONL 所在目录

    def read(self, task: dict, material: dict) -> Facts:
        url, key, model = _endpoint(self.config)
        material_id = material.get("material_id") or "m0"
        rel = material.get("relative_path", "")
        path = os.path.join(self.base_dir, rel) if getattr(self, "base_dir", None) else rel
        if not os.path.exists(path):
            raise ReaderError("材料缺失：" + rel)
        facts = Facts(material_id=material_id)
        payload = {"model": model, "temperature": 0,
                   "messages": [{"role": "user", "content": [
                       {"type": "text", "text": PROMPT},
                       {"type": "text", "text": f"面={material.get('face') or ''} 源页={material.get('page_index') or 1}"},
                       _image_part(path)]}]}
        last = None
        for attempt in range(self.retries + 1):
            try:
                body = _post(url, key, payload, self.timeout)
                data = _extract_json(body["choices"][0]["message"]["content"])
                self._fill(facts, data, material)
                if facts.lines or facts.elements or facts.boxes or facts.scene:
                    return facts
                raise ReaderError("模型返回空事实")
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
        raise ReaderError(f"视觉读取失败：{type(last).__name__}: {last}")

    def _fill(self, facts: Facts, data: dict, material: dict) -> None:
        for line in data.get("lines", []):
            bbox = _bbox(line.get("bbox"))
            text = str(line.get("text", "")).strip()
            if bbox is None or not text:
                continue
            facts.lines.append(TextLine(text=text, bbox=bbox,
                                        box_id=str(line.get("box_id") or ""),
                                        confidence=float(line.get("confidence", 1.0))))
        for box in data.get("boxes", []):
            bbox = _bbox(box.get("bbox"))
            if bbox:
                facts.boxes.append(Box(box_id=str(len(facts.boxes)), bbox=bbox,
                                       void=bool(box.get("void"))))
        for el in data.get("elements", []):
            bbox = _bbox(el.get("bbox"))
            if bbox:
                facts.elements.append(Element(kind=str(el.get("kind") or "unknown"),
                                              bbox=bbox, attrs=el.get("attrs") or {}))
        scene = data.get("scene")
        if isinstance(scene, dict):
            facts.scene.update(scene)
        facts.scene.setdefault("face", data.get("face") or material.get("face") or "")
        facts.scene.setdefault("page_index", material.get("page_index") or 1)
        if data.get("notes"):
            facts.notes.append(str(data["notes"]))
