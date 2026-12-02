#!/usr/bin/env python3
"""Independent verification of the whole task evidence chain.

Cross-checks, without trusting the ledger engine's own readback:
  * API workflow report: all 34 HTTP/role/gate assertions passed;
  * canonical signed ledger conclusion vs the API release / capacity-6 plan /
    release CSV / input SHA-256;
  * CA sign audit recomputed independently from the 180 fixture rows for the
    full / weekday / weekend partitions (expect exactly 2 sign-unstable cells);
  * both dispute registers preserve both team submissions and the expected
    coverage/conflict facts;
  * crash-resume and hash-change evidence and checkpoints;
  * live API health (best effort).

Writes artifacts/ledger/independent_verification.json and exits non-zero on
any failed check. Run with the task venv python -I.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path("/workspace/pair-ledger")
sys.path.insert(0, "/workspace/backend")

import httpx  # noqa: E402
from src.domain.algorithm import BIKE_SIZES, RACK_WIDTH, _aggregate, _decompose  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402

ART = ROOT / "artifacts"
API = ART / "api"
LED = ART / "ledger"
STATE = ROOT / "state"
checks: list[dict] = []


def check(name: str, ok: bool, detail="") -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def canon_sha(obj) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def lift_for(rows):
    counts, _, _ = _aggregate(rows)
    lift, _, _, _ = _decompose(counts, 2)
    return lift


def main() -> int:
    # 1) API workflow report -------------------------------------------------
    api_report = load(API / "api_workflow_report.json")
    check("api_workflow_all_assertions", api_report.get("ok") is True,
          f"{sum(a['ok'] for a in api_report['assertions'])}/{len(api_report['assertions'])}")
    release = load(API / "signed_release_readback.json")
    cap6 = load(API / "placements_capacity_6.json")
    run2 = load(API / "run_w39_2d.json")
    check("api_release_approved", release["review"]["verdict"] == "approve")
    check("api_gate_value", run2["report"]["metrics"]["retained_inertia_share"] == 0.98957901)

    # 2) Canonical rows hash chain ------------------------------------------
    rows_artifact = load(API / "canonical_rows.json")
    fixture_rows = sample_rows()
    check("canonical_rows_equal_fixture", rows_artifact == fixture_rows,
          f"{len(rows_artifact)} rows")
    check("rows_sha_matches_release", canon_sha(rows_artifact) == release["dataset_sha256"]
          == "279b4655981c8d028ae422becc9aa7902d46b100cbad669a3035a608b1d82ed7",
          canon_sha(rows_artifact))

    # 3) Canonical signed ledger conclusion ---------------------------------
    concl = load(STATE / "signed" / "signed_conclusion_w39-reconciled.json")
    embedded_sha = canon_sha({k: v for k, v in concl["clue_snapshot"].items()
                              if k != "clue_set_sha256"})
    check("ledger_clue_hash_reverifies", embedded_sha == concl["clue_set_sha256"]
          == load(STATE / "clues" / "w39-reconciled.json")["clue_set_sha256"],
          concl["clue_set_sha256"][:16])
    check("ledger_conclusion_signed_and_gate", concl["signed"] is True
          and concl["gate"]["met"] is True and concl["gate"]["observed_2d"] == 0.98957901)
    ledger_map = {p["site"]: p["selected_rack_type"] for p in concl["pairings_one_to_one_per_site"]}
    api_map = {i["site"]: i["rack_type"] for i in cap6["items"]}
    check("ledger_pairings_match_api_capacity6", ledger_map == api_map,
          json.dumps(ledger_map, ensure_ascii=False, sort_keys=True))
    expected_map = {"library_lane": "compact_post", "hall_north": "standard_loop",
                    "market_west": "cargo_bay", "plaza_edge": "cargo_bay",
                    "clinic_back": "compact_post", "studio_row": "standard_loop"}
    check("six_sites_one_to_one", ledger_map == expected_map and len(ledger_map) == 6)
    check("all_clearance_margins_nonnegative",
          all(p["side_clearance_margin_cm"] >= 0 for p in concl["pairings_one_to_one_per_site"]))
    check("non_uniqueness_recorded", concl["non_uniqueness"]["present"] is True)
    check("pending_review_count_14", concl["pending_items"]["site_rack_review_count"] == 14)
    check("uncomputable_case_recorded",
          any(c["state"] == "failed" for c in concl["pending_items"]["uncomputable_cases"]))
    check("api_system_of_record_linked",
          concl["api_system_of_record"]["api_run_id"] == release["release_id"]
          and concl["api_system_of_record"]["api_review_verdict"] == "approve")

    # Release CSV contains the 24 artifact rows and the six chosen ids.
    csv_text = (API / "haixing-w39-release.csv").read_text(encoding="utf-8")
    check("release_csv_has_header_and_rows", csv_text.count("\n") >= 25
          and "library_lane:compact_post" in csv_text and "market_west:cargo_bay" in csv_text)

    # 4) Independent CA sign audit -------------------------------------------
    parts = {"full": rows_artifact,
             "weekday": [r for r in rows_artifact if r["survey"] == "weekday"],
             "weekend": [r for r in rows_artifact if r["survey"] == "weekend"]}
    lifts = {k: lift_for(v) for k, v in parts.items()}
    unstable = []
    stable_pos = stable_neg = 0
    for ri, rack in enumerate(RACK_WIDTH):
        for ci, size in enumerate(BIKE_SIZES):
            vals = [lifts[k][ri, ci] for k in ("full", "weekday", "weekend")]
            signs = [1 if v > 1e-8 else (-1 if v < -1e-8 else 0) for v in vals]
            uniform = all(s != 0 for s in signs) and len(set(signs)) == 1
            if uniform and signs[0] > 0:
                stable_pos += 1
            elif uniform:
                stable_neg += 1
            else:
                unstable.append(f"{rack}×{size}")
    check("sign_audit_exactly_two_unstable_cells", unstable == ["angled_rail×folding", "angled_rail×compact"],
          json.dumps(unstable, ensure_ascii=False))
    check("sign_audit_18_stable_cells", stable_pos + stable_neg == 18,
          f"positive={stable_pos} negative={stable_neg}")
    ledger_unstable = [f"{c['rack_type']}×{c['bike_size']}"
                       for c in concl["pending_items"]["sign_unstable_rack_size_cells"]]
    check("ledger_unstable_matches_independent", sorted(ledger_unstable) == sorted(unstable))

    # 5) Disputes -------------------------------------------------------------
    disputes = load(STATE / "disputes" / "disputes.json")["disputes"]
    raw = next(d for d in disputes if d["dispute_id"] == "DISP-w39-teams-raw-01")
    drill = next(d for d in disputes if d["dispute_id"] == "DISP-drill-coverage-gap-02")
    check("raw_dispute_resolved_with_both_submissions", raw["status"] == "resolved"
          and len(raw["submissions"]) == 2
          and {s["team_id"] for s in raw["submissions"]} == {"team_weekday", "team_weekend"})
    check("raw_conflict_market_west_preserved",
          any(c["site"] == "market_west" and {x["rack_type"] for x in c["choices"]}
              == {"cargo_bay", "standard_loop"} for c in raw["conflicts"]))
    check("drill_dispute_open_coverage_5_of_6", drill["status"] == "open"
          and drill["missing_sites"] == ["studio_row"]
          and len(drill["submissions"]) == 2)
    suspended_raw = load(STATE / "signed" / "conclusion_w39-teams-raw_SUSPENDED.json")
    suspended_drill = load(STATE / "signed" / "conclusion_drill-coverage-gap_SUSPENDED.json")
    check("raw_case_never_signed", suspended_raw["signed"] is False
          and suspended_raw["decision"] == "suspended_pending_reconciliation")
    check("drill_case_never_signed", suspended_drill["signed"] is False
          and suspended_drill["decision"] == "suspended_dispute")

    # 6) Resume / checkpoint evidence ----------------------------------------
    demo = load(LED / "resume_change_demo.json")
    check("resume_change_demo_evidence_ok", demo["ok"] is True
          and demo["changed"] and demo["checkpoint_matches_v2"]
          and demo["signed_v2_hash_matches"] and len(demo["checkpoint_invalidated_events"]) == 1)
    cp_rec = load(STATE / "checkpoints" / "w39-reconciled.json")
    clue_rec = load(STATE / "clues" / "w39-reconciled.json")
    check("canonical_checkpoint_complete_and_hash_bound",
          set(cp_rec["completed"]) == {"load_clues", "ca_analysis", "sign_audit",
                                       "team_rules", "sign_conclusion"}
          and cp_rec["clue_sha256"] == clue_rec["clue_set_sha256"])
    log = load(STATE / "ledger.json")["events"]
    kinds = [e["kind"] for e in log]
    check("crash_and_resume_events_present",
          "simulated_interruption" in kinds and kinds.count("stage_resumed") >= 2
          and "checkpoint_invalidated" in kinds)

    # 7) Live stack best-effort ----------------------------------------------
    try:
        r = httpx.get("http://127.0.0.1:19304/healthz", timeout=3)
        check("api_live_healthz", r.status_code == 200 and r.json().get("status") == "healthy",
              r.text[:120])
    except Exception as exc:  # noqa: BLE001
        check("api_live_healthz", False, repr(exc))

    out = {"ts": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
           "total": len(checks), "passed": sum(c["ok"] for c in checks),
           "ok": all(c["ok"] for c in checks), "checks": checks}
    (LED / "independent_verification.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nINDEPENDENT VERIFICATION: {out['passed']}/{out['total']} passed -> {'OK' if out['ok'] else 'FAILED'}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
