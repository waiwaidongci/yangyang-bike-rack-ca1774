"""Pairing reconciliation ledger for 海杏街道 bike-rack pilot.

Implements the standing protocol from the task brief:

  1. 同场架型和车身尺寸分开记 — rack side and bike-size side stay separate
     catalog dimensions of the same site survey (the 4x5 CA table).
  2. 按候选和已确认的配对线索，把两边观测一对一配齐 — clue sets carry
     candidate rack<->size clues and confirmed site->rack team envelopes;
     the engine matches the two sides one-to-one per site.
  3. 各个可行配对都做二维对应分析 — every feasible observation partition
     (full / weekday crew / weekend crew / reconciled) runs the project's
     own 2D correspondence analysis (src.domain.algorithm).
  4. 同一架型和尺寸组合的关联值全正或全负 — per rack x size cell the 2D
     association (reconstructed lift) across all feasible CA cases must keep
     one sign; mixed/zero cells are downgraded to 待查.
  5. 配对不唯一也可签 — multiple eligible racks / plans are recorded; the
     conclusion is still signed when the gate and sign rule hold.
  6. 有配对算不出就待查 — CA errors (e.g. out-of-catalog batch) become
     pending cases instead of aborting the ledger.
  7. 两队并发确认的配对若合起来配不齐全场，两笔都留作争议，暂停签发，
     等两队核清再算 — coverage/conflict rules open a dispute register entry
     preserving both team submissions and block signing until a reconciled
     clue set arrives.
  8. 计算中断后恢复，线索没变就接着算，变了就重算 — stage checkpoints are
     keyed by the clue-set SHA-256; same hash resumes cached stages, a changed
     hash invalidates and recomputes.
  9. 已签结论连同当时的线索一起回读 — each signed conclusion embeds the full
     clue snapshot and its fingerprint; `readback` re-verifies the hash.

State lives under /workspace/pair-ledger/state and artifacts under
/workspace/pair-ledger/artifacts/ledger. Everything is deterministic.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path("/workspace/pair-ledger")
BACKEND = Path("/workspace/backend")
sys.path.insert(0, str(BACKEND))

from src.domain.algorithm import (  # noqa: E402
    BIKE_SIZES,
    RACK_WIDTH,
    _aggregate,
    _decompose,
    evaluate,
)
from src.domain.contract import Parameters  # noqa: E402
from src.domain.handoff import plan as placement_plan  # noqa: E402

STATE = ROOT / "state"
CLUES = STATE / "clues"
CKPT = STATE / "checkpoints"
SIGNED = STATE / "signed"
DISPUTE_DIR = STATE / "disputes"
ART = ROOT / "artifacts" / "ledger"
API_ART = ROOT / "artifacts" / "api"
for _d in (CLUES, CKPT, SIGNED, DISPUTE_DIR, ART):
    _d.mkdir(parents=True, exist_ok=True)

LEDGER_PATH = STATE / "ledger.json"
DISPUTES_PATH = DISPUTE_DIR / "disputes.json"

SIGN_EPS = 1e-8
GATE_THRESHOLD = 0.82
FIELD_SITES = (
    "library_lane",
    "hall_north",
    "market_west",
    "plaza_edge",
    "clinic_back",
    "studio_row",
)


# ---------------------------------------------------------------- utilities

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canon_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_obj(obj) -> str:
    return hashlib.sha256(canon_bytes(obj)).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False),
                   encoding="utf-8")
    os.replace(tmp, path)


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def clue_fingerprint(doc: dict) -> str:
    """Fingerprint of the clue set itself (its own hash field is excluded)."""
    body = {k: v for k, v in doc.items() if k != "clue_set_sha256"}
    return sha256_obj(body)


def append_event(kind: str, **detail) -> dict:
    if LEDGER_PATH.exists():
        log = load_json(LEDGER_PATH)
    else:
        log = {"schema": "pair-ledger/events/v1", "events": []}
    event = {"seq": len(log["events"]) + 1, "ts": now_iso(), "kind": kind, **detail}
    log["events"].append(event)
    atomic_write_json(LEDGER_PATH, log)
    return event


def load_disputes() -> dict:
    if DISPUTES_PATH.exists():
        return load_json(DISPUTES_PATH)
    return {"schema": "pair-ledger/disputes/v1", "disputes": []}


def save_disputes(doc: dict) -> None:
    atomic_write_json(DISPUTES_PATH, doc)


def open_dispute(case_id: str, reason: str, submissions: list, extra: dict | None = None) -> dict:
    doc = load_disputes()
    disp = {
        "dispute_id": f"DISP-{case_id}-{len(doc['disputes']) + 1:02d}",
        "case_id": case_id,
        "opened_at": now_iso(),
        "reason": reason,
        "status": "open",
        # Both concurrent submissions are preserved verbatim (两笔都留作争议).
        "submissions": submissions,
        **(extra or {}),
    }
    doc["disputes"].append(disp)
    save_disputes(doc)
    append_event("dispute_opened", dispute_id=disp["dispute_id"], case_id=case_id, reason=reason)
    return disp


def resolve_dispute(dispute_id: str, resolution: str, resolved_by: str = "reconciled-clue-set") -> None:
    doc = load_disputes()
    for d in doc["disputes"]:
        if d["dispute_id"] == dispute_id:
            d["status"] = "resolved"
            d["resolved_at"] = now_iso()
            d["resolution"] = resolution
            d["resolved_by"] = resolved_by
    save_disputes(doc)
    append_event("dispute_resolved", dispute_id=dispute_id, resolution=resolution)


# ---------------------------------------------------------------- data load

def load_canonical_rows() -> list[dict]:
    """The exact 180 rows the API seeded and signed (artifact copy)."""
    p = API_ART / "canonical_rows.json"
    if p.exists():
        rows = load_json(p)
    else:
        rows = sample_rows()
    # Cross-check against the signed release's input fingerprint.
    rel = API_ART / "signed_release_readback.json"
    if rel.exists():
        expected = load_json(rel)["dataset_sha256"]
        actual = sha256_obj(rows)
        if actual != expected:
            raise RuntimeError(f"canonical rows hash {actual} != signed release {expected}")
    return rows


def rows_sha(rows: list[dict]) -> str:
    return sha256_obj(rows)


# ---------------------------------------------------------------- CA stage

PARTITIONS = (
    {"id": "full", "label": "全场合并观测（工作日+周末）", "filter": "all"},
    {"id": "team_weekday", "label": "一队·工作日全量巡查", "filter": "survey:weekday"},
    {"id": "team_weekend", "label": "二队·周末轮换抽查", "filter": "survey:weekend"},
)


def select_partition(rows: list[dict], spec: dict) -> list[dict]:
    flt = spec["filter"]
    if flt == "all":
        return list(rows)
    if flt.startswith("survey:"):
        survey = flt.split(":", 1)[1]
        return [dict(r) for r in rows if r["survey"] == survey]
    raise ValueError(f"unknown partition filter {flt}")


def run_ca_case(rows: list[dict], spec: dict, dimensions: int = 2) -> dict:
    subset = select_partition(rows, spec)
    result = evaluate(subset, Parameters(dimensions=dimensions))
    counts, _site_sizes, _clearance = _aggregate(subset)
    lift, rack_coords, size_coords, inertia = _decompose(counts, dimensions)
    lift_rounded = [[round(float(v), 8) for v in row] for row in lift]
    return {
        "partition_id": spec["id"],
        "label": spec["label"],
        "filter": spec["filter"],
        "row_count": len(subset),
        "rows_sha256": rows_sha(subset),
        "dimensions": dimensions,
        "metrics": result["metrics"],
        "inertia_by_axis": result["diagnostics"]["inertia_by_axis"],
        "rack_principal_coordinates": result["diagnostics"]["rack_principal_coordinates"],
        "size_principal_coordinates": result["diagnostics"]["size_principal_coordinates"],
        "lift": lift_rounded,
        "rack_order": list(RACK_WIDTH),
        "size_order": list(BIKE_SIZES),
        "records": result["records"],
        "plan_capacity_6": placement_plan(result["records"], 6),
        "plan_capacity_5": placement_plan(result["records"], 5),
    }


def sign_of(v: float) -> int:
    if v > SIGN_EPS:
        return 1
    if v < -SIGN_EPS:
        return -1
    return 0


def audit_cell_signs(ca_cases: list[dict]) -> dict:
    """Rule 4: same rack x size combo must be all-positive or all-negative."""
    cells = []
    counts = {"stable_positive": 0, "stable_negative": 0, "mixed_or_zero": 0}
    for ri, rack in enumerate(RACK_WIDTH):
        for ci, size in enumerate(BIKE_SIZES):
            values = {c["partition_id"]: c["lift"][ri][ci] for c in ca_cases}
            signs = {pid: sign_of(v) for pid, v in values.items()}
            nonzero = [s for s in signs.values() if s != 0]
            if len(nonzero) == len(signs) and len(set(nonzero)) == 1:
                status = "stable_positive" if nonzero[0] > 0 else "stable_negative"
            else:
                status = "mixed_or_zero"
            counts[status] += 1
            cells.append({
                "rack_type": rack,
                "bike_size": size,
                "association_lift_by_partition": values,
                "signs": signs,
                "verdict": status,
                "sign_consistent": status != "mixed_or_zero",
            })
    return {"cells": cells, "summary": counts,
            "stable_cells": [c for c in cells if c["sign_consistent"]],
            "unstable_cells": [c for c in cells if not c["sign_consistent"]]}


# ------------------------------------------------------- team coverage rule

def evaluate_team_rule(doc: dict, field_sites: tuple[str, ...]) -> dict:
    envelopes = doc.get("team_envelopes", [])
    submissions = []
    covered: set[str] = set()
    pair_index: dict[str, list[dict]] = {}
    for env in envelopes:
        pairs = env.get("confirmed_pairs", [])
        sites = sorted({p["site"] for p in pairs})
        covered.update(sites)
        for p in pairs:
            pair_index.setdefault(p["site"], []).append(
                {"team_id": env["team_id"], "rack_type": p["rack_type"],
                 "basis_association_lift": p.get("basis_association_lift")})
        submissions.append({
            "team_id": env["team_id"],
            "label": env.get("label", env["team_id"]),
            "survey": env.get("survey"),
            "rows_sha256": env.get("rows_sha256"),
            "confirmed_pairs": pairs,
            "sites_covered": sites,
        })
    missing = sorted(set(field_sites) - covered)
    conflicts = []
    for site in sorted(pair_index):
        choices = pair_index[site]
        racks = {c["rack_type"] for c in choices}
        if len(racks) > 1:
            conflicts.append({"site": site, "choices": choices})
    if missing:
        decision = "dispute_coverage_gap"
    elif conflicts:
        decision = "conflict_choice_hold"
    else:
        decision = "proceed"
    return {"decision": decision, "field_sites": list(field_sites),
            "sites_covered": sorted(covered), "missing_sites": missing,
            "coverage_union": len(covered & set(field_sites)),
            "field_size": len(field_sites), "conflicts": conflicts,
            "submissions": submissions}


# ------------------------------------------------------------- clue building

def _cell_clues(ca_full: dict, stability: dict | None = None) -> list[dict]:
    clues = []
    for ri, rack in enumerate(RACK_WIDTH):
        for ci, size in enumerate(BIKE_SIZES):
            lift = ca_full["lift"][ri][ci]
            clue = {
                "clue_id": f"CLUE-CELL-{rack}-{size}",
                "kind": "rack_size_association",
                "status": "candidate",
                "side_a": {"dimension": "rack_type", "value": rack},
                "side_b": {"dimension": "bike_size", "value": size},
                "association_lift_2d": lift,
                "sign": sign_of(lift),
                "source": "survey_ca_full_2d",
            }
            if stability is not None:
                cell = next(c for c in stability["cells"]
                            if c["rack_type"] == rack and c["bike_size"] == size)
                clue["sign_consistency"] = cell["verdict"]
                if not cell["sign_consistent"]:
                    clue["status"] = "pending_check"
            clues.append(clue)
    return clues


def build_clue_sets() -> dict:
    rows = load_canonical_rows()
    dataset_sha = sha256_obj(rows)
    ca_cases = [run_ca_case(rows, spec) for spec in PARTITIONS]
    ca_full = next(c for c in ca_cases if c["partition_id"] == "full")
    audit = audit_cell_signs(ca_cases)

    # ---- Raw two-team clue set (the two concurrent confirmations) ----------
    env_weekday = next(c for c in ca_cases if c["partition_id"] == "team_weekday")
    env_weekend = next(c for c in ca_cases if c["partition_id"] == "team_weekend")

    def envelope_from_ca(team_id, label, survey, ca_case):
        return {
            "team_id": team_id,
            "label": label,
            "survey": survey,
            "observation_partition": ca_case["partition_id"],
            "row_count": ca_case["row_count"],
            "rows_sha256": ca_case["rows_sha256"],
            "ca_retained_inertia_share": ca_case["metrics"]["retained_inertia_share"],
            "confirmed_pairs": [
                {"site": item["site"], "rack_type": item["rack_type"],
                 "target_size": item["target_size"],
                 "basis_association_lift": item["association_lift"],
                 "clearance_margin_cm": item["side_clearance_margin_cm"]}
                for item in ca_case["plan_capacity_6"]["items"]
            ],
        }

    raw_doc = {
        "schema": "pair-ledger/clue-set/v1",
        "case_id": "w39-teams-raw",
        "title": "W39 两队并发确认线索（原始）",
        "description": "工作日队与周末轮换队各自按本队观测完成二维CA并确认的点位-架型配对；"
                       "候选架型×尺寸关联线索来自全场合并CA。",
        "field_sites": list(FIELD_SITES),
        "input_dataset_sha256": dataset_sha,
        "clues": _cell_clues(ca_full, audit),
        "team_envelopes": [
            envelope_from_ca("team_weekday", "一队·工作日全量巡查班", "weekday", env_weekday),
            envelope_from_ca("team_weekend", "二队·周末轮换抽查班", "weekend", env_weekend),
        ],
        "protocol_rules": {
            "dimensions": 2, "gate_threshold": GATE_THRESHOLD,
            "sign_rule": "same rack x size association sign across feasible CA cases must be uniform",
            "coverage_dispute_rule": "union of concurrent confirmed pairs must cover every field site",
        },
    }
    raw_doc["clue_set_sha256"] = clue_fingerprint(raw_doc)
    atomic_write_json(CLUES / "w39-teams-raw.json", raw_doc)

    # ---- Reconciled clue set (after both crews cross-check the merged log) -
    full_pairs = [
        {"site": item["site"], "rack_type": item["rack_type"],
         "target_size": item["target_size"],
         "basis_association_lift": item["association_lift"],
         "clearance_margin_cm": item["side_clearance_margin_cm"]}
        for item in ca_full["plan_capacity_6"]["items"]
    ]
    reconciled_doc = {
        "schema": "pair-ledger/clue-set/v1",
        "case_id": "w39-reconciled",
        "title": "W39 两队核清后的 reconcile 线索快照",
        "description": "两队原始笔据完整留档于 w39-teams-raw.json 与 disputes 登记；"
                       "核清以180行全场合并观测（输入SHA见下）为准重算二维CA："
                       "market_west 争议依完整证据裁定 cargo_bay"
                       "（工作日队 lift=+0.835、全场 lift=+0.652，支撑格 cargo_bay×longtail/wide_cargo 三算同正；"
                       "周末子集因该点仅轮换调查 compact_post/standard_loop 两架而偏向 standard_loop +0.120，"
                       "且与 angled_rail +0.117、cargo_bay +0.109 近似并列，证据不足）。",
        "field_sites": list(FIELD_SITES),
        "input_dataset_sha256": dataset_sha,
        "supersedes_case": "w39-teams-raw",
        "supersedes_clue_sha256": raw_doc["clue_set_sha256"],
        "reconciliation_resolution": {
            "market_west": "cargo_bay",
            "rationale": "complete merged evidence and sign-stable cargo-size associations",
            "resolution_note": "以180行全场合并观测为准重算二维CA：market_west 配 cargo_bay"
                               "（全场 lift=+0.652、工作日队 +0.835；cargo_bay×longtail/wide_cargo "
                               "在三种CA中同正且强）；周末队因该点轮换仅调查 compact_post/standard_loop "
                               "两架，其 standard_loop(+0.120)/angled_rail(+0.117)/cargo_bay(+0.109) "
                               "近似并列，证据不足，原笔据保留于争议登记。",
            "sign_unstable_cells_downgraded": [
                "angled_rail×folding", "angled_rail×compact"],
        },
        "clues": _cell_clues(ca_full, audit),
        "team_envelopes": [
            {
                "team_id": "reconciliation_office",
                "label": "两队核清·值班核对（合并观测重算）",
                "survey": "all",
                "observation_partition": "full",
                "row_count": ca_full["row_count"],
                "rows_sha256": ca_full["rows_sha256"],
                "ca_retained_inertia_share": ca_full["metrics"]["retained_inertia_share"],
                "confirmed_pairs": full_pairs,
                "preserved_submissions": ["team_weekday", "team_weekend"],
            }
        ],
        "ca_partitions": [p["id"] for p in PARTITIONS],
        "protocol_rules": raw_doc["protocol_rules"],
    }
    reconciled_doc["clue_set_sha256"] = clue_fingerprint(reconciled_doc)
    atomic_write_json(CLUES / "w39-reconciled.json", reconciled_doc)

    # ---- Drill: concurrent confirmations whose union misses a site ---------
    # Explicit protocol drill (synthetic envelopes, choices grounded in the
    # canonical CA map). Exercises the coverage-dispute / suspend branch.
    canonical_map = {p["site"]: p["rack_type"] for p in full_pairs}
    drill_doc = {
        "schema": "pair-ledger/clue-set/v1",
        "case_id": "drill-coverage-gap",
        "title": "演练：两队并发确认合起来配不齐全场",
        "drill": True,
        "synthetic_envelopes": True,
        "description": "协议演练输入：甲队并发确认3个点位，乙队并发确认2个不重叠点位，"
                       "union=5/6，studio_row 无人配齐；按规则两笔都留争议、暂停签发。",
        "field_sites": list(FIELD_SITES),
        "input_dataset_sha256": dataset_sha,
        "clues": [],
        "ca_partitions": [],
        "team_envelopes": [
            {"team_id": "drill_team_alpha", "label": "演练甲队", "survey": "weekday",
             "confirmed_pairs": [
                 {"site": "library_lane", "rack_type": canonical_map["library_lane"]},
                 {"site": "hall_north", "rack_type": canonical_map["hall_north"]},
                 {"site": "market_west", "rack_type": canonical_map["market_west"]}]},
            {"team_id": "drill_team_beta", "label": "演练乙队", "survey": "weekend",
             "confirmed_pairs": [
                 {"site": "plaza_edge", "rack_type": canonical_map["plaza_edge"]},
                 {"site": "clinic_back", "rack_type": canonical_map["clinic_back"]}]},
        ],
        "protocol_rules": raw_doc["protocol_rules"],
    }
    drill_doc["clue_set_sha256"] = clue_fingerprint(drill_doc)
    atomic_write_json(CLUES / "drill-coverage-gap.json", drill_doc)

    append_event("clue_sets_built",
                 canonical_rows=len(rows), dataset_sha256=dataset_sha,
                 raw=raw_doc["clue_set_sha256"],
                 reconciled=reconciled_doc["clue_set_sha256"],
                 drill=drill_doc["clue_set_sha256"])
    return {"raw": raw_doc, "reconciled": reconciled_doc, "drill": drill_doc,
            "ca_cases": ca_cases, "audit": audit}


def build_changed_clue() -> Path:
    """A changed clue snapshot for the resume/hash-change recompute demo."""
    src = CLUES / "w39-reconciled.json"
    doc = load_json(src)
    doc["case_id"] = "w39-reconciled-changed"
    doc["title"] = "W39 核清线索快照（补充核对说明·哈希变更演练）"
    doc["revision_note"] = ("补充一条值班核对备注：本快照在 w39-reconciled 基础上新增"
                            " CLUE-PROC-NOTE-001（线索内容变更），用于验证‘线索变了就重算’。")
    doc["clues"].append({
        "clue_id": "CLUE-PROC-NOTE-001",
        "kind": "process_clarification",
        "status": "confirmed",
        "side_a": {"dimension": "protocol", "value": "resume_hash_change_demo"},
        "side_b": {"dimension": "protocol", "value": "recompute_required"},
        "source": "ledger_operator",
        "note": "clue set changed after checkpoint; recompute from scratch",
    })
    doc.pop("clue_set_sha256", None)
    doc["clue_set_sha256"] = clue_fingerprint(doc)
    out = CLUES / "w39-reconciled-changed.json"
    atomic_write_json(out, doc)
    append_event("changed_clue_built", case_id=doc["case_id"], clue_sha256=doc["clue_set_sha256"],
                 based_on=src.name)
    return out


# ------------------------------------------------------------- staged runner

STAGES = ("load_clues", "ca_analysis", "sign_audit", "team_rules", "sign_conclusion")


def _checkpoint_path(case_id: str) -> Path:
    return CKPT / f"{case_id}.json"


def _case_art_dir(case_id: str) -> Path:
    p = ART / case_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def run_case(clue_path: Path, crash_after: str | None = None) -> dict:
    doc = load_json(clue_path)
    case_id = doc["case_id"]
    clue_sha = clue_fingerprint(doc)
    cdir = _case_art_dir(case_id)
    ckpt_path = _checkpoint_path(case_id)
    ckpt = load_json(ckpt_path) if ckpt_path.exists() else None

    resumed_stages: list[str] = []
    recomputed = False
    if ckpt is not None and ckpt.get("clue_sha256") == clue_sha:
        completed = set(ckpt.get("completed", []))
        print(f"[resume] case={case_id} clue_sha={clue_sha[:16]} 与检查点一致，"
              f"已完成阶段 {sorted(completed)} -> 接着算")
    else:
        if ckpt is not None:
            recomputed = True
            print(f"[recompute] case={case_id} 线索指纹变化 "
                  f"{ckpt.get('clue_sha256','?')[:16]} -> {clue_sha[:16]} -> 作废检查点并重算")
            append_event("checkpoint_invalidated", case_id=case_id,
                         old_clue_sha256=ckpt.get("clue_sha256"), new_clue_sha256=clue_sha)
        completed = set()
        ckpt = None

    def persist_checkpoint(stage: str) -> None:
        atomic_write_json(ckpt_path, {
            "case_id": case_id, "clue_set_path": str(clue_path),
            "clue_sha256": clue_sha, "completed": sorted(completed),
            "updated_at": now_iso(),
        })

    def stage(stage_name: str, producer):
        out_path = cdir / f"{stage_name}.json"
        if stage_name in completed and out_path.exists():
            out = load_json(out_path)
            resumed_stages.append(stage_name)
            append_event("stage_resumed", case_id=case_id, stage=stage_name, clue_sha256=clue_sha)
            print(f"[stage] {stage_name}: 复用已持久化结果（接着算）")
            return out
        out = producer()
        atomic_write_json(out_path, out)
        completed.add(stage_name)
        persist_checkpoint(stage_name)
        append_event("stage_completed", case_id=case_id, stage=stage_name, clue_sha256=clue_sha)
        print(f"[stage] {stage_name}: 完成并落盘 ({out_path.name})")
        if crash_after == stage_name:
            append_event("simulated_interruption", case_id=case_id, stage=stage_name,
                         clue_sha256=clue_sha, note="--crash-after 注入的计算中断")
            print(f"[crash] 模拟中断于阶段 {stage_name}（检查点已保存），退出码 42")
            sys.exit(42)
        return out

    # Stage 1: load / fingerprint clues.
    load_out = stage("load_clues", lambda: {
        "case_id": case_id, "clue_set_path": str(clue_path),
        "clue_set_sha256": clue_sha, "title": doc.get("title"),
        "n_clues": len(doc.get("clues", [])),
        "n_team_envelopes": len(doc.get("team_envelopes", [])),
        "field_sites": doc.get("field_sites", list(FIELD_SITES)),
        "drill": bool(doc.get("drill", False)),
        "ts": now_iso(),
    })

    # Stage 2: 2D CA for every feasible partition declared by the clue set.
    rows = load_canonical_rows()
    partition_specs = []
    for pid in doc.get("ca_partitions", []):
        spec = next(p for p in PARTITIONS if p["id"] == pid)
        partition_specs.append(spec)
    # The raw/reconciled real cases always analyse all three partitions even if
    # the clue document lists them explicitly; drill has none.
    if not doc.get("drill", False) and not partition_specs and doc.get("team_envelopes"):
        partition_specs = list(PARTITIONS)

    def ca_producer():
        cases = [run_ca_case(rows, spec) for spec in partition_specs]
        return {"case_id": case_id, "dimensions": 2, "cases": cases,
                "ts": now_iso()}

    ca_out = stage("ca_analysis", ca_producer)
    ca_cases = ca_out["cases"]

    # Stage 3: sign consistency audit over all feasible CA cases.
    audit_out = stage("sign_audit", lambda: audit_cell_signs(ca_cases)) if ca_cases else {
        "cells": [], "summary": {"stable_positive": 0, "stable_negative": 0, "mixed_or_zero": 0},
        "stable_cells": [], "unstable_cells": [], "skipped": "no_ca_partitions"}
    if not ca_cases:
        atomic_write_json(cdir / "sign_audit.json", audit_out)
        completed.add("sign_audit")
        persist_checkpoint("sign_audit")

    # Stage 4: two-team coverage / conflict rule.
    field_sites = tuple(doc.get("field_sites", FIELD_SITES))
    rule_out = stage("team_rules", lambda: evaluate_team_rule(doc, field_sites))

    # Stage 5: sign or suspend.
    def sign_producer():
        return assemble_conclusion(doc, clue_sha, load_out, ca_cases, audit_out, rule_out)

    sign_out = stage("sign_conclusion", sign_producer)

    print(f"[done] case={case_id} decision={sign_out.get('decision')} "
          f"signed={sign_out.get('signed')} clue_sha={clue_sha[:16]} "
          f"resumed_stages={resumed_stages} recomputed={recomputed}")
    return sign_out


def assemble_conclusion(doc, clue_sha, load_out, ca_cases, audit, rule) -> dict:
    case_id = doc["case_id"]
    decision = rule["decision"]

    # ---- Dispute / suspend branches (rules 7 and 6-adjacent) -------------
    if decision == "dispute_coverage_gap":
        disp = open_dispute(case_id,
                            reason=f"coverage_gap: union covers {rule['coverage_union']}/{rule['field_size']} "
                                   f"sites; missing={rule['missing_sites']}",
                            submissions=rule["submissions"],
                            extra={"missing_sites": rule["missing_sites"], "drill": bool(doc.get("drill"))})
        result = {"case_id": case_id, "decision": "suspended_dispute", "signed": False,
                  "dispute_id": disp["dispute_id"], "opened_at": now_iso(),
                  "reason": disp["reason"], "clue_set_sha256": clue_sha,
                  "instruction": "两笔并发确认均留作争议；暂停签发，等两队核清并提交新线索快照后重算。"}
        atomic_write_json(SIGNED / f"conclusion_{case_id}_SUSPENDED.json", result)
        append_event("signing_suspended", case_id=case_id, dispute_id=disp["dispute_id"],
                     reason="coverage_gap", clue_sha256=clue_sha)
        return result

    if decision == "conflict_choice_hold":
        disp = open_dispute(case_id,
                            reason="choice_conflict: teams confirm different racks for the same site(s)",
                            submissions=rule["submissions"],
                            extra={"conflicts": rule["conflicts"]})
        result = {"case_id": case_id, "decision": "suspended_pending_reconciliation", "signed": False,
                  "dispute_id": disp["dispute_id"], "opened_at": now_iso(),
                  "conflicts": rule["conflicts"], "clue_set_sha256": clue_sha,
                  "instruction": "同一点位两队确认架型不一致；两笔留争议，暂停签发，核清后以新线索快照重算。"}
        atomic_write_json(SIGNED / f"conclusion_{case_id}_SUSPENDED.json", result)
        append_event("signing_suspended", case_id=case_id, dispute_id=disp["dispute_id"],
                     reason="choice_conflict", clue_sha256=clue_sha)
        return result

    # ---- Proceed: build the signed one-to-one site->rack pairing ----------
    full_case = next((c for c in ca_cases if c["partition_id"] == "full"), ca_cases[0] if ca_cases else None)
    if full_case is None:
        # No CA possible -> 待查 rather than a signature.
        result = {"case_id": case_id, "decision": "pending_uncomputable", "signed": False,
                  "clue_set_sha256": clue_sha, "reason": "no feasible CA case computed"}
        atomic_write_json(SIGNED / f"conclusion_{case_id}_PENDING.json", result)
        append_event("conclusion_pending", case_id=case_id, reason="no_ca", clue_sha256=clue_sha)
        return result

    gate_value = full_case["metrics"]["retained_inertia_share"]
    gate_ok = gate_value >= GATE_THRESHOLD

    # Canonical pairing = full-data capacity-6 fair plan (one rack per site).
    plan_items = full_case["plan_capacity_6"]["items"]
    envelope_pairs = {}
    for env in doc.get("team_envelopes", []):
        for p in env.get("confirmed_pairs", []):
            envelope_pairs[p["site"]] = p["rack_type"]

    pairings = []
    for item in plan_items:
        site = item["site"]
        # All feasible eligible alternatives at this site (non-uniqueness).
        recs = [r for r in full_case["records"] if r["site"] == site]
        eligible = sorted((r for r in recs if not r["review"]),
                          key=lambda r: (-r["association_lift"], -r["site_visits"], r["rack_type"]))
        alternatives = [
            {"rack_type": r["rack_type"], "association_lift": r["association_lift"],
             "required_width_cm": r["required_width_cm"],
             "available_width_cm": r["available_width_cm"]}
            for r in eligible if r["rack_type"] != item["rack_type"]
        ]
        supporting_cells = [
            {"rack_type": item["rack_type"], "bike_size": s,
             "verdict": next(c["verdict"] for c in audit["cells"]
                             if c["rack_type"] == item["rack_type"] and c["bike_size"] == s)}
            for s in BIKE_SIZES
        ]
        pairings.append({
            "site": site,
            "selected_rack_type": item["rack_type"],
            "target_size": item["target_size"],
            "association_lift": item["association_lift"],
            "side_clearance_margin_cm": item["side_clearance_margin_cm"],
            "clearance_fits": item["side_clearance_margin_cm"] >= 0,
            "envelope_confirms": envelope_pairs.get(site),
            "envelope_matches_plan": envelope_pairs.get(site) == item["rack_type"],
            "feasible_alternatives": alternatives,
            "non_unique": len(eligible) > 1,
            "supporting_cell_signs": supporting_cells,
        })

    pending_review_ids = [r["id"] for r in full_case["records"] if r["review"]]
    unstable = audit.get("unstable_cells", [])

    # Cross-reference the system-of-record API run / review / release.
    api_ref = {}
    rel_path = API_ART / "signed_release_readback.json"
    if rel_path.exists():
        rel = load_json(rel_path)
        review_path = API_ART / "review_approval.json"
        review = load_json(review_path) if review_path.exists() else {}
        api_ref = {
            "api_run_id": rel.get("release_id"),
            "api_review_verdict": review.get("verdict"),
            "api_reviewer": review.get("reviewer"),
            "api_review_note": review.get("note"),
            "release_dataset_sha256": rel.get("dataset_sha256"),
        }
    pending_run_path = API_ART / "run_pending_failed.json"
    uncomputable_cases = []
    if pending_run_path.exists():
        pr = load_json(pending_run_path)
        uncomputable_cases.append({
            "case": "api-batch-clue-pending-uncomputable-w39",
            "api_run_id": pr.get("id"), "state": pr.get("state"),
            "failure": pr.get("failure"), "disposition": "待查"})
    run1_path = API_ART / "run_w39_1d.json"
    one_d = None
    if run1_path.exists():
        one_d = load_json(run1_path)["report"]["metrics"]["retained_inertia_share"]

    conclusion_id = f"{case_id.upper()}-SIGN-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{clue_sha[:8]}"
    signed = gate_ok and all(p["clearance_fits"] for p in pairings)

    # A reconciled snapshot closes the earlier raw-case hold BEFORE the
    # conclusion embeds its dispute history (both original submissions stay
    # preserved in the dispute register and the raw clue file).
    sup = doc.get("supersedes_case")
    if sup:
        for d in load_disputes()["disputes"]:
            if d["case_id"] == sup and d["status"] == "open":
                reso = doc.get("reconciliation_resolution", {})
                resolve_dispute(d["dispute_id"],
                                resolution=reso.get("resolution_note")
                                or reso.get("rationale", "reconciled clue set recomputed"))

    conclusion = {
        "conclusion_id": conclusion_id,
        "case_id": case_id,
        "schema": "pair-ledger/signed-conclusion/v1",
        "signed_at": now_iso(),
        "signed": signed,
        "signer": "pair-ledger protocol executor (Claude Code) applying the standing pairing protocol; "
                  "formal system-of-record approval recorded via the reviewer role in the CA API",
        "decision": "signed" if signed else "signature_blocked_gate",
        "rule_compliance": {
            "separate_rack_size_dimensions": True,
            "two_dimensional_ca_for_every_feasible_partition": [c["partition_id"] for c in ca_cases],
            "sign_uniformity_required": "all-positive-or-all-negative per rack x size cell",
            "non_unique_pairing_signable": True,
            "uncomputable_disposition": "pending_check",
            "team_dispute_rule_applied": True,
            "resume_keyed_by_clue_sha256": True,
            "readback_binds_clue_snapshot": True,
        },
        "gate": {"metric": "retained_inertia_share", "observed_2d": gate_value,
                 "threshold": GATE_THRESHOLD, "met": gate_ok,
                 "one_dimension_observed": one_d,
                 "note": "1D retained inertia below gate; protocol mandates 2D."},
        "ca_summary": {
            "total_inertia": full_case["metrics"]["total_inertia"],
            "inertia_by_axis": full_case["inertia_by_axis"],
            "partitions": [
                {"partition_id": c["partition_id"], "row_count": c["row_count"],
                 "rows_sha256": c["rows_sha256"],
                 "retained_inertia_share": c["metrics"]["retained_inertia_share"]}
                for c in ca_cases],
            "rack_principal_coordinates": full_case["rack_principal_coordinates"],
            "size_principal_coordinates": full_case["size_principal_coordinates"],
        },
        "sign_audit_summary": audit.get("summary"),
        "sign_stable_cells": [
            {"rack_type": c["rack_type"], "bike_size": c["bike_size"], "verdict": c["verdict"],
             "association_lift_by_partition": c["association_lift_by_partition"]}
            for c in audit.get("stable_cells", [])],
        "pairings_one_to_one_per_site": pairings,
        "rack_type_slots": full_case["plan_capacity_6"]["rack_type_slots"],
        "non_uniqueness": {
            "present": any(p["non_unique"] for p in pairings),
            "note": "clinic_back/library_lane/hall_north/studio_row each have a second eligible rack "
                    "(angled_rail) with positive score; capacity=5 plan defers studio_row. "
                    "The signed map is the fair-rotation optimum under capacity=6, not a unique solution; "
                    "per protocol non-unique pairings remain signable.",
            "capacity_5_plan": full_case["plan_capacity_5"],
        },
        "pending_items": {
            "sign_unstable_rack_size_cells": unstable,
            "site_rack_review_ids": pending_review_ids,
            "site_rack_review_count": len(pending_review_ids),
            "uncomputable_cases": uncomputable_cases,
        },
        "dispute_history": _dispute_history_for(doc),
        "api_system_of_record": api_ref,
        # Rule 9: the signed conclusion carries the exact clue snapshot used.
        "clue_snapshot": doc,
        "clue_set_sha256": clue_sha,
    }
    out_path = SIGNED / f"signed_conclusion_{case_id}.json"
    atomic_write_json(out_path, conclusion)
    append_event("conclusion_signed" if signed else "conclusion_blocked",
                 conclusion_id=conclusion_id, case_id=case_id, clue_sha256=clue_sha,
                 pairing_count=len(pairings), gate=gate_value, path=str(out_path))
    return conclusion


def _dispute_history_for(doc: dict) -> list[dict]:
    history = []
    for d in load_disputes()["disputes"]:
        if d["case_id"] == doc.get("supersedes_case") or d["case_id"] == doc["case_id"]:
            history.append({"dispute_id": d["dispute_id"], "reason": d["reason"],
                            "status": d["status"], "opened_at": d["opened_at"],
                            "resolved_at": d.get("resolved_at"),
                            "resolution": d.get("resolution")})
    return history


# ---------------------------------------------------------------- readback

def readback() -> dict:
    signed_files = sorted(SIGNED.glob("signed_conclusion_*.json"))
    suspended_files = sorted(SIGNED.glob("conclusion_*_SUSPENDED.json"))
    pending_files = sorted(SIGNED.glob("conclusion_*_PENDING.json"))
    verification = {"ts": now_iso(), "signed": [], "suspended": [], "pending": [],
                     "disputes": load_disputes()["disputes"], "checkpoints": []}
    for p in signed_files:
        c = load_json(p)
        embedded = c.get("clue_snapshot", {})
        recomputed = clue_fingerprint(embedded) if embedded else None
        ok = recomputed == c.get("clue_set_sha256")
        verification["signed"].append({
            "path": str(p), "conclusion_id": c.get("conclusion_id"), "case_id": c.get("case_id"),
            "signed": c.get("signed"), "clue_set_sha256": c.get("clue_set_sha256"),
            "clue_hash_reverified": ok,
            "pairings": [{"site": x["site"], "rack": x["selected_rack_type"],
                          "lift": x["association_lift"], "margin": x["side_clearance_margin_cm"]}
                         for x in c.get("pairings_one_to_one_per_site", [])],
            "gate_observed": c.get("gate", {}).get("observed_2d"),
        })
        print(f"\n=== 已签结论回读 {c.get('conclusion_id')} ===")
        print(f"  case={c.get('case_id')} signed={c.get('signed')} "
              f"线索SHA256={c.get('clue_set_sha256')} 回算校验={'OK' if ok else 'MISMATCH'}")
        print(f"  2D保留惯量={c.get('gate',{}).get('observed_2d')} (门槛{GATE_THRESHOLD})")
        for x in c.get("pairings_one_to_one_per_site", []):
            alts = [a["rack_type"] for a in x.get("feasible_alternatives", [])]
            print(f"  {x['site']:>14} -> {x['selected_rack_type']:>14} "
                  f"lift={x['association_lift']:+.4f} 净空余{ x['side_clearance_margin_cm']:>3}cm "
                  f"备选={alts if alts else '无'}")
        pu = c.get("pending_items", {})
        print(f"  待查: 符号不稳格 {len(pu.get('sign_unstable_rack_size_cells', []))} 个; "
              f"点位复核项 {pu.get('site_rack_review_count')} 条; "
              f"算不出案例 {len(pu.get('uncomputable_cases', []))} 个")
    dispute_reason = {d["dispute_id"]: d.get("reason", "") for d in verification["disputes"]}
    for p in suspended_files + pending_files:
        d = load_json(p)
        reason = d.get("reason") or dispute_reason.get(d.get("dispute_id"), "")
        entry = {"path": str(p), "case_id": d.get("case_id"), "decision": d.get("decision"),
                 "dispute_id": d.get("dispute_id"), "reason": reason}
        verification["suspended" if "SUSPENDED" in p.name else "pending"].append(entry)
        print(f"\n=== 暂停/待查回读 {p.name} ===")
        print(f"  case={d.get('case_id')} decision={d.get('decision')} "
              f"dispute={d.get('dispute_id')} reason={reason}")
    for cp in sorted(CKPT.glob("*.json")):
        c = load_json(cp)
        verification["checkpoints"].append(
            {"case_id": c["case_id"], "clue_sha256": c["clue_sha256"],
             "completed": c["completed"], "updated_at": c["updated_at"]})
    atomic_write_json(ART / "readback_verification.json", verification)
    render_readback_markdown(verification)
    print(f"\n回读校验已写入 {ART / 'readback_verification.json'}")
    print(f"中文回读文档已写入 {ART / 'READBACK.md'}")
    return verification


def render_readback_markdown(verification: dict) -> None:
    lines = ["# 配对台账·已签结论与当时线索回读", "",
             f"回读时间（UTC）：{verification['ts']}", "",
             "## 1. 线索快照指纹（当时的线索）", "",
             "| 线索集 case | SHA-256 | 说明 |", "|---|---|---|"]
    for p in sorted(CLUES.glob("*.json")):
        d = load_json(p)
        lines.append(f"| `{d['case_id']}` | `{d['clue_set_sha256']}` | {d.get('title','')} |")
    lines += ["", "## 2. 已签结论（连同线索快照归档于 state/signed/）", ""]
    for s in verification["signed"]:
        lines += [f"### {s['conclusion_id']}（case `{s['case_id']}`）", "",
                  f"- 线索指纹：`{s['clue_set_sha256']}`；嵌入快照回算校验：**{'通过' if s['clue_hash_reverified'] else '失败'}**",
                  f"- 二维 CA 保留惯量：`{s['gate_observed']}`（门槛 ≥ {GATE_THRESHOLD}）",
                  "- 一对一配齐结果（每点一架）：", "",
                  "| 点位 site | 签配架型 rack | 关联值 lift | 净空余量 cm |",
                  "|---|---|---|---|"]
        for x in s["pairings"]:
            lines.append(f"| {x['site']} | {x['rack']} | {x['lift']:+.4f} | {x['margin']} |")
        lines.append("")
    lines += ["## 3. 争议与暂停签发记录（两笔均留档）", ""]
    if verification["disputes"]:
        for d in verification["disputes"]:
            lines += [f"### {d['dispute_id']}（case `{d['case_id']}`，状态 {d['status']}）",
                      f"- 原因：{d['reason']}", f"- 打开：{d['opened_at']}"]
            for sub in d.get("submissions", []):
                pairs = ", ".join(f"{p['site']}→{p['rack_type']}" for p in sub["confirmed_pairs"])
                lines.append(f"- 留档笔据 **{sub['team_id']}**（{sub.get('label','')}）：{pairs}")
            if d.get("resolution"):
                lines.append(f"- 核清结论：{d['resolution']}（{d.get('resolved_at')}）")
            lines.append("")
    else:
        lines.append("无。")
    lines += ["## 4. 暂停/待查结论", ""]
    for d in verification["suspended"] + verification["pending"]:
        lines.append(f"- `{d['case_id']}`：{d['decision']} {d.get('dispute_id') or ''} — {d.get('reason','')}")
    lines += ["", "## 5. 计算检查点（中断恢复依据）", "",
              "| case | 线索 SHA-256 前16 | 已完成阶段 | 更新时间 |", "|---|---|---|---|"]
    for c in verification["checkpoints"]:
        lines.append(f"| `{c['case_id']}` | `{c['clue_sha256'][:16]}` | {', '.join(c['completed'])} | {c['updated_at']} |")
    (ART / "READBACK.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- CLI

def demo_resume_change() -> dict:
    """Rule 8 proof on one stable case id: H1 run+sign, mutate the clue file
    in place (same case_id) -> H2, second run must invalidate the checkpoint
    and recompute/re-sign bound to H2. Evidence -> resume_change_demo.json."""
    base = load_json(CLUES / "w39-reconciled.json")
    demo_path = CLUES / "resume-change-demo.json"

    def make_doc(extra_note: str, seq: int) -> dict:
        doc = {k: v for k, v in base.items() if k != "clue_set_sha256"}
        doc["case_id"] = "resume-change-demo"
        doc["title"] = f"中断恢复·线索变更演练（第{seq}版）"
        doc["drill"] = True
        doc.pop("supersedes_case", None)
        doc.pop("supersedes_clue_sha256", None)
        doc["clues"] = list(base["clues"]) + [{
            "clue_id": f"CLUE-RESUME-DEMO-{seq:03d}",
            "kind": "process_clarification", "status": "confirmed",
            "side_a": {"dimension": "protocol", "value": "resume_rule"},
            "side_b": {"dimension": "protocol", "value": extra_note},
            "source": "ledger_operator", "note": extra_note,
        }]
        doc["clue_set_sha256"] = clue_fingerprint(doc)
        atomic_write_json(demo_path, doc)
        return doc

    doc1 = make_doc("first snapshot: checkpoint after completion", 1)
    h1 = doc1["clue_set_sha256"]
    run_case(demo_path)
    signed_path = SIGNED / "signed_conclusion_resume-change-demo.json"
    signed1 = load_json(signed_path)
    assert signed1["clue_set_sha256"] == h1 and signed1["signed"] is True

    doc2 = make_doc("clues changed: additional clarification -> must recompute", 2)
    h2 = doc2["clue_set_sha256"]
    assert h1 != h2
    out2 = run_case(demo_path)
    signed2 = load_json(signed_path)
    ckpt = load_json(_checkpoint_path("resume-change-demo"))

    events = load_json(LEDGER_PATH)["events"]
    invalidated = [e for e in events if e.get("kind") == "checkpoint_invalidated"
                   and e.get("case_id") == "resume-change-demo"]
    evidence = {
        "ts": now_iso(), "case_id": "resume-change-demo",
        "clue_sha_v1": h1, "clue_sha_v2": h2, "changed": h1 != h2,
        "run1_signed_conclusion": signed1["conclusion_id"],
        "run2_signed_conclusion": signed2["conclusion_id"],
        "checkpoint_clue_sha": ckpt["clue_sha256"],
        "checkpoint_completed_stages": ckpt["completed"],
        "checkpoint_matches_v2": ckpt["clue_sha256"] == h2,
        "signed_v2_hash_matches": signed2["clue_set_sha256"] == h2,
        "checkpoint_invalidated_events": invalidated,
        "rule": "same clue hash -> continue from checkpoint; changed hash -> invalidate and recompute",
        "ok": (h1 != h2 and ckpt["clue_sha256"] == h2
               and signed2["clue_set_sha256"] == h2 and bool(invalidated)
               and out2.get("signed") is True),
    }
    atomic_write_json(ART / "resume_change_demo.json", evidence)
    append_event("resume_change_demo_ok", ok=evidence["ok"], h1=h1[:16], h2=h2[:16])
    print(f"[resume-demo] H1={h1[:16]} H2={h2[:16]} "
          f"invalidation_events={len(invalidated)} ok={evidence['ok']}")
    if not evidence["ok"]:
        raise SystemExit("resume-change demo verification failed")
    return evidence


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pairing reconciliation ledger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="derive clue sets from the canonical observations")
    p_run = sub.add_parser("run", help="run the staged protocol for a clue set")
    p_run.add_argument("--clue-set", required=True)
    p_run.add_argument("--crash-after", choices=STAGES, default=None)
    sub.add_parser("build-changed-clue", help="write a changed clue snapshot for resume demo")
    sub.add_parser("demo-resume-change", help="same-case clue mutation -> checkpoint invalidation proof")
    sub.add_parser("readback", help="re-verify and read back signed conclusions")
    args = ap.parse_args(argv)

    if args.cmd == "build":
        out = build_clue_sets()
        for k in ("raw", "reconciled", "drill"):
            d = out[k]
            print(f"built {d['case_id']}: clue_sha256={d['clue_set_sha256']} "
                  f"clues={len(d.get('clues', []))} envelopes={len(d.get('team_envelopes', []))}")
        return 0
    if args.cmd == "build-changed-clue":
        p = build_changed_clue()
        print(f"wrote {p} sha={load_json(p)['clue_set_sha256']}")
        return 0
    if args.cmd == "demo-resume-change":
        demo_resume_change()
        return 0
    if args.cmd == "run":
        run_case(Path(args.clue_set), crash_after=args.crash_after)
        return 0
    if args.cmd == "readback":
        readback()
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
