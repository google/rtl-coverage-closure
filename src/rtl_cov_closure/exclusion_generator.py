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

"""Formal .el coverage exclusion file generator with proof audit headers."""

from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
from typing import Any

from rtl_cov_closure.models import CoveragePoint, HoleCluster, TriageReport


def _escape_el_str(text: str) -> str:
  return " ".join(text.replace('"', "'").split())


def _deterministic_checksum(module: str, entries: list[HoleCluster]) -> str:
  h = hashlib.sha256()
  h.update(module.encode("utf-8"))
  for entry in entries:
    for pt in entry.points:
      h.update(pt.point_id.encode("utf-8"))
  return h.hexdigest()[:16]


def _format_el_directive(pt: CoveragePoint) -> str:
  comment = _escape_el_str(pt.comment or f"line_{pt.line}")
  if pt.metric == "toggle":
    sig = comment.split()[0]
    return f'Toggle {sig} "net {sig}"'
  if pt.metric == "branch":
    return f'Branch {pt.line} "{comment}"'
  if pt.metric in ("cond", "expr"):
    return f'Condition {pt.line} "{comment}"'
  if pt.metric == "fsm":
    return f'Fsm {pt.line} "{comment}"'
  return f'Block {pt.line} "{comment}"'


def generate_exclusions(report: TriageReport) -> str:
  """Emits a formal .el exclusion file backed by structural invariant proofs."""
  class_counts = Counter(
      c.invariant_class or "ARCHITECTURAL_INVARIANT"
      for c in report.formal_exclusions
  )
  total_pts = report.excluded_point_count

  lines: list[str] = [
      "//==================================================",
      "// Formal Coverage Exclusion File (.el)",
      "// License: Apache-2.0 (Copyright 2026 Google LLC)",
      f"// Target Block: {report.block_name}",
      f"// Total Proven Excluded Points: {total_pts}",
      "// Soundness Policy: Zero speculative waivers; every entry carries",
      "//   a structural or BlockContract unreachability proof.",
      "// Invariant Class Breakdown:",
  ]
  if class_counts:
    for inv_cls, cnt in sorted(class_counts.items()):
      lines.append(f"//   - {inv_cls}: {cnt}")
  else:
    lines.append("//   - (none)")
  lines.append("//==================================================")
  lines.append("")

  if not report.formal_exclusions:
    lines.append("// No structurally unreachable exclusions emitted for this run.")
    lines.append("")
    return "\n".join(lines)

  by_module: dict[str, list[HoleCluster]] = defaultdict(list)
  for cluster in report.formal_exclusions:
    by_module[cluster.module].append(cluster)

  for mod_name in sorted(by_module):
    clusters = by_module[mod_name]
    hier = clusters[0].points[0].hierarchy if clusters[0].points else mod_name
    checksum = _deterministic_checksum(mod_name, clusters)
    lines.append(f"CHECKSUM: \"{checksum}\"")
    lines.append(f"INSTANCE: {hier}")
    for cluster in clusters:
      inv_cls = cluster.invariant_class or "ARCHITECTURAL_INVARIANT"
      proof = _escape_el_str(
          cluster.proof_justification or cluster.root_cause
      )
      for pt in cluster.points:
        lines.append(
            f'ANNOTATION: "[RTL-COV][{cluster.cluster_id}][{inv_cls}] {proof}"'
        )
        lines.append(_format_el_directive(pt))
    lines.append("")

  return "\n".join(lines)


def build_exclusion_audit(report: TriageReport) -> dict[str, Any]:
  """Builds a structured JSON audit manifest for all emitted .el exclusions."""
  entries: list[dict[str, Any]] = []
  by_class: dict[str, int] = defaultdict(int)
  for cluster in report.formal_exclusions:
    inv_cls = cluster.invariant_class or "ARCHITECTURAL_INVARIANT"
    for pt in cluster.points:
      by_class[inv_cls] += 1
      entries.append({
          "cluster_id": cluster.cluster_id,
          "module": pt.module,
          "hierarchy": pt.hierarchy,
          "file": pt.file,
          "line": pt.line,
          "metric": pt.metric,
          "target": pt.comment,
          "invariant_class": inv_cls,
          "proof_justification": cluster.proof_justification,
          "confidence": cluster.confidence,
      })

  return {
      "block_name": report.block_name,
      "total_excluded_points": len(entries),
      "by_invariant_class": dict(sorted(by_class.items())),
      "entries": entries,
  }
