// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Original open-source demonstration RTL for RTL coverage closure.
// Contains a parameterized UART transmitter top (`uart_tx_fifo`) and a
// synchronous FIFO controller (`uart_fifo_ctrl`) with explicit architectural
// modes, corner cases, and provable structural invariants.

module uart_fifo_ctrl #(
  parameter int DATA_WIDTH = 8,
  parameter int FIFO_DEPTH = 16,
  parameter int ADDR_WIDTH = 16,
  parameter bit ENABLE_DEBUG_PARITY = 1'b0
) (
  input  logic                  clk_i,
  input  logic                  rst_ni,
  input  logic                  push_i,
  input  logic                  pop_i,
  input  logic                  drain_en_i,
  input  logic [DATA_WIDTH-1:0] wdata_i,
  input  logic [ADDR_WIDTH-1:0] dbg_addr_i,
  output logic [DATA_WIDTH-1:0] rdata_o,
  output logic                  fifo_full_o,
  output logic                  fifo_empty_o,
  output logic                  almost_full_o,
  output logic                  dbg_parity_err_o
);
  localparam int PTR_W = $clog2(FIFO_DEPTH);

  typedef enum logic [0:0] {
    DRAIN_NORM   = 1'b0,
    DRAIN_ACTIVE = 1'b1
  } drain_mode_e;

  logic [DATA_WIDTH-1:0] mem [0:FIFO_DEPTH-1];
  logic [PTR_W-1:0]      wr_ptr_q, rd_ptr_q;
  logic [PTR_W:0]        count_q;
  logic                  under_rst;
  drain_mode_e           drain_mode_q;

  assign under_rst     = !rst_ni;
  assign fifo_empty_o  = (count_q == '0);
  assign fifo_full_o   = (count_q == FIFO_DEPTH[PTR_W:0]);
  assign almost_full_o = (count_q == (FIFO_DEPTH - 1));
  assign rdata_o       = mem[rd_ptr_q];

  // INVARIANT: fifo_full_o and fifo_empty_o are mutually exclusive.
  // INVARIANT: dbg_addr_i[15:4] upper bits are unused when FIFO_DEPTH=16.
  logic [DATA_WIDTH-1:0] dbg_peek_data;
  assign dbg_peek_data = mem[dbg_addr_i[PTR_W-1:0]];

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) begin
      wr_ptr_q     <= '0;
      rd_ptr_q     <= '0;
      count_q      <= '0;
      drain_mode_q <= DRAIN_NORM;
    end else begin
      drain_mode_q <= drain_en_i ? DRAIN_ACTIVE : DRAIN_NORM;
      if (push_i && pop_i && !fifo_empty_o && !fifo_full_o) begin
        // Simultaneous push and pop corner case (including wraparound).
        mem[wr_ptr_q] <= wdata_i;
        wr_ptr_q      <= wr_ptr_q + 1'b1;
        rd_ptr_q      <= rd_ptr_q + 1'b1;
      end else if (push_i && !fifo_full_o) begin
        mem[wr_ptr_q] <= wdata_i;
        wr_ptr_q      <= wr_ptr_q + 1'b1;
        count_q       <= count_q + 1'b1;
      end else if (pop_i && !fifo_empty_o) begin
        rd_ptr_q      <= rd_ptr_q + 1'b1;
        count_q       <= count_q - 1'b1;
      end
    end
  end

  // Compile-time disabled debug parity checker (ENABLE_DEBUG_PARITY == 0).
  always_comb begin
    dbg_parity_err_o = 1'b0;
    if (ENABLE_DEBUG_PARITY) begin
      dbg_parity_err_o = ^dbg_peek_data;
    end
  end

  // Exhaustive 1-bit 2-state enum decoder with defensive default branch.
  logic drain_flush_active;
  always_comb begin
    case (drain_mode_q)
      DRAIN_NORM:   drain_flush_active = 1'b0;
      DRAIN_ACTIVE: drain_flush_active = !fifo_empty_o;
      default:      drain_flush_active = 1'b0;
    endcase
  end

  // Safety guard: impossible full+empty state and reset-only condition.
  logic illegal_state_flag;
  always_comb begin
    if (under_rst) begin
      illegal_state_flag = 1'b0;
    end else begin
      illegal_state_flag = (fifo_full_o && fifo_empty_o);
    end
  end
endmodule : uart_fifo_ctrl

module uart_tx_fifo #(
  parameter int DATA_WIDTH = 8,
  parameter int FIFO_DEPTH = 16,
  parameter int BAUD_WIDTH = 16,
  parameter bit ENABLE_HW_FLOW_CTRL = 1'b0
) (
  input  logic                  clk_i,
  input  logic                  rst_ni,
  input  logic                  tx_valid_i,
  output logic                  tx_ready_o,
  input  logic [DATA_WIDTH-1:0] tx_data_i,
  input  logic                  parity_en_i,
  input  logic                  parity_odd_i,
  input  logic                  loopback_en_i,
  input  logic                  break_en_i,
  input  logic                  cts_n_i,
  input  logic [BAUD_WIDTH-1:0] baud_div_i,
  input  logic [15:0]           dbg_addr_i,
  output logic                  tx_serial_o,
  output logic                  tx_busy_o,
  output logic                  tx_frame_err_o
);
  // MODE: parity - Optional even/odd parity bit insertion (parity_en_i, parity_odd_i)
  // MODE: loopback - Internal TX-to-RX diagnostic loopback (loopback_en_i)
  // MODE: break_tx - Continuous line-break signaling (break_en_i)

  typedef enum logic [2:0] {
    ST_IDLE   = 3'd0,
    ST_START  = 3'd1,
    ST_DATA   = 3'd2,
    ST_PARITY = 3'd3,
    ST_STOP   = 3'd4
  } tx_state_e;

  tx_state_e              tx_state_q, tx_state_d;
  logic [DATA_WIDTH-1:0]  fifo_rdata;
  logic [DATA_WIDTH-1:0]  shift_reg_q;
  logic [2:0]             bit_idx_q;
  logic [BAUD_WIDTH-1:0]  baud_cnt_q;
  logic                   fifo_full, fifo_empty, almost_full, dbg_parity_err;
  logic                   fifo_pop;
  logic                   flow_stall;
  logic                   parity_bit;

  assign tx_ready_o = !fifo_full && !flow_stall;
  assign tx_busy_o  = (tx_state_q != ST_IDLE);
  assign parity_bit = parity_odd_i ? ~(^shift_reg_q) : (^shift_reg_q);

  assign flow_stall = ENABLE_HW_FLOW_CTRL ? cts_n_i : 1'b0;

  uart_fifo_ctrl #(
    .DATA_WIDTH(DATA_WIDTH),
    .FIFO_DEPTH(FIFO_DEPTH),
    .ADDR_WIDTH(16),
    .ENABLE_DEBUG_PARITY(1'b0)
  ) u_fifo (
    .clk_i            (clk_i),
    .rst_ni           (rst_ni),
    .push_i           (tx_valid_i && tx_ready_o),
    .pop_i            (fifo_pop),
    .drain_en_i       (break_en_i),
    .wdata_i          (tx_data_i),
    .dbg_addr_i       (dbg_addr_i),
    .rdata_o          (fifo_rdata),
    .fifo_full_o      (fifo_full),
    .fifo_empty_o     (fifo_empty),
    .almost_full_o    (almost_full),
    .dbg_parity_err_o (dbg_parity_err)
  );

  always_comb begin
    tx_state_d     = tx_state_q;
    fifo_pop       = 1'b0;
    tx_serial_o    = 1'b1;
    tx_frame_err_o = 1'b0;

    if (break_en_i) begin
      tx_serial_o = 1'b0;
    end else if (loopback_en_i) begin
      tx_serial_o = shift_reg_q[0];
    end else begin
      case (tx_state_q)
        ST_IDLE: begin
          tx_serial_o = 1'b1;
          if (!fifo_empty && !flow_stall) begin
            fifo_pop   = 1'b1;
            tx_state_d = ST_START;
          end
        end
        ST_START: begin
          tx_serial_o = 1'b0;
          if (baud_cnt_q == baud_div_i) begin
            tx_state_d = ST_DATA;
          end
        end
        ST_DATA: begin
          tx_serial_o = shift_reg_q[bit_idx_q];
          if (baud_cnt_q == baud_div_i && bit_idx_q == 3'd7) begin
            tx_state_d = parity_en_i ? ST_PARITY : ST_STOP;
          end
        end
        ST_PARITY: begin
          tx_serial_o = parity_bit;
          if (baud_cnt_q == baud_div_i) begin
            tx_state_d = ST_STOP;
          end
        end
        ST_STOP: begin
          tx_serial_o = 1'b1;
          if (baud_cnt_q == baud_div_i) begin
            tx_state_d = ST_IDLE;
          end
        end
        default: begin
          tx_state_d     = ST_IDLE;
          tx_frame_err_o = 1'b1;
        end
      endcase
    end
  end

  always_ff @(posedge clk_i or negedge rst_ni) begin
    if (!rst_ni) begin
      tx_state_q  <= ST_IDLE;
      shift_reg_q <= '0;
      bit_idx_q   <= '0;
      baud_cnt_q  <= '0;
    end else begin
      tx_state_q <= tx_state_d;
      if (fifo_pop) begin
        shift_reg_q <= fifo_rdata;
        bit_idx_q   <= '0;
        baud_cnt_q  <= '0;
      end else if (tx_state_q != ST_IDLE) begin
        if (baud_cnt_q == baud_div_i) begin
          baud_cnt_q <= '0;
          if (tx_state_q == ST_DATA) begin
            bit_idx_q <= bit_idx_q + 1'b1;
          end
        end else begin
          baud_cnt_q <= baud_cnt_q + 1'b1;
        end
      end
    end
  end
endmodule : uart_tx_fifo
