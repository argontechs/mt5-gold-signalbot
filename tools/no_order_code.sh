#!/usr/bin/env bash
# no_order_code.sh — phase-scoped merge gate for the READ-ONLY signal surface.
#
# The read-only files must contain NO order-placement / login call-sites. This greps them for
# forbidden patterns and FAILS (non-zero exit) if any is found. grep return codes are handled
# explicitly: rc 0 = a match was found = FAIL, rc 1 = no match = clean/OK, rc > 1 = grep error
# = FAIL (a broken gate must never read as "clean").
#
# Usage:
#   tools/no_order_code.sh [file ...]   # scan given files, or the default read-only surface
#   tools/no_order_code.sh --selftest   # prove the gate has teeth (plants order_send( and checks it trips)
set -u

FORBIDDEN='order_send|order_check|mt5\.login|\.login\(|TRADE_ACTION'
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# scan FILE... -> 0 if clean, 1 if a forbidden pattern is found OR grep errored.
# Never call with zero args (empty-array expansion is unsafe under `set -u` on bash 3.2).
scan() {
    local existing=()
    local f
    for f in "$@"; do
        [ -f "$f" ] && existing+=("$f")
    done
    if [ ${#existing[@]} -eq 0 ]; then
        echo "no_order_code: (nothing to scan — none of the given files exist)" >&2
        return 0
    fi
    local out rc
    out="$(grep -E -n -H -- "$FORBIDDEN" "${existing[@]}")"
    rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "no_order_code: FORBIDDEN pattern in the read-only surface:" >&2
        echo "$out" >&2
        return 1
    elif [ "$rc" -eq 1 ]; then
        return 0
    else
        echo "no_order_code: grep errored (rc=$rc) — failing closed" >&2
        return 1
    fi
}

selftest() {
    local rc=0
    # 1) a planted order_send( MUST trip the gate
    local bad
    bad="$(mktemp -t no_order_code_bad.XXXXXX)"
    printf 'x = mt5.order_send(req)\n' > "$bad"
    if scan "$bad"; then
        echo "no_order_code --selftest FAILED: gate did NOT flag a planted order_send(" >&2
        rc=1
    else
        echo "no_order_code --selftest: gate correctly flagged planted order_send( (teeth OK)"
    fi
    rm -f "$bad"
    # 2) a clean file MUST pass
    local good
    good="$(mktemp -t no_order_code_good.XXXXXX)"
    printf 'price = entry - abs(sl_usd)  # pure, no order code\n' > "$good"
    if scan "$good"; then
        echo "no_order_code --selftest: gate correctly passed a clean file"
    else
        echo "no_order_code --selftest FAILED: gate wrongly flagged a clean file" >&2
        rc=1
    fi
    rm -f "$good"
    return $rc
}

if [ "${1:-}" = "--selftest" ]; then
    selftest
    exit $?
fi

if [ "$#" -gt 0 ]; then
    FILES=("$@")
else
    FILES=()
    for cand in \
        "$REPO_ROOT/bot/signalbot.py" \
        "$REPO_ROOT/bot/notify.py" \
        "$REPO_ROOT/bot/pricing.py" \
        "$REPO_ROOT/bot/mt5read.py" \
        "$REPO_ROOT/bot/snapshot.py" \
        "$REPO_ROOT/bot/pusher.py" \
        "$REPO_ROOT/bot/signal_core.py"; do
        [ -f "$cand" ] && FILES+=("$cand")
    done
fi

if [ ${#FILES[@]} -eq 0 ]; then
    echo "no_order_code: no read-only surface files found to scan" >&2
    exit 0
fi

if scan "${FILES[@]}"; then
    echo "no_order_code: OK — read-only surface is clean (${#FILES[@]} file(s) scanned)"
    exit 0
else
    exit 1
fi
