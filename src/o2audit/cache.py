"""感知层结果缓存：把“读图”从“判定”里拆出来后，读图就可以按内容寻址复用。

缓存键 = 材料文件内容的 sha256 + 读取器指纹 + 材料在任务里的角色信息。
判定（规则、阈值、决策顺序）不参与缓存键：改规则只会让“判定”重算，
不会让“读图”重算；反过来，换图只会让该图重读，其他单元全部命中。

设计上刻意保持“笨”：一个键一个 JSON 文件，命中即反序列化，不命中就写。
这样缓存可以被安全删除、可以逐条核对，也不会因为并发写坏一个索引。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile

from .facts import Facts


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint(paths: list[str] | None = None, label: str = "") -> str:
    """读取器指纹：代码/金标/覆盖文件一变，缓存自动失效。"""
    h = hashlib.sha256(label.encode("utf-8"))
    for path in paths or []:
        if path and os.path.exists(path):
            h.update(_sha256_file(path).encode("ascii"))
    return h.hexdigest()[:16]


class FactsCache:
    def __init__(self, root: str, namespace: str):
        self.root = os.path.join(root, namespace)
        os.makedirs(self.root, exist_ok=True)
        self.hits = 0
        self.misses = 0
        self.bytes_read = 0

    # ------------------------------------------------------------------
    def key(self, material_path: str, material: dict) -> str | None:
        try:
            digest = _sha256_file(material_path)
        except OSError:
            return None
        role = "|".join(str(material.get(k) or "") for k in
                        ("material_id", "material_type", "document_id", "page_index", "face_id"))
        return hashlib.sha256(f"{digest}|{role}".encode("utf-8")).hexdigest()[:32]

    def get(self, key: str) -> Facts | None:
        path = os.path.join(self.root, key + ".json")
        try:
            with open(path, encoding="utf-8") as fh:
                return Facts.from_dict(json.load(fh))
        except (OSError, ValueError, KeyError):
            self.misses += 1
            return None

    def put(self, key: str, facts: Facts) -> None:
        path = os.path.join(self.root, key + ".json")
        try:
            fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(facts.to_dict(), fh, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, path)
            self.bytes_read += os.path.getsize(path)
        except OSError:
            pass

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {"hits": self.hits, "misses": self.misses, "total": total,
                "hit_rate": round(self.hits / total, 4) if total else 0.0}
