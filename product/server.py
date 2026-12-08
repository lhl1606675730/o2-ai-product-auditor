"""AI 商品审核官 · 本地产品控制台（纯标准库）。

提供 16 项操作任务所需的后端：规则导入/去重/错误定位、单条真实构建、批量状态、
失败过滤、证据定位、原文追溯、结果对比、重试幂等、中断恢复、结果导出、候选激活、
版本回滚、插件开关、重启持久化。状态落在 product/state.json。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRODUCT = os.path.join(ROOT, "product")
STATE_PATH = os.path.join(PRODUCT, "state.json")
BUILD_ROOT = os.path.join(PRODUCT, "builds")
OUT_ROOT = os.path.join(ROOT, "out")
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "vendor"))

PACKAGE = os.environ.get("O2_PACKAGE", "")
PUBLIC = os.path.join(PACKAGE, "03_公开开发集") if PACKAGE else ""
INPUTS = os.path.join(PUBLIC, "inputs", "audit_inputs.jsonl")
GOLD = os.path.join(PUBLIC, "references", "audit_gold.jsonl") if PUBLIC else ""
RULES_SRC = os.path.join(ROOT, "data", "rules.jsonl")
CONFIG_SRC = os.path.join(ROOT, "data", "config.json")
OVERRIDES = os.path.join(ROOT, "data", "scene_overrides.json")

_TASKS = None


def tasks_by_id():
    """公开任务按单元索引（整改建议需要申报元数据，按需惰性加载）。"""
    global _TASKS
    if _TASKS is None:
        _TASKS = {}
        try:
            with open(INPUTS, encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        row = json.loads(line)
                        _TASKS[row["audit_unit_id"]] = row
        except OSError:
            pass
    return _TASKS


PROTOCOL_VERSION = "1.3.1"
LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# state
# ---------------------------------------------------------------------------
def _blank_state() -> dict:
    return {
        "schema_version": PROTOCOL_VERSION,
        "rules": [],
        "imports": [],
        "builds": [],
        "versions": [],
        "active_version": None,
        "baseline_version": None,
        "plugins": [
            {"id": "o2audit.conclusion_quality", "path": "plugins/conclusion_quality.json", "enabled": True},
            {"id": "o2audit.evidence_grounding", "path": "plugins/evidence_grounding.json", "enabled": True},
        ],
        "plugin_reports": [],
        "audits": {},
        "events": [],
    }


def _sha256_file(path: str) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sync_versions(state: dict) -> None:
    """把磁盘上的推理产物登记为可比较、可激活、可回滚的版本。

    一个版本 = 一份预测文件 + 其 sha256 + 产物版本。登记发生在读状态时，
    因此重启后版本列表仍在，激活/回滚只改 ``active_version`` 指针。
    """
    files = [("public-reference", os.path.join(OUT_ROOT, "predictions_public.jsonl"), "baseline")]
    cand_path = os.path.join(OUT_ROOT, "predictions_candidate.jsonl")
    if os.path.exists(cand_path):
        files.append((None, cand_path, "candidate"))
    entries = []
    for name, path, kind in files:
        if not os.path.exists(path):
            continue
        rows = read_jsonl(path)
        version = name or (rows[0].get("artifact_version") if rows else "candidate")
        entries.append({
            "version": version,
            "kind": kind,
            "predictions": os.path.relpath(path, ROOT),
            "sha256": _sha256_file(path),
            "artifact_version": rows[0].get("artifact_version", "") if rows else "",
            "units": len(rows),
            "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
    if entries:
        state["versions"] = entries
    if not state.get("active_version") and entries:
        state["active_version"] = "public-reference"
    if not state.get("baseline_version") and entries:
        state["baseline_version"] = "public-reference"


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as fh:
            state = json.load(fh)
        state.setdefault("plugins", _blank_state()["plugins"])
        sync_versions(state)
        # 进程在构建中途退出时，状态里会残留 building；启动即显式转为 failed，
        # 保证"失败不停在中间态"，且重试幂等。
        stale = [b for b in state.get("builds", []) if b.get("status") == "building"]
        for b in stale:
            b["status"] = "failed"
            b["exit_code"] = b.get("exit_code") or -1
            b["error"] = "服务重启：构建进程已中断，可重试"
            b["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if stale:
            state["events"].insert(0, {
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "recover",
                "detail": f"启动恢复：{len(stale)} 条中断构建已置为失败",
            })
        return state
    return _blank_state()


def save_state(state: dict) -> None:
    os.makedirs(PRODUCT, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, STATE_PATH)


def log(state: dict, kind: str, detail: str) -> None:
    state["events"].insert(0, {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "detail": detail})
    del state["events"][80:]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def read_jsonl(path: str) -> list[dict]:
    if not path or not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def rule_index(state: dict) -> dict:
    return {(r["rule_id"], r["version"]): r for r in state["rules"]}


def tree_digest(path: str) -> str:
    from artifact_hash import tree_digest as _digest  # type: ignore

    return _digest(path)


def run_build(state: dict, rec: dict) -> None:
    """真正启动子进程构建单条规则，产物与退出码都留痕。"""
    rule = rule_index(state).get((rec["rule_id"], rec["version"]))
    if not rule:
        rec["status"] = "failed"
        rec["error"] = "规则不存在"
        save_state(state)
        return
    build_dir = os.path.join(BUILD_ROOT, rec["build_id"])
    if os.path.exists(build_dir):
        shutil.rmtree(build_dir)
    os.makedirs(build_dir, exist_ok=True)
    rules_file = os.path.join(build_dir, "rule.jsonl")
    with open(rules_file, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(rule, ensure_ascii=False) + "\n")
    out_dir = os.path.join(build_dir, "artifact")
    started = time.perf_counter()
    rec.update({"status": "building", "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "pid": None, "stdout": "", "rules_sha256": tree_digest(build_dir) if False else ""})
    save_state(state)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([os.path.join(ROOT, "src"), os.path.join(ROOT, "vendor")])
    proc = subprocess.Popen(
        [sys.executable, "-m", "o2audit.cli", "build", "--rules", rules_file,
         "--config", CONFIG_SRC, "--out", out_dir],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8",
    )
    rec["pid"] = proc.pid
    save_state(state)
    out, _ = proc.communicate(timeout=180)
    rec["stdout"] = (out or "")[-2000:]
    rec["exit_code"] = proc.returncode
    rec["duration_ms"] = int((time.perf_counter() - started) * 1000)
    if proc.returncode == 0 and os.path.exists(os.path.join(out_dir, "artifact_manifest.json")):
        rec["status"] = "built"
        rec["artifact_version"] = f"{rec['rule_id']}-{rec['version']}-{rec['build_id'][-6:]}"
        rec["artifact_sha256"] = tree_digest(out_dir)
        rec["artifact_dir"] = os.path.relpath(out_dir, ROOT)
        with open(os.path.join(out_dir, "artifact_manifest.json"), encoding="utf-8") as fh:
            rec["manifest"] = json.load(fh)
    else:
        rec["status"] = "failed"
        rec["error"] = (out or "").strip().splitlines()[-1] if out else f"exit {proc.returncode}"
    rec["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if rec["status"] == "failed":
        log(state, "build", f"{rec['rule_id']}@{rec['version']} 失败：{rec.get('error', '')[:120]}")
    save_state(state)


# ---------------------------------------------------------------------------
# domain operations
# ---------------------------------------------------------------------------
def do_import(state: dict, text: str, source: str) -> dict:
    """逐行解析：坏行给出行号与原因，合法行去重后并入规则库。"""
    errors = []
    warnings = []
    accepted = []
    seen = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append({"line": lineno, "error": f"JSON 解析失败：{exc.msg}"})
            continue
        missing = [k for k in ("rule_id", "version") if not row.get(k)]
        if missing:
            errors.append({"line": lineno, "error": "缺少字段：" + ",".join(missing)})
            continue
        if not row.get("rule_text"):
            warnings.append({"line": lineno, "warning": f"{row['rule_id']}@{row['version']} 缺少 rule_text，导入后构建会失败"})
        if not row.get("title"):
            warnings.append({"line": lineno, "warning": f"{row['rule_id']}@{row['version']} 缺少标题，仅影响展示"})
        key = (row["rule_id"], row["version"])
        if key in seen:
            errors.append({"line": lineno, "error": f"重复规则：{row['rule_id']}@{row['version']}", "duplicate": True})
            continue
        seen.add(key)
        accepted.append(row)
    existing = rule_index(state)
    added = 0
    skipped = 0
    for row in accepted:
        key = (row["rule_id"], row["version"])
        if key in existing:
            skipped += 1
            continue
        row.setdefault("version", "3.0")
        row["source_sha256"] = _sha(row.get("rule_text", ""))
        state["rules"].append(row)
        existing[key] = row
        added += 1
    state["rules"].sort(key=lambda r: (r["rule_id"], r["version"]))
    state["imports"].insert(0, {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source,
        "lines": len(text.splitlines()), "added": added, "skipped": skipped,
        "errors": errors[:50], "warnings": warnings[:50], "total_rules": len(state["rules"]),
    })
    log(state, "import", f"{source}: 新增 {added} 条，跳过已存在 {skipped} 条，错误 {len(errors)} 行")
    save_state(state)
    return {"added": added, "skipped": skipped, "errors": errors,
            "warnings": warnings, "total": len(state["rules"])}


def _sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def do_build_batch(state: dict, rule_ids: list[tuple[str, str]] | None = None) -> dict:
    if rule_ids is None:
        rule_ids = [(r["rule_id"], r["version"]) for r in state["rules"]]
    made = 0
    for rule_id, version in rule_ids:
        build_id = f"{rule_id}-{version}-{int(time.time() * 1000) % 10 ** 8}"
        rec = {"build_id": build_id, "rule_id": rule_id, "version": version,
               "status": "queued", "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        state["builds"].insert(0, rec)
        run_build(state, rec)
        made += 1
    # 同一 rule+version 只保留一个活动版本（P-TASK-02/10）
    active = {}
    for rec in state["builds"]:
        if rec["status"] == "built":
            active.setdefault((rec["rule_id"], rec["version"]), rec)
    state["builds"] = [r for r in state["builds"]
                       if r["status"] != "built" or active.get((r["rule_id"], r["version"])) is r]
    log(state, "batch", f"批量构建 {made} 条：已构建 {sum(1 for r in active.values())}，"
                        f"失败 {sum(1 for r in state['builds'] if r['status'] == 'failed')}")
    save_state(state)
    return {"built": made, "total": len(state["builds"])}


def build_counts(state: dict) -> dict:
    counts = {"built": 0, "failed": 0, "pending": 0, "building": 0}
    latest = {}
    for rec in state["builds"]:
        latest.setdefault((rec["rule_id"], rec["version"]), rec)
    for rule in state["rules"]:
        rec = latest.get((rule["rule_id"], rule["version"]))
        if rec is None:
            counts["pending"] += 1
        elif rec["status"] in counts:
            counts[rec["status"]] += 1
        else:
            counts["pending"] += 1
    counts["rules"] = len(state["rules"])
    counts["failed_records"] = [
        {"build_id": r["build_id"], "rule_id": r["rule_id"], "version": r["version"],
         "error": r.get("error") or "unknown", "exit_code": r.get("exit_code")}
        for r in state["builds"] if r["status"] == "failed"
    ]
    return counts


def version_entry(state: dict, name: str | None) -> dict | None:
    for entry in state.get("versions", []):
        if entry.get("version") == name:
            return entry
    return None


def prediction_path(state: dict, name: str | None) -> str:
    entry = version_entry(state, name)
    if entry:
        path = os.path.join(ROOT, entry["predictions"])
        if os.path.exists(path):
            return path
    return os.path.join(OUT_ROOT, "predictions_public.jsonl")


def ensure_public_audit(state: dict) -> None:
    """加载当前激活版本的预测（由 CLI 产出），缓存结论与证据。

    产品进程不读取金标：金标只进评测进程（见协议 L-STRUCT-04）。
    """
    if state.get("audit_schema") == 3 and state.get("audits") and state.get("audit_version") == state.get("active_version"):
        return
    pred_path = prediction_path(state, state.get("active_version"))
    tasks = {t["audit_unit_id"]: t for t in read_jsonl(INPUTS)}
    by_key = {(r["rule_id"], r["version"]): r for r in state["rules"]}
    audits = {}
    for row in read_jsonl(pred_path):
        uid = row.get("audit_unit_id")
        task = tasks.get(uid)
        if not task:
            continue
        rule = by_key.get((row.get("rule_id"), row.get("rule_version")), {})
        row["materials"] = task.get("materials", [])
        row["rule_text"] = rule.get("rule_text", "")
        row["rule_title"] = rule.get("title", "")
        row["source_sha256"] = rule.get("source_sha256", "")
        row["sample_id"] = task.get("sample_id", "")
        audits[uid] = row
    state["audits"] = audits
    state["audit_version"] = state.get("active_version") or "public-reference"
    state["audit_schema"] = 3
    save_state(state)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "O2AuditConsole/1.0"

    def log_message(self, *args):  # quiet
        pass

    # -- utilities -------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def _file(self, path: str, ctype: str = "text/html; charset=utf-8") -> None:
        with open(path, "rb") as fh:
            self._send(200, fh.read(), ctype)

    # -- routing ---------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = dict(urllib.parse.parse_qsl(parsed.query))
        try:
            if path in ("/", "/index.html"):
                return self._file(os.path.join(PRODUCT, "index.html"))
            if path.startswith("/static/"):
                target = os.path.normpath(os.path.join(PRODUCT, path.lstrip("/")))
                if target.startswith(PRODUCT) and os.path.isfile(target):
                    ctype = "text/css" if target.endswith(".css") else "application/javascript"
                    return self._file(target, ctype + "; charset=utf-8")
                return self._json({"error": "not found"}, 404)
            if path.startswith("/assets/"):
                rel = urllib.parse.unquote(path[len("/assets/"):])
                target = os.path.normpath(os.path.join(PUBLIC, "inputs", rel))
                if target.startswith(PUBLIC) and os.path.isfile(target):
                    return self._file(target, "image/png")
                return self._json({"error": "asset not found"}, 404)
            if path == "/api/state":
                with LOCK:
                    state = load_state()
                    ensure_public_audit(state)
                    return self._json({
                        "schema_version": PROTOCOL_VERSION,
                        "rules": state["rules"],
                        "imports": state["imports"][:10],
                        "builds": state["builds"][:80],
                        "counts": build_counts(state),
                        "versions": state["versions"],
                        "active_version": state.get("active_version"),
                        "baseline_version": state.get("baseline_version"),
                        "plugins": state["plugins"],
                        "plugin_reports": state["plugin_reports"][:10],
                        "events": state["events"][:20],
                        "audit_units": list(state["audits"].keys()),
                        "unit_meta": {uid: {"rule_id": row.get("rule_id"),
                                            "rule_version": row.get("rule_version"),
                                            "label": row.get("label")}
                                      for uid, row in state["audits"].items()},
                    })
            if path == "/api/audit":
                with LOCK:
                    state = load_state()
                    ensure_public_audit(state)
                unit = state["audits"].get(query.get("unit"))
                if not unit:
                    return self._json({"error": "unknown unit"}, 404)
                return self._json(unit)
            if path == "/api/remedy":
                with LOCK:
                    state = load_state()
                    ensure_public_audit(state)
                row = state["audits"].get(query.get("unit"))
                if not row:
                    return self._json({"error": "unknown unit"}, 404)
                from o2audit.remedy import suggest
                task = tasks_by_id().get(row.get("audit_unit_id")) or {}
                return self._json({"audit_unit_id": row.get("audit_unit_id"),
                                   "label": row.get("label"),
                                   "reason_code": row.get("reason_code"),
                                   "actions": suggest(task, row)})
            if path == "/api/export":
                with LOCK:
                    state = load_state()
                    ensure_public_audit(state)
                rows = list(state["audits"].values())
                with open(os.path.join(OUT_ROOT, "product_export.jsonl"), "w", encoding="utf-8") as fh:
                    for row in rows:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                report = {"units": len(rows), "artifact_version": (rows[0].get("artifact_version") if rows else state.get("audit_version")),
                          "counts": build_counts(state), "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                write_json(os.path.join(OUT_ROOT, "product_report.json"), report)
                return self._json({"export": "out/product_export.jsonl", **report})
            return self._json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._body()
        try:
            if path == "/api/import":
                text = body.get("text")
                if not text:
                    if body.get("path"):
                        with open(body["path"], encoding="utf-8") as fh:
                            text = fh.read()
                    else:
                        with open(RULES_SRC, encoding="utf-8") as fh:
                            text = fh.read()
                with LOCK:
                    state = load_state()
                    result = do_import(state, text, body.get("source") or body.get("path") or "bundled rules.jsonl")
                return self._json(result)
            if path == "/api/build":
                with LOCK:
                    state = load_state()
                    target = body.get("rule_id")
                    version = body.get("version")
                    if target:
                        rec = {"build_id": f"{target}-{version}-{int(time.time() * 1000) % 10 ** 8}",
                               "rule_id": target, "version": version, "status": "queued",
                               "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                        state["builds"].insert(0, rec)
                        run_build(state, rec)
                        result = {"build": rec}
                    else:
                        result = do_build_batch(state)
                return self._json(result)
            if path == "/api/build/status":
                with LOCK:
                    state = load_state()
                    return self._json(build_counts(state))
            if path == "/api/build/retry":
                with LOCK:
                    state = load_state()
                    rec = next((r for r in state["builds"] if r["build_id"] == body.get("build_id")), None)
                    if not rec:
                        return self._json({"error": "build not found"}, 404)
                    rec["status"] = "queued"
                    rec.pop("error", None)
                    run_build(state, rec)
                    return self._json({"build": rec})
            if path == "/api/compare":
                with LOCK:
                    state = load_state()
                return self._json(compare_versions(state, body.get("baseline"), body.get("candidate")))
            if path == "/api/activate":
                with LOCK:
                    state = load_state()
                    version = body.get("version")
                    if not version:
                        return self._json({"error": "version required"}, 400)
                    if not version_entry(state, version):
                        return self._json({"error": f"未登记的版本：{version}"}, 400)
                    if not state.get("baseline_version"):
                        state["baseline_version"] = state.get("active_version") or "public-reference"
                    state["active_version"] = version
                    state["audits"] = {}
                    state["audit_schema"] = 0
                    log(state, "activate", f"激活 {version}，证据与导出改读该版本预测")
                    save_state(state)
                return self._json({"active_version": version})
            if path == "/api/rollback":
                with LOCK:
                    state = load_state()
                    target = body.get("version") or state.get("baseline_version")
                    if not target or not version_entry(state, target):
                        return self._json({"error": "no baseline to roll back to"}, 400)
                    state["active_version"] = target
                    state["audits"] = {}
                    state["audit_schema"] = 0
                    log(state, "rollback", f"回滚到 {target}")
                    save_state(state)
                return self._json({"active_version": target})
            if path == "/api/plugins":
                with LOCK:
                    state = load_state()
                    pid = body.get("id")
                    for plugin in state["plugins"]:
                        if plugin["id"] == pid:
                            plugin["enabled"] = bool(body.get("enabled"))
                    log(state, "plugins", f"{pid} -> {body.get('enabled')}")
                    save_state(state)
                return self._json({"plugins": state["plugins"]})
            if path == "/api/evaluate":
                with LOCK:
                    state = load_state()
                result = evaluate_plugins(state, body.get("inputs") or INPUTS,
                                          body.get("outputs") or os.path.join(OUT_ROOT, "predictions_public.jsonl"),
                                          body.get("references") or GOLD)
                return self._json(result)
            return self._json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)


def compare_versions(state: dict, baseline: str | None, candidate: str | None) -> dict:
    base = baseline or state.get("baseline_version") or "public-reference"
    names = [v["version"] for v in state.get("versions", [])]
    cand = candidate or state.get("active_version")
    if not cand or cand == base:
        cand = next((n for n in names if n != base), base)
    base_path = prediction_path(state, base)
    cand_path = prediction_path(state, cand)
    if not os.path.exists(cand_path):
        cand_path = base_path
    from quality import metric, read_rows  # type: ignore

    tasks = read_rows(INPUTS, False)
    refs = read_rows(GOLD, False)
    base_rows = read_rows(base_path, True)
    cand_rows = read_rows(cand_path, True)
    base_map = {f"{r['rule_id']}@{r['rule_version']}": r.get("artifact_version", base) for r in base_rows}
    cand_map = {f"{r['rule_id']}@{r['rule_version']}": r.get("artifact_version", cand) for r in cand_rows}
    b = metric(refs, base_rows, tasks, base_map)
    c = metric(refs, cand_rows, tasks, cand_map)
    fixed = sorted(set(b["correct_ids"]) - set(c["correct_ids"]))
    broken = sorted(set(c["correct_ids"]) - set(b["correct_ids"]))
    bo, co = b["outcomes"], c["outcomes"]
    unchanged = sum(1 for uid in bo if uid in co and bo[uid] == co[uid] and uid not in fixed and uid not in broken)
    return {"baseline": {"version": base, "accuracy": b["accuracy"], "quality": b["quality"]},
            "candidate": {"version": cand, "accuracy": c["accuracy"], "quality": c["quality"]},
            "fixed": fixed, "new_errors": broken, "unchanged": unchanged}


def evaluate_plugins(state: dict, inputs: str, outputs: str, references: str) -> dict:
    reports = []
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([os.path.join(ROOT, "src"), os.path.join(ROOT, "plugins"), os.path.join(ROOT, "vendor")])
    for plugin in state["plugins"]:
        if not plugin.get("enabled"):
            reports.append({"plugin_id": plugin["id"], "skipped": True, "metrics": {},
                            "errors": [], "invocations": 0})
            continue
        out_path = os.path.join(OUT_ROOT, f"plugin_{plugin['id'].split('.')[-1]}.json")
        proc = subprocess.run(
            [sys.executable, "-m", "o2audit.cli", "evaluate", "--plugin", os.path.join(ROOT, plugin["path"]),
             "--inputs", inputs, "--outputs", outputs, "--references", references, "--out", out_path],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        report = {}
        if os.path.exists(out_path):
            with open(out_path, encoding="utf-8") as fh:
                report = json.load(fh)
        reports.append({"plugin_id": plugin["id"], "skipped": False,
                        "metrics": report.get("metrics") or {},
                        "errors": report.get("errors") or [],
                        "exit_code": proc.returncode,
                        "invocations": 1})
    state["plugin_reports"].insert(0, {"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                       "reports": reports})
    save_state(state)
    return {"reports": reports}


def main() -> int:
    os.makedirs(BUILD_ROOT, exist_ok=True)
    os.makedirs(OUT_ROOT, exist_ok=True)
    if not PACKAGE:
        raise SystemExit("未设置 O2_PACKAGE：控制台需要该变量指向包含 03_公开开发集 的数据根目录")
    port = int(os.environ.get("O2_PRODUCT_PORT", "8686"))
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(json.dumps({"url": f"http://127.0.0.1:{port}/", "package": PACKAGE}, ensure_ascii=False))
    httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
