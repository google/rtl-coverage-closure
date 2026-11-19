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

"""Tests for spec_extractor: modes, parameter bounds, enums, and invariants."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from rtl_cov_closure.spec_extractor import extract_contract


class SpecExtractorTest(unittest.TestCase):

  def test_extracts_modes_parameters_enums_and_invariants(self) -> None:
    spec_md = """
# SPI Master Specification

## Operating Modes
| Mode | Signals | Legal Values | Description |
| :--- | :--- | :--- | :--- |
| Dual IO Mode | `dual_io_en_i` | `0`, `1` | Drives `sdo_o` in 2-bit dual mode. |
| Loopback Mode | `loopback_en_i` | `0`, `1` | Connects TX to RX internally. |

## Parameter Bounds
| Parameter | Default | Notes |
| :--- | :--- | :--- |
| `FIFO_DEPTH` | `32` | 32-entry buffer. |
| `ENABLE_CRC` | `0` | CRC unit disabled at elaboration. |

Legal clock divider range: `2 <= clk_div_i <= 63`.

## Architectural Invariants
- **FIFO Mutual Exclusion** (`fifo_full && fifo_empty`): Cannot both be high.
- **Disabled CRC** (`ENABLE_CRC`): Tied off when `ENABLE_CRC = 0`.
"""
    rtl_sv = """
module spi_master #(
  parameter int FIFO_DEPTH = 32,
  parameter bit ENABLE_CRC = 1'b0
) (
  input logic clk_i,
  input logic rst_ni
);
  localparam int PTR_W = $clog2(FIFO_DEPTH);

  typedef enum logic [0:0] {
    ST_A = 1'b0,
    ST_B = 1'b1
  } tiny_e;

  typedef enum logic [1:0] {
    S0 = 2'd0,
    S1 = 2'd1,
    S2 = 2'd2
  } partial_e;

  // INVARIANT: cs_n_o never toggles during reset.
  a_no_full_empty: assert property (@(posedge clk_i) !(fifo_full && fifo_empty));
endmodule
"""
    with tempfile.TemporaryDirectory() as tmpdir:
      spec_p = Path(tmpdir) / "spi_spec.md"
      rtl_p = Path(tmpdir) / "spi_master.sv"
      spec_p.write_text(spec_md, encoding="utf-8")
      rtl_p.write_text(rtl_sv, encoding="utf-8")

      contract = extract_contract(
          block_name="spi_master",
          spec_paths=[spec_p],
          rtl_paths=[rtl_p],
      )

      mode_names = [m.name for m in contract.modes]
      self.assertEqual(mode_names, ["Dual IO Mode", "Loopback Mode"])
      # Signal column only: sdo_o from Description must not leak into signals.
      self.assertEqual(contract.modes[0].signals, ("dual_io_en_i",))

      params = contract.parameter_map()
      self.assertEqual(params["FIFO_DEPTH"].max_val, 32)
      self.assertEqual(params["ENABLE_CRC"].max_val, 0)
      self.assertEqual(params["CLK_DIV_I"].min_val, 2)
      self.assertEqual(params["CLK_DIV_I"].max_val, 63)
      self.assertEqual(params["PTR_W"].value, "$clog2(FIFO_DEPTH)")

      enum_map = {e.name: e for e in contract.enums}
      self.assertTrue(enum_map["tiny_e"].is_exhaustive)
      self.assertFalse(enum_map["partial_e"].is_exhaustive)

      inv_names = [i.name for i in contract.invariants]
      self.assertIn("fifo_mutual_exclusion", inv_names)
      self.assertIn("a_no_full_empty", inv_names)


if __name__ == "__main__":
  unittest.main()
