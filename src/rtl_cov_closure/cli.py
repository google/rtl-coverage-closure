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

"""Command-line interface (`rtl-cov-closure`) for RTL coverage closure."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from rtl_cov_closure.coverage_parser import (
    build_agent_digest,
    estimate_token_count,
    parse_coverage,
)
from rtl_cov_closure.exclusion_generator import (
    build_exclusion_audit,
    generate_exclusions,
)
from rtl_cov_closure.hole_classifier import classify_holes
from rtl_cov_closure.report_generator import generate_closure_report
from rtl_cov_closure.spec_extractor import extract_contract
from rtl_cov_closure.sva_generator import generate_sva_bind


def _add_common_cov_args(parser: argparse.ArgumentParser) -> None:
  parser.add_argument(
      "--coverage",
      required=True,
      help="Path to Verilator coverage.dat, JSON summary, or text report.",
  )
  parser.add_argument(
      "--format",
      default="auto",
      choices=["auto", "verilator", "json", "text"],
      help="Coverage input format (default: auto).",
  )
  parser.add_argument(
      "--block",
      default=None,
      help="Optional exact module or hierarchy block scope filter.",
  )


def _add_triage_args(parser: argparse.ArgumentParser) -> None:
  parser.add_argument(
      "--spec",
      action="append",
      default=[],
      help="Path to Markdown/text specification file (repeatable).",
  )
  parser.add_argument(
      "--rtl",
      action="append",
      default=[],
      help="Path to SystemVerilog RTL file (repeatable).",
  )
  parser.add_argument(
      "--threshold",
      type=int,
      default=10,
      help="Dual-regime Macro-Clustering vs. Micro-Surgery threshold tau.",
  )


def _cmd_digest(args: argparse.Namespace) -> int:
  db = parse_coverage(args.coverage, fmt=args.format, block=args.block)
  digest = build_agent_digest(
      db, top_k=args.top_k, max_tokens=args.max_tokens
  )
  compact = json.dumps(digest, separators=(",", ":"))
  if args.output:
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(compact + "\n", encoding="utf-8")
  print(compact)
  return 0


def _cmd_triage(args: argparse.Namespace) -> int:
  db = parse_coverage(args.coverage, fmt=args.format, block=args.block)
  block_name = args.block or (
      next(iter(sorted(db.modules))) if db.modules else "design"
  )
  contract = extract_contract(
      block_name=block_name, spec_paths=args.spec, rtl_paths=args.rtl
  )
  report = classify_holes(
      db, contract, threshold_tau=args.threshold, rtl_paths=args.rtl
  )
  rendered = json.dumps(report.to_dict(), indent=2)
  if args.output:
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered + "\n", encoding="utf-8")
  else:
    print(rendered)
  return 0


def _cmd_gen_sva(args: argparse.Namespace) -> int:
  db = parse_coverage(args.coverage, fmt=args.format, block=args.block)
  block_name = args.block or (
      next(iter(sorted(db.modules))) if db.modules else "design"
  )
  contract = extract_contract(
      block_name=block_name, spec_paths=args.spec, rtl_paths=args.rtl
  )
  report = classify_holes(
      db, contract, threshold_tau=args.threshold, rtl_paths=args.rtl
  )
  sva_text = generate_sva_bind(
      report, contract, clk_signal=args.clk, rst_n_signal=args.rst
  )
  if args.output:
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(sva_text, encoding="utf-8")
  else:
    print(sva_text)
  return 0


def _cmd_gen_el(args: argparse.Namespace) -> int:
  db = parse_coverage(args.coverage, fmt=args.format, block=args.block)
  block_name = args.block or (
      next(iter(sorted(db.modules))) if db.modules else "design"
  )
  contract = extract_contract(
      block_name=block_name, spec_paths=args.spec, rtl_paths=args.rtl
  )
  report = classify_holes(
      db, contract, threshold_tau=args.threshold, rtl_paths=args.rtl
  )
  el_text = generate_exclusions(report)
  if args.output:
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(el_text, encoding="utf-8")
  else:
    print(el_text)
  if args.audit_json:
    audit_path = Path(args.audit_json)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    audit_path.write_text(
        json.dumps(build_exclusion_audit(report), indent=2) + "\n",
        encoding="utf-8",
    )
  return 0


def _cmd_run_pipeline(args: argparse.Namespace) -> int:
  out_dir = Path(args.out_dir)
  out_dir.mkdir(parents=True, exist_ok=True)

  db = parse_coverage(args.coverage, fmt=args.format, block=args.block)
  digest = build_agent_digest(db)
  digest_compact = json.dumps(digest, separators=(",", ":"))
  digest_tokens = estimate_token_count(digest_compact)

  block_name = args.block or (
      next(iter(sorted(db.modules))) if db.modules else "design"
  )
  contract = extract_contract(
      block_name=block_name, spec_paths=args.spec, rtl_paths=args.rtl
  )
  report = classify_holes(
      db, contract, threshold_tau=args.threshold, rtl_paths=args.rtl
  )
  sva_text = generate_sva_bind(
      report, contract, clk_signal=args.clk, rst_n_signal=args.rst
  )
  el_text = generate_exclusions(report)
  audit = build_exclusion_audit(report)

  artifact_names = [
      "agent_digest.json",
      "block_contract.json",
      "triage_report.json",
      "cov_sva_bind.sv",
      "formal_exclusions.el",
      "exclusions_audit.json",
      "Closure_Report.md",
  ]
  report_md = generate_closure_report(
      report, contract, digest_tokens=digest_tokens, artifacts=artifact_names
  )

  (out_dir / "agent_digest.json").write_text(
      digest_compact + "\n", encoding="utf-8"
  )
  (out_dir / "block_contract.json").write_text(
      json.dumps(contract.to_dict(), indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "triage_report.json").write_text(
      json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "cov_sva_bind.sv").write_text(sva_text, encoding="utf-8")
  (out_dir / "formal_exclusions.el").write_text(el_text, encoding="utf-8")
  (out_dir / "exclusions_audit.json").write_text(
      json.dumps(audit, indent=2) + "\n", encoding="utf-8"
  )
  (out_dir / "Closure_Report.md").write_text(report_md, encoding="utf-8")

  summary = {
      "stop_gate": report.stop_gate,
      "block_name": report.block_name,
      "baseline_pct": report.baseline_pct,
      "effective_pct_with_exclusions": report.effective_pct_with_exclusions,
      "macro_clusters": len(report.macro_clusters),
      "micro_tests": len(report.micro_tests),
      "formal_exclusions": report.excluded_point_count,
      "digest_tokens": digest_tokens,
      "out_dir": str(out_dir),
  }
  print(json.dumps(summary, indent=2))
  return 0


def build_parser() -> argparse.ArgumentParser:
  """Constructs the top-level rtl-cov-closure CLI parser."""
  parser = argparse.ArgumentParser(
      prog="rtl-cov-closure",
      description=(
          "Specification-grounded adaptive triage, non-invasive SVA "
          "bind synthesis, and formal invariant exclusion generation."
      ),
  )
  subparsers = parser.add_subparsers(dest="command", required=True)

  p_digest = subparsers.add_parser(
      "digest", help="Emit a compact <200-token agent_digest.json summary."
  )
  _add_common_cov_args(p_digest)
  p_digest.add_argument("--top-k", type=int, default=5)
  p_digest.add_argument("--max-tokens", type=int, default=200)
  p_digest.add_argument("--output", default=None)
  p_digest.set_defaults(func=_cmd_digest)

  p_triage = subparsers.add_parser(
      "triage", help="Run adaptive Macro-Clustering / Micro-Surgery triage."
  )
  _add_common_cov_args(p_triage)
  _add_triage_args(p_triage)
  p_triage.add_argument("--output", default=None)
  p_triage.set_defaults(func=_cmd_triage)

  p_sva = subparsers.add_parser(
      "gen-sva", help="Generate non-invasive SystemVerilog SVA bind file."
  )
  _add_common_cov_args(p_sva)
  _add_triage_args(p_sva)
  p_sva.add_argument("--clk", default="clk_i")
  p_sva.add_argument("--rst", default="rst_ni")
  p_sva.add_argument("--output", default=None)
  p_sva.set_defaults(func=_cmd_gen_sva)

  p_el = subparsers.add_parser(
      "gen-el", help="Generate formal .el exclusions with proof audit."
  )
  _add_common_cov_args(p_el)
  _add_triage_args(p_el)
  p_el.add_argument("--output", default=None)
  p_el.add_argument("--audit-json", default=None)
  p_el.set_defaults(func=_cmd_gen_el)

  p_pipe = subparsers.add_parser(
      "run-pipeline",
      help="Run full end-to-end RTL coverage closure pipeline and emit Closure_Report.md.",
  )
  _add_common_cov_args(p_pipe)
  _add_triage_args(p_pipe)
  p_pipe.add_argument("--clk", default="clk_i")
  p_pipe.add_argument("--rst", default="rst_ni")
  p_pipe.add_argument("--out-dir", required=True)
  p_pipe.set_defaults(func=_cmd_run_pipeline)

  return parser


def main(argv: Sequence[str] | None = None) -> int:
  parser = build_parser()
  args = parser.parse_args(argv)
  return int(args.func(args))


if __name__ == "__main__":
  sys.exit(main())
