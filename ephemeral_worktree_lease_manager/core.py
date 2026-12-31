"""Core git worktree lease registry, path-overlap guard, and merge-conflict risk scorer."""
import fnmatch
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


class WorktreeLeaseError(ValueError):
    """Raised when worktree lease request or state payload is invalid."""


class LeaseConflictError(WorktreeLeaseError):
    """Raised when an exclusive write lease overlaps an active lease."""


@dataclass
class WorktreeLease:
    """Isolated git worktree lease held by a parallel coding agent."""

    lease_id: str
    agent_id: str
    worktree_path: str
    branch: str
    claimed_paths: Tuple[str, ...]
    base_commit: str
    acquired_at: float
    heartbeat_at: float
    ttl_seconds: float
    commits_behind: int = 0
    modified_files: Tuple[str, ...] = ()
    status: str = "active"

    def is_expired(self, now_ts: float) -> bool:
        return (now_ts - self.heartbeat_at) > self.ttl_seconds

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "agent_id": self.agent_id,
            "worktree_path": self.worktree_path,
            "branch": self.branch,
            "claimed_paths": list(self.claimed_paths),
            "base_commit": self.base_commit,
            "acquired_at": self.acquired_at,
            "heartbeat_at": self.heartbeat_at,
            "ttl_seconds": self.ttl_seconds,
            "commits_behind": self.commits_behind,
            "modified_files": list(self.modified_files),
            "status": self.status,
        }


@dataclass(frozen=True)
class ConflictRiskPair:
    """Pairwise merge-conflict risk assessment between two agent worktrees."""

    branch_a: str
    branch_b: str
    overlapping_paths: Tuple[str, ...]
    risk_score: float
    risk_level: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "branch_a": self.branch_a,
            "branch_b": self.branch_b,
            "overlapping_paths": list(self.overlapping_paths),
            "risk_score": self.risk_score,
            "risk_level": self.risk_level,
        }


@dataclass(frozen=True)
class IntegrationPlanReport:
    """Worktree pool state, stale-lock reap summary, and ordered merge plan."""

    active_leases: Tuple[WorktreeLease, ...]
    reaped_lease_ids: Tuple[str, ...]
    conflict_pairs: Tuple[ConflictRiskPair, ...]
    recommended_merge_order: Tuple[str, ...]
    safe_to_parallelize: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active_lease_count": len(self.active_leases),
            "active_leases": [l.to_dict() for l in self.active_leases],
            "reaped_lease_ids": list(self.reaped_lease_ids),
            "conflict_pairs": [c.to_dict() for c in self.conflict_pairs],
            "recommended_merge_order": list(self.recommended_merge_order),
            "safe_to_parallelize": self.safe_to_parallelize,
        }


def _normalize_pattern(pat: str) -> str:
    return pat.strip().lstrip("./").rstrip("/")


def paths_overlap(pattern_a: str, pattern_b: str) -> bool:
    """Determine whether two file/glob/directory patterns can collide on writes."""
    a = _normalize_pattern(pattern_a)
    b = _normalize_pattern(pattern_b)
    if not a or not b:
        return False
    if a == b:
        return True
    if fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    a_prefix = a[:-3] if a.endswith("/**") else (a.split("*", 1)[0].rstrip("/") if "*" in a else a)
    b_prefix = b[:-3] if b.endswith("/**") else (b.split("*", 1)[0].rstrip("/") if "*" in b else b)
    if a.endswith("/**") and (b == a_prefix or b.startswith(a_prefix + "/")):
        return True
    if b.endswith("/**") and (a == b_prefix or a.startswith(b_prefix + "/")):
        return True
    if "*" not in a and "*" not in b:
        if b.startswith(a + "/") or a.startswith(b + "/"):
            return True
    return False


class WorktreeLeaseManager:
    """In-memory deterministic lease coordinator for isolated git worktrees."""

    def __init__(self, now_ts: float = 0.0, default_ttl_seconds: float = 600.0) -> None:
        if default_ttl_seconds <= 0:
            raise WorktreeLeaseError("default_ttl_seconds must be > 0")
        self.now_ts = float(now_ts)
        self.default_ttl_seconds = float(default_ttl_seconds)
        self._leases: Dict[str, WorktreeLease] = {}
        self._counter = 0

    def advance_clock(self, new_ts: float) -> None:
        if new_ts < self.now_ts:
            raise WorktreeLeaseError("Clock cannot move backwards")
        self.now_ts = float(new_ts)

    def reap_stale_leases(self) -> List[str]:
        """Expire and remove leases whose heartbeat exceeded TTL."""
        reaped: List[str] = []
        for lid in list(self._leases):
            lease = self._leases[lid]
            if lease.status == "active" and lease.is_expired(self.now_ts):
                lease.status = "expired"
                reaped.append(lid)
                del self._leases[lid]
        return sorted(reaped)

    def acquire_lease(
        self,
        agent_id: str,
        worktree_path: str,
        branch: str,
        claimed_paths: Sequence[str],
        base_commit: str = "HEAD",
        ttl_seconds: Optional[float] = None,
        commits_behind: int = 0,
        modified_files: Sequence[str] = (),
        allow_overlap: bool = False,
    ) -> WorktreeLease:
        """Acquire a worktree lease after checking stale locks and write overlaps."""
        if not agent_id or not worktree_path or not branch:
            raise WorktreeLeaseError("agent_id, worktree_path, and branch are required")
        paths = tuple(p.strip() for p in claimed_paths if str(p).strip())
        if not paths:
            raise WorktreeLeaseError("claimed_paths must be non-empty")
        ttl = float(ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds)
        if ttl <= 0:
            raise WorktreeLeaseError("ttl_seconds must be > 0")

        self.reap_stale_leases()

        for existing in self._leases.values():
            if existing.branch == branch or existing.worktree_path == worktree_path:
                raise LeaseConflictError(
                    f"Branch '{branch}' or worktree '{worktree_path}' already leased by '{existing.agent_id}'"
                )
            if not allow_overlap:
                collisions = [
                    (pa, pb)
                    for pa in paths
                    for pb in existing.claimed_paths
                    if paths_overlap(pa, pb)
                ]
                if collisions:
                    raise LeaseConflictError(
                        f"Claimed paths {paths} overlap active lease '{existing.lease_id}' ({existing.agent_id}): {collisions}"
                    )

        self._counter += 1
        lease_id = f"wt-{self._counter:04d}"
        lease = WorktreeLease(
            lease_id=lease_id,
            agent_id=agent_id,
            worktree_path=worktree_path,
            branch=branch,
            claimed_paths=paths,
            base_commit=base_commit,
            acquired_at=self.now_ts,
            heartbeat_at=self.now_ts,
            ttl_seconds=ttl,
            commits_behind=max(0, int(commits_behind)),
            modified_files=tuple(modified_files) if modified_files else paths,
            status="active",
        )
        self._leases[lease_id] = lease
        return lease

    def renew_lease(self, lease_id: str) -> WorktreeLease:
        """Refresh heartbeat timestamp on an active lease."""
        if lease_id not in self._leases:
            raise WorktreeLeaseError(f"Unknown or expired lease_id '{lease_id}'")
        lease = self._leases[lease_id]
        if lease.is_expired(self.now_ts):
            del self._leases[lease_id]
            raise WorktreeLeaseError(f"Lease '{lease_id}' already expired")
        lease.heartbeat_at = self.now_ts
        return lease

    def release_lease(self, lease_id: str) -> WorktreeLease:
        """Release a worktree lease cleanly after agent completion."""
        if lease_id not in self._leases:
            raise WorktreeLeaseError(f"Unknown lease_id '{lease_id}'")
        lease = self._leases.pop(lease_id)
        lease.status = "released"
        return lease

    def evaluate_integration_plan(self) -> IntegrationPlanReport:
        """Compute pairwise merge-conflict risk and optimal integration order."""
        reaped = self.reap_stale_leases()
        active = sorted(self._leases.values(), key=lambda l: l.lease_id)
        conflicts: List[ConflictRiskPair] = []
        branch_risk: Dict[str, float] = {l.branch: l.commits_behind * 0.05 for l in active}

        for i in range(len(active)):
            for j in range(i + 1, len(active)):
                la, lb = active[i], active[j]
                set_a = la.modified_files or la.claimed_paths
                set_b = lb.modified_files or lb.claimed_paths
                overlaps = sorted({pa for pa in set_a for pb in set_b if paths_overlap(pa, pb)})
                divergence = (la.commits_behind + lb.commits_behind) * 0.03
                base_diff_penalty = 0.15 if la.base_commit != lb.base_commit else 0.0
                if overlaps or base_diff_penalty > 0:
                    raw_score = min(1.0, len(overlaps) * 0.35 + divergence + base_diff_penalty)
                else:
                    raw_score = min(0.25, divergence)
                score = round(raw_score, 4)
                if score >= 0.7:
                    level = "high"
                elif score >= 0.35:
                    level = "medium"
                else:
                    level = "low"
                if overlaps or score >= 0.35:
                    conflicts.append(
                        ConflictRiskPair(
                            branch_a=la.branch,
                            branch_b=lb.branch,
                            overlapping_paths=tuple(overlaps),
                            risk_score=score,
                            risk_level=level,
                        )
                    )
                branch_risk[la.branch] += score
                branch_risk[lb.branch] += score

        merge_order = tuple(sorted(branch_risk, key=lambda b: (branch_risk[b], b)))
        safe_parallel = not any(c.risk_level == "high" for c in conflicts)

        return IntegrationPlanReport(
            active_leases=tuple(active),
            reaped_lease_ids=tuple(reaped),
            conflict_pairs=tuple(conflicts),
            recommended_merge_order=merge_order,
            safe_to_parallelize=safe_parallel,
        )


def evaluate_worktree_leases(payload: Dict[str, Any]) -> IntegrationPlanReport:
    """Evaluate a declarative snapshot of parallel agent worktree leases."""
    if not isinstance(payload, dict):
        raise WorktreeLeaseError("payload must be a JSON object")
    now_ts = float(payload.get("now_ts", 0.0))
    default_ttl = float(payload.get("default_ttl_seconds", 600.0))
    raw_leases = payload.get("leases", [])
    if not isinstance(raw_leases, list):
        raise WorktreeLeaseError("leases must be a list")

    mgr = WorktreeLeaseManager(now_ts=now_ts, default_ttl_seconds=default_ttl)
    reaped_ids: List[str] = []

    for idx, item in enumerate(raw_leases):
        if not isinstance(item, dict):
            raise WorktreeLeaseError(f"leases[{idx}] must be an object")
        hb = float(item.get("heartbeat_at", item.get("acquired_at", now_ts)))
        ttl = float(item.get("ttl_seconds", default_ttl))
        if (now_ts - hb) > ttl:
            reaped_ids.append(str(item.get("lease_id", f"stale-{idx + 1}")))
            continue
        mgr.acquire_lease(
            agent_id=str(item.get("agent_id", "")),
            worktree_path=str(item.get("worktree_path", "")),
            branch=str(item.get("branch", "")),
            claimed_paths=item.get("claimed_paths", []),
            base_commit=str(item.get("base_commit", "HEAD")),
            ttl_seconds=ttl,
            commits_behind=int(item.get("commits_behind", 0)),
            modified_files=item.get("modified_files", ()),
            allow_overlap=bool(item.get("allow_overlap", False)),
        )

    plan = mgr.evaluate_integration_plan()
    return IntegrationPlanReport(
        active_leases=plan.active_leases,
        reaped_lease_ids=tuple(sorted(set(reaped_ids) | set(plan.reaped_lease_ids))),
        conflict_pairs=plan.conflict_pairs,
        recommended_merge_order=plan.recommended_merge_order,
        safe_to_parallelize=plan.safe_to_parallelize,
    )
