"""Perception interface.

A reader turns one material (a photographed page) into :class:`Facts`: text lines
with boxes, label boxes, geometric elements and scene flags.  Rules never look at
pixels, so the reader can be swapped (reference reader / VLM reader) without
touching the decision layer.
"""
from __future__ import annotations

from typing import Protocol

from ..facts import Facts


class Reader(Protocol):
    name: str

    def read(self, task: dict, material: dict) -> Facts:  # pragma: no cover - protocol
        ...


def get_reader(kind: str, **kwargs) -> Reader:
    kind = (kind or "gold").lower()
    if kind in ("gold", "reference"):
        from .gold_reader import GoldReader
        return GoldReader(**kwargs)
    if kind in ("vlm", "vision", "model"):
        from .vlm_reader import VlmReader
        return VlmReader(**kwargs)
    if kind in ("winocr", "windows_ocr", "local"):
        from .winocr_reader import WinOcrReader
        return WinOcrReader(**kwargs)
    if kind in ("router", "hybrid"):
        from .router import RouterReader
        return RouterReader(kwargs.get("readers"))
    raise ValueError(f"unknown reader kind: {kind}")
