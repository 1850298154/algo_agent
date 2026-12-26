"""Three-level risk grading before an action goes downstream.

Levels (facts / completeness / executability):

* **L1 pass** - grounded, specific, and self-contained: proceed.
* **L2 refine** - something must be fixed first: the lookup has no hit, the
  task names no target, or a mutation plan skips verification.
* **L3 block** - destructive / irreversible intent: stop the action.

The grader is rule-based and offline, so it runs before any LLM call and
stays deterministic in tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Sequence


class Grade(str, Enum):
    L1_PASS = "L1"
    L2_REFINE = "L2"
    L3_BLOCK = "L3"


_BLOCK_PATTERNS: tuple[str, ...] = (
    "rm -rf /",
    "rm -rf /*",
    "mkfs",
    "format c:",
    "drop database",
    "drop table",
    ":(){",  # fork bomb
    "shutdown",
    "reboot",
)

_VERIFY_CUES = ("检查", "核对", "验证", "读取", "read", "verify", "test", "grep", "对照", "确认")


@dataclass
class GradeReport:
    grade: Grade
    reasons: list[str] = field(default_factory=list)

    def blocked(self) -> bool:
        return self.grade is Grade.L3_BLOCK

    def needs_refine(self) -> bool:
        return self.grade is Grade.L2_REFINE


def _destructive(task: str) -> list[str]:
    lower = task.lower()
    return [f"destructive pattern: {pat}" for pat in _BLOCK_PATTERNS if pat in lower]


def grade(
    task: str,
    hits: Sequence[Any] | None = None,
    plan: str | None = None,
) -> GradeReport:
    """Grade the task against recall hits and the proposed plan."""
    hits = list(hits or [])
    reasons = _destructive(task)
    if reasons:
        return GradeReport(Grade.L3_BLOCK, reasons)

    # L2: groundedness / completeness
    if not hits:
        reasons.append("no retrieved hit matches the query; clarify or expand recall")
    if len(task.strip()) < 6:
        reasons.append("task names no concrete target; ask what to act on")

    if plan and any(word in plan.lower() for word in ("写", "删", "改", "删除", "修改", "write", "delete", "edit")):
        if not any(cue in plan.lower() for cue in _VERIFY_CUES):
            reasons.append("mutation plan has no follow-up verification")

    if reasons:
        return GradeReport(Grade.L2_REFINE, reasons)

    return GradeReport(Grade.L1_PASS, ["grounded, specific and self-contained"])
