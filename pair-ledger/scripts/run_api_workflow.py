#!/usr/bin/env python3
"""Drive the bike-rack CA handoff lifecycle against the local API.

Implements the documented shift handoff:
  login(analyst) -> locate seeded batch -> submit 2D CA run (idempotency key)
  -> poll to terminal state -> compare 1D compression -> ingest an
  uncomputable batch (pending) and a clue-revised batch (hash changed)
  -> reviewer approve with gate check -> read back signed release with the
  input SHA-256 clue fingerprint -> download release.csv -> placement plans.

Every exchange and assertion is recorded into artifacts/api/api_workflow_report.json.
Run with the task venv python; environment for DATABASE_URL is not needed here.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

BACKEND = Path("/workspace/backend")
sys.path.insert(0, str(BACKEND))

from src.domain.fixture import sample_rows  # noqa: E402
from src.schemas.datasets import DatasetInput  # noqa: E402
from src.services.datasets import prepare  # noqa: E402

BASE = "http://127.0.0.1:19304"
OUT = Path("/workspace/pair-ledger/artifacts/api")
OUT.mkdir(parents=True, exist_ok=True)
DEMO_PASSWORD = "Local-bike-2026!"
SAMPLE_NAME = "haixing-bike-rack-pilot-w39.json"

report: dict = {"base": BASE, "steps": [], "assertions": [], "artifacts": {}}


def record(step: str, **payload) -> None:
    entry = {"step": step, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    entry.update(payload)
    report["steps"].append(entry)
    print(f"[{step}] {json.dumps(payload, ensure_ascii=False)[:300]}")


def check(name: str, ok: bool, detail="") -> None:
    report["assertions"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}: {name} {detail}")
    if not ok:
        raise AssertionError(f"assertion failed: {name} {detail}")


def save_json(name: str, obj) -> Path:
    p = OUT / name
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report["artifacts"][name] = str(p)
    return p


def login(client: httpx.Client, username: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": DEMO_PASSWORD})
    r.raise_for_status()
    tok = r.json()["access_token"]
    record("login", user=username, role=r.json()["role"], token_len=len(tok))
    return tok


def auth(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}"}


def wait_run(client: httpx.Client, tok: str, run_id: str, timeout: float = 90) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/runs/{run_id}", headers=auth(tok))
        r.raise_for_status()
        last = r.json()
        if last["state"] in ("succeeded", "failed"):
            return last
        time.sleep(0.5)
    raise TimeoutError(f"run {run_id} did not finish; last={last and last['state']}")


def main() -> None:
    # ---- Independent fingerprint of the canonical clue batch -----------------
    canonical_rows = sample_rows()
    _rows, canonical_sha = prepare(DatasetInput(name=SAMPLE_NAME, rows=canonical_rows))
    record("canonical_fingerprint", rows=len(canonical_rows), dataset_sha256=canonical_sha)
    save_json("canonical_rows.json", canonical_rows)

    with httpx.Client(base_url=BASE, timeout=30) as client:
        analyst = login(client, "analyst")
        reviewer = login(client, "reviewer")
        reader = login(client, "reader")

        # Unauthenticated access is rejected.
        r = client.get("/api/runs")
        check("unauthenticated_runs_401", r.status_code == 401, str(r.status_code))

        # ---- Locate the seeded sample batch ---------------------------------
        r = client.get("/api/rack-size-counts?limit=100", headers=auth(analyst))
        r.raise_for_status()
        batches = r.json()
        seeded = next(b for b in batches if b["name"] == SAMPLE_NAME)
        ds_id = seeded["id"]
        check("seeded_batch_present", seeded["row_count"] == 180, json.dumps(seeded, ensure_ascii=False))
        check("seeded_checksum_matches_canonical", seeded["checksum"] == canonical_sha,
              f"api={seeded['checksum']} canonical={canonical_sha}")
        record("seeded_dataset", dataset_id=ds_id, **{k: seeded[k] for k in ("name", "checksum", "row_count")})

        # ---- Submit canonical 2D run with idempotency key -------------------
        key2 = "w39-ca-2d-signed-v1"
        r = client.post("/api/runs", headers={**auth(analyst), "Idempotency-Key": key2},
                        json={"dataset_id": ds_id, "parameters": {"dimensions": 2}})
        check("submit_2d_status_202", r.status_code == 202, f"{r.status_code} {r.text[:200]}")
        run2 = r.json()
        run2_id = run2["id"]
        record("submit_run_2d", run_id=run2_id, state=run2["state"], key=key2)

        # Replay same key: must return the SAME run (clues unchanged -> reuse).
        r2 = client.post("/api/runs", headers={**auth(analyst), "Idempotency-Key": key2},
                         json={"dataset_id": ds_id, "parameters": {"dimensions": 2}})
        check("idempotent_replay_same_run", r2.status_code == 202 and r2.json()["id"] == run2_id,
              f"first={run2_id} replay={r2.json().get('id')}")

        run2_detail = wait_run(client, analyst, run2_id)
        check("run2_succeeded", run2_detail["state"] == "succeeded",
              f"state={run2_detail['state']} failure={run2_detail.get('failure')}")
        save_json("run_w39_2d.json", run2_detail)
        rep2 = run2_detail["report"]
        metric2 = rep2["metrics"]["retained_inertia_share"]
        eligible2 = rep2["handoff"]["eligible"]
        review_ids = rep2["handoff"]["review_ids"]
        record("ca_2d_result", retained_inertia_share=metric2, total_inertia=rep2["metrics"]["total_inertia"],
               inertia_by_axis=rep2["diagnostics"]["inertia_by_axis"],
               gate=rep2["handoff"], review_item_count=len(review_ids))
        check("gate_threshold_0.82_met", metric2 >= 0.82 and eligible2 is True, f"share={metric2}")
        check("artifact_has_24_site_rack_records", len(rep2["artifact"]["records"]) == 24,
              f"n={len(rep2['artifact']['records'])}")
        check("report_binds_input_sha", rep2["dataset_sha256"] == canonical_sha, rep2["dataset_sha256"])

        # ---- 1D comparison: compression below the acceptance gate -------------
        key1 = "w39-ca-1d-compare"
        r = client.post("/api/runs", headers={**auth(analyst), "Idempotency-Key": key1},
                        json={"dataset_id": ds_id, "parameters": {"dimensions": 1}})
        run1_id = r.json()["id"]
        run1_detail = wait_run(client, analyst, run1_id)
        save_json("run_w39_1d.json", run1_detail)
        m1 = run1_detail["report"]["metrics"]["retained_inertia_share"]
        record("ca_1d_result", retained_inertia_share=m1,
               eligible=run1_detail["report"]["handoff"]["eligible"])
        check("1d_below_gate", m1 < 0.82 and run1_detail["report"]["handoff"]["eligible"] is False,
              f"share={m1}")

        # ---- Reader role cannot submit runs ----------------------------------
        r = client.post("/api/runs", headers=auth(reader),
                        json={"dataset_id": ds_id, "parameters": {"dimensions": 2}})
        check("reader_forbidden_submit_403", r.status_code == 403, str(r.status_code))

        # ---- Uncomputable pairing batch -> run failed -> 待查 ----------------
        pending_rows = []
        sizes = ("folding", "compact", "standard", "longtail", "wide_cargo")
        for i in range(40):
            pending_rows.append({
                "id": f"pend-{i + 1:03d}", "site": f"probe_site_{i % 4}",
                "rack_type": "mystery_rack_outside_catalog", "bike_size": sizes[i % 5],
                "survey": "weekday", "visits": 12 + (i % 7), "available_width_cm": 120,
            })
        r = client.post("/api/rack-size-counts", headers=auth(analyst),
                        json={"name": "clue-pending-uncomputable-w39.json", "rows": pending_rows})
        check("pending_batch_ingested_201", r.status_code == 201, f"{r.status_code} {r.text[:200]}")
        pend_ds = r.json()
        save_json("batch_pending.json", pend_ds)
        r = client.post("/api/runs", headers={**auth(analyst), "Idempotency-Key": "pend-catalog-v1"},
                        json={"dataset_id": pend_ds["id"], "parameters": {"dimensions": 2}})
        pend_run = wait_run(client, analyst, r.json()["id"])
        save_json("run_pending_failed.json", pend_run)
        record("uncomputable_run", state=pend_run["state"], failure=pend_run.get("failure"))
        check("uncomputable_run_failed_pending", pend_run["state"] == "failed"
              and "outside the survey catalog" in (pend_run.get("failure") or ""),
              pend_run.get("failure") or "")

        # ---- Clue-revised batch: coherent width correction -> new SHA -> recompute
        revised_rows = [dict(row) for row in canonical_rows]
        for row in revised_rows:
            if row["site"] == "library_lane":
                row["available_width_cm"] = 100  # was 95, measured clearance corrected
        _rev_rows, revised_sha = prepare(DatasetInput(name="haixing-bike-rack-pilot-w39-clue-revised.json",
                                                      rows=revised_rows))
        r = client.post("/api/rack-size-counts", headers=auth(analyst),
                        json={"name": "haixing-bike-rack-pilot-w39-clue-revised.json", "rows": revised_rows})
        check("revised_batch_ingested", r.status_code == 201, f"{r.status_code} {r.text[:200]}")
        rev_ds = r.json()
        check("revised_checksum_differs", rev_ds["checksum"] != canonical_sha and rev_ds["checksum"] == revised_sha,
              f"canonical={canonical_sha[:16]} revised={rev_ds['checksum'][:16]}")
        r = client.post("/api/runs", headers={**auth(analyst), "Idempotency-Key": "w39-clue-revised-2d-v1"},
                        json={"dataset_id": rev_ds["id"], "parameters": {"dimensions": 2}})
        rev_run = wait_run(client, analyst, r.json()["id"])
        save_json("run_w39_revised.json", rev_run)
        record("revised_recompute", state=rev_run["state"],
               dataset_sha256=rev_run["report"]["dataset_sha256"],
               metric=rev_run["report"]["metrics"]["retained_inertia_share"])
        check("revised_run_succeeded_new_sha", rev_run["state"] == "succeeded"
              and rev_run["report"]["dataset_sha256"] == revised_sha, "")
        check("width_change_does_not_alter_ca_inertia",
              rev_run["report"]["metrics"]["retained_inertia_share"] == metric2,
              f"orig={metric2} revised={rev_run['report']['metrics']['retained_inertia_share']}")

        # ---- Validation paths ------------------------------------------------
        r = client.post("/api/rack-size-counts", headers=auth(analyst),
                        json={"name": "bad-dup-ids.json",
                              "rows": [{"id": "x", "site": "s", "rack_type": "compact_post",
                                        "bike_size": "folding", "survey": "weekday",
                                        "visits": 1, "available_width_cm": 80},
                                       {"id": "x", "site": "s", "rack_type": "compact_post",
                                        "bike_size": "compact", "survey": "weekday",
                                        "visits": 1, "available_width_cm": 80}]})
        check("duplicate_ids_rejected_422", r.status_code == 422, str(r.status_code))
        r = client.post("/api/rack-size-counts", headers=auth(analyst),
                        json={"name": "too-few.json",
                              "rows": [{"id": f"q{i}", "site": "s", "rack_type": "compact_post",
                                        "bike_size": "folding", "survey": "weekday",
                                        "visits": 1, "available_width_cm": 80} for i in range(10)]})
        check("min_rows_rejected_422", r.status_code == 422, str(r.status_code))

        # ---- Reviewer sign-off on the canonical 2D run -----------------------
        note = ("二维对应分析保留惯量0.9896≥0.82验收门槛；四类架型×五类尺寸的关联符号稳定一致；"
                "24条点位候选中宽度不足/观察不足/匹配非正的记录已列入handoff.review_ids待查，"
                "配对不唯一处按公平轮换规则保留；准予签发并发布点位卡。")
        r = client.put(f"/api/runs/{run2_id}/review", headers=auth(reviewer),
                       json={"verdict": "approve", "note": note})
        check("review_approve_200", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        review = r.json()
        save_json("review_approval.json", review)
        record("review_signed", run_id=run2_id, reviewer=review["reviewer"], verdict=review["verdict"],
               created_at=review["created_at"], note=note)

        # Exact duplicate submission is idempotent; conflicting final review is 409.
        r = client.put(f"/api/runs/{run2_id}/review", headers=auth(reviewer),
                       json={"verdict": "approve", "note": note})
        check("review_repeat_idempotent", r.status_code == 200 and r.json()["created_at"] == review["created_at"],
              str(r.status_code))
        r = client.put(f"/api/runs/{run2_id}/review", headers=auth(reviewer),
                       json={"verdict": "reject", "note": "different note attempting to overturn final verdict"})
        check("review_finalized_conflict_409", r.status_code == 409, f"{r.status_code} {r.json().get('error', {}).get('code')}")

        # Analyst role cannot review.
        r = client.put(f"/api/runs/{run2_id}/review", headers=auth(analyst),
                       json={"verdict": "approve", "note": "analyst trying to self-approve the run now"})
        check("analyst_review_forbidden_403", r.status_code == 403, str(r.status_code))

        # ---- Read back the signed release together with its clue fingerprint --
        r = client.get(f"/api/runs/{run2_id}/release", headers=auth(reader))
        check("release_reader_200", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        release = r.json()
        save_json("signed_release_readback.json", release)
        check("release_binds_signed_review", release["review"]["verdict"] == "approve"
              and release["review"]["run_id"] == run2_id, "")
        check("release_binds_clue_sha", release["dataset_sha256"] == canonical_sha, release["dataset_sha256"])
        check("release_handoff_gate", release["handoff"]["eligible"] is True
              and release["handoff"]["observed"] == metric2, "")
        record("release_readback", release_id=release["release_id"], dataset_sha256=release["dataset_sha256"],
               artifact_columns=release["artifact"]["columns"], records=len(release["artifact"]["records"]))

        # CSV delivery.
        r = client.get(f"/api/runs/{run2_id}/release.csv", headers=auth(analyst))
        check("release_csv_200", r.status_code == 200 and r.text.startswith("id,site,rack_type"),
              f"{r.status_code} first={r.text[:60]!r}")
        (OUT / "haixing-w39-release.csv").write_bytes(r.content)
        report["artifacts"]["haixing-w39-release.csv"] = str(OUT / "haixing-w39-release.csv")

        # ---- Placement plans under capacity constraints ----------------------
        for cap in (6, 5, 0):
            r = client.get(f"/api/runs/{run2_id}/release/rack-pilot-placements?capacity={cap}",
                           headers=auth(analyst))
            check(f"placements_capacity_{cap}_200", r.status_code == 200, f"{r.status_code} {r.text[:150]}")
            plan = r.json()
            save_json(f"placements_capacity_{cap}.json", plan)
            record(f"placement_plan_cap_{cap}", items=len(plan["items"]),
                   rack_type_slots=plan["rack_type_slots"], unused=plan["unused_slots"],
                   deferred=plan["deferred_sites"], no_supported=plan["no_supported_rack_sites"])
            if cap == 0:
                check("capacity_zero_empty_items", plan["items"] == [] and plan["unused_slots"] == 0, "")
            if cap == 6:
                check("capacity_six_covers_six_sites", len({i["site"] for i in plan["items"]}) == 6
                      and len(plan["items"]) == 6, f"items={len(plan['items'])}")

        # Release of an unreviewed run is blocked.
        r = client.get(f"/api/runs/{run1_id}/release", headers=auth(analyst))
        check("unreviewed_release_blocked_409", r.status_code == 409, str(r.status_code))

    report["ok"] = all(a["ok"] for a in report["assertions"])
    save_json("api_workflow_report.json", report)
    print("\n=== API WORKFLOW", "ALL CHECKS PASSED" if report["ok"] else "CHECKS FAILED", "===")
    print(f"assertions: {sum(a['ok'] for a in report['assertions'])}/{len(report['assertions'])} passed")
    if not report["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
