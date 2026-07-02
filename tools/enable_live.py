#!/usr/bin/env python3
"""Kill-flag control: python tools/enable_live.py [status|set <reason>|clear]
The kill switch is set automatically (equity floor) but ONLY cleared here — by a human."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bot import journal  # noqa: E402


def main(argv):
    con = journal.ensure_kb_tables(journal.connect())
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        flag = journal.get_state(con, "kill_flag", "0")
        print(f"kill_flag={flag}"
              + (f"  reason: {journal.get_state(con, 'kill_reason')}" if flag == "1" else ""))
    elif cmd == "set":
        journal.set_state(con, "kill_flag", "1")
        journal.set_state(con, "kill_reason", " ".join(argv[2:]) or "manual")
        print("kill_flag SET — live bot will not open new trades.")
    elif cmd == "clear":
        journal.set_state(con, "kill_flag", "0")
        print("kill_flag CLEARED — live bot may trade again. Be sure you reviewed the journal.")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
