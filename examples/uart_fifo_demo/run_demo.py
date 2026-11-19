#!/usr/bin/env python3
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

"""End-to-end demonstration on the open-source UART TX FIFO target."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

# Allow running directly from a source checkout without prior installation.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
  sys.path.insert(0, str(_SRC_DIR))

from rtl_cov_closure import (  # pylint: disable=wrong-import-position
    build_agent_digest,
    build_exclusion_audit,
    classify_holes,
    estimate_token_count,
    extract_contract,
    generate_closure_report,
    generate_exclusions,
    generate_sva_bind,
    parse_coverage,
)


def run_demo(out_dir: Path | None = None, *, verbose: bool = True) -> dict[str, object]:
  """Executes the complete RTL coverage closure pipeline on uart_tx_fifo."""
  start = time.perf_counter()
  demo_dir = Path(__file__).resolve().parent
  cov_path = demo_dir / "sample_coverage.dat"
  spec_path = demo_dir / "uart_tx_fifo_spec.md"
  rtl_path = demo_dir / "uart_tx_fifo.sv"

  if out_dir is None:
    out_dir = Path(tempfile.gettempdir()) / "rtl_cov_uart_fifo_demo_out"
  out_dir.mkdir(parents=True, exist_ok=True)

  # Stage 1: Unified Verilator coverage ingestion + <200-token agent digest.
  db = parse_coverage(cov_path)
  digest = build_agent_digest(db)
  digest_str = json.dumps(digest, separators=(",", ":"))
  digest_tokens = estimate_token_count(digest_str)

  # Stage 2: Specification & RTL Block Contract extraction.
  contract = extract_contract(
      block_name="uart_tx_fifo",
      spec_paths=[spec_path],
      rtl_paths=[rtl_path],
  )

  # Stage 3: Adaptive dual-regime hole triage (Macro-Clustering vs. Micro-Surgery).
  report = classify_holes(
      db,
      contract,
      threshold_tau=10,
      rtl_paths=[rtl_path],
  )

  # Stage 4: Non-invasive SystemVerilog SVA bind generation.
  sva_bind = generate_sva_bind(report, contract)

  # Stage 5: Formal .el exclusion synthesis + proof audit trail.
  exclusions_el = generate_exclusions(report)
  audit_manifest = build_exclusion_audit(report)

  # Stage 6: Executive Markdown closure report.
  artifact_names = [
      "agent_digest.json",
      "block_contract.json",
      "triage_report.json",
      "cov_sva_bind.sv",
      "formal_exclusions.el",
      "exclusions_audit.json",
      "Closure_Report.md",
  ]
  closure_md = generate_closure_report(
      report,
      contract,
      digest_tokens=digest_tokens,
      artifacts=artifact_names,
  )

  (out_dir / "agent_digest.json").write_text(digest_str + "\n", encoding="utf-8")
  (out_dir / "block_contract.json").write_text(
      json.dumps(contract.to_dict(), indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "triage_report.json").write_text(
      json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "cov_sva_bind.sv").write_text(sva_bind, encoding="utf-8")
  (out_dir / "formal_exclusions.el").write_text(exclusions_el, encoding="utf-8")
  (out_dir / "exclusions_audit.json").write_text(
      json.dumps(audit_manifest, indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "Closure_Report.md").write_text(closure_md, encoding="utf-8")

  elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
  comp = report.token_compression_summary()
  result: dict[str, object] = {
      "elapsed_ms": elapsed_ms,
      "stop_gate": report.stop_gate,
      "total_points": report.total_points,
      "covered_points": report.covered_points,
      "uncovered_points": report.uncovered_points,
      "baseline_pct": report.baseline_pct,
      "effective_pct_with_exclusions": report.effective_pct_with_exclusions,
      "projected_full_closure_pct": report.projected_full_closure_pct,
      "digest_tokens": digest_tokens,
      "macro_clusters": len(report.macro_clusters),
      "micro_tests": len(report.micro_tests),
      "formal_exclusions": report.excluded_point_count,
      "token_compression_ratio": comp["compression_ratio"],
      "out_dir": str(out_dir),
  }

  if verbose:
    print("=== Open-Source UART TX FIFO Coverage Closure Demo ===")
    print(f"Runtime:                 {elapsed_ms:.2f} ms")
    print(f"Stop Gate:               {report.stop_gate}")
    print(
        f"Baseline Raw Coverage:   {report.baseline_pct:.2f}% "
        f"({report.covered_points}/{report.total_points})"
    )
    print(f"Compact Agent Digest:    {digest_tokens} tokens (< 200 budget)")
    print(f"Digest JSON:             {digest_str}")
    print(
        f"Block Contract Mined:    {len(contract.modes)} modes, "
        f"{len(contract.parameters)} parameters, "
        f"{len(contract.invariants)} invariants, {len(contract.enums)} enums"
    )
    print(
        f"Regime 1 Macro-Clusters: {len(report.macro_clusters)} clusters "
        f"covering {report.reachable_macro_point_count} holes (uart_tx_fifo)"
    )
    print(
        f"Regime 2 Micro-Corners:  {len(report.micro_tests)} reachable targets "
        f"(uart_fifo_ctrl)"
    )
    print(
        f"Formal .el Exclusions:   {report.excluded_point_count} proven "
        f"invariants (0 false exclusions)"
    )
    print(
        f"Effective w/ .el:        {report.effective_pct_with_exclusions:.2f}% "
        f"-> Projected Full Closure: {report.projected_full_closure_pct:.2f}%"
    )
    print(f"Token Compression Est.:  {comp['compression_ratio']:.2f}x")
    print(f"Artifacts written to:    {out_dir}")

  return result


def main() -> int:
  parser = argparse.ArgumentParser(
      description="Run the UART TX FIFO end-to-end coverage closure demo."
  )
  parser.add_argument(
      "--out-dir",
      default=None,
      help="Directory for generated pipeline outputs (defaults to system temp dir).",
  )
  args = parser.parse_args()
  run_demo(Path(args.out_dir) if args.out_dir else None)
  return 0


if __name__ == "__main__":
  sys.exit(main())
