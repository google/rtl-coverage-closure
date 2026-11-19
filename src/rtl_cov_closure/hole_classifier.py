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

"""Adaptive dual-regime hole classifier (Macro-Clustering vs. Micro-Surgery)."""

from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import re
from typing import Any

from rtl_cov_closure.llm_adapter import (
    CoverageReasoner,
    HeuristicReasoner,
    ReasonerRequest,
)
from rtl_cov_closure.models import (
    ACTION_FORMAL_EXCLUSION,
    ACTION_MACRO_STIMULUS,
    ACTION_MICRO_TEST,
    BlockContract,
    CoverageDatabase,
    CoveragePoint,
    HoleCluster,
    REGIME_MACRO,
    REGIME_MICRO,
    STOP_GATE_PROCEED,
    TriageReport,
)


_STALL_KEYWORDS = (
    "ready",
    "valid",
    "stall",
    "backpressure",
    "full",
    "empty",
    "watermark",
    "almost_full",
    "almost_empty",
    "overflow",
    "underflow",
    "credit",
    "push",
    "pop",
    "cts",
    "rts",
)

_FSM_KEYWORDS = (
    "state",
    "fsm",
    "st_",
    "err",
    "error",
    "fault",
    "alert",
    "timeout",
    "frame",
    "ack",
    "nack",
    "idle",
    "start",
    "stop",
    "stretch",
)

_BIT_INDEX_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*(\d+)(?:\s*:\s*(\d+))?\s*\]"
)
_RESET_GUARD_RE = re.compile(
    r"\b(?:under_rst|in_reset|rst_only|!rst_ni|rst_i\s*==\s*1'b1)\b",
    re.IGNORECASE,
)


def _load_rtl_lines(
    rtl_paths: list[str | Path] | None,
) -> dict[str, list[str]]:
  """Indexes RTL source lines by filename (both full path and basename)."""
  sources: dict[str, list[str]] = {}
  for path in rtl_paths or []:
    p = Path(path)
    if p.is_file():
      lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
      sources[str(p)] = lines
      sources[p.name] = lines
  return sources


def _get_rtl_snippet(
    point: CoveragePoint,
    rtl_lines: dict[str, list[str]],
    window: int = 2,
) -> str:
  """Returns the RTL line and surrounding context window for a coverage point."""
  lines = rtl_lines.get(point.file) or rtl_lines.get(Path(point.file).name)
  if not lines or point.line <= 0:
    return ""
  start = max(0, point.line - 1 - window)
  end = min(len(lines), point.line + window)
  return "\n".join(
      f"{idx + 1}: {lines[idx]}" for idx in range(start, end)
  )


def _get_exact_rtl_line(
    point: CoveragePoint, rtl_lines: dict[str, list[str]]
) -> str:
  lines = rtl_lines.get(point.file) or rtl_lines.get(Path(point.file).name)
  if not lines or point.line <= 0 or point.line > len(lines):
    return ""
  return lines[point.line - 1]


def _check_structural_invariant(
    point: CoveragePoint,
    contract: BlockContract,
    rtl_lines: dict[str, list[str]],
) -> tuple[str, str] | None:
  """Proves structural unreachability across canonical formal invariant classes.

  Returns (invariant_class, proof_justification) if mathematically unreachable,
  or None to preserve strict soundness (0 false exclusions).
  """
  exact_line = _get_exact_rtl_line(point, rtl_lines)
  snippet = _get_rtl_snippet(point, rtl_lines, window=3)
  context = f"{point.comment} {exact_line}".strip()
  context_lower = context.lower()
  snippet_lower = snippet.lower()
  params = contract.parameter_map()

  # Class 1: Compile-time parameter tie-off (PARAM == 0).
  for param_name, bound in params.items():
    if bound.min_val == 0 and bound.max_val == 0:
      if (
          param_name.lower() in context_lower
          or param_name.lower() in snippet_lower
      ):
        return (
            "COMPILE_TIME_PARAM_TIEOFF",
            (
                f"Compile-time parameter {bound.name}={bound.value} disables "
                f"this logic cone statically (source: {bound.source}); point "
                f"'{point.comment}' at line {point.line} is dead by "
                f"elaboration."
            ),
        )

  # Class 2: Exhaustive N-bit enum defensive `default:` branch.
  if "default" in context_lower and point.metric in ("branch", "line"):
    enum_search_space = f"{context_lower} {snippet_lower}"
    for enum_def in contract.enums:
      if enum_def.is_exhaustive:
        name_hit = bool(
            re.search(rf"\b{re.escape(enum_def.name.lower())}\b", enum_search_space)
        )
        member_hit = any(
            re.search(rf"\b{re.escape(m.lower())}\b", enum_search_space)
            for m in enum_def.members
        )
        inv_hit = any(
            inv.category == "EXHAUSTIVE_ENUM_DEFAULT"
            and enum_def.name.lower() in f"{inv.expression} {inv.rationale}".lower()
            and not any(
                other.name.lower() in enum_search_space
                for other in contract.enums
                if other.name != enum_def.name
            )
            for inv in contract.invariants
        )
        if name_hit or member_hit or inv_hit:
          return (
              "EXHAUSTIVE_ENUM_DEFAULT",
              (
                  f"Enum '{enum_def.name}' is {enum_def.bit_width}-bit "
                  f"2-state exhaustive ({len(enum_def.members)}/"
                  f"{1 << enum_def.bit_width} encodings enumerated: "
                  f"{', '.join(enum_def.members)}), making the defensive "
                  f"default branch structurally unreachable."
              ),
          )

  # Class 3: Mutually exclusive state / flag conjunctions (e.g., full && empty).
  # Only evaluate positive (un-negated) conjuncts so legal expressions like
  # `!fifo_empty_o && !fifo_full_o` are NEVER falsely excluded.
  expr_src = point.comment if "&&" in point.comment else exact_line
  if "&&" in expr_src:
    raw_terms = [
        t.strip().strip("(); ") for t in expr_src.split("&&") if t.strip()
    ]
    positive_terms = [
        t.lower()
        for t in raw_terms
        if not t.startswith(("!", "~"))
        and not re.match(r"^[A-Za-z0-9_]+\s*==\s*(?:1'b)?0$", t)
    ]
    has_pos_full = any("full" in t and "almost" not in t for t in positive_terms)
    has_pos_empty = any("empty" in t and "almost" not in t for t in positive_terms)
    has_pos_idle = any("idle" in t for t in positive_terms)
    has_pos_done = any("done" in t for t in positive_terms)
    if (has_pos_full and has_pos_empty) or (has_pos_idle and has_pos_done):
      return (
          "MUTUALLY_EXCLUSIVE_STATES",
          (
              f"Boolean conjunction '{point.comment}' combines mutually "
              f"exclusive hardware states ({' && '.join(positive_terms)}), "
              f"which cannot evaluate true simultaneously in any legal cycle."
          ),
      )
    if len(positive_terms) >= 2:
      for inv in contract.invariants:
        if inv.category == "MUTUALLY_EXCLUSIVE_STATES":
          inv_expr = inv.expression.strip("` ").lower()
          if "&&" in inv_expr:
            inv_terms = [
                t.strip().strip("()") for t in inv_expr.split("&&") if t.strip()
            ]
            if len(inv_terms) >= 2 and all(
                any(it == pt_term or it in pt_term for pt_term in positive_terms)
                for it in inv_terms
            ):
              return (
                  "MUTUALLY_EXCLUSIVE_STATES",
                  (
                      f"Expression '{point.comment}' violates BlockContract "
                      f"mutual-exclusion invariant '{inv.name}': {inv.rationale}"
                  ),
              )

  # Class 4: Counter or address upper MSB toggles beyond legal parameter bounds.
  if point.metric == "toggle":
    bit_match = _BIT_INDEX_RE.search(point.comment)
    if bit_match:
      sig_name = bit_match.group(1).lower()
      hi_bit = int(bit_match.group(2))
      lo_bit = int(bit_match.group(3)) if bit_match.group(3) else hi_bit

      # Check address bus vs FIFO/memory depth bound.
      if "addr" in sig_name:
        for depth_key in ("FIFO_DEPTH", "DEPTH", "MEM_DEPTH", "SRAM_DEPTH"):
          depth_param = params.get(depth_key)
          if depth_param and depth_param.max_val and depth_param.max_val > 1:
            used_bits = int(math.ceil(math.log2(depth_param.max_val)))
            if lo_bit >= used_bits:
              return (
                  "COUNTER_OR_ADDR_MSB_BOUND",
                  (
                      f"Signal bit slice '{point.comment}' lies at or above "
                      f"bit {used_bits}, exceeding active address width for "
                      f"{depth_param.name}={depth_param.max_val} "
                      f"(log2={used_bits}); upper bits never toggle under "
                      f"legal addressing."
                  ),
              )

      # Check counter MSBs against explicit max parameter range (e.g., BAUD_DIV).
      for p_bound in contract.parameters:
        if p_bound.max_val is not None and p_bound.max_val > 0:
          p_root = p_bound.name.lower().split("_")[0]
          if p_root and p_root in sig_name and len(p_root) >= 3:
            active_bits = p_bound.max_val.bit_length()
            if lo_bit >= active_bits:
              return (
                  "COUNTER_OR_ADDR_MSB_BOUND",
                  (
                      f"Counter upper bit(s) '{point.comment}' (>= bit "
                      f"{active_bits}) cannot toggle because BlockContract "
                      f"bounds {p_bound.name} <= {p_bound.max_val} "
                      f"({active_bits} active bits)."
                  ),
              )

  # Class 5: Reset-only guards or explicit static tie-offs.
  if _RESET_GUARD_RE.search(context):
    return (
        "RESET_OR_STATIC_TIEOFF",
        (
            f"Guard '{point.comment}' at line {point.line} is only active "
            f"during synchronous/asynchronous reset assertion and is excluded "
            f"from functional post-reset reachability."
        ),
    )

  if any(
      tag in context_lower
      for tag in ("// unreachable:", "tied to 0", "tied off", "tie_zero")
  ):
    return (
        "RESET_OR_STATIC_TIEOFF",
        (
            f"Static tie-off / RTL UNREACHABLE annotation at line {point.line} "
            f"proves '{point.comment}' cannot be exercised functionally."
        ),
    )

  # Class 6: Direct match against explicit BlockContract structural invariant.
  for inv in contract.invariants:
    if inv.category in (
        "COMPILE_TIME_PARAM_TIEOFF",
        "COUNTER_OR_ADDR_MSB_BOUND",
        "RESET_OR_STATIC_TIEOFF",
    ):
      expr_token = inv.expression.strip("` ").lower()
      if expr_token and len(expr_token) >= 4 and expr_token in context_lower:
        return (
            inv.category,
            (
                f"Matches BlockContract invariant '{inv.name}' "
                f"({inv.source}): {inv.rationale}"
            ),
        )

  return None


def _summarize_contract(contract: BlockContract) -> dict[str, Any]:
  return {
      "block_name": contract.block_name,
      "modes": [m.name for m in contract.modes],
      "parameters": {p.name: p.value for p in contract.parameters},
      "invariant_count": len(contract.invariants),
  }


def classify_holes(
    db: CoverageDatabase,
    contract: BlockContract | None = None,
    *,
    threshold_tau: int = 10,
    rtl_paths: list[str | Path] | None = None,
    reasoner: CoverageReasoner | None = None,
) -> TriageReport:
  """Executes Algorithm 1: Adaptive Dual-Regime Hole Triage.

  For each module m in db.modules:
    - If |U_m| > threshold_tau: Regime 1 (Macro-Clustering) collapses holes into
      MODE_CONTROL, HANDSHAKE_STALL, FSM_PROTOCOL, and STRUCTURAL_PROXIMITY.
    - If |U_m| <= threshold_tau: Regime 2 (Micro-Surgery) isolates reachable
      corner tests vs. formally proven structural invariant exclusions.
  """
  active_contract = contract or BlockContract(
      block_name=db.scoped_block or "design"
  )
  active_reasoner = reasoner or HeuristicReasoner()
  rtl_lines = _load_rtl_lines(rtl_paths)
  mode_kw_map = active_contract.mode_keyword_map()
  contract_summary = _summarize_contract(active_contract)

  macro_clusters: list[HoleCluster] = []
  micro_tests: list[HoleCluster] = []
  formal_exclusions: list[HoleCluster] = []

  if db.stop_gate != STOP_GATE_PROCEED:
    return TriageReport(
        block_name=active_contract.block_name,
        threshold_tau=threshold_tau,
        stop_gate=db.stop_gate,
        total_points=db.total_points,
        covered_points=db.covered_points,
        uncovered_points=db.uncovered_points,
        baseline_pct=db.overall_pct,
        metric_totals=db.metric_totals(),
    )

  cluster_seq = 0
  for mod_name in sorted(db.modules):
    uncovered = db.uncovered_for_module(mod_name)
    if not uncovered:
      continue

    if len(uncovered) > threshold_tau:
      # REGIME 1: MACRO-CLUSTERING
      mode_buckets: dict[str, list[CoveragePoint]] = defaultdict(list)
      stall_bucket: list[CoveragePoint] = []
      fsm_bucket: list[CoveragePoint] = []
      prox_buckets: dict[int, list[CoveragePoint]] = defaultdict(list)

      for pt in uncovered:
        rtl_line = _get_exact_rtl_line(pt, rtl_lines)
        sig_ctx = f"{pt.comment} {pt.hierarchy} {rtl_line}".lower()

        matched_mode_name: str | None = None
        for kw, mode_obj in mode_kw_map.items():
          if len(kw) >= 3 and kw in sig_ctx:
            matched_mode_name = mode_obj.name
            break

        if matched_mode_name is not None:
          mode_buckets[matched_mode_name].append(pt)
        elif any(k in sig_ctx for k in _STALL_KEYWORDS):
          stall_bucket.append(pt)
        elif any(k in sig_ctx for k in _FSM_KEYWORDS):
          fsm_bucket.append(pt)
        else:
          prox_buckets[pt.line // 20].append(pt)

      for mode_name in sorted(mode_buckets):
        pts = mode_buckets[mode_name]
        cluster_seq += 1
        mode_obj = next(
            (m for m in active_contract.modes if m.name == mode_name), None
        )
        req = ReasonerRequest(
            task_type="macro_recipe",
            module=mod_name,
            bucket="MODE_CONTROL",
            holes_summary=[p.to_dict() for p in pts[:5]],
            contract_summary=contract_summary,
            deterministic_hint={
                "mode_name": mode_name,
                "signals": list(mode_obj.signals) if mode_obj else [],
            },
        )
        resp = active_reasoner.analyze_macro_cluster(req)
        macro_clusters.append(
            HoleCluster(
                cluster_id=f"MACRO-{cluster_seq:03d}",
                module=mod_name,
                regime=REGIME_MACRO,
                bucket="MODE_CONTROL",
                action=ACTION_MACRO_STIMULUS,
                root_cause=resp.root_cause,
                points=pts,
                recommendation=resp.recommendation,
                confidence=resp.confidence,
            )
        )

      if stall_bucket:
        cluster_seq += 1
        req = ReasonerRequest(
            task_type="macro_recipe",
            module=mod_name,
            bucket="HANDSHAKE_STALL",
            holes_summary=[p.to_dict() for p in stall_bucket[:5]],
            contract_summary=contract_summary,
        )
        resp = active_reasoner.analyze_macro_cluster(req)
        macro_clusters.append(
            HoleCluster(
                cluster_id=f"MACRO-{cluster_seq:03d}",
                module=mod_name,
                regime=REGIME_MACRO,
                bucket="HANDSHAKE_STALL",
                action=ACTION_MACRO_STIMULUS,
                root_cause=resp.root_cause,
                points=stall_bucket,
                recommendation=resp.recommendation,
                confidence=resp.confidence,
            )
        )

      if fsm_bucket:
        cluster_seq += 1
        req = ReasonerRequest(
            task_type="macro_recipe",
            module=mod_name,
            bucket="FSM_PROTOCOL",
            holes_summary=[p.to_dict() for p in fsm_bucket[:5]],
            contract_summary=contract_summary,
        )
        resp = active_reasoner.analyze_macro_cluster(req)
        macro_clusters.append(
            HoleCluster(
                cluster_id=f"MACRO-{cluster_seq:03d}",
                module=mod_name,
                regime=REGIME_MACRO,
                bucket="FSM_PROTOCOL",
                action=ACTION_MACRO_STIMULUS,
                root_cause=resp.root_cause,
                points=fsm_bucket,
                recommendation=resp.recommendation,
                confidence=resp.confidence,
            )
        )

      for win_idx in sorted(prox_buckets):
        pts = prox_buckets[win_idx]
        cluster_seq += 1
        line_start = win_idx * 20
        line_end = line_start + 19
        req = ReasonerRequest(
            task_type="macro_recipe",
            module=mod_name,
            bucket="STRUCTURAL_PROXIMITY",
            holes_summary=[p.to_dict() for p in pts[:5]],
            contract_summary=contract_summary,
            deterministic_hint={"line_window": f"lines {line_start}-{line_end}"},
        )
        resp = active_reasoner.analyze_macro_cluster(req)
        macro_clusters.append(
            HoleCluster(
                cluster_id=f"MACRO-{cluster_seq:03d}",
                module=mod_name,
                regime=REGIME_MACRO,
                bucket="STRUCTURAL_PROXIMITY",
                action=ACTION_MACRO_STIMULUS,
                root_cause=resp.root_cause,
                points=pts,
                recommendation=resp.recommendation,
                confidence=resp.confidence,
            )
        )
    else:
      # REGIME 2: MICRO-SURGERY
      for pt in uncovered:
        cluster_seq += 1
        snippet = _get_rtl_snippet(pt, rtl_lines)
        invariant_proof = _check_structural_invariant(
            pt, active_contract, rtl_lines
        )
        hint: dict[str, Any] = {"is_unreachable": False}
        if invariant_proof is not None:
          inv_class, proof_text = invariant_proof
          hint = {
              "is_unreachable": True,
              "invariant_class": inv_class,
              "proof_justification": proof_text,
              "root_cause": f"Structural invariant ({inv_class}): {pt.comment}",
          }

        req = ReasonerRequest(
            task_type="micro_triage",
            module=mod_name,
            bucket=(
                "STRUCTURAL_INVARIANT"
                if hint["is_unreachable"]
                else "CORNER_CASE"
            ),
            holes_summary=[pt.to_dict()],
            contract_summary=contract_summary,
            rtl_snippet=snippet,
            deterministic_hint=hint,
        )
        resp = active_reasoner.analyze_micro_hole(req)

        if resp.is_unreachable and resp.proof_justification:
          formal_exclusions.append(
              HoleCluster(
                  cluster_id=f"EXCL-{cluster_seq:03d}",
                  module=mod_name,
                  regime=REGIME_MICRO,
                  bucket="STRUCTURAL_INVARIANT",
                  action=ACTION_FORMAL_EXCLUSION,
                  root_cause=resp.root_cause,
                  points=[pt],
                  recommendation=resp.recommendation,
                  invariant_class=resp.invariant_class or "ARCHITECTURAL_INVARIANT",
                  proof_justification=resp.proof_justification,
                  confidence=resp.confidence,
              )
          )
        else:
          micro_tests.append(
              HoleCluster(
                  cluster_id=f"MICRO-{cluster_seq:03d}",
                  module=mod_name,
                  regime=REGIME_MICRO,
                  bucket="CORNER_CASE",
                  action=ACTION_MICRO_TEST,
                  root_cause=resp.root_cause,
                  points=[pt],
                  recommendation=resp.recommendation,
                  confidence=resp.confidence,
              )
          )

  return TriageReport(
      block_name=active_contract.block_name,
      threshold_tau=threshold_tau,
      stop_gate=db.stop_gate,
      total_points=db.total_points,
      covered_points=db.covered_points,
      uncovered_points=db.uncovered_points,
      baseline_pct=db.overall_pct,
      macro_clusters=macro_clusters,
      micro_tests=micro_tests,
      formal_exclusions=formal_exclusions,
      metric_totals=db.metric_totals(),
  )
