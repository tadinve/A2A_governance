"""Pause or resume purchase-order writes (GOV-15). Reads are never paused.

    uv run python scripts/kill_switch.py status
    uv run python scripts/kill_switch.py pause --by "Sensei" --reason "duplicate orders under investigation"
    uv run python scripts/kill_switch.py resume --by "Sensei"

Local services share runtime/, so this pauses the local demo immediately. For
the deployed UI use its operator endpoint (sign in as an agentops.operator) or
redeploy with WRITES_PAUSED=true; see docs/RELEASE.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from governance_demo import killswitch  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["status", "pause", "resume"])
    parser.add_argument("--by", default="")
    parser.add_argument("--reason", default="")
    args = parser.parse_args()
    if args.action != "status" and not args.by:
        parser.error("--by is required: every pause and resume names the operator")
    if args.action == "pause":
        state = killswitch.pause(args.by, args.reason)
    elif args.action == "resume":
        state = killswitch.resume(args.by)
    else:
        state = killswitch.status()
    print(json.dumps(state, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
