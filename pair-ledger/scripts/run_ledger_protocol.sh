#!/usr/bin/env bash
# Run the full pairing-ledger protocol sequence and capture a log.
# Sequence:
#   1. build data-derived clue sets (raw two-team / reconciled / coverage drill)
#   2. run the raw two-team case  -> conflict hold + dispute register
#   3. crash the reconciled run after the CA stage (simulated interruption)
#   4. resume the reconciled run with unchanged clues -> reuse checkpoint -> sign
#   5. run the coverage-gap drill -> both submissions disputed, signing suspended
#   6. build a changed clue snapshot -> hash mismatch -> recompute -> re-sign
#   7. read back every signed conclusion with its clue snapshot and verify hash
set -uo pipefail

PY=/opt/solo2611/python/bin/python
ENG=/workspace/pair-ledger/pairmatch/engine.py
LEDGER=/workspace/pair-ledger
LOG="$LEDGER/artifacts/ledger/protocol_run.log"
mkdir -p "$LEDGER/artifacts/ledger"

{
  echo "############################################################"
  echo "# Pairing ledger protocol run @ $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "############################################################"

  echo; echo "===== 1) build clue sets ====="
  "$PY" -I "$ENG" build

  echo; echo "===== 2) raw two-team concurrent confirmations (expect conflict hold) ====="
  "$PY" -I "$ENG" run --clue-set "$LEDGER/state/clues/w39-teams-raw.json"
  echo "raw run rc=$?"

  echo; echo "===== 3) reconciled run, simulated interruption after ca_analysis ====="
  "$PY" -I "$ENG" run --clue-set "$LEDGER/state/clues/w39-reconciled.json" --crash-after ca_analysis
  echo "crash run rc=$? (42 = expected injected interruption)"

  echo; echo "===== 4) resume reconciled with unchanged clues (continue from checkpoint) ====="
  "$PY" -I "$ENG" run --clue-set "$LEDGER/state/clues/w39-reconciled.json"
  echo "resume run rc=$?"

  echo; echo "===== 5) coverage-gap drill (expect suspended dispute) ====="
  "$PY" -I "$ENG" run --clue-set "$LEDGER/state/clues/drill-coverage-gap.json"
  echo "drill run rc=$?"

  echo; echo "===== 6) changed clue snapshot (new case) -> new fingerprint -> recompute ====="
  "$PY" -I "$ENG" build-changed-clue
  "$PY" -I "$ENG" run --clue-set "$LEDGER/state/clues/w39-reconciled-changed.json"
  echo "changed-clue run rc=$?"

  echo; echo "===== 6b) same-case clue mutation -> checkpoint invalidation -> recompute+resign ====="
  "$PY" -I "$ENG" demo-resume-change
  echo "resume-change demo rc=$?"

  echo; echo "===== 7) readback + hash re-verification ====="
  "$PY" -I "$ENG" readback
  echo "readback rc=$?"

  echo; echo "===== protocol sequence finished @ $(date -u +%Y-%m-%dT%H:%M:%SZ) ====="
} 2>&1 | tee "$LOG"
