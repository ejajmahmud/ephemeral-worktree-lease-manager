"""Ephemeral git worktree lease manager and conflict-risk planner for parallel agents."""
from .core import (
    ConflictRiskPair,
    IntegrationPlanReport,
    LeaseConflictError,
    WorktreeLease,
    WorktreeLeaseError,
    WorktreeLeaseManager,
    evaluate_worktree_leases,
)

__version__ = "0.1.0"
__all__ = [
    "ConflictRiskPair",
    "IntegrationPlanReport",
    "LeaseConflictError",
    "WorktreeLease",
    "WorktreeLeaseError",
    "WorktreeLeaseManager",
    "evaluate_worktree_leases",
]
