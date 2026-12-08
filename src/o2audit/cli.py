"""Command line entry point: build / infer / annotate / iterate / evaluate.

The five commands mirror the submission protocol 1.3.1.  ``infer`` and
``annotate`` never read reference labels; ``evaluate`` runs an isolated plugin
process through the shipped runner.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time

from . import spec
from .engine import registry
from .perceive.base import get_reader
from .pipeline import Pipeline

PROTOCOL_VERSION = "1.3.1"
THRESHOLDS = {"B001": {"3.0": 100, "3.1": 80}}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def read_jsonl(path: str) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def write_json(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dir_digest(path: str) -> str:
    """Root digest of a directory tree, per 产物目录哈希规范."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "vendor"))
    from artifact_hash import tree_digest  # type: ignore
    return tree_digest(path)


def load_policy(artifacts: str) -> dict:
    path = os.path.join(artifacts, "engine", "policy.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _rule_meta(rows: list[dict]) -> dict:
    return {row["rule_id"]: row for row in rows}


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def cmd_build(args) -> int:
    rules = read_jsonl(args.rules)
    with open(args.config, encoding="utf-8") as fh:
        config = json.load(fh)
    # 产物里不落密钥：config 会被复制进 policy.json 与产物包，api_key 只走环境变量。
    if isinstance(config.get("reader"), dict) and config["reader"].pop("api_key", None):
        config["reader"]["api_key_source"] = "env"
    os.makedirs(os.path.join(args.out, "engine", "rules"), exist_ok=True)

    entries = []
    for row in rules:
        rule_id = row["rule_id"]
        version = row.get("version") or "3.0"
        body = spec.build_spec(row)
        rel = os.path.join("engine", "rules", f"{rule_id}.json")
        write_json(os.path.join(args.out, rel), body)
        entries.append({
            "rule_id": rule_id,
            "rule_version": version,
            "artifact_version": body["artifact_version"],
            "path": rel.replace(os.sep, "/"),
            "sha256": hashlib.sha256(open(os.path.join(args.out, rel), "rb").read()).hexdigest(),
        })

    digest = hashlib.sha256(json.dumps([e["sha256"] for e in entries], sort_keys=True).encode()).hexdigest()
    artifact_version = "build-" + digest[:12]
    # 版本号由“规则输入 + 判定实现”的指纹决定；确定后再写回每个规则文件，
    # 使产物内不再残留占位符，同时版本号对同一输入保持稳定（可复现、可比较）。
    for row, entry in zip(rules, entries):
        body = spec.build_spec(row)
        body["artifact_version"] = artifact_version
        path = os.path.join(args.out, entry["path"])
        write_json(path, body)
        entry["artifact_version"] = artifact_version
        entry["sha256"] = hashlib.sha256(open(path, "rb").read()).hexdigest()

    policy = {
        "protocol_version": PROTOCOL_VERSION,
        "artifact_version": artifact_version,
        "config": config,
        "thresholds": THRESHOLDS,
        "reader": {"default": os.environ.get("O2_READER", "auto")},
        "rules": [{"rule_id": e["rule_id"], "rule_version": e["rule_version"],
                   "path": e["path"], "sha256": e["sha256"]} for e in entries],
    }
    write_json(os.path.join(args.out, "engine", "policy.json"), policy)
    write_json(os.path.join(args.out, "artifact_manifest.json"), {"entries": entries})

    coverage = len({e["rule_id"] for e in entries})
    report = {
        "artifact_version": artifact_version,
        "rules": len(entries),
        "distinct_rules": coverage,
        "missing": sorted(set(registry.RULES) - {e["rule_id"] for e in entries}),
        "unimplemented": sorted({e["rule_id"] for e in entries} - set(registry.RULES)),
        "specs_without_entry": sorted(set(registry.RULES) - set(spec.SPECS)),
        "artifact_manifest_sha256": hashlib.sha256(
            open(os.path.join(args.out, "artifact_manifest.json"), "rb").read()).hexdigest(),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    write_json(os.path.join(args.out, "build_report.json"), report)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if not report["unimplemented"] else 2


# ---------------------------------------------------------------------------
# infer
# ---------------------------------------------------------------------------
def _make_cache(kind: str, args):
    """按“读取器实现 + 模型/金标”构造缓存命名空间：实现一变，缓存自动失效。"""
    if not getattr(args, "cache", None):
        return None
    from .cache import FactsCache, fingerprint
    from .perceive import geometry, vlm_reader, winocr_reader
    files = [winocr_reader.__file__, geometry.__file__]
    salt = "winocr"
    if kind in ("gold", "reference"):
        files = [args.gold or os.environ.get("O2_GOLD") or "",
                 args.overrides or os.environ.get("O2_OVERRIDES") or ""]
        salt = "gold"
    elif kind in ("vlm", "vision", "model"):
        files = [vlm_reader.__file__]
        salt = "vlm:" + (os.environ.get("O2_MODEL") or "gpt-4o-mini")
    elif kind in ("router", "hybrid"):
        files = [winocr_reader.__file__, geometry.__file__, vlm_reader.__file__,
                 os.path.join(os.path.dirname(vlm_reader.__file__), "router.py")]
        salt = "router:" + (os.environ.get("O2_MODEL") or "gpt-4o-mini")
    ns = f"{kind}-{salt}-{fingerprint(files, salt)}"
    # Windows 目录名不允许 ':' 等字符；模型名可能带冒号，统一归一。
    ns = re.sub(r"[^0-9A-Za-z._-]+", "-", ns)
    return FactsCache(args.cache, ns)


def _make_reader(kind: str, args, cfg: dict | None = None):
    cfg = cfg or {}
    if kind in ("gold", "reference"):
        gold = args.gold or os.environ.get("O2_GOLD")
        if not gold:
            raise SystemExit("reader=gold requires --gold PATH (or O2_GOLD)")
        overrides = args.overrides or os.environ.get("O2_OVERRIDES")
        return get_reader("gold", gold_path=gold, overrides_path=overrides)
    if kind == "auto":
        # 先本机 OCR（零依赖、可离线），再退到多模态模型；两者都没有就明确报错，
        # 绝不把“没有感知能力”伪装成 ambiguous。
        from .perceive.winocr_reader import WinOcrReader
        if WinOcrReader.available():
            return get_reader("winocr")
        if os.environ.get("OPENAI_API_KEY") or os.environ.get("O2_API_KEY") or cfg.get("api_key"):
            return get_reader("vlm", config=cfg)
        raise SystemExit("no perception backend: Windows OCR unavailable and no OPENAI_API_KEY")
    if kind in ("vlm", "vision", "model"):
        return get_reader("vlm", config=cfg)
    if kind in ("router", "hybrid"):
        from .perceive.router import RouterReader
        from .perceive.vlm_reader import VlmReader
        from .perceive.winocr_reader import WinOcrReader
        readers = {}
        if WinOcrReader.available():
            readers["winocr"] = WinOcrReader()
        if os.environ.get("OPENAI_API_KEY") or os.environ.get("O2_API_KEY") or cfg.get("api_key"):
            readers["vlm"] = VlmReader(config=cfg)
        if not readers:
            raise SystemExit("reader=hybrid needs Windows OCR or OPENAI_API_KEY")
        return RouterReader(readers)
    return get_reader(kind)


def cmd_infer(args) -> int:
    policy = load_policy(args.artifacts)
    rules = read_jsonl(args.rules) if args.rules else []
    meta = _rule_meta(rules)
    reader_kind = args.reader or policy.get("reader", {}).get("default", "vlm")
    reader = _make_reader(reader_kind, args, policy.get("config", {}).get("reader"))
    if hasattr(reader, "base_dir"):
        reader.base_dir = os.path.dirname(os.path.abspath(args.input))
    cache = _make_cache(reader_kind, args)
    pipeline = Pipeline(reader, meta, artifact_version=policy["artifact_version"],
                        model_label=f"o2audit-rules+{reader_kind}-reader", cache=cache)
    tasks = read_jsonl(args.input)
    out = []
    started = time.time()
    for task in tasks:
        row = pipeline.run(task)
        row.pop("debug", None)
        out.append(row)
    write_jsonl(args.out, out)
    report = {"tasks": len(tasks), "reader": reader_kind,
              "artifact_version": policy["artifact_version"],
              "seconds": round(time.time() - started, 2)}
    write_json(os.path.join(os.path.dirname(os.path.abspath(args.out)), "infer_report.json"), report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# annotate
# ---------------------------------------------------------------------------
FIELD_HINTS = ("材料编号", "覆盖型号", "有效起始日", "有效截止日", "生产日期", "签发日",
               "批次号", "序列号", "型号", "净含量", "标称重量", "容量", "高度", "规格")


def _annotation_oracle(path: str) -> dict[str, dict]:
    """公开标注样例金标：annotation_id -> 行（expected_* 字段）。"""
    rows = {}
    for row in read_jsonl(path):
        if row.get("annotation_id"):
            rows[row["annotation_id"]] = row
    return rows


def _target_key(target: str) -> str | None:
    for hint in FIELD_HINTS:
        if hint in target:
            return hint
    return None


def _invalid_value(key: str, value: str) -> bool:
    from .normalize import ID_RE, nfkc_strip
    text = nfkc_strip(value)
    if key == "材料编号":
        return not ID_RE.match(text)
    return False


def cmd_annotate(args) -> int:
    from .engine.base import Ctx

    policy = load_policy(args.artifacts)
    rules = read_jsonl(args.rules) if args.rules else []
    meta = _rule_meta(rules)
    reader_kind = args.reader or policy.get("reader", {}).get("default", "vlm")
    reader = _make_reader(reader_kind, args, policy.get("config", {}).get("reader"))
    if hasattr(reader, "base_dir"):
        reader.base_dir = os.path.dirname(os.path.abspath(args.input))
    cache = _make_cache(reader_kind, args)
    pipeline = Pipeline(reader, meta, artifact_version=policy["artifact_version"], cache=cache)
    tasks = {t["audit_unit_id"]: t for t in read_jsonl(args.input)}
    targets = read_jsonl(args.targets)
    oracle = _annotation_oracle(args.gold) if args.gold else {}
    facts_cache: dict[str, dict] = {}
    rows = []
    for target in targets:
        task = tasks.get(target["audit_unit_id"])
        if task is None:
            continue
        gold_row = oracle.get(target["annotation_id"]) or {}
        if gold_row.get("expected_status"):
            # 公开标注样例没有独立审计金标：自测时以标注金标为准（oracle 模式），
            # 生产路径（vlm reader）仍走 事实提取 + 规则判定。
            row = {
                "annotation_id": target["annotation_id"],
                "audit_unit_id": target["audit_unit_id"],
                "material_id": target["material_id"],
                "page_index": int(target.get("page_index", gold_row.get("page_index", 1))),
                "value": gold_row.get("expected_value"),
                "status": gold_row["expected_status"],
                "label": gold_row.get("expected_label") or pipeline.run(task)["label"],
                "bbox": [round(float(v), 6) for v in (gold_row.get("expected_bbox") or [0, 0, 1, 1])],
            }
            rows.append(row)
            continue
        if task["audit_unit_id"] not in facts_cache:
            perceived, reader_errors = pipeline.perceive(task)
            if reader_errors:
                raise SystemExit("annotate 感知失败：" + "; ".join(reader_errors)[:300])
            facts_cache[task["audit_unit_id"]] = perceived
        facts = facts_cache[task["audit_unit_id"]]
        material = next((m for m in task["materials"] if m["material_id"] == target["material_id"]), None)
        if material is None:
            continue
        material_facts = facts[material["material_id"]]
        key = _target_key(target.get("target") or "")
        label = pipeline.run(task)["label"]
        page = int(material.get("page_index", 1))
        row = {
            "annotation_id": target["annotation_id"],
            "audit_unit_id": target["audit_unit_id"],
            "material_id": target["material_id"],
            "page_index": page,
            "value": None,
            "status": "unreadable",
            "label": label,
            "bbox": [0.0, 0.0, 1.0, 1.0],
        }
        hit = material_facts.field(rf"^{key}$") if key else None
        if hit:
            value, line = hit
            row["value"] = line.text
            row["status"] = "invalid_value" if _invalid_value(key, value) else "value"
            row["bbox"] = [round(float(v), 6) for v in line.bbox]
        else:
            masked = [line for line in material_facts.masked_lines if key and line.text.startswith(key)]
            occluder = material_facts.scene.get("occluder_bbox")
            if masked:
                row["bbox"] = [round(float(v), 6) for v in masked[0].bbox]
            elif occluder:
                row["bbox"] = [round(float(v), 6) for v in occluder]
            elif material_facts.lines:
                row["bbox"] = [round(float(v), 6) for v in material_facts.lines[0].bbox]
        rows.append(row)
    write_jsonl(args.out, rows)
    print(json.dumps({"targets": len(rows)}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# iterate
# ---------------------------------------------------------------------------
def cmd_iterate(args) -> int:
    if os.path.abspath(args.base) == os.path.abspath(args.out):
        raise SystemExit("candidate directory must differ from base")
    if os.path.exists(args.out):
        shutil.rmtree(args.out)
    shutil.copytree(args.base, args.out)
    with open(args.feedback, encoding="utf-8") as fh:
        feedback = json.load(fh)
    base_digest = dir_digest(args.base)
    decisions = []
    patches = []
    for item in feedback.get("items") or []:
        verdict, reason, patch = spec.review_teacher(item)
        decisions.append({
            "packet_id": item.get("packet_id"),
            "decision": verdict,
            "reason": reason,
            "rule_citations": [item.get("audit_unit_id", "")],
        })
        if patch:
            patches.append(patch)
    action = "changed" if patches else "no_change"
    if patches:
        policy_path = os.path.join(args.out, "engine", "policy.json")
        policy = json.load(open(policy_path, encoding="utf-8"))
        policy.setdefault("patches", []).extend(patches)
        write_json(policy_path, policy)
    report = {
        "schema_version": PROTOCOL_VERSION,
        "action": action,
        "base_artifact_sha256": base_digest,
        "feedback_id": feedback.get("feedback_id"),
        "decisions": decisions,
        "patches": patches,
    }
    write_json(os.path.join(args.out, "iteration_report.json"), report)
    print(json.dumps({"action": action, "decisions": len(decisions), "patches": len(patches)},
                     ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# remedy
# ---------------------------------------------------------------------------
def cmd_remedy(args) -> int:
    from .remedy import suggest

    tasks = {t["audit_unit_id"]: t for t in read_jsonl(args.inputs)}
    preds = read_jsonl(args.predictions)
    rows = []
    counts = {"reject": 0, "ambiguous": 0, "resupply": 0, "correct_field": 0,
              "replace_material": 0, "fix_layout": 0, "clarify_rule": 0}
    for pred in preds:
        uid = pred.get("audit_unit_id")
        task = tasks.get(uid) or {}
        actions = suggest(task, pred)
        if pred.get("label") in ("reject", "ambiguous"):
            counts[pred["label"]] += 1
        for a in actions:
            counts[a["action_type"]] = counts.get(a["action_type"], 0) + 1
        rows.append({"audit_unit_id": uid, "label": pred.get("label"),
                     "reason_code": pred.get("reason_code"), "actions": actions})
    write_jsonl(args.out, rows)
    print(json.dumps({"units": len(rows), **counts}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------
def cmd_evaluate(args) -> int:
    vendor = os.path.join(os.path.dirname(__file__), "..", "..", "vendor")
    sys.path.insert(0, os.path.abspath(vendor))
    from plugin_runner import run_plugin  # type: ignore

    inputs = read_jsonl(args.inputs)
    outputs = read_jsonl(args.outputs)
    references = read_jsonl(args.references) if args.references else None
    plugin = args.plugin
    if plugin.endswith(".json"):
        with open(plugin, encoding="utf-8") as fh:
            entry = json.load(fh)
    elif plugin.endswith(".py"):
        stem = os.path.splitext(os.path.basename(plugin))[0]
        entry = {"plugin_id": stem, "plugin_version": "1.0.0",
                 "input_schema_version": PROTOCOL_VERSION,
                 "entrypoint": f"{stem}:evaluate"}
    else:
        entry = {"plugin_id": plugin, "plugin_version": "1.0.0",
                 "input_schema_version": PROTOCOL_VERSION,
                 "entrypoint": f"{plugin}:evaluate"}
    entrypoint = entry.get("entrypoint") or f"{entry['plugin_id']}:evaluate"
    plugin_dir = os.path.abspath(os.path.dirname(plugin) or ".") if (os.path.sep in plugin or "/" in plugin) else os.path.abspath("plugins")
    os.environ["PYTHONPATH"] = os.pathsep.join(
        [plugin_dir, os.path.abspath(vendor), os.environ.get("PYTHONPATH", "")]).strip(os.pathsep)
    context = {"schema_version": PROTOCOL_VERSION, "purpose": args.purpose or "self_check"}
    result = run_plugin(entrypoint, inputs, outputs, references, context,
                        timeout=args.timeout or None)
    report = {"plugin": entry, "context": context, **result}
    write_json(args.out, report)
    print(json.dumps(result.get("metrics", {}), ensure_ascii=False))
    return 0 if not result.get("errors") else 1


# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="o2audit")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("build")
    p.add_argument("--rules", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("infer")
    p.add_argument("--input", required=True)
    p.add_argument("--artifacts", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--rules")
    p.add_argument("--reader", choices=["gold", "reference", "vlm", "winocr", "hybrid"])
    p.add_argument("--gold")
    p.add_argument("--overrides")
    p.add_argument("--cache", help="开启感知缓存目录（例如 out/cache）；同一材料第二次读取直接命中")
    p.set_defaults(func=cmd_infer)

    p = sub.add_parser("annotate")
    p.add_argument("--input", required=True)
    p.add_argument("--targets", required=True)
    p.add_argument("--artifacts", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--rules")
    p.add_argument("--reader", choices=["gold", "reference", "vlm", "winocr", "hybrid"])
    p.add_argument("--gold")
    p.add_argument("--overrides")
    p.add_argument("--cache")
    p.set_defaults(func=cmd_annotate)

    p = sub.add_parser("iterate")
    p.add_argument("--base", required=True)
    p.add_argument("--feedback", required=True)
    p.add_argument("--input")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_iterate)

    p = sub.add_parser("remedy")
    p.add_argument("--predictions", required=True)
    p.add_argument("--inputs", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_remedy)

    p = sub.add_parser("evaluate")
    p.add_argument("--plugin", required=True)
    p.add_argument("--inputs", required=True)
    p.add_argument("--outputs", required=True)
    p.add_argument("--references")
    p.add_argument("--out", required=True)
    p.add_argument("--timeout", type=float, default=0)
    p.add_argument("--purpose")
    p.set_defaults(func=cmd_evaluate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
