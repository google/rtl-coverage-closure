# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Core data models for RTL coverage closure pipelines."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


STOP_GATE_PROCEED = "PROCEED"
STOP_GATE_EARLY_EXIT = "EARLY_EXIT_100_PERCENT"
STOP_GATE_NOMATCH = "NOMATCH"

ACTION_MACRO_STIMULUS = "MACRO_STIMULUS"
ACTION_MICRO_TEST = "SYNTHESIZE_MICRO_TEST"
ACTION_FORMAL_EXCLUSION = "FORMAL_EXCLUSION"

REGIME_MACRO = "MACRO"
REGIME_MICRO = "MICRO"


@dataclass(frozen=True)
class CoveragePoint:
  """Single coverage point parsed from a simulator coverage database."""

  file: str
  line: int
  column: int
  metric: str
  hierarchy: str
  module: str
  comment: str
  hits: int

  @property
  def covered(self) -> bool:
    return self.hits > 0

  @property
  def point_id(self) -> str:
    return (
        f"{self.module}:{self.metric}:{self.file}:{self.line}:"
        f"{self.column}:{self.comment}"
    )

  def to_dict(self) -> dict[str, Any]:
    data = asdict(self)
    data["covered"] = self.covered
    return data


@dataclass
class MetricBreakdown:
  """Covered vs. total point counts for a single coverage metric."""

  covered: int = 0
  total: int = 0

  @property
  def uncovered(self) -> int:
    return max(0, self.total - self.covered)

  @property
  def pct(self) -> float:
    if self.total <= 0:
      return 100.0
    return round((self.covered / self.total) * 100.0, 2)

  def to_dict(self) -> dict[str, Any]:
    return {
        "covered": self.covered,
        "total": self.total,
        "uncovered": self.uncovered,
        "pct": self.pct,
    }


@dataclass
class ModuleCoverage:
  """Aggregated coverage statistics for one RTL module."""

  module: str
  hierarchy: str
  total_points: int = 0
  covered_points: int = 0
  metrics: dict[str, MetricBreakdown] = field(default_factory=dict)

  @property
  def uncovered_points(self) -> int:
    return max(0, self.total_points - self.covered_points)

  @property
  def coverage_pct(self) -> float:
    if self.total_points <= 0:
      return 100.0
    return round((self.covered_points / self.total_points) * 100.0, 2)

  def to_dict(self) -> dict[str, Any]:
    return {
        "module": self.module,
        "hierarchy": self.hierarchy,
        "covered_points": self.covered_points,
        "total_points": self.total_points,
        "uncovered_points": self.uncovered_points,
        "coverage_pct": self.coverage_pct,
        "metrics": {k: v.to_dict() for k, v in sorted(self.metrics.items())},
    }


@dataclass
class CoverageDatabase:
  """Unified in-memory representation of a parsed coverage database."""

  source_path: str
  source_format: str
  points: list[CoveragePoint] = field(default_factory=list)
  modules: dict[str, ModuleCoverage] = field(default_factory=dict)
  scoped_block: str | None = None
  stop_gate: str = STOP_GATE_PROCEED

  @property
  def total_points(self) -> int:
    return sum(m.total_points for m in self.modules.values())

  @property
  def covered_points(self) -> int:
    return sum(m.covered_points for m in self.modules.values())

  @property
  def uncovered_points(self) -> int:
    return max(0, self.total_points - self.covered_points)

  @property
  def overall_pct(self) -> float:
    if self.total_points <= 0:
      return 0.0 if self.stop_gate == STOP_GATE_NOMATCH else 100.0
    return round((self.covered_points / self.total_points) * 100.0, 2)

  def metric_totals(self) -> dict[str, MetricBreakdown]:
    """Aggregates covered/total counts per metric across all modules."""
    totals: dict[str, MetricBreakdown] = {}
    for mod in self.modules.values():
      for metric, breakdown in mod.metrics.items():
        agg = totals.setdefault(metric, MetricBreakdown())
        agg.covered += breakdown.covered
        agg.total += breakdown.total
    return totals

  def uncovered_for_module(self, module: str) -> list[CoveragePoint]:
    """Returns all uncovered points belonging to a module."""
    return [p for p in self.points if p.module == module and not p.covered]

  def to_dict(self) -> dict[str, Any]:
    return {
        "source_path": self.source_path,
        "source_format": self.source_format,
        "scoped_block": self.scoped_block,
        "stop_gate": self.stop_gate,
        "covered_points": self.covered_points,
        "total_points": self.total_points,
        "uncovered_points": self.uncovered_points,
        "overall_pct": self.overall_pct,
        "metrics": {
            k: v.to_dict() for k, v in sorted(self.metric_totals().items())
        },
        "modules": {k: v.to_dict() for k, v in sorted(self.modules.items())},
    }


@dataclass(frozen=True)
class OperatingMode:
  """An architectural operating mode extracted from specs or RTL."""

  name: str
  description: str
  signals: tuple[str, ...] = ()
  values: tuple[str, ...] = ()
  source: str = "spec"

  def to_dict(self) -> dict[str, Any]:
    return {
        "name": self.name,
        "description": self.description,
        "signals": list(self.signals),
        "values": list(self.values),
        "source": self.source,
    }


@dataclass(frozen=True)
class ParameterBound:
  """Compile-time parameter or legal domain bound extracted from spec/RTL."""

  name: str
  value: str
  min_val: int | None = None
  max_val: int | None = None
  width: int | None = None
  source: str = "rtl"

  def to_dict(self) -> dict[str, Any]:
    return asdict(self)


@dataclass(frozen=True)
class EnumDefinition:
  """SystemVerilog enum definition used for exhaustive default reachability."""

  name: str
  bit_width: int
  members: tuple[str, ...]
  source: str = "rtl"

  @property
  def is_exhaustive(self) -> bool:
    return self.bit_width > 0 and len(self.members) == (1 << self.bit_width)

  def to_dict(self) -> dict[str, Any]:
    data = asdict(self)
    data["members"] = list(self.members)
    data["is_exhaustive"] = self.is_exhaustive
    return data


@dataclass(frozen=True)
class SpecInvariant:
  """Formal architectural invariant or SVA assumption."""

  name: str
  expression: str
  category: str
  rationale: str
  source: str = "spec"

  def to_dict(self) -> dict[str, Any]:
    return asdict(self)


@dataclass
class BlockContract:
  """Formal Block Contract C = (O_modes, R_params, Phi_inv) for a hardware block."""

  block_name: str
  modes: list[OperatingMode] = field(default_factory=list)
  parameters: list[ParameterBound] = field(default_factory=list)
  invariants: list[SpecInvariant] = field(default_factory=list)
  enums: list[EnumDefinition] = field(default_factory=list)

  def mode_keyword_map(self) -> dict[str, OperatingMode]:
    """Maps lowercase signal and mode tokens to their OperatingMode."""
    mapping: dict[str, OperatingMode] = {}
    for mode in self.modes:
      mapping[mode.name.lower()] = mode
      for sig in mode.signals:
        cleaned = sig.strip().lower()
        if cleaned:
          mapping[cleaned] = mode
          if cleaned.endswith("_i") or cleaned.endswith("_o"):
            mapping[cleaned[:-2]] = mode
    return mapping

  def parameter_map(self) -> dict[str, ParameterBound]:
    """Maps uppercase parameter names to their ParameterBound."""
    return {p.name.upper(): p for p in self.parameters}

  def to_dict(self) -> dict[str, Any]:
    return {
        "block_name": self.block_name,
        "modes": [m.to_dict() for m in self.modes],
        "parameters": [p.to_dict() for p in self.parameters],
        "invariants": [i.to_dict() for i in self.invariants],
        "enums": [e.to_dict() for e in self.enums],
    }


@dataclass
class HoleCluster:
  """Classified coverage hole unit emitted by the dual-regime triage engine."""

  cluster_id: str
  module: str
  regime: str
  bucket: str
  action: str
  root_cause: str
  points: list[CoveragePoint] = field(default_factory=list)
  recommendation: str = ""
  invariant_class: str | None = None
  proof_justification: str | None = None
  confidence: str = "HIGH"

  @property
  def hole_count(self) -> int:
    return len(self.points)

  def to_dict(self) -> dict[str, Any]:
    return {
        "cluster_id": self.cluster_id,
        "module": self.module,
        "regime": self.regime,
        "bucket": self.bucket,
        "action": self.action,
        "hole_count": self.hole_count,
        "root_cause": self.root_cause,
        "recommendation": self.recommendation,
        "invariant_class": self.invariant_class,
        "proof_justification": self.proof_justification,
        "confidence": self.confidence,
        "points": [p.to_dict() for p in self.points],
    }


@dataclass
class TriageReport:
  """Complete output of adaptive dual-regime hole classification."""

  block_name: str
  threshold_tau: int
  stop_gate: str
  total_points: int
  covered_points: int
  uncovered_points: int
  baseline_pct: float
  macro_clusters: list[HoleCluster] = field(default_factory=list)
  micro_tests: list[HoleCluster] = field(default_factory=list)
  formal_exclusions: list[HoleCluster] = field(default_factory=list)
  metric_totals: dict[str, MetricBreakdown] = field(default_factory=dict)

  @property
  def excluded_point_count(self) -> int:
    return sum(c.hole_count for c in self.formal_exclusions)

  @property
  def reachable_macro_point_count(self) -> int:
    return sum(c.hole_count for c in self.macro_clusters)

  @property
  def reachable_micro_point_count(self) -> int:
    return sum(c.hole_count for c in self.micro_tests)

  @property
  def effective_pct_with_exclusions(self) -> float:
    if self.total_points <= 0:
      return 0.0 if self.stop_gate == STOP_GATE_NOMATCH else 100.0
    effective_cov = min(
        self.total_points, self.covered_points + self.excluded_point_count
    )
    return round((effective_cov / self.total_points) * 100.0, 2)

  @property
  def projected_full_closure_pct(self) -> float:
    if self.total_points <= 0:
      return 0.0 if self.stop_gate == STOP_GATE_NOMATCH else 100.0
    addressed = (
        self.covered_points
        + self.reachable_macro_point_count
        + self.reachable_micro_point_count
        + self.excluded_point_count
    )
    return round((min(self.total_points, addressed) / self.total_points) * 100.0, 2)

  def token_compression_summary(self) -> dict[str, Any]:
    """Estimates LLM query & token compression vs. flat per-hole prompting."""
    raw_holes = self.uncovered_points
    triage_units = (
        len(self.macro_clusters)
        + len(self.micro_tests)
        + len(self.formal_exclusions)
    )
    if raw_holes <= 0 or triage_units <= 0:
      return {
          "raw_holes": raw_holes,
          "triaged_units": triage_units,
          "flat_tokens_est": 0,
          "compressed_tokens_est": 0,
          "compression_ratio": 1.0,
      }
    # Flat loops typically spend ~400 prompt/completion tokens per raw hole;
    # Adaptive clustering compresses correlated macro holes into compact unit queries.
    flat_tokens = raw_holes * 400
    compressed_tokens = (
        len(self.macro_clusters) * 320
        + len(self.micro_tests) * 260
        + len(self.formal_exclusions) * 180
    )
    ratio = round(flat_tokens / max(1, compressed_tokens), 2)
    return {
        "raw_holes": raw_holes,
        "triaged_units": triage_units,
        "flat_tokens_est": flat_tokens,
        "compressed_tokens_est": compressed_tokens,
        "compression_ratio": ratio,
    }

  def to_dict(self) -> dict[str, Any]:
    return {
        "block_name": self.block_name,
        "threshold_tau": self.threshold_tau,
        "stop_gate": self.stop_gate,
        "total_points": self.total_points,
        "covered_points": self.covered_points,
        "uncovered_points": self.uncovered_points,
        "baseline_pct": self.baseline_pct,
        "excluded_point_count": self.excluded_point_count,
        "effective_pct_with_exclusions": self.effective_pct_with_exclusions,
        "projected_full_closure_pct": self.projected_full_closure_pct,
        "token_compression": self.token_compression_summary(),
        "metrics": {
            k: v.to_dict() for k, v in sorted(self.metric_totals.items())
        },
        "macro_clusters": [c.to_dict() for c in self.macro_clusters],
        "micro_tests": [c.to_dict() for c in self.micro_tests],
        "formal_exclusions": [c.to_dict() for c in self.formal_exclusions],
    }
