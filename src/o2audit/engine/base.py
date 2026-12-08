"""Rule execution context, verdict objects and the predicates shared by all rules.

Every rule is a pure function ``Ctx -> Verdict``.  A rule may only read the task
declaration, the review date and the perceived facts; it may not call a model or
touch the network.  That is what makes a verdict reproducible and reviewable.
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from ..facts import Box, Element, Facts, TextLine, contains, elements_of
from ..normalize import nfkc_strip, norm_id, norm_model, parse_date

PASS = "pass"
REJECT = "reject"
AMBIGUOUS = "ambiguous"

APPLICABLE = "applicable"
NOT_APPLICABLE = "not_applicable"
UNKNOWN_APP = "unknown"


@dataclass
class Evidence:
    material_id: str
    page_index: int
    fact: str
    bbox: Optional[list[float]] = None

    def to_dict(self) -> dict:
        out = {"material_id": self.material_id, "page_index": self.page_index, "fact": self.fact}
        if self.bbox:
            out["bbox"] = list(self.bbox)
        return out


@dataclass
class Verdict:
    label: str
    applicability: str
    reason_code: str
    reason: str
    evidence: list[Evidence] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "applicability": self.applicability,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass
class FieldHit:
    value: str
    line: TextLine
    box_id: Optional[str]
    material_id: str

    def evidence(self, page_index: int) -> Evidence:
        return Evidence(self.material_id, page_index, self.line.text, list(self.line.bbox))


def pass_(reason, evidence=(), code="all_requirements_met") -> Verdict:
    return Verdict(PASS, APPLICABLE, code, reason, list(evidence))


def reject(reason, evidence=(), code="requirement_not_met") -> Verdict:
    return Verdict(REJECT, APPLICABLE, code, reason, list(evidence))


def ambiguous(reason, evidence=(), code="evidence_insufficient") -> Verdict:
    return Verdict(AMBIGUOUS, APPLICABLE, code, reason, list(evidence))


def na(reason, evidence=(), code="rule_not_applicable") -> Verdict:
    return Verdict(PASS, NOT_APPLICABLE, code, reason, list(evidence))


def unknown_app(reason, evidence=(), code="applicability_unknown") -> Verdict:
    return Verdict(AMBIGUOUS, UNKNOWN_APP, code, reason, list(evidence))


class Ctx:
    """Everything a rule is allowed to look at."""

    def __init__(self, task: dict, facts: dict[str, Facts], rule: dict):
        self.task = task
        self.rule = rule
        self.rule_id = task["rule_id"]
        self.rule_version = task["rule_version"]
        self.meta: dict = task.get("metadata") or {}
        self.review_date = parse_date(task.get("review_date"))
        self.materials = task.get("materials") or []
        self._facts = facts

    # -- materials -------------------------------------------------------
    @property
    def any_material(self) -> Optional[dict]:
        return self.materials[0] if self.materials else None

    def materials_with_role(self, *roles: str) -> list[dict]:
        return [m for m in self.materials if m.get("role") in roles]

    @property
    def package_photos(self) -> list[dict]:
        return self.materials_with_role("package_photos")

    @property
    def cert_pages(self) -> list[dict]:
        return sorted(self.materials_with_role("certificate_pages"), key=lambda m: m.get("page_index", 1))

    @property
    def tags(self) -> list[dict]:
        return self.materials_with_role("tag_photos", "tag_photo")

    @property
    def first(self) -> Optional[dict]:
        return self.package_photos[0] if self.package_photos else (self.materials[0] if self.materials else None)

    def facts_of(self, material: Optional[dict]) -> Optional[Facts]:
        if not material:
            return None
        return self._facts.get(material["material_id"])

    @property
    def facts(self) -> Facts:
        found = self.facts_of(self.first)
        return found if found is not None else Facts(material_id="")

    def page(self, material: dict) -> int:
        return int(material.get("page_index", 1))

    # -- field access ----------------------------------------------------
    def field(self, material: Optional[dict], key: str) -> Optional[FieldHit]:
        if not material:
            return None
        facts = self.facts_of(material)
        if facts is None:
            return None
        hit = facts.field(key)
        if not hit:
            return None
        value, line = hit
        return FieldHit(value, line, line.box_id, material["material_id"])

    def first_field(self, key: str, role: Optional[str] = None) -> Optional[FieldHit]:
        mats = self.materials_with_role(role) if role else self.materials
        for material in mats:
            hit = self.field(material, key)
            if hit:
                return hit
        return None

    def all_fields(self, key: str, material: Optional[dict] = None) -> list[FieldHit]:
        mats = [material] if material else self.materials
        out = []
        for m in mats:
            facts = self.facts_of(m)
            if not facts:
                continue
            for line in facts.lines:
                match = re.match(r"^\s*(?P<k>[^:：]{1,14}?)\s*[:：]\s*(?P<v>.+?)\s*$", line.text)
                if match and re.search(key, nfkc_strip(match.group("k"))):
                    out.append(FieldHit(nfkc_strip(match.group("v")), line, line.box_id, m["material_id"]))
        return out

    def text(self, material: Optional[dict]) -> str:
        facts = self.facts_of(material)
        return facts.text() if facts else ""

    # -- scene -----------------------------------------------------------
    def context(self, material: Optional[dict]) -> dict:
        if not material:
            return {}
        return (self.meta.get("material_context") or {}).get(material["material_id"]) or {}

    def scene_flag(self, material: Optional[dict], key: str, default=None):
        facts = self.facts_of(material)
        if not facts:
            return default
        value = facts.scene.get(key, default)
        return value

    def ev(self, material: dict, line: Optional[TextLine] = None, fact: Optional[str] = None) -> Evidence:
        if line is not None:
            return Evidence(material["material_id"], self.page(material), fact or line.text, list(line.bbox))
        return Evidence(material["material_id"], self.page(material), fact or "已检视该材料")

    def evidence_for(self, hit: Optional[FieldHit], fallback: Optional[dict] = None) -> list[Evidence]:
        if hit is not None:
            return [Evidence(hit.material_id, self._page_of(hit.material_id), hit.line.text, list(hit.line.bbox))]
        if fallback is not None:
            return [self.ev(fallback)]
        return []

    def _page_of(self, material_id: str) -> int:
        for m in self.materials:
            if m["material_id"] == material_id:
                return self.page(m)
        return 1

    # -- metadata shorthands --------------------------------------------
    def meta_value(self, *keys, default=None):
        value: Any = self.meta
        for key in keys:
            if not isinstance(value, dict) or key not in value:
                return default
            value = value[key]
        return value

    @property
    def scenario(self) -> dict:
        return self.meta.get("scenario") or {}

    def declared_model(self) -> Optional[str]:
        value = self.meta.get("declared_model")
        return nfkc_strip(value) if value else None

    def region(self, material: dict, name: str) -> Optional[list[float]]:
        for region in self.meta.get("designated_regions") or []:
            if region.get("material_id") == material["material_id"] and region.get("region_name") == name:
                return region.get("bbox")
        return None

    def cut_lines(self, material: dict) -> list:
        out = []
        for item in self.meta.get("opening_cut_lines") or []:
            if item.get("material_id") == material["material_id"]:
                out.append(item)
        for edge in self.meta.get("opening_edges") or []:
            if edge.get("material_id") == material["material_id"]:
                out.append(edge)
        return out


# ---------------------------------------------------------------------------
# Shared predicates.  A rule that cannot establish a fact returns ambiguous,
# never a guess: the three-valued contract is the core of the SOP.
# ---------------------------------------------------------------------------
def same_model(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return norm_model(a) == norm_model(b)


def same_id(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return norm_id(a) == norm_id(b)


def value_present(value: Optional[str]) -> bool:
    return bool(nfkc_strip(value or ""))


def label_boxes(ctx: Ctx, material: dict) -> list[Box]:
    facts = ctx.facts_of(material)
    return list(facts.boxes) if facts else []


def label_box_for(ctx: Ctx, material: dict, line: TextLine) -> Optional[Box]:
    for box in label_boxes(ctx, material):
        if box.box_id and box.box_id == line.box_id:
            return box
    return None


def elements(ctx: Ctx, material: dict, kind: str) -> list[Element]:
    facts = ctx.facts_of(material)
    return elements_of(facts, kind) if facts else []


def all_elements(ctx: Ctx, material: dict) -> list[Element]:
    facts = ctx.facts_of(material)
    return list(facts.elements) if facts else []


def unreadable(ctx: Ctx, material: dict) -> bool:
    facts = ctx.facts_of(material)
    return bool(facts and facts.scene.get("unreadable"))


def date_or_none(value: Optional[str]) -> Optional[_dt.date]:
    return parse_date(value)


def parse_range(text: str) -> Optional[tuple[float, float]]:
    """Parse '30-50cm' / '30~50 cm' / '30 至 50cm' into numbers."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|~|～|—|至|到)\s*(\d+(?:\.\d+)?)", nfkc_strip(text))
    if not match:
        return None
    return float(match.group(1)), float(match.group(2))


def has_any(text: str, needles: Iterable[str]) -> bool:
    return any(n in text for n in needles)


def merge_evidence(*groups: Iterable[Evidence]) -> list[Evidence]:
    out: list[Evidence] = []
    seen = set()
    for group in groups:
        for item in group:
            key = (item.material_id, item.fact, tuple(item.bbox or ()))
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    return out
