#!/usr/bin/env python3
"""把内置提示词逐条输入 graduate_design 命令行执行。"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


PROMPTS = [
    "基础：实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。",
    "进阶：实现一个 32 位 RV32I ALU，输入为两个 32 位操作数 a、b 和 4 位 op，支持 ADD、SUB、AND、OR、XOR、SLL、SRL、SRA、SLT、SLTU 十种运算，并输出一位 zero 标志表示结果是否为零。",
    "边界：实现 RV32I ALU，支持全部十种运算；移位量取 b 的低 5 位，SLT 作有符号比较，SLTU 作无符号比较，非法 op 时结果清零且 zero=1。",
    "实现一个 32 位有符号乘法器，输入 a、b 为 32 位补码，输出 64 位乘积 {hi, lo}，对应 RV32M 的 MUL/MULH 指令。",
    "实现一个 32 位整数除法器，支持有符号与无符号两种模式（div_signed 控制位），输出商与余数；被除数全 1 且除数 0 时按 RV32M 规范返回约定值。",
    "基础：实现一个 RV32I 寄存器文件，支持双读单写、低有效复位和 x0 恒为零。",
    "进阶：实现 RV32I 寄存器堆，32 × 32 位，两路组合读端口（rs1、rs2）和一路同步写端口（rd，由 we 使能，clk 上升沿写入）；rst_n 低有效异步清零所有寄存器；写入 x0 永远被忽略，读 x0 永远返回 0。",
    "边界：实现一个 RV32I 寄存器堆，满足下列约束：读端口必须组合输出（同周期可见），写端口必须时序（clk 上升沿触发）；当 rd 与 rs1/rs2 同地址时，该周期读到的是旧值，下一周期读到的是新值；写 x0 不生效。",
    "基础：实现一个 32 位 PC 寄存器，复位值为 0x00000000，每个时钟上升沿按 pc_next 更新。",
    "进阶：实现一个 RV32I PC 单元，输入 pc_next、branch_taken、jump_taken、stall，支持同步复位到 RESET_VECTOR（参数默认 0x00000000）；stall 有效时保持不变。",
    "基础：实现一个 RV32I Load/Store Unit，支持 lw/sw、按字对齐、复位后 ready 输出。",
    "进阶：实现 RV32I LSU，支持 LB、LH、LW、LBU、LHU 和 SB、SH、SW；32 位地址总线与 32 位数据总线，地址未对齐时输出 misalign 异常信号；读操作根据 funct3 做符号/零扩展。",
    "边界：LSU 对 LH/LW/SH/SW 严格检查对齐（地址低位必须为 0），不对齐时拉高 addr_misaligned 且不发起总线访问；LB/LBU 允许任意字节对齐。",
    "基础：实现一个 RV32I 指令译码器，输入 32 位 instr，输出 opcode、rs1、rs2、rd、funct3、funct7。",
    "进阶：实现 RV32I instruction decoder，解析 R/I/S/B/U/J 六种指令格式；输出 rs1、rs2、rd、opcode、funct3、funct7、imm_type（2 位枚举指示立即数类型）以及 illegal_instr（opcode 不在合法 RV32I 集合时置 1）。",
    "边界：译码器必须在 1 个组合周期内完成；opcode 为 0x00000000（全 0）和 0xFFFFFFFF（全 1）时必须标记 illegal_instr。",
    "基础：实现 RV32I 立即数生成器，根据指令格式输出 32 位带符号扩展立即数。",
    "进阶：实现 RV32I immediate generator，输入 32 位 instr 和 3 位 imm_type（I/S/B/U/J 五类），按 RV32I 规范拼装 imm 的各个字段并做符号扩展；U-type 低 12 位补零，J-type 最低位补零。",
    "边界：立即数生成器对 B-type 和 J-type 必须正确处理\"非连续字段\"的拼装（如 B 型 imm[12|10:5|4:1|11]），测试至少覆盖最大正数、最大负数、0 三种边界。",
    "基础：实现 RV32I 单周期控制器，根据 opcode 输出 RegWrite、ALUSrc、MemRead、MemWrite、Branch 五个控制信号。",
    "进阶：实现 RV32I 多周期主控 FSM，状态集合为 {FETCH, DECODE, EXECUTE, MEM, WB}，状态转移由 opcode 决定：R/I 型在 EXECUTE 后直接跳到 WB，Load/Store 经过 MEM，Branch/Jump 在 EXECUTE 后直接回 FETCH；rst_n 低有效复位到 FETCH。",
    "边界：控制器对未知 opcode 进入一个单独的 ILLEGAL 状态，拉高 trap 信号并回到 FETCH；trap 不改写寄存器与内存。",
    "实现 RV32I 五级流水线的 forwarding unit：输入 EX 级 rs1/rs2、MEM 级 rd、WB 级 rd 及对应 RegWrite，输出 forward_a、forward_b（2 位，00=寄存器堆、01=MEM 旁路、10=WB 旁路）；MEM 优先于 WB。",
    "实现 RV32I 五级流水线的 hazard detection unit，识别 load-use 冒险并产生 stall_if、stall_id、flush_ex；其他情况全部置 0。",
    "实现一个 2 位饱和计数器分支预测器，1024 项 BHT，index 取 PC[11:2]；输入 update 信号按分支实际方向更新状态机（SN→WN→WT→ST）。",
    "实现 RV32I 五级流水线的 IF/ID 级间寄存器，寄存 PC 和 instr；输入 flush 有效时下周期输出全 0（等效 NOP），stall 有效时保持不变。",
    "实现 ID/EX 级间寄存器，寄存 rs1_data、rs2_data、imm、rd、控制信号（ALUSrc、ALUOp、MemRead、MemWrite、RegWrite、MemToReg、Branch）；复位后全部清零。",
    "基础：实现一个 8 位同步计数器，clk 上升沿自增，rst_n 低有效复位到 0。",
    "进阶：实现一个参数化位宽（WIDTH 默认 32）的可加载同步计数器，支持 load（同步装载 din）、en（使能）、rst_n（低有效异步复位）；溢出自动回绕。",
    "实现一个 8 位 UART 发送器，输入 tx_data、tx_start，输出 tx 串行线与 tx_busy；波特率由参数 CLKS_PER_BIT 控制，默认 16。",
    "实现一个 GPIO 模块，8 根可配置方向的引脚，通过 memory-mapped 寄存器（DDR、PORT、PIN）控制；clk 上升沿同步采样输入。",
    "基础：实现一个单周期 RV32I CPU 核，包含 PC、IMEM 接口、译码、寄存器堆、ALU、DMEM 接口、写回；支持 RV32I 基础指令集。",
    "进阶：实现单周期 rv32i_core，顶层端口为 clk、rst_n、imem_addr、imem_rdata、dmem_addr、dmem_rdata、dmem_wdata、dmem_wstrb、dmem_we；内部子模块：pc、if_mem、decoder、regfile、immgen、alu、branch_unit、lsu、controller；支持所有 RV32I 指令（算术、逻辑、分支、跳转、load/store、lui/auipc）。",
    "边界：单周期核在复位后从 RESET_VECTOR=0x00000000 开始取指；遇到非法指令时 PC 停止前进并拉高 trap。",
    "实现五级流水线 RV32I 核（IF / ID / EX / MEM / WB），包含 forwarding、load-use 冒险检测、分支在 EX 级解决；提供完整的级间寄存器与流控信号。",
    "实现一个 RV32I branch comparator，输入 rs1_data、rs2_data 和 funct3，支持 BEQ、BNE、BLT、BGE、BLTU、BGEU 六种比较，输出 branch_taken。",
    "实现一个 RV32I branch target generator，输入 pc、rs1_data、imm、is_branch、is_jal、is_jalr、branch_taken，输出 next_pc；JALR 结果最低位必须清零。",
    "实现一个 RV32I writeback mux，输入 alu_result、mem_rdata、pc_plus4、imm_u 和 2 位 wb_sel，输出 rd_wdata；支持 ALU、Load、PC+4、U-type 四种写回来源。",
    "实现一个 RV32I byte-enable generator，输入 funct3、addr[1:0] 和 mem_we，输出 dmem_wstrb[3:0] 与 addr_misaligned；SB/SH/SW 要按小端序生成写掩码。",
    "实现一个 RV32I branch unit，输入 pc、rs1_data、rs2_data、imm、funct3、is_branch、is_jal、is_jalr，输出 branch_taken 和 target_pc；B-type 使用 branch comparator，JAL/JALR 无条件跳转。",
]


@dataclass
class RunResult:
    """记录单条提示词的执行结果。"""

    index: int
    ok: bool
    returncode: int
    seconds: float


def build_parser() -> argparse.ArgumentParser:
    """构建脚本参数。"""

    parser = argparse.ArgumentParser(description="逐条执行内置提示词。")
    parser.add_argument("--start", type=int, default=1, help="从第几条开始执行，默认 1。")
    parser.add_argument("--limit", type=int, default=0, help="最多执行几条，0 表示全部。")
    parser.add_argument("--timeout", type=int, default=0, help="单条超时秒数，0 表示不限制。")
    parser.add_argument("--python", default=sys.executable, help="Python 解释器路径。")
    parser.add_argument("--list", action="store_true", help="只列出提示词，不执行。")
    parser.add_argument("--dry-run", action="store_true", help="只打印命令，不执行。")
    parser.add_argument("--stop-on-failure", action="store_true", help="失败后立即停止。")
    return parser


def main() -> int:
    """按顺序执行提示词。"""

    args = build_parser().parse_args()
    project_root = Path(__file__).resolve().parents[1]
    prompts = select_prompts(start=args.start, limit=args.limit)

    if args.list:
        for index, prompt in prompts:
            print(f"{index:02d}. {prompt}")
        return 0

    print(f"项目根目录: {project_root}")
    print(f"计划执行: {len(prompts)} 条")

    results: list[RunResult] = []
    for order, (index, prompt) in enumerate(prompts, start=1):
        print("\n" + "=" * 80)
        print(f"开始执行 [{order}/{len(prompts)}] 原始编号 {index}")
        print(prompt)
        print("=" * 80)

        command = [args.python, "main.py", "chat", "--query", prompt]
        if args.dry_run:
            print("命令:", " ".join(command))
            results.append(RunResult(index=index, ok=True, returncode=0, seconds=0.0))
            continue

        result = run_command(
            index=index,
            command=command,
            cwd=project_root,
            timeout=None if args.timeout <= 0 else args.timeout,
        )
        results.append(result)

        status = "成功" if result.ok else "失败"
        print(f"完成 [{index}] {status}，耗时 {result.seconds:.1f}s，退出码 {result.returncode}")
        if not result.ok and args.stop_on_failure:
            print("检测到失败，停止后续执行。")
            break

    success_count = sum(1 for result in results if result.ok)
    failed_count = len(results) - success_count
    print("\n" + "=" * 80)
    print(f"批量执行结束：成功 {success_count} 条，失败 {failed_count} 条。")
    print("=" * 80)
    return 0 if failed_count == 0 else 1


def select_prompts(start: int, limit: int) -> list[tuple[int, str]]:
    """按起始编号和数量选择提示词。"""

    if start < 1:
        raise ValueError("--start 必须大于等于 1")
    indexed = list(enumerate(PROMPTS, start=1))[start - 1 :]
    if limit > 0:
        indexed = indexed[:limit]
    return indexed


def run_command(index: int, command: list[str], cwd: Path, timeout: int | None) -> RunResult:
    """执行单条命令，输出直接继承当前终端。"""

    started = time.monotonic()
    try:
        completed = subprocess.run(command, cwd=cwd, timeout=timeout, check=False)
        returncode = completed.returncode
    except subprocess.TimeoutExpired:
        print(f"任务超时：超过 {timeout} 秒。")
        returncode = 124
    seconds = time.monotonic() - started
    return RunResult(index=index, ok=(returncode == 0), returncode=returncode, seconds=seconds)


if __name__ == "__main__":
    raise SystemExit(main())
