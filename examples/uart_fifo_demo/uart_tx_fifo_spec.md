# UART TX FIFO Microarchitectural Specification

## Overview

`uart_tx_fifo` is a parameterized asynchronous serial transmitter paired with a
16-entry synchronous FIFO (`uart_fifo_ctrl`). It serves as a compact,
self-contained RTL target demonstrating specification-grounded
Block Contract extraction, adaptive Macro/Micro hole triage, non-invasive SVA
bind synthesis, and formal `.el` exclusion proof generation.

## Operating Modes

| Mode | Signals | Legal Values | Description |
| :--- | :--- | :--- | :--- |
| Parity Mode | `parity_en_i`, `parity_odd_i` | `0`, `1` | Inserts an even (`parity_odd_i=0`) or odd (`parity_odd_i=1`) parity bit after the 8-bit payload. |
| Loopback Mode | `loopback_en_i` | `0`, `1` | Routes the active shift-register LSB directly onto `tx_serial_o` for internal diagnostics. |
| Line Break Mode | `break_en_i` | `0`, `1` | Forces `tx_serial_o` low continuously and asserts FIFO drain mode. |

## Parameter Bounds

| Parameter | Default / Legal Domain | Notes |
| :--- | :--- | :--- |
| `DATA_WIDTH` | `8` | Fixed 8-bit UART data frame payload. |
| `FIFO_DEPTH` | `16` | Active FIFO depth is 16 entries (4 active pointer/address bits `[3:0]`). |
| `ADDR_WIDTH` | `16` | Debug peek bus width; upper bits `dbg_addr_i[15:4]` are unused. |
| `BAUD_DIV` | `[4, 255]` | Supported baud divider domain (`4 <= baud_div_i <= 255`); upper `baud_cnt_q[15:8]` never toggles. |
| `ENABLE_HW_FLOW_CTRL` | `0` | Hardware CTS/RTS flow-control gating is statically disabled in this configuration. |
| `ENABLE_DEBUG_PARITY` | `0` | Debug peek parity checker is statically tied off at elaboration time. |

## Architectural Invariants

- **FIFO Mutual Exclusion** (`fifo_full_o && fifo_empty_o`): `fifo_full_o` and `fifo_empty_o` are mutually exclusive and can never assert simultaneously in any legal cycle.
- **Disabled Debug Parity Tie-Off** (`ENABLE_DEBUG_PARITY`): With `ENABLE_DEBUG_PARITY = 0`, the debug parity branch in `uart_fifo_ctrl` is structurally unreachable by compile-time elaboration.
- **Exhaustive Drain Enum Default** (`drain_mode_e`): `drain_mode_e` is a 1-bit 2-state exhaustive enum (`DRAIN_NORM`, `DRAIN_ACTIVE`), making its defensive `default:` branch unreachable.
- **Upper Debug Address Bits** (`dbg_addr_i[15:4]`): Because `FIFO_DEPTH = 16`, upper address bits `[15:4]` are discarded and cannot functionally toggle.
- **Upper Baud Counter MSBs** (`baud_cnt_q[15:8]`): Because `BAUD_DIV` is bounded to `[4, 255]`, counter bits `[15:8]` never toggle in legal operation.
- **Reset-Only Guard** (`under_rst`): The `under_rst` safety path executes solely while reset is asserted and is excluded from post-reset functional reachability.
