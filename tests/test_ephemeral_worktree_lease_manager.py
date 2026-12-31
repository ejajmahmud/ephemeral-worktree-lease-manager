import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from ephemeral_worktree_lease_manager import (
    LeaseConflictError,
    WorktreeLeaseError,
    WorktreeLeaseManager,
    evaluate_worktree_leases,
)
from ephemeral_worktree_lease_manager.cli import main


class TestEphemeralWorktreeLeaseManager(unittest.TestCase):
    def test_disjoint_parallel_leases_succeed(self):
        mgr = WorktreeLeaseManager(now_ts=100.0)
        l1 = mgr.acquire_lease("a1", "/tmp/wt1", "feat/a", ["src/auth/**"], base_commit="c1")
        l2 = mgr.acquire_lease("a2", "/tmp/wt2", "feat/b", ["docs/*.md"], base_commit="c1")
        self.assertEqual(l1.status, "active")
        self.assertEqual(l2.status, "active")
        plan = mgr.evaluate_integration_plan()
        self.assertTrue(plan.safe_to_parallelize)
        self.assertEqual(len(plan.conflict_pairs), 0)

    def test_overlapping_write_claims_raise_lease_conflict_error(self):
        mgr = WorktreeLeaseManager(now_ts=100.0)
        mgr.acquire_lease("a1", "/tmp/wt1", "feat/a", ["src/auth/**"])
        with self.assertRaises(LeaseConflictError):
            mgr.acquire_lease("a2", "/tmp/wt2", "feat/b", ["src/auth/jwt.py"])

    def test_stale_lease_reaped_after_ttl_allows_new_agent(self):
        mgr = WorktreeLeaseManager(now_ts=100.0, default_ttl_seconds=60.0)
        stale = mgr.acquire_lease("crashed", "/tmp/wt1", "feat/old", ["src/api/**"])
        mgr.advance_clock(200.0)
        fresh = mgr.acquire_lease("recovery", "/tmp/wt2", "feat/new", ["src/api/routes.py"])
        self.assertNotEqual(stale.lease_id, fresh.lease_id)

    def test_renew_and_release_lease_lifecycle(self):
        mgr = WorktreeLeaseManager(now_ts=500.0, default_ttl_seconds=100.0)
        lease = mgr.acquire_lease("a1", "/tmp/wt1", "feat/x", ["pkg/**"])
        mgr.advance_clock(580.0)
        renewed = mgr.renew_lease(lease.lease_id)
        self.assertEqual(renewed.heartbeat_at, 580.0)
        mgr.advance_clock(650.0)
        released = mgr.release_lease(lease.lease_id)
        self.assertEqual(released.status, "released")

    def test_conflict_risk_scoring_and_merge_order(self):
        rep = evaluate_worktree_leases({
            "now_ts": 1000.0,
            "leases": [
                {
                    "agent_id": "a1",
                    "worktree_path": "/tmp/w1",
                    "branch": "feat/clean",
                    "claimed_paths": ["docs/readme.md"],
                    "base_commit": "abc",
                    "commits_behind": 0,
                    "allow_overlap": True,
                },
                {
                    "agent_id": "a2",
                    "worktree_path": "/tmp/w2",
                    "branch": "feat/shared-1",
                    "claimed_paths": ["src/core.py", "src/utils.py"],
                    "base_commit": "abc",
                    "commits_behind": 5,
                    "allow_overlap": True,
                },
                {
                    "agent_id": "a3",
                    "worktree_path": "/tmp/w3",
                    "branch": "feat/shared-2",
                    "claimed_paths": ["src/core.py", "src/utils.py"],
                    "base_commit": "def",
                    "commits_behind": 4,
                    "allow_overlap": True,
                },
            ],
        })
        self.assertFalse(rep.safe_to_parallelize)
        self.assertEqual(rep.recommended_merge_order[0], "feat/clean")

    def test_invalid_inputs_and_cli_demo_and_input_file(self):
        with self.assertRaises(WorktreeLeaseError):
            evaluate_worktree_leases({"leases": "bad"})

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo", "--json"])
        self.assertEqual(rc, 0)
        demo = json.loads(buf.getvalue())
        self.assertEqual(demo["report"]["reaped_lease_ids"], ["wt-stale"])
        self.assertTrue(demo["report"]["safe_to_parallelize"])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "leases.json"
            p.write_text(
                json.dumps({
                    "now_ts": 100.0,
                    "leases": [{
                        "agent_id": "a1",
                        "worktree_path": "/tmp/w1",
                        "branch": "feat/one",
                        "claimed_paths": ["src/a.py"],
                    }],
                }),
                encoding="utf-8",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rc2 = main(["--input", str(p), "--json"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out.getvalue())["safe_to_parallelize"])


if __name__ == "__main__":
    unittest.main()
