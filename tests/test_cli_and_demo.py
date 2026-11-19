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

"""End-to-end tests for the rtl-cov-closure CLI and the UART TX FIFO demo."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

from rtl_cov_closure.cli import main as cli_main
from rtl_cov_closure.coverage_parser import estimate_token_count


_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEMO_DIR = _REPO_ROOT / "examples" / "uart_fifo_demo"


class CliAndDemoTest(unittest.TestCase):

  def test_cli_subcommands_end_to_end(self) -> None:
    cov = str(_DEMO_DIR / "sample_coverage.dat")
    spec = str(_DEMO_DIR / "uart_tx_fifo_spec.md")
    rtl = str(_DEMO_DIR / "uart_tx_fifo.sv")

    with tempfile.TemporaryDirectory() as tmpdir:
      out_root = Path(tmpdir)

      # 1. digest
      digest_out = out_root / "agent_digest.json"
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = cli_main(["digest", "--coverage", cov, "--output", str(digest_out)])
      self.assertEqual(rc, 0)
      digest_text = digest_out.read_text(encoding="utf-8").strip()
      self.assertLess(estimate_token_count(digest_text), 200)
      digest_obj = json.loads(digest_text)
      self.assertEqual(digest_obj["gate"], "PROCEED")

      # 2. digest with NOMATCH --block stop gate
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = cli_main(["digest", "--coverage", cov, "--block", "no_such_blk"])
      self.assertEqual(rc, 0)
      self.assertEqual(json.loads(buf.getvalue())["gate"], "NOMATCH")

      # 3. triage
      triage_out = out_root / "triage.json"
      rc = cli_main([
          "triage",
          "--coverage",
          cov,
          "--spec",
          spec,
          "--rtl",
          rtl,
          "--output",
          str(triage_out),
      ])
      self.assertEqual(rc, 0)
      triage_obj = json.loads(triage_out.read_text(encoding="utf-8"))
      self.assertEqual(triage_obj["excluded_point_count"], 6)
      self.assertEqual(len(triage_obj["micro_tests"]), 2)
      self.assertGreaterEqual(len(triage_obj["macro_clusters"]), 4)

      # 4. gen-sva
      sva_out = out_root / "bind.sv"
      rc = cli_main([
          "gen-sva",
          "--coverage",
          cov,
          "--spec",
          spec,
          "--rtl",
          rtl,
          "--output",
          str(sva_out),
      ])
      self.assertEqual(rc, 0)
      sva_txt = sva_out.read_text(encoding="utf-8")
      self.assertIn("cover property", sva_txt)
      self.assertIn("assert property", sva_txt)
      self.assertIn("bind uart_fifo_ctrl", sva_txt)

      # 5. gen-el
      el_out = out_root / "excl.el"
      audit_out = out_root / "audit.json"
      rc = cli_main([
          "gen-el",
          "--coverage",
          cov,
          "--spec",
          spec,
          "--rtl",
          rtl,
          "--output",
          str(el_out),
          "--audit-json",
          str(audit_out),
      ])
      self.assertEqual(rc, 0)
      self.assertIn("CHECKSUM:", el_out.read_text(encoding="utf-8"))
      self.assertEqual(
          json.loads(audit_out.read_text(encoding="utf-8"))[
              "total_excluded_points"
          ],
          6,
      )

      # 6. run-pipeline
      pipe_dir = out_root / "pipeline_out"
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        rc = cli_main([
            "run-pipeline",
            "--coverage",
            cov,
            "--spec",
            spec,
            "--rtl",
            rtl,
            "--out-dir",
            str(pipe_dir),
        ])
      self.assertEqual(rc, 0)
      for expected in (
          "agent_digest.json",
          "block_contract.json",
          "triage_report.json",
          "cov_sva_bind.sv",
          "formal_exclusions.el",
          "exclusions_audit.json",
          "Closure_Report.md",
      ):
        self.assertTrue((pipe_dir / expected).is_file(), f"Missing {expected}")

  def test_uart_fifo_demo_end_to_end(self) -> None:
    demo_script = _DEMO_DIR / "run_demo.py"
    spec = importlib.util.spec_from_file_location("uart_demo", demo_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with tempfile.TemporaryDirectory() as tmpdir:
      result = mod.run_demo(Path(tmpdir), verbose=False)
      self.assertLess(result["elapsed_ms"], 2000.0)
      self.assertLess(result["digest_tokens"], 200)
      self.assertEqual(result["stop_gate"], "PROCEED")
      self.assertEqual(result["formal_exclusions"], 6)
      self.assertEqual(result["micro_tests"], 2)
      self.assertEqual(result["projected_full_closure_pct"], 100.0)
      self.assertTrue((Path(tmpdir) / "Closure_Report.md").is_file())


if __name__ == "__main__":
  unittest.main()
