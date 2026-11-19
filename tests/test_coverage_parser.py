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

"""Tests for coverage_parser: Verilator, JSON, text, scoping, stop gates, digest."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from rtl_cov_closure.coverage_parser import (
    build_agent_digest,
    estimate_token_count,
    matches_block_scope,
    normalize_module_name,
    parse_coverage,
)
from rtl_cov_closure.models import (
    CoverageDatabase,
    MetricBreakdown,
    ModuleCoverage,
    STOP_GATE_EARLY_EXIT,
    STOP_GATE_NOMATCH,
    STOP_GATE_PROCEED,
)


def _verilator_line(
    page: str,
    metric: str,
    src_file: str,
    line: int,
    hier: str,
    comment: str,
    hits: int,
) -> str:
  payload = "\x01".join([
      f"f\x02{src_file}",
      f"l\x02{line}",
      "n\x024",
      f"t\x02{metric}",
      f"page\x02{page}",
      f"o\x02{comment}",
      f"h\x02{hier}",
  ])
  return f"C '{payload}' {hits}"


class CoverageParserTest(unittest.TestCase):

  def test_verilator_dat_parsing_and_suffix_stripping(self) -> None:
    content = "\n".join([
        "# SystemC::Coverage-3",
        _verilator_line(
            "v_line/prim_fifo__W8_D32",
            "line",
            "prim_fifo.sv",
            12,
            "TOP.u_sys.u_fifo",
            "push_ok",
            42,
        ),
        _verilator_line(
            "v_branch/prim_fifo__W8_D32",
            "branch",
            "prim_fifo.sv",
            18,
            "TOP.u_sys.u_fifo",
            "fifo_full",
            0,
        ),
        _verilator_line(
            "v_toggle/fifo_ctrl",
            "toggle",
            "fifo_ctrl.sv",
            9,
            "TOP.u_sys.u_fifo_ctrl",
            "stall_i",
            10,
        ),
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
      dat_path = Path(tmpdir) / "coverage.dat"
      dat_path.write_text(content + "\n", encoding="utf-8")

      db = parse_coverage(dat_path)
      self.assertEqual(db.source_format, "verilator_dat")
      self.assertEqual(db.stop_gate, STOP_GATE_PROCEED)
      self.assertEqual(db.total_points, 3)
      self.assertEqual(db.covered_points, 2)
      self.assertEqual(db.uncovered_points, 1)
      self.assertIn("prim_fifo", db.modules)
      self.assertIn("fifo_ctrl", db.modules)
      self.assertEqual(normalize_module_name("prim_fifo__W8_D32"), "prim_fifo")

  def test_block_scoping_zero_cross_block_bleed(self) -> None:
    self.assertTrue(matches_block_scope("fifo", "TOP.u_sys.fifo", "fifo"))
    self.assertTrue(
        matches_block_scope("sub_cell", "TOP.u_uart.sub_cell", "u_uart")
    )
    # Exact segment matching must prevent substring bleed into sibling blocks.
    self.assertFalse(
        matches_block_scope("fifo_ctrl", "TOP.u_sys.fifo_ctrl", "fifo")
    )
    self.assertFalse(
        matches_block_scope("my_fifo", "TOP.u_sys.my_fifo", "fifo")
    )

    content = "\n".join([
        "# SystemC::Coverage-3",
        _verilator_line(
            "v_line/fifo", "line", "fifo.sv", 10, "TOP.u_sys.fifo", "a", 5
        ),
        _verilator_line(
            "v_line/fifo_ctrl",
            "line",
            "fifo_ctrl.sv",
            20,
            "TOP.u_sys.fifo_ctrl",
            "b",
            0,
        ),
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
      dat_path = Path(tmpdir) / "cov.dat"
      dat_path.write_text(content + "\n", encoding="utf-8")

      scoped = parse_coverage(dat_path, block="fifo")
      self.assertEqual(list(scoped.modules.keys()), ["fifo"])
      self.assertEqual(scoped.stop_gate, STOP_GATE_EARLY_EXIT)
      self.assertEqual(scoped.overall_pct, 100.0)

      nomatch = parse_coverage(dat_path, block="nonexistent_block")
      self.assertEqual(nomatch.stop_gate, STOP_GATE_NOMATCH)
      self.assertEqual(nomatch.total_points, 0)

  def test_json_and_text_summary_parsers(self) -> None:
    json_payload = {
        "modules": [
            {
                "module": "uart_rx",
                "hierarchy": "top.u_uart_rx",
                "metrics": {
                    "line": {"covered": 18, "total": 20},
                    "branch": {"covered": 9, "total": 10},
                },
            }
        ]
    }
    text_table = "\n".join([
        "SCORE  | LINE   | BRANCH | TOGGLE | FSM   | NAME",
        "-------+--------+--------+--------+-------+----------------",
        " 90.00 | 18/20  | 9/10   | 45/50  | 4/4   | top.u_uart_rx",
        "100.00 | 10/10  | 4/4    | 20/20  | 2/2   | top.u_baud_gen",
    ])
    with tempfile.TemporaryDirectory() as tmpdir:
      jpath = Path(tmpdir) / "summary.json"
      jpath.write_text(json.dumps(json_payload), encoding="utf-8")
      jdb = parse_coverage(jpath)
      self.assertEqual(jdb.source_format, "summary_json")
      self.assertEqual(jdb.covered_points, 27)
      self.assertEqual(jdb.total_points, 30)
      self.assertEqual(jdb.uncovered_points, 3)

      tpath = Path(tmpdir) / "summary.txt"
      tpath.write_text(text_table + "\n", encoding="utf-8")
      tdb = parse_coverage(tpath)
      self.assertEqual(tdb.source_format, "summary_text")
      self.assertEqual(len(tdb.modules), 2)
      self.assertEqual(tdb.modules["u_uart_rx"].uncovered_points, 8)
      self.assertEqual(tdb.modules["u_baud_gen"].uncovered_points, 0)

      # Scoped 100% module triggers EARLY_EXIT_100_PERCENT.
      tdb_baud = parse_coverage(tpath, block="u_baud_gen")
      self.assertEqual(tdb_baud.stop_gate, STOP_GATE_EARLY_EXIT)

  def test_agent_digest_strictly_under_200_tokens_at_scale(self) -> None:
    modules: dict[str, ModuleCoverage] = {}
    for idx in range(500):
      mod_name = f"subsystem_datapath_pipeline_stage_controller_unit_{idx:04d}"
      modules[mod_name] = ModuleCoverage(
          module=mod_name,
          hierarchy=f"top.u_sub.{mod_name}",
          total_points=200,
          covered_points=120 + (idx % 50),
          metrics={
              "line": MetricBreakdown(covered=40, total=50),
              "branch": MetricBreakdown(covered=30, total=50),
              "cond": MetricBreakdown(covered=25, total=50),
              "toggle": MetricBreakdown(covered=25, total=50),
              "fsm": MetricBreakdown(covered=10, total=10),
          },
      )
    large_db = CoverageDatabase(
        source_path="synthetic_500_mods.dat",
        source_format="verilator_dat",
        modules=modules,
        stop_gate=STOP_GATE_PROCEED,
    )
    digest = build_agent_digest(large_db, top_k=10, max_tokens=200)
    serialized = json.dumps(digest, separators=(",", ":"))
    tok_count = estimate_token_count(serialized)
    self.assertLess(tok_count, 200)
    self.assertEqual(digest["modules"], 500)
    self.assertEqual(digest["gate"], STOP_GATE_PROCEED)


if __name__ == "__main__":
  unittest.main()
