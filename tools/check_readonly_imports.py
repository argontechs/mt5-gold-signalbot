#!/usr/bin/env python3
"""Transitive-import proof for the READ-ONLY signal surface.

Importing `bot.signalbot` must NOT drag in any order code (`bot.executor`) or the heavy,
MT5/pandas-facing modules. If it did, money-touching code or broker I/O would sit exactly one
import away from the read-only process — the merge gate's grep only sees the file itself, not
what it transitively pulls in. This asserts the import graph stays clean. Exit non-zero on any
violation so it can run as a pre-merge / CI check.
"""
import os
import sys

# Make the repo root importable when run as a plain script from anywhere.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FORBIDDEN = ("bot.executor", "MetaTrader5", "pandas")


def main():
    import bot.signalbot  # noqa: F401 — the import under test
    leaked = [m for m in FORBIDDEN if m in sys.modules]
    if leaked:
        print("READONLY IMPORT PROOF FAILED — `import bot.signalbot` pulled in:",
              ", ".join(leaked), file=sys.stderr)
        return 1
    print("readonly import proof OK — none of", FORBIDDEN, "imported by bot.signalbot")
    return 0


if __name__ == "__main__":
    sys.exit(main())
