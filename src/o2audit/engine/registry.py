"""Rule registry: rule_id -> callable, plus rule metadata for citations."""
from __future__ import annotations

import json
from typing import Callable

from . import b001, f01, f02, f03, f04, f05, f06, f07, f08, f09, f10

_MODULES = (f01, f02, f03, f04, f05, f06, f07, f08, f09, f10)


def _build() -> dict[str, Callable]:
    table: dict[str, Callable] = {"B001": b001.evaluate}
    for module in _MODULES:
        for name in dir(module):
            if len(name) == 4 and name.startswith("r0") and name[1:].isdigit():
                rule_id = "R" + name[1:]
                table[rule_id] = getattr(module, name)
    return table


RULES = _build()


def load_rule_meta(path: str) -> dict[str, dict]:
    meta: dict[str, dict] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            meta.setdefault(row["rule_id"], row)
    return meta


def resolve(rule_id: str) -> Callable:
    if rule_id not in RULES:
        raise KeyError(f"no implementation for rule {rule_id}")
    return RULES[rule_id]
