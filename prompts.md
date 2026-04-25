# RISC-V 模块生成示例提示词

本项目支持的黄金模型：`alu`、`register_file`、`instruction_decoder`、`immediate_generator`、`controller_fsm`、`load_store_unit`；另外支持 `counter` 与顶层 `rv32i_core_single_cycle`，以及无黄金模型时走 `custom` 路径。

每个分类下按 **基础 / 进阶 / 边界** 三档给出可直接粘贴到 REPL 的中文提示词。

---

## 一、运算核心

### 1.1 ALU（算术逻辑单元）

- 基础：实现一个 RV32I ALU，支持加减、与或异或和非法操作码默认清零。
- 进阶：实现一个 32 位 RV32I ALU，输入为两个 32 位操作数 a、b 和 4 位 op，支持 ADD、SUB、AND、OR、XOR、SLL、SRL、SRA、SLT、SLTU 十种运算，并输出一位 zero 标志表示结果是否为零。
- 边界：实现 RV32I ALU，支持全部十种运算；移位量取 b 的低 5 位，SLT 作有符号比较，SLTU 作无符号比较，非法 op 时结果清零且 zero=1。

### 1.2 乘除法扩展（M 扩展，作为 custom 模块生成）

- 实现一个 32 位有符号乘法器，输入 a、b 为 32 位补码，输出 64 位乘积 {hi, lo}，对应 RV32M 的 MUL/MULH 指令。
- 实现一个 32 位整数除法器，支持有符号与无符号两种模式（div_signed 控制位），输出商与余数；被除数全 1 且除数 0 时按 RV32M 规范返回约定值。

---

## 二、寄存器与存储

### 2.1 通用寄存器文件

- 基础：实现一个 RV32I 寄存器文件，支持双读单写、低有效复位和 x0 恒为零。
- 进阶：实现 RV32I 寄存器堆，32 × 32 位，两路组合读端口（rs1、rs2）和一路同步写端口（rd，由 we 使能，clk 上升沿写入）；rst_n 低有效异步清零所有寄存器；写入 x0 永远被忽略，读 x0 永远返回 0。
- 边界：实现一个 RV32I 寄存器堆，满足下列约束：读端口必须组合输出（同周期可见），写端口必须时序（clk 上升沿触发）；当 rd 与 rs1/rs2 同地址时，该周期读到的是旧值，下一周期读到的是新值；写 x0 不生效。

### 2.2 PC / 程序计数器

- 基础：实现一个 32 位 PC 寄存器，复位值为 0x00000000，每个时钟上升沿按 pc_next 更新。
- 进阶：实现一个 RV32I PC 单元，输入 pc_next、branch_taken、jump_taken、stall，支持同步复位到 RESET_VECTOR（参数默认 0x00000000）；stall 有效时保持不变。

### 2.3 Load/Store 单元（LSU）

- 基础：实现一个 RV32I Load/Store Unit，支持 lw/sw、按字对齐、复位后 ready 输出。
- 进阶：实现 RV32I LSU，支持 LB、LH、LW、LBU、LHU 和 SB、SH、SW；32 位地址总线与 32 位数据总线，地址未对齐时输出 misalign 异常信号；读操作根据 funct3 做符号/零扩展。
- 边界：LSU 对 LH/LW/SH/SW 严格检查对齐（地址低位必须为 0），不对齐时拉高 addr_misaligned 且不发起总线访问；LB/LBU 允许任意字节对齐。

---

## 三、译码与控制

### 3.1 指令译码器

- 基础：实现一个 RV32I 指令译码器，输入 32 位 instr，输出 opcode、rs1、rs2、rd、funct3、funct7。
- 进阶：实现 RV32I instruction decoder，解析 R/I/S/B/U/J 六种指令格式；输出 rs1、rs2、rd、opcode、funct3、funct7、imm_type（2 位枚举指示立即数类型）以及 illegal_instr（opcode 不在合法 RV32I 集合时置 1）。
- 边界：译码器必须在 1 个组合周期内完成；opcode 为 0x00000000（全 0）和 0xFFFFFFFF（全 1）时必须标记 illegal_instr。

### 3.2 立即数生成器

- 基础：实现 RV32I 立即数生成器，根据指令格式输出 32 位带符号扩展立即数。
- 进阶：实现 RV32I immediate generator，输入 32 位 instr 和 3 位 imm_type（I/S/B/U/J 五类），按 RV32I 规范拼装 imm 的各个字段并做符号扩展；U-type 低 12 位补零，J-type 最低位补零。
- 边界：立即数生成器对 B-type 和 J-type 必须正确处理"非连续字段"的拼装（如 B 型 imm[12|10:5|4:1|11]），测试至少覆盖最大正数、最大负数、0 三种边界。

### 3.3 控制器 / 主控 FSM

- 基础：实现 RV32I 单周期控制器，根据 opcode 输出 RegWrite、ALUSrc、MemRead、MemWrite、Branch 五个控制信号。
- 进阶：实现 RV32I 多周期主控 FSM，状态集合为 {FETCH, DECODE, EXECUTE, MEM, WB}，状态转移由 opcode 决定：R/I 型在 EXECUTE 后直接跳到 WB，Load/Store 经过 MEM，Branch/Jump 在 EXECUTE 后直接回 FETCH；rst_n 低有效复位到 FETCH。
- 边界：控制器对未知 opcode 进入一个单独的 ILLEGAL 状态，拉高 trap 信号并回到 FETCH；trap 不改写寄存器与内存。

### 3.4 Hazard / Forwarding（流水线相关，custom）

- 实现 RV32I 五级流水线的 forwarding unit：输入 EX 级 rs1/rs2、MEM 级 rd、WB 级 rd 及对应 RegWrite，输出 forward_a、forward_b（2 位，00=寄存器堆、01=MEM 旁路、10=WB 旁路）；MEM 优先于 WB。
- 实现 RV32I 五级流水线的 hazard detection unit，识别 load-use 冒险并产生 stall_if、stall_id、flush_ex；其他情况全部置 0。

### 3.5 分支预测（custom）

- 实现一个 2 位饱和计数器分支预测器，1024 项 BHT，index 取 PC[11:2]；输入 update 信号按分支实际方向更新状态机（SN→WN→WT→ST）。

---

## 四、流水线级间寄存器（custom）

- 实现 RV32I 五级流水线的 IF/ID 级间寄存器，寄存 PC 和 instr；输入 flush 有效时下周期输出全 0（等效 NOP），stall 有效时保持不变。
- 实现 ID/EX 级间寄存器，寄存 rs1_data、rs2_data、imm、rd、控制信号（ALUSrc、ALUOp、MemRead、MemWrite、RegWrite、MemToReg、Branch）；复位后全部清零。

---

## 五、辅助外设

### 5.1 计数器

- 基础：实现一个 8 位同步计数器，clk 上升沿自增，rst_n 低有效复位到 0。
- 进阶：实现一个参数化位宽（WIDTH 默认 32）的可加载同步计数器，支持 load（同步装载 din）、en（使能）、rst_n（低有效异步复位）；溢出自动回绕。

### 5.2 UART / SPI / GPIO 占位（custom）

- 实现一个 8 位 UART 发送器，输入 tx_data、tx_start，输出 tx 串行线与 tx_busy；波特率由参数 CLKS_PER_BIT 控制，默认 16。
- 实现一个 GPIO 模块，8 根可配置方向的引脚，通过 memory-mapped 寄存器（DDR、PORT、PIN）控制；clk 上升沿同步采样输入。

---

## 六、顶层核

### 6.1 单周期 RV32I 核

- 基础：实现一个单周期 RV32I CPU 核，包含 PC、IMEM 接口、译码、寄存器堆、ALU、DMEM 接口、写回；支持 RV32I 基础指令集。
- 进阶：实现单周期 rv32i_core，顶层端口为 clk、rst_n、imem_addr、imem_rdata、dmem_addr、dmem_rdata、dmem_wdata、dmem_wstrb、dmem_we；内部子模块：pc、if_mem、decoder、regfile、immgen、alu、branch_unit、lsu、controller；支持所有 RV32I 指令（算术、逻辑、分支、跳转、load/store、lui/auipc）。
- 边界：单周期核在复位后从 RESET_VECTOR=0x00000000 开始取指；遇到非法指令时 PC 停止前进并拉高 trap。

### 6.2 五级流水线核（custom）

- 实现五级流水线 RV32I 核（IF / ID / EX / MEM / WB），包含 forwarding、load-use 冒险检测、分支在 EX 级解决；提供完整的级间寄存器与流控信号。

---

## 七、验证 / 边界用例提示词模板

以下不是独立模块，而是**可附加在上面任何提示词之后**的补充要求，用来强制覆盖某些边界：

- 请确保处理所有非法或未定义 opcode 的情况，默认输出为 0 并拉高 illegal 标志。
- 请严格遵守 RV32I 规范：移位量只取低 5 位；SLT 为有符号比较，SLTU 为无符号比较。
- 请在 testbench 覆盖至少以下用例：两个操作数同为 0、同为 0xFFFFFFFF、一正一负、最大正数与最小负数相加导致溢出。
- 同步复位与异步复位请按规格实现，不要混用；复位电平为低有效（rst_n）。
- 所有写端口须在 clk 上升沿触发，读端口如规格要求组合输出则不得引入寄存器。

---

## 用法

在 `gd >>` 提示符后直接粘贴任意一条即可，例如：

```
gd >> 实现一个 RV32I 寄存器文件，支持双读单写、低有效复位和 x0 恒为零。
```

若希望生成多个模块，重复输入不同提示词即可，每次会生成一个独立的 `runs/<timestamp>-<module_name>/` 目录。
