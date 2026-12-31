"""CLI entrypoint for ephemeral-worktree-lease-manager."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core import WorktreeLeaseError, evaluate_worktree_leases


def _demo_payload() -> Dict[str, Any]:
    return {
        "now_ts": 2000.0,
        "default_ttl_seconds": 600.0,
        "leases": [
            {
                "lease_id": "wt-stale",
                "agent_id": "crashed-agent",
                "worktree_path": "/tmp/wt-crashed",
                "branch": "fix/old",
                "claimed_paths": ["src/auth/**"],
                "heartbeat_at": 1000.0,
                "ttl_seconds": 300.0,
            },
            {
                "agent_id": "agent-auth",
                "worktree_path": "/tmp/wt-auth",
                "branch": "feat/auth-hardening",
                "claimed_paths": ["src/auth/**"],
                "base_commit": "abc123",
                "heartbeat_at": 1950.0,
                "commits_behind": 0,
            },
            {
                "agent_id": "agent-ui",
                "worktree_path": "/tmp/wt-ui",
                "branch": "feat/ui-panel",
                "claimed_paths": ["src/ui/**"],
                "base_commit": "abc123",
                "heartbeat_at": 1980.0,
                "commits_behind": 1,
            },
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ephemeral-worktree-lease-manager",
        description="Coordinate isolated git worktree leases, reap stale locks, and plan low-conflict merges.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in stale-reap & parallel lease demo")
    parser.add_argument("--input", type=str, help="Path to JSON worktree leases snapshot")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    payload: Dict[str, Any]
    if args.demo:
        payload = _demo_payload()
    else:
        if not args.input:
            parser.error("Provide --input <path> or --demo")
        try:
            payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 2

    try:
        report = evaluate_worktree_leases(payload)
    except WorktreeLeaseError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    if args.json:
        out = report.to_dict()
        if args.demo:
            out = {"demo": True, "report": out}
        print(json.dumps(out, indent=2))
    else:
        print(
            f"active={len(report.active_leases)} reaped={list(report.reaped_lease_ids)} "
            f"safe={report.safe_to_parallelize} order={list(report.recommended_merge_order)}"
        )
    return 0 if report.safe_to_parallelize else 1


if __name__ == "__main__":
    raise SystemExit(main())
