from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pandas as pd

    from agent.sampling import SampleInfo


@dataclass
class RunContext:
    """Execution context passed to each task."""

    base_dir: Path
    config: dict[str, Any]
    sample_df: "pd.DataFrame | None" = None
    # How sample_df was drawn (method, seed, rows); shown in every report header.
    sampling: "SampleInfo | None" = None
    # Samples of the other datasets declared under `datasets:` (backlog P2.4),
    # by name. sample_df stays the primary CSV, so single-file tasks are
    # unchanged.
    frames: "dict[str, pd.DataFrame]" = field(default_factory=dict)


@dataclass
class TaskResult:
    ok: bool
    message: str = ""
    findings: dict[str, Any] = field(default_factory=dict)
    report_path: Path | None = None
    # Structured finding lists used by the human review step.
    # Keys: "missing_defs", "extra_dict_vars", "inconsistencies", "kb_path"
    raw_findings: dict[str, Any] = field(default_factory=dict)


class BaseTask(ABC):
    """Abstract base for quality tasks."""

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @abstractmethod
    def run(self, ctx: RunContext) -> TaskResult:
        pass


def skipped_section(skipped: list[str]) -> list[str]:
    """Report lines listing what was not checked and why, e.g.
    'amount (too few non-null values: 12)'. Empty when nothing was skipped."""
    if not skipped:
        return []
    return ["## Skipped", "", *(f"- {s}" for s in skipped), ""]
