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

"""Tests for sva_generator, exclusion_generator, and report_generator."""

from __future__ import annotations

import unittest

from rtl_cov_closure.exclusion_generator import (
    build_exclusion_audit,
    generate_exclusions,
)
from rtl_cov_closure.models import (
    ACTION_FORMAL_EXCLUSION,
    ACTION_MICRO_TEST,
    BlockContract,
    CoveragePoint,
    HoleCluster,
    MetricBreakdown,
    REGIME_MICRO,
    STOP_GATE_PROCEED,
    SpecInvariant,
    TriageReport,
)
from rtl_cov_closure.report_generator import generate_closure_report
from rtl_cov_closure.sva_generator import generate_sva_bind


class GeneratorsTest(unittest.TestCase):

  def _sample_report_and_contract(self) -> tuple[TriageReport, BlockContract]:
    micro_pt = CoveragePoint(
        "fifo.sv", 55, 1, "expr", "top.u_fifo", "fifo", "almost_full_o", 0
    )
    excl_pt = CoveragePoint(
        "fifo.sv", 90, 1, "toggle", "top.u_fifo", "fifo", "dbg_addr_i[15:4]", 0
    )
    report = TriageReport(
        block_name="fifo",
        threshold_tau=10,
        stop_gate=STOP_GATE_PROCEED,
        total_points=20,
        covered_points=18,
        uncovered_points=2,
        baseline_pct=90.0,
        micro_tests=[
            HoleCluster(
                cluster_id="MICRO-001",
                module="fifo",
                regime=REGIME_MICRO,
                bucket="CORNER_CASE",
                action=ACTION_MICRO_TEST,
                root_cause="Reachable watermark corner",
                points=[micro_pt],
                recommendation="Drive 15 consecutive pushes.",
            )
        ],
        formal_exclusions=[
            HoleCluster(
                cluster_id="EXCL-002",
                module="fifo",
                regime=REGIME_MICRO,
                bucket="STRUCTURAL_INVARIANT",
                action=ACTION_FORMAL_EXCLUSION,
                root_cause="Unused upper address bits",
                points=[excl_pt],
                invariant_class="COUNTER_OR_ADDR_MSB_BOUND",
                proof_justification="FIFO_DEPTH=16 uses only bits [3:0].",
            )
        ],
        metric_totals={
            "expr": MetricBreakdown(covered=9, total=10),
            "toggle": MetricBreakdown(covered=9, total=10),
        },
    )
    contract = BlockContract(
        block_name="fifo",
        invariants=[
            SpecInvariant(
                name="no_full_and_empty",
                expression="fifo_full_o && fifo_empty_o",
                category="MUTUALLY_EXCLUSIVE_STATES",
                rationale="FIFO cannot be simultaneously full and empty.",
            )
        ],
    )
    return report, contract

  def test_sva_bind_generation(self) -> None:
    report, contract = self._sample_report_and_contract()
    sva = generate_sva_bind(report, contract)
    self.assertIn("Copyright 2026 Google LLC", sva)
    self.assertIn("module fifo_cov_sva", sva)
    self.assertIn("cover property (@(posedge clk_i) disable iff (!rst_ni) (almost_full_o))", sva)
    self.assertIn(
        "assert property (@(posedge clk_i) disable iff (!rst_ni) (!(fifo_full_o && fifo_empty_o)))",
        sva,
    )
    self.assertIn("bind fifo fifo_cov_sva u_fifo_cov_sva", sva)

  def test_exclusion_generation_and_audit_manifest(self) -> None:
    report, _ = self._sample_report_and_contract()
    el_text = generate_exclusions(report)
    self.assertIn("Formal Coverage Exclusion File (.el)", el_text)
    self.assertIn("INSTANCE: top.u_fifo", el_text)
    self.assertIn("COUNTER_OR_ADDR_MSB_BOUND", el_text)
    self.assertIn('Toggle dbg_addr_i[15:4] "net dbg_addr_i[15:4]"', el_text)

    audit = build_exclusion_audit(report)
    self.assertEqual(audit["total_excluded_points"], 1)
    self.assertEqual(
        audit["by_invariant_class"]["COUNTER_OR_ADDR_MSB_BOUND"], 1
    )

  def test_markdown_closure_report(self) -> None:
    report, contract = self._sample_report_and_contract()
    md = generate_closure_report(
        report, contract, digest_tokens=88, artifacts=["cov_sva_bind.sv"]
    )
    self.assertIn("# RTL Coverage Closure Report: `fifo`", md)
    self.assertIn("90.00%", md)
    self.assertIn("95.00%", md)
    self.assertIn("88 tokens", md)
    self.assertIn("COUNTER_OR_ADDR_MSB_BOUND", md)
    self.assertIn("cov_sva_bind.sv", md)


if __name__ == "__main__":
  unittest.main()
