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

"""Specification-Grounded Adaptive Triage and Formal Invariant Exclusion Synthesis for RTL Coverage Closure."""

from __future__ import annotations

from rtl_cov_closure.coverage_parser import (
    build_agent_digest,
    estimate_token_count,
    parse_coverage,
    parse_summary_json,
    parse_summary_text,
    parse_verilator_dat,
)
from rtl_cov_closure.exclusion_generator import (
    build_exclusion_audit,
    generate_exclusions,
)
from rtl_cov_closure.hole_classifier import classify_holes
from rtl_cov_closure.llm_adapter import (
    CallableReasoner,
    CoverageReasoner,
    HeuristicReasoner,
    ReasonerRequest,
    ReasonerResponse,
)
from rtl_cov_closure.models import (
    BlockContract,
    CoverageDatabase,
    CoveragePoint,
    EnumDefinition,
    HoleCluster,
    MetricBreakdown,
    ModuleCoverage,
    OperatingMode,
    ParameterBound,
    SpecInvariant,
    TriageReport,
)
from rtl_cov_closure.report_generator import generate_closure_report
from rtl_cov_closure.spec_extractor import extract_contract
from rtl_cov_closure.sva_generator import generate_sva_bind

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "BlockContract",
    "CallableReasoner",
    "CoverageDatabase",
    "CoveragePoint",
    "CoverageReasoner",
    "EnumDefinition",
    "HeuristicReasoner",
    "HoleCluster",
    "MetricBreakdown",
    "ModuleCoverage",
    "OperatingMode",
    "ParameterBound",
    "ReasonerRequest",
    "ReasonerResponse",
    "SpecInvariant",
    "TriageReport",
    "build_agent_digest",
    "build_exclusion_audit",
    "classify_holes",
    "estimate_token_count",
    "extract_contract",
    "generate_closure_report",
    "generate_exclusions",
    "generate_sva_bind",
    "parse_coverage",
    "parse_summary_json",
    "parse_summary_text",
    "parse_verilator_dat",
]
