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

"""Coverage parsers, hierarchy scoping, stop gates, and compact agent digests."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

from rtl_cov_closure.models import (
    CoverageDatabase,
    CoveragePoint,
    MetricBreakdown,
    ModuleCoverage,
    STOP_GATE_EARLY_EXIT,
    STOP_GATE_NOMATCH,
    STOP_GATE_PROCEED,
)


_VERILATOR_LINE_RE = re.compile(r"^C\s+'(.*)'\s+(\d+)\s*$")
_PARAM_SUFFIX_RE = re.compile(r"__(?:[A-Z0-9]+_[A-Z0-9_]+|pi\d+|z\d+|p\d+)$")
_FRACTION_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")
_FLOAT_RE = re.compile(r"^(\d+(?:\.\d+)?)%?$")
_TOKEN_RE = re.compile(r"\w+|[^\w\s]")

_METRIC_ALIASES = {
    "v_line": "line",
    "line": "line",
    "block": "line",
    "blk": "line",
    "v_branch": "branch",
    "branch": "branch",
    "br": "branch",
    "v_expr": "expr",
    "expr": "expr",
    "cond": "cond",
    "condition": "cond",
    "v_toggle": "toggle",
    "toggle": "toggle",
    "tgl": "toggle",
    "v_fsm": "fsm",
    "fsm": "fsm",
    "user": "user",
    "functional": "user",
}


def normalize_metric(raw_metric: str) -> str:
  """Normalizes simulator metric or Verilator page names to canonical keys."""
  token = raw_metric.strip().lower()
  if "/" in token:
    token = token.split("/", 1)[0]
  return _METRIC_ALIASES.get(token, token or "line")


def normalize_module_name(raw_name: str) -> str:
  """Strips Verilator parameter specialization suffixes from a module name."""
  name = raw_name.strip()
  if not name:
    return "unknown_module"
  if "/" in name:
    name = name.rsplit("/", 1)[-1]
  if "." in name:
    name = name.rsplit(".", 1)[-1]
  if name.endswith((".sv", ".v", ".svh")):
    name = Path(name).stem
  cleaned = _PARAM_SUFFIX_RE.sub("", name)
  return cleaned or name


def matches_block_scope(
    module: str, hierarchy: str, block: str | None
) -> bool:
  """Checks exact module or hierarchy-segment scope with zero substring bleed."""
  if not block:
    return True
  scope = block.strip().strip(".")
  if not scope:
    return True
  norm_mod = normalize_module_name(module)
  if norm_mod == scope or module == scope:
    return True
  hier = hierarchy.strip().strip(".")
  if not hier:
    return False
  if hier == scope or hier.startswith(scope + "."):
    return True
  if "." not in scope:
    segments = [normalize_module_name(seg) for seg in hier.split(".")]
    raw_segments = hier.split(".")
    return scope in segments or scope in raw_segments
  return (f".{scope}." in f".{hier}.") or hier.endswith(f".{scope}")


def _decode_verilator_kv(payload: str) -> dict[str, str]:
  """Decodes Verilator SystemC::Coverage-3 \\x01/\\x02 key-value records."""
  # Support both real Verilator control bytes and escaped literal forms.
  if "\x01" not in payload and "\\x01" in payload:
    payload = payload.replace("\\x01", "\x01").replace("\\x02", "\x02")
  fields: dict[str, str] = {}
  for entry in payload.split("\x01"):
    if not entry:
      continue
    if "\x02" in entry:
      key, val = entry.split("\x02", 1)
      fields[key] = val
  return fields


def _finalize_database(
    source_path: str,
    source_format: str,
    points: list[CoveragePoint],
    modules: dict[str, ModuleCoverage],
    block: str | None,
) -> CoverageDatabase:
  """Applies stop-gate evaluation to a populated coverage database."""
  if block and not modules and not points:
    gate = STOP_GATE_NOMATCH
  else:
    total = sum(m.total_points for m in modules.values())
    uncovered = sum(m.uncovered_points for m in modules.values())
    if total > 0 and uncovered == 0:
      gate = STOP_GATE_EARLY_EXIT
    elif total == 0 and block:
      gate = STOP_GATE_NOMATCH
    else:
      gate = STOP_GATE_PROCEED

  return CoverageDatabase(
      source_path=source_path,
      source_format=source_format,
      points=points,
      modules=modules,
      scoped_block=block,
      stop_gate=gate,
  )


def _aggregate_points_to_modules(
    points: list[CoveragePoint],
) -> dict[str, ModuleCoverage]:
  """Aggregates individual coverage points into ModuleCoverage summaries."""
  modules: dict[str, ModuleCoverage] = {}
  for pt in points:
    mod = modules.get(pt.module)
    if mod is None:
      mod = ModuleCoverage(module=pt.module, hierarchy=pt.hierarchy)
      modules[pt.module] = mod
    mod.total_points += 1
    if pt.covered:
      mod.covered_points += 1
    metric_agg = mod.metrics.setdefault(pt.metric, MetricBreakdown())
    metric_agg.total += 1
    if pt.covered:
      metric_agg.covered += 1
  return modules


def parse_verilator_dat(
    path: str | Path, *, block: str | None = None
) -> CoverageDatabase:
  """Parses a Verilator SystemC::Coverage-3 coverage.dat file."""
  file_path = Path(path)
  text = file_path.read_text(encoding="utf-8", errors="replace")
  points: list[CoveragePoint] = []

  for raw_line in text.splitlines():
    line = raw_line.strip()
    if not line or line.startswith("#"):
      continue
    match = _VERILATOR_LINE_RE.match(line)
    if not match:
      continue
    payload, hits_str = match.group(1), match.group(2)
    kv = _decode_verilator_kv(payload)
    if not kv:
      continue

    page = kv.get("page", "")
    metric_raw = kv.get("t", "") or page
    metric = normalize_metric(page if page.startswith("v_") else metric_raw)
    src_file = kv.get("f", "unknown.sv")
    try:
      line_no = int(kv.get("l", "0"))
    except ValueError:
      line_no = 0
    try:
      col_no = int(kv.get("n", "0"))
    except ValueError:
      col_no = 0

    hierarchy = kv.get("h", "")
    module_hint = ""
    if "/" in page:
      module_hint = page.split("/", 1)[1]
    elif hierarchy:
      module_hint = hierarchy.rsplit(".", 1)[-1]
    else:
      module_hint = src_file
    module = normalize_module_name(module_hint)
    if not hierarchy:
      hierarchy = module

    if not matches_block_scope(module, hierarchy, block):
      continue

    comment = kv.get("o", "") or kv.get("c", "") or kv.get("S", "")
    points.append(
        CoveragePoint(
            file=src_file,
            line=line_no,
            column=col_no,
            metric=metric,
            hierarchy=hierarchy,
            module=module,
            comment=comment,
            hits=int(hits_str),
        )
    )

  modules = _aggregate_points_to_modules(points)
  return _finalize_database(
      str(file_path), "verilator_dat", points, modules, block
  )


def parse_summary_json(
    path: str | Path, *, block: str | None = None
) -> CoverageDatabase:
  """Parses a generic hierarchical JSON coverage report."""
  file_path = Path(path)
  payload: Any = json.loads(file_path.read_text(encoding="utf-8"))
  points: list[CoveragePoint] = []
  modules: dict[str, ModuleCoverage] = {}

  if isinstance(payload, dict) and isinstance(payload.get("points"), list):
    for item in payload["points"]:
      module = normalize_module_name(str(item.get("module", "unknown")))
      hierarchy = str(item.get("hierarchy", module))
      if not matches_block_scope(module, hierarchy, block):
        continue
      points.append(
          CoveragePoint(
              file=str(item.get("file", f"{module}.sv")),
              line=int(item.get("line", 0)),
              column=int(item.get("column", 0)),
              metric=normalize_metric(str(item.get("metric", "line"))),
              hierarchy=hierarchy,
              module=module,
              comment=str(item.get("comment", "")),
              hits=int(item.get("hits", 0)),
          )
      )
    modules = _aggregate_points_to_modules(points)
    return _finalize_database(
        str(file_path), "summary_json", points, modules, block
    )

  raw_modules = (
      payload.get("modules", []) if isinstance(payload, dict) else payload
  )
  if isinstance(raw_modules, list):
    for entry in raw_modules:
      module = normalize_module_name(str(entry.get("module", "unknown")))
      hierarchy = str(entry.get("hierarchy", module))
      if not matches_block_scope(module, hierarchy, block):
        continue
      mod_cov = ModuleCoverage(module=module, hierarchy=hierarchy)
      metrics_map = entry.get("metrics", {})
      for metric_name, counts in metrics_map.items():
        norm_metric = normalize_metric(metric_name)
        covered = int(counts.get("covered", 0))
        total = int(counts.get("total", covered))
        mod_cov.metrics[norm_metric] = MetricBreakdown(
            covered=covered, total=total
        )
        mod_cov.covered_points += covered
        mod_cov.total_points += total

      explicit_holes = entry.get("uncovered", [])
      for hole in explicit_holes:
        points.append(
            CoveragePoint(
                file=str(hole.get("file", f"{module}.sv")),
                line=int(hole.get("line", 0)),
                column=int(hole.get("column", 0)),
                metric=normalize_metric(str(hole.get("metric", "line"))),
                hierarchy=hierarchy,
                module=module,
                comment=str(hole.get("comment", "uncovered_hole")),
                hits=0,
            )
        )
      # If no explicit uncovered point records were supplied, synthesize
      # summary placeholders so downstream triage accounts for exact counts.
      if not explicit_holes and mod_cov.uncovered_points > 0:
        for metric_name, breakdown in mod_cov.metrics.items():
          for idx in range(breakdown.uncovered):
            points.append(
                CoveragePoint(
                    file=f"{module}.sv",
                    line=idx + 1,
                    column=0,
                    metric=metric_name,
                    hierarchy=hierarchy,
                    module=module,
                    comment=f"{module}_{metric_name}_hole_{idx + 1}",
                    hits=0,
                )
            )
      modules[module] = mod_cov

  return _finalize_database(
      str(file_path), "summary_json", points, modules, block
  )


def _parse_table_cell(cell: str) -> tuple[int, int] | None:
  """Parses a 'covered/total' fraction or percentage cell into counts."""
  cleaned = cell.strip()
  if not cleaned or cleaned in ("--", "-", "N/A", "n/a"):
    return None
  frac = _FRACTION_RE.match(cleaned)
  if frac:
    return int(frac.group(1)), int(frac.group(2))
  flt = _FLOAT_RE.match(cleaned)
  if flt:
    pct = float(flt.group(1))
    covered = int(round(pct))
    return min(100, max(0, covered)), 100
  return None


def parse_summary_text(
    path: str | Path, *, block: str | None = None
) -> CoverageDatabase:
  """Parses a hierarchical tabular text coverage summary (Line/Branch/Cond/Toggle/FSM)."""
  file_path = Path(path)
  lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
  headers: list[str] = []
  modules: dict[str, ModuleCoverage] = {}
  points: list[CoveragePoint] = []

  for raw_line in lines:
    stripped = raw_line.strip()
    if not stripped or set(stripped) <= {"-", "=", "+", "|", " "}:
      continue
    if "|" in stripped:
      cols = [c.strip() for c in stripped.strip("|").split("|")]
    else:
      cols = stripped.split()

    upper_cols = [c.upper() for c in cols]
    if not headers and any(
        k in upper_cols for k in ("LINE", "BRANCH", "TOGGLE", "COND", "FSM")
    ):
      headers = upper_cols
      continue

    if not headers or len(cols) < 2:
      continue

    name_idx = -1
    for candidate in ("NAME", "MODULE", "HIERARCHY", "INSTANCE"):
      if candidate in headers:
        name_idx = headers.index(candidate)
        break
    if name_idx < 0:
      name_idx = len(cols) - 1
    if name_idx >= len(cols):
      continue

    raw_hier = cols[name_idx]
    if raw_hier.upper() in ("TOTAL", "SUMMARY", "NAME", "MODULE"):
      continue
    module = normalize_module_name(raw_hier)
    hierarchy = raw_hier
    if not matches_block_scope(module, hierarchy, block):
      continue

    mod_cov = ModuleCoverage(module=module, hierarchy=hierarchy)
    for col_idx, header in enumerate(headers):
      if col_idx == name_idx or col_idx >= len(cols):
        continue
      if header in ("SCORE", "OVERALL", "TOTAL"):
        continue
      norm_metric = normalize_metric(header)
      if norm_metric not in ("line", "branch", "cond", "expr", "toggle", "fsm"):
        continue
      parsed_cell = _parse_table_cell(cols[col_idx])
      if parsed_cell is None:
        continue
      covered, total = parsed_cell
      mod_cov.metrics[norm_metric] = MetricBreakdown(
          covered=covered, total=total
      )
      mod_cov.covered_points += covered
      mod_cov.total_points += total

    if mod_cov.total_points > 0:
      modules[module] = mod_cov
      for metric_name, breakdown in mod_cov.metrics.items():
        for idx in range(breakdown.uncovered):
          points.append(
              CoveragePoint(
                  file=f"{module}.sv",
                  line=idx + 1,
                  column=0,
                  metric=metric_name,
                  hierarchy=hierarchy,
                  module=module,
                  comment=f"{module}_{metric_name}_hole_{idx + 1}",
                  hits=0,
              )
          )

  return _finalize_database(
      str(file_path), "summary_text", points, modules, block
  )


def parse_coverage(
    path: str | Path,
    *,
    fmt: str = "auto",
    block: str | None = None,
) -> CoverageDatabase:
  """Auto-detects and parses Verilator .dat, JSON summary, or text table reports."""
  file_path = Path(path)
  selected_fmt = fmt.lower().strip()
  if selected_fmt == "auto":
    suffix = file_path.suffix.lower()
    head = file_path.read_text(encoding="utf-8", errors="replace")[:512]
    if (
        suffix == ".dat"
        or "SystemC::Coverage" in head
        or head.lstrip().startswith("C '")
    ):
      selected_fmt = "verilator"
    elif suffix == ".json" or head.lstrip().startswith(("{", "[")):
      selected_fmt = "json"
    else:
      selected_fmt = "text"

  if selected_fmt in ("verilator", "verilator_dat", "dat"):
    return parse_verilator_dat(file_path, block=block)
  if selected_fmt in ("json", "summary_json"):
    return parse_summary_json(file_path, block=block)
  if selected_fmt in ("text", "txt", "summary_text"):
    return parse_summary_text(file_path, block=block)
  raise ValueError(f"Unsupported coverage format: {fmt!r}")


def estimate_token_count(text: str) -> int:
  """Conservative token estimator for bounding LLM agent context budgets."""
  if not text:
    return 0
  piece_count = len(_TOKEN_RE.findall(text))
  char_est = int(math.ceil(len(text) / 4.0))
  return max(piece_count, char_est)


def build_agent_digest(
    db: CoverageDatabase,
    *,
    top_k: int = 5,
    max_tokens: int = 200,
) -> dict[str, Any]:
  """Emits a compact <200-token agent_digest.json payload for LLM triage."""
  ranked_modules = sorted(
      (m for m in db.modules.values() if m.uncovered_points > 0),
      key=lambda m: (-m.uncovered_points, m.coverage_pct, m.module),
  )

  metric_pcts = {
      metric: breakdown.pct
      for metric, breakdown in sorted(db.metric_totals().items())
  }

  def _make_payload(k: int, max_name_len: int) -> dict[str, Any]:
    top_holes = [
        [
            m.module[:max_name_len],
            m.uncovered_points,
            m.coverage_pct,
        ]
        for m in ranked_modules[:k]
    ]
    return {
        "gate": db.stop_gate,
        "block": db.scoped_block or "ALL",
        "modules": len(db.modules),
        "covered": db.covered_points,
        "total": db.total_points,
        "uncovered": db.uncovered_points,
        "pct": db.overall_pct,
        "metrics": metric_pcts,
        "top_holes": top_holes,
    }

  current_k = min(top_k, len(ranked_modules))
  name_len = 28
  digest = _make_payload(current_k, name_len)

  while (
      estimate_token_count(json.dumps(digest, separators=(",", ":")))
      >= max_tokens
  ):
    if current_k > 1:
      current_k -= 1
    elif name_len > 12:
      name_len -= 4
    elif current_k > 0:
      current_k = 0
    else:
      digest.pop("metrics", None)
      break
    digest = _make_payload(current_k, name_len)

  return digest
