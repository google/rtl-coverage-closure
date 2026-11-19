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

"""Provider-agnostic reasoner interface for RTL coverage triage."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import json
from typing import Any, Callable


@dataclass(frozen=True)
class ReasonerRequest:
  """Compact, token-budgeted context passed to a CoverageReasoner."""

  task_type: str  # "macro_recipe" or "micro_triage"
  module: str
  bucket: str
  holes_summary: list[dict[str, Any]] = field(default_factory=list)
  contract_summary: dict[str, Any] = field(default_factory=dict)
  rtl_snippet: str = ""
  deterministic_hint: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReasonerResponse:
  """Structured reasoning output returned by a CoverageReasoner."""

  root_cause: str
  recommendation: str
  is_unreachable: bool | None = None
  invariant_class: str | None = None
  proof_justification: str | None = None
  confidence: str = "HIGH"


class CoverageReasoner(ABC):
  """Abstract provider-agnostic interface for coverage closure reasoning.

  Implementations may run fully offline (HeuristicReasoner) or wrap any
  external or local LLM backend (via CallableReasoner or a custom subclass)
  without coupling the framework to any proprietary service or model family.
  """

  @abstractmethod
  def analyze_macro_cluster(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    """Synthesizes a root-cause stimulus recipe for a macro hole cluster."""

  @abstractmethod
  def analyze_micro_hole(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    """Evaluates an isolated micro-surgery hole for corner stimulus vs. proof."""


class HeuristicReasoner(CoverageReasoner):
  """Deterministic, zero-dependency offline reasoner grounded in BlockContract."""

  def analyze_macro_cluster(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    hint = request.deterministic_hint
    bucket = request.bucket
    mod = request.module
    count = len(request.holes_summary)

    if bucket == "MODE_CONTROL":
      mode_name = hint.get("mode_name", "inactive operating mode")
      signals = hint.get("signals", [])
      sig_str = ", ".join(signals) if signals else mode_name
      return ReasonerResponse(
          root_cause=(
              f"Operating mode '{mode_name}' ({sig_str}) is unexercised in "
              f"module '{mod}' ({count} correlated holes)."
          ),
          recommendation=(
              f"Synthesize a directed stimulus sequence enabling {sig_str} "
              f"within legal BlockContract bounds and verify outputs against "
              f"the golden reference scoreboard."
          ),
          is_unreachable=False,
          confidence="HIGH",
      )

    if bucket == "HANDSHAKE_STALL":
      return ReasonerResponse(
          root_cause=(
              f"Backpressure / FIFO boundary handshakes are under-stressed in "
              f"module '{mod}' ({count} correlated holes)."
          ),
          recommendation=(
              "Drive sustained ready/valid backpressure (50%-75% stall duty "
              "cycle) alongside full-depth burst transfers to trigger FIFO "
              "watermarks, full/empty transitions, and stall recovery."
          ),
          is_unreachable=False,
          confidence="HIGH",
      )

    if bucket == "FSM_PROTOCOL":
      return ReasonerResponse(
          root_cause=(
              f"Protocol FSM corner states or error transitions were not "
              f"reached in module '{mod}' ({count} correlated holes)."
          ),
          recommendation=(
              "Construct a directed protocol sequence exercising all legal FSM "
              "state transitions, boundary framing conditions, and error "
              "recovery paths specified in the BlockContract."
          ),
          is_unreachable=False,
          confidence="HIGH",
      )

    line_window = hint.get("line_window", "local logic cone")
    return ReasonerResponse(
        root_cause=(
            f"Localized datapath/control cluster around {line_window} in "
            f"module '{mod}' ({count} holes)."
        ),
        recommendation=(
            f"Add a targeted directed test sweeping data/control inputs "
            f"driving {line_window} in '{mod}' with scoreboard verification."
        ),
        is_unreachable=False,
        confidence="MEDIUM",
    )

  def analyze_micro_hole(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    hint = request.deterministic_hint
    if hint.get("is_unreachable"):
      return ReasonerResponse(
          root_cause=str(hint.get("root_cause", "Structurally unreachable logic")),
          recommendation=(
              "Emit formal .el exclusion with structural invariant proof; "
              "do not waste simulation budget attempting to hit dead code."
          ),
          is_unreachable=True,
          invariant_class=str(
              hint.get("invariant_class", "ARCHITECTURAL_INVARIANT")
          ),
          proof_justification=str(
              hint.get("proof_justification", "Proven unreachable by BlockContract.")
          ),
          confidence="HIGH",
      )

    hole = request.holes_summary[0] if request.holes_summary else {}
    metric = hole.get("metric", "line")
    line_no = hole.get("line", 0)
    comment = hole.get("comment", "target expression")
    return ReasonerResponse(
        root_cause=(
            f"Reachable {metric} corner case at line {line_no} ({comment}) "
            f"in module '{request.module}'."
        ),
        recommendation=(
            f"Write a focused micro-test targeting {metric} condition "
            f"'{comment}' at line {line_no} while enforcing BlockContract "
            f"scoreboards and non-invasive SVA cover probes."
        ),
        is_unreachable=False,
        confidence="HIGH",
    )


ProviderCallable = Callable[[str, dict[str, Any]], str | dict[str, Any]]


class CallableReasoner(CoverageReasoner):
  """BYO-provider adapter wrapping any user-supplied LLM or model callable.

  Example:
      def my_model(prompt: str, context: dict[str, Any]) -> str:
          return my_client.complete(prompt)

      reasoner = CallableReasoner(my_model)
  """

  def __init__(
      self,
      provider_fn: ProviderCallable,
      *,
      fallback: CoverageReasoner | None = None,
      strict_soundness: bool = True,
  ) -> None:
    self._provider_fn = provider_fn
    self._fallback = fallback or HeuristicReasoner()
    self._strict_soundness = strict_soundness

  def _build_prompt(self, request: ReasonerRequest) -> str:
    payload = {
        "task_type": request.task_type,
        "module": request.module,
        "bucket": request.bucket,
        "holes": request.holes_summary,
        "contract": request.contract_summary,
        "rtl_snippet": request.rtl_snippet,
    }
    return (
        "Analyze the following RTL coverage triage unit and respond strictly "
        "with a JSON object containing keys: root_cause, recommendation, "
        "is_unreachable (bool), invariant_class (str or null), "
        "proof_justification (str or null), confidence (HIGH|MEDIUM|LOW).\n"
        + json.dumps(payload, indent=2)
    )

  def _invoke(
      self,
      request: ReasonerRequest,
      fallback_resp: ReasonerResponse,
  ) -> ReasonerResponse:
    prompt = self._build_prompt(request)
    context = {
        "task_type": request.task_type,
        "module": request.module,
        "bucket": request.bucket,
        "deterministic_hint": request.deterministic_hint,
    }
    try:
      raw = self._provider_fn(prompt, context)
      data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except Exception:  # pylint: disable=broad-exception-caught
      return fallback_resp

    root_cause = str(data.get("root_cause") or fallback_resp.root_cause)
    recommendation = str(
        data.get("recommendation") or fallback_resp.recommendation
    )
    is_unreach = data.get("is_unreachable")
    inv_class = data.get("invariant_class")
    proof = data.get("proof_justification")
    confidence = str(data.get("confidence") or fallback_resp.confidence)

    # Strict soundness guard: refuse unbacked LLM exclusion claims when
    # deterministic structural analysis found no proof.
    if self._strict_soundness and is_unreach and not proof:
      is_unreach = fallback_resp.is_unreachable
      inv_class = fallback_resp.invariant_class
      proof = fallback_resp.proof_justification

    if is_unreach is None:
      is_unreach = fallback_resp.is_unreachable

    return ReasonerResponse(
        root_cause=root_cause,
        recommendation=recommendation,
        is_unreachable=bool(is_unreach),
        invariant_class=str(inv_class) if inv_class else fallback_resp.invariant_class,
        proof_justification=str(proof) if proof else fallback_resp.proof_justification,
        confidence=confidence,
    )

  def analyze_macro_cluster(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    fallback_resp = self._fallback.analyze_macro_cluster(request)
    return self._invoke(request, fallback_resp)

  def analyze_micro_hole(
      self, request: ReasonerRequest
  ) -> ReasonerResponse:
    fallback_resp = self._fallback.analyze_micro_hole(request)
    return self._invoke(request, fallback_resp)
