#!/bin/bash
# One board session, every test in order (2026-11-21).
#
# Wiring: the probe Pico on its USB cable, the target Pico on its own USB
# data cable, the 3 debug wires on the target's DEBUG header, no VBUS jumper.
#
# Run from anywhere:   bash ~/picosim-t1/tools/board_session.sh
#
# Each step's result is logged; a failed step does not stop the later ones
# (except preflight: if the board is not reachable nothing else can run).
# The summary at the end lists every step.  Takes about 20-25 minutes.

cd "$(dirname "$0")/.." || exit 1
LOGDIR="$HOME/picosim-board-logs"
mkdir -p "$LOGDIR"
STAMP=$(date +%Y%m%d-%H%M%S)
LOG="$LOGDIR/session-$STAMP.log"
REPORTS="$LOGDIR/session-$STAMP"
mkdir -p "$REPORTS"
exec > >(tee -a "$LOG") 2>&1

RESULTS=()
step() {   # step "name" command...
    local name="$1"; shift
    echo
    echo "================================================================"
    echo "== $name"
    echo "== $(date +%H:%M:%S)   $*"
    echo "================================================================"
    "$@"
    local rc=$?
    if [ $rc -eq 0 ]; then RESULTS+=("PASS  $name")
    else RESULTS+=("FAIL  $name (exit $rc)"); fi
    return $rc
}

echo "picosim board session $STAMP (branch $(git branch --show-current), $(git rev-parse --short HEAD) + uncommitted Stage 4)"
echo "Log: $LOG"

# 1. Is the board reachable, is a stale OpenOCD running, is a flash restore pending?
if ! step "1. preflight" python3 -m picosim.discover preflight; then
    echo
    echo "Preflight found a problem (above). Fix it (quit picosim, replug the TARGET's USB) and run this again."
    exit 1
fi

# 2. Testing: every trace in hwtests/ against the chip, then the benchmarks
#    (regression check: Stage 4 must not change any of them)
step "2. Testing traces (hwtests/t*.s)" \
    python3 -m picosim.hwtest --report "$REPORTS/traces.md" hwtests/t*.s
step "3. Testing benchmarks (hwtests/b*.s)" \
    python3 -m picosim.hwtest --bench --report "$REPORTS/benches.md" hwtests/b*.s

# 3. The address sweep (review handoff, session zeta): every address of the 4 GB
step "4. Address sweep (memmap --stages sweep, about 5 min)" \
    python3 -m picosim.discover memmap --stages sweep
step "5. Address coverage test" \
    python3 -m unittest tests.test_address_coverage
step "6. Fuzz with address edges (10 rounds)" \
    python3 -m picosim.discover fuzz --rounds 10

# 4. Every recorded chip capture against picosim with Stage 4 in it
step "7. check: picosim against all chip captures" \
    python3 -m picosim.discover check --report "$REPORTS/report.md"

# 5. Stage 4 on the chip: tools/board_flash_examples.sh (needs BOOTSEL)
echo
read -r -p "Flash the two Stage 4 examples now? (needs BOOTSEL on the target) Enter = yes, s = skip: " ans
if [ "$ans" != "s" ]; then
    if bash tools/board_flash_examples.sh --inner; then RESULTS+=("PASS  8. Stage 4 examples on the chip")
    else RESULTS+=("FAIL  8. Stage 4 examples on the chip (see above)"); fi
else
    RESULTS+=("SKIP  8. flashing the Stage 4 examples")
fi

echo
echo "================================================================"
echo "SUMMARY ($(date +%H:%M:%S))"
for r in "${RESULTS[@]}"; do echo "  $r"; done
echo
echo "Full log: $LOG"
echo "Reports:  $REPORTS/"
echo "Send me the summary (or tell me the log's name) and I will go through it."
