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

"""Non-invasive SystemVerilog SVA bind generator for corner covers and safety asserts."""

from __future__ import annotations

from collections import defaultdict
import re

from rtl_cov_closure.models import BlockContract, HoleCluster, SpecInvariant, TriageReport


_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
_SV_KEYWORDS = frozenset({
    "and",
    "or",
    "not",
    "if",
    "else",
    "posedge",
    "negedge",
    "disable",
    "iff",
    "property",
    "assert",
    "cover",
    "assume",
    "default",
    "case",
    "logic",
    "bit",
    "input",
    "output",
    "wire",
    "reg",
    "begin",
    "end",
})


def _sanitize_sv_ident(raw: str, prefix: str = "p") -> str:
  cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_").lower()
  if not cleaned:
    cleaned = "probe"
  if cleaned[0].isdigit():
    cleaned = f"{prefix}_{cleaned}"
  return cleaned[:48]


_VALID_SV_EXPR_RE = re.compile(
    r"^[!~A-Za-z0-9_\[\]\s&|=<>\(\)'\?\:]+$"
)
_BARE_ASSIGN_RE = re.compile(r"(?<![=!<>])=(?![=])")
_ADJACENT_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\s+[A-Za-z_][A-Za-z0-9_]*\b")


def _extract_cover_expr(cluster: HoleCluster) -> tuple[str, list[str]]:
  """Builds a clean boolean SVA expression and signal port list for a cluster."""
  expr = "1'b1"
  if cluster.points:
    # Prefer the cleanest boolean/identifier comment among the cluster's points.
    candidates = [pt.comment.strip() for pt in cluster.points if pt.comment.strip()]
    chosen: str | None = None
    for cand in candidates:
      if (
          _VALID_SV_EXPR_RE.match(cand)
          and not _BARE_ASSIGN_RE.search(cand)
          and not _ADJACENT_IDENT_RE.search(cand)
          and "?" not in cand
          and not cand.lower().startswith(("if", "else", "default"))
      ):
        chosen = cand
        break
    if chosen is not None:
      expr = chosen
    else:
      for cand in candidates:
        idents = [
            tok
            for tok in _IDENT_RE.findall(cand)
            if tok.lower() not in _SV_KEYWORDS
            and not tok.isdigit()
            and not tok.isupper()
        ]
        if idents:
          expr = idents[0]
          break

  ports = []
  for tok in _IDENT_RE.findall(expr):
    if (
        tok.lower() not in _SV_KEYWORDS
        and not tok.isdigit()
        and not tok.isupper()
        and tok not in ports
    ):
      ports.append(tok)
  return expr, ports


def _extract_safety_expr(inv: SpecInvariant) -> tuple[str, list[str]] | None:
  """Converts a BlockContract invariant into a SystemVerilog safety assertion."""
  raw = inv.expression.strip().strip("`")
  if "&&" in raw and not raw.startswith("!"):
    expr = f"!({raw})"
  elif re.match(r"^[!~A-Za-z0-9_\[\]\s&|=<>\(\)']+$", raw) and any(
      op in raw for op in ("&&", "||", "==", "!=", "<=", ">=", "!", "|->")
  ):
    expr = raw
  else:
    return None

  ports = []
  for tok in _IDENT_RE.findall(expr):
    if (
        tok.lower() not in _SV_KEYWORDS
        and not tok.isdigit()
        and not tok.isupper()
        and tok not in ports
    ):
      ports.append(tok)
  if not ports:
    return None
  return expr, ports


def generate_sva_bind(
    report: TriageReport,
    contract: BlockContract | None = None,
    *,
    clk_signal: str = "clk_i",
    rst_n_signal: str = "rst_ni",
) -> str:
  """Generates a standalone non-invasive SystemVerilog `bind` file.

  Golden RTL is never edited; cover properties for reachable holes and safety
  assertions from BlockContract invariants are attached via SV `bind`.
  """
  active_contract = contract or BlockContract(block_name=report.block_name)
  clusters_by_mod: dict[str, list[HoleCluster]] = defaultdict(list)
  for cluster in [*report.macro_clusters, *report.micro_tests]:
    clusters_by_mod[cluster.module].append(cluster)

  if not clusters_by_mod and report.block_name:
    clusters_by_mod[report.block_name] = []

  lines: list[str] = [
      "// Copyright 2026 Google LLC",
      "//",
      '// Licensed under the Apache License, Version 2.0 (the "License");',
      "// you may not use this file except in compliance with the License.",
      "// You may obtain a copy of the License at",
      "//",
      "//     http://www.apache.org/licenses/LICENSE-2.0",
      "//",
      "// Unless required by applicable law or agreed to in writing, software",
      '// distributed under the License is distributed on an "AS IS" BASIS,',
      "// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.",
      "// See the License for the specific language governing permissions and",
      "// limitations under the License.",
      "",
      "// Auto-generated non-invasive SVA bind file.",
      "// Attach to simulation or formal runs without modifying golden RTL.",
      f"// Target block: {report.block_name}",
      "",
  ]

  safety_specs: list[tuple[str, str, str, list[str]]] = []
  for inv in active_contract.invariants:
    parsed = _extract_safety_expr(inv)
    if parsed is not None:
      expr, ports = parsed
      safety_specs.append((inv.name, inv.rationale, expr, ports))

  bind_statements: list[str] = []

  for mod_idx, mod_name in enumerate(sorted(clusters_by_mod)):
    mod_clusters = clusters_by_mod[mod_name]
    sva_mod = f"{_sanitize_sv_ident(mod_name, 'm')}_cov_sva"

    cover_items: list[tuple[str, str, str]] = []
    port_set: list[str] = [clk_signal, rst_n_signal]

    for cluster in mod_clusters:
      expr, ports = _extract_cover_expr(cluster)
      for p in ports:
        if p not in port_set:
          port_set.append(p)
      prop_name = _sanitize_sv_ident(
          f"cov_{cluster.cluster_id}_{cluster.bucket}", "c"
      )
      cover_items.append((prop_name, cluster.root_cause, expr))

    mod_asserts: list[tuple[str, str, str]] = []
    if mod_idx == 0 or len(clusters_by_mod) == 1:
      for inv_name, rationale, expr, ports in safety_specs:
        for p in ports:
          if p not in port_set:
            port_set.append(p)
        mod_asserts.append(
            (_sanitize_sv_ident(f"ast_{inv_name}", "a"), rationale, expr)
        )

    lines.append(f"module {sva_mod} (")
    for idx, port in enumerate(port_set):
      comma = "," if idx + 1 < len(port_set) else ""
      lines.append(f"  input logic {port}{comma}")
    lines.append(");")
    lines.append("")

    if cover_items:
      lines.append("  // --- Reachable Coverage Corner Probes ---")
      for prop_name, desc, expr in cover_items:
        lines.append(f"  // {desc}")
        lines.append(
            f"  {prop_name}: cover property ("
            f"@(posedge {clk_signal}) disable iff (!{rst_n_signal}) ({expr})"
            ");"
        )
      lines.append("")

    if mod_asserts:
      lines.append("  // --- BlockContract Safety Invariant Assertions ---")
      for prop_name, rationale, expr in mod_asserts:
        lines.append(f"  // {rationale}")
        lines.append(
            f"  {prop_name}: assert property ("
            f"@(posedge {clk_signal}) disable iff (!{rst_n_signal}) ({expr})"
            ");"
        )
      lines.append("")

    lines.append(f"endmodule : {sva_mod}")
    lines.append("")

    bind_statements.append(
        f"bind {mod_name} {sva_mod} u_{sva_mod} (\n  .*\n);"
    )

  lines.append("// --- Non-Invasive RTL Bindings ---")
  lines.extend(bind_statements)
  lines.append("")
  return "\n".join(lines)
