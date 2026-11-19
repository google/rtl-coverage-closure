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

"""Tests for hole_classifier and provider-agnostic llm_adapter."""

from __future__ import annotations

import json
import unittest

from rtl_cov_closure.hole_classifier import classify_holes
from rtl_cov_closure.llm_adapter import CallableReasoner
from rtl_cov_closure.models import (
    ACTION_FORMAL_EXCLUSION,
    ACTION_MACRO_STIMULUS,
    ACTION_MICRO_TEST,
    BlockContract,
    CoverageDatabase,
    CoveragePoint,
    EnumDefinition,
    MetricBreakdown,
    ModuleCoverage,
    OperatingMode,
    ParameterBound,
    REGIME_MACRO,
    REGIME_MICRO,
    STOP_GATE_EARLY_EXIT,
    STOP_GATE_PROCEED,
)


def _make_db(points: list[CoveragePoint]) -> CoverageDatabase:
  modules: dict[str, ModuleCoverage] = {}
  for pt in points:
    mod = modules.setdefault(
        pt.module, ModuleCoverage(module=pt.module, hierarchy=pt.hierarchy)
    )
    mod.total_points += 1
    if pt.covered:
      mod.covered_points += 1
    mb = mod.metrics.setdefault(pt.metric, MetricBreakdown())
    mb.total += 1
    if pt.covered:
      mb.covered += 1
  return CoverageDatabase(
      source_path="mem.dat",
      source_format="verilator_dat",
      points=points,
      modules=modules,
      stop_gate=STOP_GATE_PROCEED,
  )


class HoleClassifierTest(unittest.TestCase):

  def test_macro_clustering_switches_above_threshold(self) -> None:
    points: list[CoveragePoint] = []
    # 12 uncovered holes in big_mod (> tau=10) covering all 4 macro buckets.
    specs = [
        (10, "branch", "parity_en_i"),
        (11, "line", "parity_en_i path"),
        (12, "toggle", "parity_en_i"),
        (20, "branch", "tx_ready_o stall"),
        (21, "expr", "fifo_full backpressure"),
        (22, "toggle", "tx_ready_o"),
        (30, "branch", "fsm_state error_recovery"),
        (31, "line", "st_err timeout"),
        (32, "toggle", "fsm_alert"),
        (60, "line", "datapath_mux_a"),
        (65, "line", "datapath_mux_b"),
        (68, "line", "datapath_mux_c"),
    ]
    for line, metric, comment in specs:
      points.append(
          CoveragePoint("big.sv", line, 1, metric, "top.big", "big_mod", comment, 0)
      )

    contract = BlockContract(
        block_name="big_mod",
        modes=[
            OperatingMode(
                name="Parity",
                description="Parity generation",
                signals=("parity_en_i",),
            )
        ],
    )
    report = classify_holes(_make_db(points), contract, threshold_tau=10)
    self.assertEqual(len(report.formal_exclusions), 0)
    self.assertEqual(len(report.micro_tests), 0)
    self.assertEqual(len(report.macro_clusters), 4)
    buckets = {c.bucket for c in report.macro_clusters}
    self.assertEqual(
        buckets,
        {
            "MODE_CONTROL",
            "HANDSHAKE_STALL",
            "FSM_PROTOCOL",
            "STRUCTURAL_PROXIMITY",
        },
    )
    for cluster in report.macro_clusters:
      self.assertEqual(cluster.regime, REGIME_MACRO)
      self.assertEqual(cluster.action, ACTION_MACRO_STIMULUS)

  def test_micro_surgery_soundness_and_invariant_separation(self) -> None:
    points = [
        # Provable structural invariants (6):
        CoveragePoint("u.sv", 10, 1, "branch", "top.u", "u_mod", "ENABLE_OPT", 0),
        CoveragePoint("u.sv", 20, 1, "branch", "top.u", "u_mod", "default: drain_e", 0),
        CoveragePoint("u.sv", 30, 1, "expr", "top.u", "u_mod", "fifo_full && fifo_empty", 0),
        CoveragePoint("u.sv", 40, 1, "toggle", "top.u", "u_mod", "addr_i[15:4]", 0),
        CoveragePoint("u.sv", 45, 1, "toggle", "top.u", "u_mod", "baud_cnt_q[15:8]", 0),
        CoveragePoint("u.sv", 50, 1, "line", "top.u", "u_mod", "under_rst", 0),
        # Reachable corners that MUST NOT be falsely excluded (3):
        CoveragePoint(
            "u.sv",
            60,
            1,
            "branch",
            "top.u",
            "u_mod",
            "push_i && pop_i && !fifo_empty && !fifo_full",
            0,
        ),
        CoveragePoint("u.sv", 70, 1, "expr", "top.u", "u_mod", "almost_full_o", 0),
        CoveragePoint("u.sv", 80, 1, "branch", "top.u", "u_mod", "default: partial_e", 0),
    ]
    contract = BlockContract(
        block_name="u_mod",
        parameters=[
            ParameterBound("ENABLE_OPT", "0", min_val=0, max_val=0),
            ParameterBound("FIFO_DEPTH", "16", min_val=16, max_val=16),
            ParameterBound("BAUD_DIV", "[4, 255]", min_val=4, max_val=255),
        ],
        enums=[
            EnumDefinition("drain_e", bit_width=1, members=("A", "B")),
            EnumDefinition("partial_e", bit_width=2, members=("P0", "P1", "P2")),
        ],
    )
    report = classify_holes(_make_db(points), contract, threshold_tau=10)
    self.assertEqual(len(report.macro_clusters), 0)
    self.assertEqual(len(report.formal_exclusions), 6)
    self.assertEqual(len(report.micro_tests), 3)

    excl_classes = {c.invariant_class for c in report.formal_exclusions}
    self.assertEqual(
        excl_classes,
        {
            "COMPILE_TIME_PARAM_TIEOFF",
            "EXHAUSTIVE_ENUM_DEFAULT",
            "MUTUALLY_EXCLUSIVE_STATES",
            "COUNTER_OR_ADDR_MSB_BOUND",
            "RESET_OR_STATIC_TIEOFF",
        },
    )
    micro_comments = {c.points[0].comment for c in report.micro_tests}
    self.assertEqual(
        micro_comments,
        {
            "push_i && pop_i && !fifo_empty && !fifo_full",
            "almost_full_o",
            "default: partial_e",
        },
    )
    for c in report.formal_exclusions:
      self.assertEqual(c.regime, REGIME_MICRO)
      self.assertEqual(c.action, ACTION_FORMAL_EXCLUSION)
    for c in report.micro_tests:
      self.assertEqual(c.regime, REGIME_MICRO)
      self.assertEqual(c.action, ACTION_MICRO_TEST)

  def test_callable_reasoner_hook_and_strict_soundness_guard(self) -> None:
    pt = CoveragePoint(
        "u.sv", 70, 1, "expr", "top.u", "u_mod", "almost_full_o", 0
    )
    db = _make_db([pt])
    contract = BlockContract(block_name="u_mod")

    # Provider attempts speculative exclusion without proof -> guard blocks it.
    def unbacked_provider(prompt: str, context: dict[str, object]) -> str:
      del prompt, context
      return json.dumps({
          "root_cause": "custom reasoner root cause",
          "recommendation": "custom directed micro-test",
          "is_unreachable": True,
          "proof_justification": "",
      })

    report = classify_holes(
        db,
        contract,
        threshold_tau=10,
        reasoner=CallableReasoner(unbacked_provider, strict_soundness=True),
    )
    self.assertEqual(len(report.formal_exclusions), 0)
    self.assertEqual(len(report.micro_tests), 1)
    self.assertEqual(
        report.micro_tests[0].recommendation, "custom directed micro-test"
    )

    # Failing provider falls back cleanly to HeuristicReasoner.
    def broken_provider(prompt: str, context: dict[str, object]) -> str:
      del prompt, context
      raise RuntimeError("offline")

    report_fb = classify_holes(
        db,
        contract,
        threshold_tau=10,
        reasoner=CallableReasoner(broken_provider),
    )
    self.assertEqual(len(report_fb.micro_tests), 1)

  def test_early_exit_stop_gate_produces_empty_triage(self) -> None:
    db = CoverageDatabase(
        source_path="clean.dat",
        source_format="verilator_dat",
        stop_gate=STOP_GATE_EARLY_EXIT,
    )
    report = classify_holes(db)
    self.assertEqual(report.stop_gate, STOP_GATE_EARLY_EXIT)
    self.assertEqual(report.macro_clusters, [])
    self.assertEqual(report.micro_tests, [])
    self.assertEqual(report.formal_exclusions, [])


if __name__ == "__main__":
  unittest.main()
