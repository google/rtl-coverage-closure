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

"""Extracts Block Contracts (modes, parameter bounds, invariants) from specs & RTL."""

from __future__ import annotations

from pathlib import Path
import re

from rtl_cov_closure.models import (
    BlockContract,
    EnumDefinition,
    OperatingMode,
    ParameterBound,
    SpecInvariant,
)


_MODE_BULLET_RE = re.compile(
    r"^\s*[-*]\s+(?:\*\*)?([^:*`]+?)(?:\*\*)?\s*(?:\(`([^`]+)`\))?\s*:\s*(.+)$"
)
_TABLE_ROW_RE = re.compile(r"^\s*\|(.+)\|\s*$")
_BACKTICK_TOKEN_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_\[\]:]*)`")
_BACKTICK_EXPR_RE = re.compile(r"`([^`]+)`")
_PARAM_SPEC_EQ_RE = re.compile(
    r"`?([A-Z][A-Z0-9_]{2,})`?\s*=\s*(?:(?:\d+'[bdho])?([0-9A-Fa-f_]+))"
)
_PARAM_RANGE_RE = re.compile(
    r"`?([A-Za-z_][A-Za-z0-9_]*)`?\s+(?:in|within|range)\s*\[\s*(\d+)\s*,\s*(\d+)\s*\]",
    re.IGNORECASE,
)
_PARAM_LEQ_RE = re.compile(
    r"(\d+)\s*<=\s*`?([A-Za-z_][A-Za-z0-9_]*)`?\s*<=\s*(\d+)"
)

_SV_PARAM_RE = re.compile(
    r"\b(?:parameter|localparam)\s+(?:(?:int|integer|bit|logic)\s+)?"
    r"(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^,;\n]+)"
)
_SV_ENUM_RE = re.compile(
    r"typedef\s+enum\s+(?:logic|bit)?\s*(?:\[\s*(\d+)\s*:\s*(\d+)\s*\])?\s*"
    r"\{([^}]+)\}\s*([A-Za-z_][A-Za-z0-9_]*)\s*;",
    re.MULTILINE | re.DOTALL,
)
_SV_ASSUME_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)?\s*:?\s*(assume|assert)\s+property\s*"
    r"\(([^;]+)\)\s*;",
    re.MULTILINE | re.DOTALL,
)
_SV_COMMENT_TAG_RE = re.compile(
    r"//\s*(INVARIANT|UNREACHABLE|MODE|PARAM_BOUND)\s*:\s*(.+)$",
    re.IGNORECASE,
)
_SV_MODULE_RE = re.compile(r"\bmodule\s+([A-Za-z_][A-Za-z0-9_]*)")


def _parse_int_literal(raw: str) -> int | None:
  """Parses decimal or SystemVerilog sized literals like 1'b0 or 8'hFF."""
  token = raw.strip().replace("_", "")
  if not token:
    return None
  sv_lit = re.match(r"^\d*'([bdhoBDHO])([0-9a-fA-F]+)$", token)
  if sv_lit:
    base_char = sv_lit.group(1).lower()
    digits = sv_lit.group(2)
    base = {"b": 2, "d": 10, "h": 16, "o": 8}[base_char]
    try:
      return int(digits, base)
    except ValueError:
      return None
  try:
    return int(token, 0)
  except ValueError:
    return None


def _classify_invariant_category(text: str) -> str:
  lower = text.lower()
  if any(k in lower for k in ("mutually exclusive", "never simultaneously", "&&")):
    return "MUTUALLY_EXCLUSIVE_STATES"
  if any(k in lower for k in ("tie-off", "tied to 0", "tied off", "disabled", "= 0")):
    return "COMPILE_TIME_PARAM_TIEOFF"
  if any(k in lower for k in ("enum", "exhaustive", "default")):
    return "EXHAUSTIVE_ENUM_DEFAULT"
  if any(k in lower for k in ("msb", "upper", "unused bit", "depth", "addr", "baud")):
    return "COUNTER_OR_ADDR_MSB_BOUND"
  if any(k in lower for k in ("reset", "rst")):
    return "RESET_OR_STATIC_TIEOFF"
  return "ARCHITECTURAL_INVARIANT"


def _parse_spec_markdown(
    text: str, contract: BlockContract, source_name: str
) -> None:
  """Parses operating modes, parameter bounds, and invariants from Markdown/text."""
  section = "general"
  table_headers: list[str] = []
  seen_modes: set[str] = {m.name.lower() for m in contract.modes}
  seen_params: set[str] = {p.name.upper() for p in contract.parameters}
  seen_invs: set[str] = {i.name.lower() for i in contract.invariants}

  for raw_line in text.splitlines():
    stripped = raw_line.strip()
    if not stripped:
      table_headers = []
      continue

    if stripped.startswith("#"):
      heading = stripped.lstrip("#").strip().lower()
      if "mode" in heading or "config" in heading:
        section = "modes"
      elif "param" in heading or "bound" in heading or "domain" in heading:
        section = "parameters"
      elif (
          "invariant" in heading
          or "assumption" in heading
          or "unreachable" in heading
          or "exclusion" in heading
      ):
        section = "invariants"
      else:
        section = "general"
      table_headers = []
      continue

    # Parse Markdown tables under Modes or Parameters sections.
    table_match = _TABLE_ROW_RE.match(stripped)
    if table_match:
      cells = [c.strip() for c in table_match.group(1).split("|")]
      if all(set(c) <= {"-", ":", " "} for c in cells):
        continue
      if not table_headers:
        table_headers = [c.lower() for c in cells]
        continue
      if section == "modes" and len(cells) >= 2:
        mode_name = re.sub(r"[`*]", "", cells[0]).strip()
        sig_col_idx = next(
            (i for i, h in enumerate(table_headers) if "signal" in h), 1
        )
        sig_cell = cells[sig_col_idx] if sig_col_idx < len(cells) else cells[1]
        signals = tuple(_BACKTICK_TOKEN_RE.findall(sig_cell))
        if not signals:
          sig_candidate = re.sub(r"[`*]", "", sig_cell).strip()
          if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", sig_candidate):
            signals = (sig_candidate,)
        values = tuple(
            v.strip()
            for v in (cells[2].split(",") if len(cells) >= 3 else [])
            if v.strip()
        )
        desc = cells[-1]
        if mode_name and mode_name.lower() not in seen_modes:
          seen_modes.add(mode_name.lower())
          contract.modes.append(
              OperatingMode(
                  name=mode_name,
                  description=desc,
                  signals=signals,
                  values=values,
                  source=source_name,
              )
          )
      elif section == "parameters" and len(cells) >= 2:
        p_name = re.sub(r"[`*]", "", cells[0]).strip()
        p_val = re.sub(r"[`*]", "", cells[1]).strip()
        if p_name and p_name.upper() not in seen_params:
          int_val = _parse_int_literal(p_val)
          min_v: int | None = int_val
          max_v: int | None = int_val
          range_m = re.search(r"\[\s*(\d+)\s*,\s*(\d+)\s*\]", " ".join(cells))
          if range_m:
            min_v, max_v = int(range_m.group(1)), int(range_m.group(2))
          seen_params.add(p_name.upper())
          contract.parameters.append(
              ParameterBound(
                  name=p_name,
                  value=p_val,
                  min_val=min_v,
                  max_val=max_v,
                  source=source_name,
              )
          )
      continue

    # Parse range patterns anywhere in the spec.
    for match in _PARAM_RANGE_RE.finditer(stripped):
      p_name = match.group(1)
      if p_name.upper() not in seen_params:
        seen_params.add(p_name.upper())
        contract.parameters.append(
            ParameterBound(
                name=p_name,
                value=f"[{match.group(2)}, {match.group(3)}]",
                min_val=int(match.group(2)),
                max_val=int(match.group(3)),
                source=source_name,
            )
        )
    for match in _PARAM_LEQ_RE.finditer(stripped):
      p_name = match.group(2)
      if p_name.upper() not in seen_params:
        seen_params.add(p_name.upper())
        contract.parameters.append(
            ParameterBound(
                name=p_name,
                value=f"[{match.group(1)}, {match.group(3)}]",
                min_val=int(match.group(1)),
                max_val=int(match.group(3)),
                source=source_name,
            )
        )
    if section in ("parameters", "invariants", "general"):
      for match in _PARAM_SPEC_EQ_RE.finditer(stripped):
        p_name, raw_val = match.group(1), match.group(2)
        if p_name.upper() not in seen_params:
          parsed = _parse_int_literal(raw_val)
          seen_params.add(p_name.upper())
          contract.parameters.append(
              ParameterBound(
                  name=p_name,
                  value=raw_val,
                  min_val=parsed,
                  max_val=parsed,
                  source=source_name,
              )
          )

    bullet = _MODE_BULLET_RE.match(stripped)
    if bullet and section == "modes":
      m_name = bullet.group(1).strip()
      sig_in_paren = bullet.group(2)
      desc = bullet.group(3).strip()
      signals_list = list(_BACKTICK_TOKEN_RE.findall(desc))
      if sig_in_paren and sig_in_paren not in signals_list:
        signals_list.insert(0, sig_in_paren)
      if m_name and m_name.lower() not in seen_modes:
        seen_modes.add(m_name.lower())
        contract.modes.append(
            OperatingMode(
                name=m_name,
                description=desc,
                signals=tuple(signals_list),
                source=source_name,
            )
        )
    elif section == "invariants" and stripped.startswith(("-", "*")):
      body = stripped.lstrip("-*").strip()
      inv_name = f"spec_inv_{len(contract.invariants) + 1}"
      explicit_expr: str | None = None
      if bullet:
        inv_name = re.sub(r"[^A-Za-z0-9_]+", "_", bullet.group(1).strip()).lower()
        explicit_expr = bullet.group(2)
        body = bullet.group(3).strip()
      expr_tokens = _BACKTICK_EXPR_RE.findall(body)
      expr = explicit_expr or (expr_tokens[0] if expr_tokens else body[:80])
      if inv_name not in seen_invs:
        seen_invs.add(inv_name)
        contract.invariants.append(
            SpecInvariant(
                name=inv_name,
                expression=expr,
                category=_classify_invariant_category(f"{expr} {body}"),
                rationale=body,
                source=source_name,
            )
        )


def _parse_rtl_source(
    text: str, contract: BlockContract, source_name: str
) -> None:
  """Extracts parameters, enums, SVAs, and structured comments from RTL."""
  seen_params = {p.name.upper() for p in contract.parameters}
  seen_enums = {e.name for e in contract.enums}
  seen_invs = {i.name.lower() for i in contract.invariants}
  seen_modes = {m.name.lower() for m in contract.modes}

  if not contract.block_name or contract.block_name == "unknown_block":
    mod_m = _SV_MODULE_RE.search(text)
    if mod_m:
      contract.block_name = mod_m.group(1)

  for match in _SV_PARAM_RE.finditer(text):
    hi, lo, p_name, raw_val = (
        match.group(1),
        match.group(2),
        match.group(3),
        match.group(4).strip(),
    )
    if p_name.upper() in seen_params:
      continue
    # Balance trailing closing parenthesis from module parameter lists.
    while raw_val.endswith(")") and raw_val.count(")") > raw_val.count("("):
      raw_val = raw_val[:-1].strip()
    width = (abs(int(hi) - int(lo)) + 1) if (hi is not None and lo is not None) else None
    parsed = _parse_int_literal(raw_val)
    seen_params.add(p_name.upper())
    contract.parameters.append(
        ParameterBound(
            name=p_name,
            value=raw_val,
            min_val=parsed,
            max_val=parsed,
            width=width,
            source=source_name,
        )
    )

  for match in _SV_ENUM_RE.finditer(text):
    hi, lo, body, enum_name = (
        match.group(1),
        match.group(2),
        match.group(3),
        match.group(4),
    )
    if enum_name in seen_enums:
      continue
    bit_width = (abs(int(hi) - int(lo)) + 1) if (hi is not None and lo is not None) else 1
    members = []
    for raw_member in body.split(","):
      cleaned = re.sub(r"//.*", "", raw_member).strip()
      if not cleaned:
        continue
      member_name = cleaned.split("=", 1)[0].strip()
      if member_name:
        members.append(member_name)
    seen_enums.add(enum_name)
    contract.enums.append(
        EnumDefinition(
            name=enum_name,
            bit_width=bit_width,
            members=tuple(members),
            source=source_name,
        )
    )

  for match in _SV_ASSUME_RE.finditer(text):
    prop_name = match.group(1) or f"rtl_{match.group(2)}_{len(contract.invariants) + 1}"
    expr = " ".join(match.group(3).split())
    if prop_name.lower() in seen_invs:
      continue
    seen_invs.add(prop_name.lower())
    contract.invariants.append(
        SpecInvariant(
            name=prop_name,
            expression=expr,
            category=_classify_invariant_category(expr),
            rationale=f"Embedded RTL {match.group(2)} property: {expr}",
            source=source_name,
        )
    )

  for line in text.splitlines():
    tag_m = _SV_COMMENT_TAG_RE.search(line)
    if not tag_m:
      continue
    tag = tag_m.group(1).upper()
    detail = tag_m.group(2).strip()
    if tag == "MODE":
      parts = detail.split("-", 1)
      m_name = parts[0].strip()
      desc = parts[1].strip() if len(parts) > 1 else detail
      sigs = tuple(re.findall(r"\b([a-z][a-z0-9_]*(?:_en|_mode|_i))\b", detail))
      existing_sigs = {
          s.lower() for m in contract.modes for s in m.signals
      }
      already_covered = bool(sigs) and all(
          s.lower() in existing_sigs for s in sigs
      )
      if m_name.lower() not in seen_modes and not already_covered:
        seen_modes.add(m_name.lower())
        contract.modes.append(
            OperatingMode(
                name=m_name,
                description=desc,
                signals=sigs,
                source=source_name,
            )
        )
    elif tag in ("INVARIANT", "UNREACHABLE"):
      inv_name = f"rtl_{tag.lower()}_{len(contract.invariants) + 1}"
      if inv_name not in seen_invs:
        seen_invs.add(inv_name)
        contract.invariants.append(
            SpecInvariant(
                name=inv_name,
                expression=detail,
                category=_classify_invariant_category(detail),
                rationale=detail,
                source=source_name,
            )
        )


def extract_contract(
    *,
    block_name: str = "unknown_block",
    spec_paths: list[str | Path] | None = None,
    rtl_paths: list[str | Path] | None = None,
) -> BlockContract:
  """Constructs a BlockContract from specification docs and/or SystemVerilog RTL."""
  contract = BlockContract(block_name=block_name)

  for spec_path in spec_paths or []:
    p = Path(spec_path)
    if p.is_file():
      _parse_spec_markdown(
          p.read_text(encoding="utf-8", errors="replace"), contract, p.name
      )

  for rtl_path in rtl_paths or []:
    p = Path(rtl_path)
    if p.is_file():
      _parse_rtl_source(
          p.read_text(encoding="utf-8", errors="replace"), contract, p.name
      )

  return contract
