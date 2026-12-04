# Specification-Grounded RTL Coverage Closure

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](pyproject.toml)

`rtl-coverage-closure` is a lightweight, zero-dependency Python
framework for closing the final long tail of RTL code coverage (Line, Branch,
Condition/Expression, Toggle, and FSM) without flooding LLM context windows or
emitting unsafe speculative exclusions.

## Architecture

The framework replaces flat per-hole LLM loops with a six-stage, specification-grounded
pipeline that compresses large coverage databases into a `<200`-token
`agent_digest.json`, switches adaptively between **Macro-Clustering** and
**Micro-Surgery**, and attaches non-invasive SystemVerilog `bind` assertions
alongside formally justified `.el` exclusions.

```mermaid
flowchart LR
    A["Verilator coverage.dat /<br/>JSON & Text Reports"] --> B["CoverageParser<br/>(--block scoping & stop gates)"]
    S["Markdown Specs &<br/>SystemVerilog RTL"] --> C["SpecExtractor<br/>(BlockContract C)"]
    B --> D["agent_digest.json<br/>(<200 tokens)"]
    B --> E["HoleClassifier<br/>(Adaptive tau-Switching)"]
    C --> E
    R["Pluggable CoverageReasoner<br/>(Offline Heuristic or BYO LLM)"] -.-> E
    E -->|"|U_m| > tau"| F["Regime 1: Macro-Clustering<br/>(Mode / Stall / FSM / Proximity)"]
    E -->|"|U_m| <= tau"| G["Regime 2: Micro-Surgery<br/>(Reachable Corners vs. Invariants)"]
    F --> H["SvaGenerator<br/>(Non-Invasive SV bind)"]
    G --> H
    G --> I["ExclusionGenerator<br/>(Formal .el + Audit JSON)"]
    H --> J["ReportGenerator<br/>(Closure_Report.md)"]
    I --> J
```

```text
+--------------------+    +--------------------+
| Verilator .dat /   |    | Markdown Spec &    |
| JSON / Text Report |    | SystemVerilog RTL  |
+---------+----------+    +---------+----------+
          |                         |
          v                         v
+--------------------+    +--------------------+
|   CoverageParser   |    |   SpecExtractor    |
|  (--block, gates)  |    | (BlockContract C)  |
+----+----------+----+    +---------+----------+
     |          |                   |
     v          +---------+---------+
[agent_digest.json]       v
  (<200 tokens)  +--------------------+
                 |   HoleClassifier   |<-- Pluggable CoverageReasoner
                 | (Macro vs. Micro)  |    (Heuristic / BYO Callable)
                 +----+----------+----+
                      |          |
          +-----------+          +-----------+
          v                                  v
+--------------------+             +--------------------+
|    SvaGenerator    |             | ExclusionGenerator |
| (cov_sva_bind.sv)|             | (formal_exclusions) |
+---------+----------+             +---------+----------+
          |                                  |
          +----------------+-----------------+
                           v
                 +--------------------+
                 |  ReportGenerator   |
                 | (Closure_Report.md)|
                 +--------------------+
```

## Key Features

- **Zero External Runtime Dependencies:** Runs cleanly on pure Python `>= 3.10`
  standard library.
- **Unified Coverage Ingestion & Stop Gates (`coverage_parser.py`):** Native
  Verilator `SystemC::Coverage-3` (`\x01`/`\x02`) parser plus generic
  hierarchical JSON and tabular text summary parsers, exact `--block` scoping
  (zero cross-block substring bleed), `EARLY_EXIT_100_PERCENT` / `NOMATCH` stop
  gates, and a guaranteed `<200`-token `agent_digest.json` emitter.
- **Specification-Grounded Block Contracts (`spec_extractor.py`):** Extracts
  operating modes, compile-time parameter bounds, legal ranges, exhaustive enum
  definitions, and SVA/architectural invariants from Markdown specs and RTL.
- **Adaptive Dual-Regime Triage (`hole_classifier.py`):**
  - *Regime 1 — Macro-Clustering (`|U_m| > tau`, default `tau=10`):* Collapses
    correlated holes into root-cause `MODE_CONTROL`, `HANDSHAKE_STALL`,
    `FSM_PROTOCOL`, and `STRUCTURAL_PROXIMITY` stimulus recipes.
  - *Regime 2 — Micro-Surgery (`|U_m| <= tau`):* Separates reachable corner
    cases (`SYNTHESIZE_MICRO_TEST`) from structurally unreachable invariants
    (`FORMAL_EXCLUSION`) across compile-time parameter tie-offs, exhaustive
    enum `default:` branches, mutually exclusive state conjunctions,
    counter/address MSB bounds, and reset-only guards — with strict soundness
    bias against false exclusions.
- **Provider-Agnostic Reasoning (`llm_adapter.py`):** Ships with a deterministic
  offline `HeuristicReasoner` and a clean `CallableReasoner` hook so users can
  plug in any local or external LLM provider with zero vendor lock-in.
- **Non-Invasive SVA Bind & Formal `.el` Synthesis (`sva_generator.py`,
  `exclusion_generator.py`):** Emits standalone `cov_sva_bind.sv` (`cover
  property` + safety `assert property` attached via SystemVerilog `bind`
  without editing golden RTL) and auditable `.el` exclusions with deterministic
  checksums and JSON proof manifests.

## 10-Second Quickstart

Run the self-contained UART TX FIFO end-to-end demo directly from a fresh clone
(no `pip install` or simulator required):

```bash
PYTHONPATH=src python3 examples/uart_fifo_demo/run_demo.py
```

Or install in editable mode and invoke the `rtl-cov-closure` CLI:

```bash
pip install -e .

# 1. Emit a compact <200-token agent_digest.json
rtl-cov-closure digest \
  --coverage examples/uart_fifo_demo/sample_coverage.dat

# 2. Scope strictly to a single submodule
rtl-cov-closure digest \
  --coverage examples/uart_fifo_demo/sample_coverage.dat \
  --block uart_fifo_ctrl

# 3. Execute the full 6-stage pipeline and generate Closure_Report.md
rtl-cov-closure run-pipeline \
  --coverage examples/uart_fifo_demo/sample_coverage.dat \
  --spec examples/uart_fifo_demo/uart_tx_fifo_spec.md \
  --rtl examples/uart_fifo_demo/uart_tx_fifo.sv \
  --out-dir /tmp/rtl_cov_uart_out
```

Run the complete unit test suite:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Plugging in Your Own LLM Provider (BYO-Model)

The library runs completely offline by default using `HeuristicReasoner`, and never
requires any cloud API or proprietary model. To refine triage recommendations
with any local or hosted model (e.g., Ollama, vLLM, or any HTTP endpoint), pass
a `CallableReasoner` into `classify_holes`:

```python
from rtl_cov_closure import CallableReasoner, classify_holes, extract_contract, parse_coverage

def my_local_llm(prompt: str, context: dict) -> dict:
  # Call any local or remote inference backend and return structured JSON.
  return {
      "root_cause": f"Unexercised cluster in {context['module']}",
      "recommendation": "Add directed stimulus covering missing mode bits.",
      "is_unreachable": False,
      "confidence": "HIGH",
  }

db = parse_coverage("examples/uart_fifo_demo/sample_coverage.dat")
contract = extract_contract(
    block_name="uart_tx_fifo",
    spec_paths=["examples/uart_fifo_demo/uart_tx_fifo_spec.md"],
    rtl_paths=["examples/uart_fifo_demo/uart_tx_fifo.sv"],
)
report = classify_holes(
    db,
    contract,
    rtl_paths=["examples/uart_fifo_demo/uart_tx_fifo.sv"],
    reasoner=CallableReasoner(my_local_llm, strict_soundness=True),
)
```

With `strict_soundness=True`, the classifier blocks any speculative exclusion returned
without an explicit proof justification.

## Using `rtl-cov-closure` with OpenTitan & Verilator

External researchers can apply this framework directly to open-source
[LowRISC OpenTitan](https://github.com/lowRISC/opentitan) peripherals and
cryptographic blocks (`uart_core`, `i2c_core`, `aes_cipher_core`) using
[Verilator](https://verilator.org/):

1. **Compile and simulate with Verilator coverage enabled:**

   ```bash
   verilator --cc --exe --build --coverage \
     --top-module uart_core \
     -I$OPENTITAN_ROOT/hw/ip/prim/rtl \
     $OPENTITAN_ROOT/hw/ip/uart/rtl/uart_reg_pkg.sv \
     $OPENTITAN_ROOT/hw/ip/uart/rtl/uart_core.sv \
     tb_uart_core.cpp

   ./obj_dir/Vuart_core  # Writes logs/coverage.dat (SystemC::Coverage-3)
   ```

2. **Run adaptive triage, SVA bind synthesis, and formal `.el` generation:**

   ```bash
   rtl-cov-closure run-pipeline \
     --coverage logs/coverage.dat \
     --spec $OPENTITAN_ROOT/hw/ip/uart/doc/theory_of_operation.md \
     --rtl $OPENTITAN_ROOT/hw/ip/uart/rtl/uart_core.sv \
     --threshold 10 \
     --out-dir ./rtl_cov_uart_closure
   ```

3. **Published OpenTitan Reference Benchmarks:**

   | OpenTitan IP | Coverage Points | Final Raw Closure | Formal `.el` Exclusions | Effective Closure | Token Reduction vs. Flat Loop | False Exclusions |
   | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
   | `uart_core` | 1,982 | 96.47% | 70 | 100.0% | 27.2x | 0 |
   | `i2c_core` | 3,906 | 93.70% | 246 | 100.0% | 36.4x | 0 |
   | `aes_cipher_core` (`SecMasking=0`) | 19,147 | 78.48% | 4,120 | 100.0% | 64.8x | 0 |

   Replace `uart_core` with `i2c_core` or `aes_cipher_core` and pass the
   corresponding OpenTitan specification Markdown and RTL source files to
   reproduce the same workflow across all three IPs.

## Citation

If you use this framework in academic research or EDA workflows, please cite:

```bibtex
@misc{mohan2026rtlcovclosure,
  author        = {Mohan, Veni},
  title         = {Specification-Grounded Adaptive Triage and Formal Invariant Exclusion Synthesis for Autonomous Silicon Coverage Closure},
  year          = {2026},
  eprint        = {2611.26815},
  archivePrefix = {arXiv},
  primaryClass  = {cs.AR},
  url           = {https://arxiv.org/abs/2611.26815}
}
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on submitting pull
requests and signing the Contributor License Agreement.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the
full license text.

## Disclaimer

This is not an officially supported Google product.

Eligibility for the [Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security) is determined by the [Google Open Source Software Vulnerability Reward Program Rules](https://bughunters.google.com/about/rules/open-source/google-open-source-software-vulnerability-reward-program-rules).
