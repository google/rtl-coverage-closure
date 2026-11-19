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

"""Executive Markdown coverage closure report generator."""

from __future__ import annotations

from rtl_cov_closure.models import BlockContract, TriageReport


def generate_closure_report(
    report: TriageReport,
    contract: BlockContract | None = None,
    *,
    digest_tokens: int | None = None,
    artifacts: list[str] | None = None,
) -> str:
  """Renders an executive Markdown coverage closure report."""
  comp = report.token_compression_summary()
  lines: list[str] = [
      f"# RTL Coverage Closure Report: `{report.block_name}`",
      "",
      "## Executive Summary",
      "",
      "| Metric | Value |",
      "| :--- | :--- |",
      f"| Stop Gate | `{report.stop_gate}` |",
      f"| Dual-Regime Threshold (`tau`) | `{report.threshold_tau}` |",
      f"| Baseline Raw Coverage | **{report.baseline_pct:.2f}%** ({report.covered_points}/{report.total_points}) |",
      f"| Uncovered Holes Triaged | {report.uncovered_points} |",
      f"| Regime 1: Macro-Clusters | {len(report.macro_clusters)} clusters ({report.reachable_macro_point_count} holes) |",
      f"| Regime 2: Micro Corner Tests | {len(report.micro_tests)} targets ({report.reachable_micro_point_count} holes) |",
      f"| Formally Proven `.el` Exclusions | {len(report.formal_exclusions)} entries ({report.excluded_point_count} holes) |",
      f"| Effective Coverage (Baseline + Proven `.el`) | **{report.effective_pct_with_exclusions:.2f}%** |",
      f"| Projected Full Closure (Stimulus + `.el`) | **{report.projected_full_closure_pct:.2f}%** |",
      f"| Estimated LLM Token Compression | **{comp['compression_ratio']:.2f}x** ({comp['compressed_tokens_est']} vs. {comp['flat_tokens_est']} flat tokens) |",
  ]
  if digest_tokens is not None:
    lines.append(
        f"| `agent_digest.json` Budget | **{digest_tokens} tokens** (< 200-token cap) |"
    )
  lines.append("")

  if report.metric_totals:
    lines.extend([
        "## Per-Metric Coverage Breakdown",
        "",
        "| Metric | Covered | Total | Uncovered | Coverage % |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ])
    for metric_name, breakdown in sorted(report.metric_totals.items()):
      lines.append(
          f"| `{metric_name}` | {breakdown.covered} | {breakdown.total} | "
          f"{breakdown.uncovered} | {breakdown.pct:.2f}% |"
      )
    lines.append("")

  if contract is not None:
    lines.extend([
        "## Extracted Block Contract",
        "",
        f"- **Operating Modes ({len(contract.modes)}):** "
        + (", ".join(f"`{m.name}`" for m in contract.modes) or "None"),
        f"- **Parameters & Bounds ({len(contract.parameters)}):** "
        + (
            ", ".join(f"`{p.name}={p.value}`" for p in contract.parameters)
            or "None"
        ),
        f"- **Architectural Invariants ({len(contract.invariants)}):** "
        + (
            ", ".join(f"`{i.name}`" for i in contract.invariants)
            or "None"
        ),
        f"- **RTL Enum Definitions ({len(contract.enums)}):** "
        + (
            ", ".join(
                f"`{e.name}` ({e.bit_width}b, {len(e.members)} states)"
                for e in contract.enums
            )
            or "None"
        ),
        "",
    ])

  lines.extend([
      "## Regime 1: Macro-Clustering Root-Cause Stimulus Plan",
      "",
  ])
  if report.macro_clusters:
    lines.extend([
        "| Cluster | Module | Bucket | Holes | Root Cause | Directed Stimulus Action |",
        "| :--- | :--- | :--- | ---: | :--- | :--- |",
    ])
    for c in report.macro_clusters:
      lines.append(
          f"| `{c.cluster_id}` | `{c.module}` | `{c.bucket}` | "
          f"{c.hole_count} | {c.root_cause} | {c.recommendation} |"
      )
  else:
    lines.append("_No modules exceeded the macro-clustering threshold._")
  lines.append("")

  lines.extend([
      "## Regime 2: Micro-Surgery Reachable Corner Targets",
      "",
  ])
  if report.micro_tests:
    lines.extend([
        "| Target ID | Module | Location | Metric | Condition | Recommended Micro-Test |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ])
    for c in report.micro_tests:
      pt = c.points[0]
      lines.append(
          f"| `{c.cluster_id}` | `{c.module}` | `{pt.file}:{pt.line}` | "
          f"`{pt.metric}` | `{pt.comment}` | {c.recommendation} |"
      )
  else:
    lines.append("_No isolated reachable micro-corner holes remaining._")
  lines.append("")

  lines.extend([
      "## Formal Invariant Exclusions (`.el` Proof Audit)",
      "",
  ])
  if report.formal_exclusions:
    lines.extend([
        "| Excl ID | Module | Location | Metric | Invariant Class | Proof Justification |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ])
    for c in report.formal_exclusions:
      pt = c.points[0]
      lines.append(
          f"| `{c.cluster_id}` | `{c.module}` | `{pt.file}:{pt.line}` | "
          f"`{pt.metric}` | `{c.invariant_class}` | {c.proof_justification} |"
      )
  else:
    lines.append("_No formal exclusions emitted._")
  lines.append("")

  if artifacts:
    lines.extend([
        "## Generated Artifacts",
        "",
    ])
    for art in artifacts:
      lines.append(f"- `{art}`")
    lines.append("")

  return "\n".join(lines)
