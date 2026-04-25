# 毕业设计项目

本项目用于实现一个面向 RISC-V RTL 设计任务的多智能体自动化流程，覆盖需求理解、RTL 生成、测试平台构建、仿真验证与迭代修复等环节。

## 项目结构

- `src/`：核心源码，包括 CLI、工作流编排、智能体、工具与知识库访问层。
- `tests/`：项目测试代码。
- `docs/`：设计说明与论文章节草稿。
- `knowledge_base/`：RISC-V 相关知识库内容。
- `reference/`：参考资料与外部参考仓库（以 Git 子模块方式纳入）。
- `scripts/`：辅助脚本。

## 环境准备

建议使用 Python 3.10 及以上版本，并先安装依赖：

```bash
pip install -r requirements.txt
```

## 常用入口

项目顶层入口为：

```bash
python main.py
```

如需查看命令行参数，可运行：

```bash
python main.py --help
```

## 获取完整参考仓库

本项目的 `reference/RTL-Coder`、`reference/VerilogCoder` 与 `reference/verilog-eval` 使用 Git 子模块管理。首次克隆后请执行：

```bash
git submodule update --init --recursive
```

## 说明

- 根目录 `.env` 为本地环境文件，不纳入版本控制。
- `runs/` 与 `*.vcd` 属于运行生成产物，不纳入版本控制。
