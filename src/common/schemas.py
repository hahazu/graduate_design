"""项目结构化对象定义。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any


def dataclass_to_dict(instance: Any) -> dict[str, Any]:
    """将 dataclass 安全转换为可序列化字典。"""

    return asdict(instance)


_PORT_LIST_FIELDS = {"ports", "input_ports", "output_ports"}
_STRING_LIST_FIELDS = {
    "state_elements",
    "function_points",
    "constraints",
    "timing_reset",
    "instruction_semantics",
    "memory_behavior",
    "verification_goals",
    "negative_cases",
    "submodules",
    "expected_behaviors",
    "check_rules",
    "coverage_points",
    "illegal_cases",
    "repair_hints_seed",
    "key_constraints",
    "timing_constraints",
    "boundary_conditions",
    "forbidden_behaviors",
    "verification_focus",
}


def _coerce_string_list(raw: Any) -> list[str]:
    """将输入规范化为非空字符串列表。"""

    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    return [text] if text else []


def _coerce_port_list(raw: Any) -> list["PortSpec"]:
    """将端口描述列表规范化为 PortSpec 列表。"""

    if not isinstance(raw, list):
        return []

    normalized: list[PortSpec] = []
    for item in raw:
        if isinstance(item, PortSpec):
            normalized.append(item)
            continue
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        direction = str(item.get("direction", "")).strip()
        if not name or not direction:
            continue
        normalized.append(
            PortSpec(
                name=name,
                direction=direction,
                width=str(item.get("width", "1") or "1"),
                description=str(item.get("description", "") or ""),
            )
        )
    return normalized


def structured_spec_from_dict(payload: dict[str, Any] | None) -> "StructuredSpec":
    """将任意规格字典规范化为 StructuredSpec。"""

    raw = dict(payload or {})
    valid_fields = {item.name for item in fields(StructuredSpec)}
    normalized: dict[str, Any] = {}

    for key in valid_fields:
        if key in _PORT_LIST_FIELDS:
            normalized[key] = _coerce_port_list(raw.get(key))
        elif key in _STRING_LIST_FIELDS:
            normalized[key] = _coerce_string_list(raw.get(key))
        elif key == "confidence":
            try:
                normalized[key] = float(raw.get(key, 0.0) or 0.0)
            except (TypeError, ValueError):
                normalized[key] = 0.0
        elif key in raw and raw[key] is not None:
            normalized[key] = raw[key]

    target_name = str(normalized.get("target_name", "") or raw.get("module_name", "") or "").strip()
    normalized["target_name"] = target_name or "generated_module"
    normalized["target_kind"] = str(normalized.get("target_kind", "") or "custom").strip() or "custom"

    return StructuredSpec(**normalized)


def normalize_structured_spec_dict(payload: dict[str, Any] | None) -> dict[str, Any]:
    """将规格字典规范化为兼容字段齐全的可序列化字典。"""

    raw = dict(payload or {})
    normalized = dataclass_to_dict(structured_spec_from_dict(raw))
    for key, value in raw.items():
        if key not in normalized and value is not None:
            normalized[key] = value
    return normalized


@dataclass
class PortSpec:
    """描述模块端口。"""

    name: str
    direction: str
    width: str = "1"
    description: str = ""


@dataclass
class StructuredSpec:
    """统一 DSL 与兼容字段并存的结构化规格对象。"""

    target_name: str
    target_kind: str
    abstraction_level: str = "module"
    ports: list[PortSpec] = field(default_factory=list)
    state_elements: list[str] = field(default_factory=list)
    function_points: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    timing_reset: list[str] = field(default_factory=list)
    instruction_semantics: list[str] = field(default_factory=list)
    memory_behavior: list[str] = field(default_factory=list)
    verification_goals: list[str] = field(default_factory=list)
    negative_cases: list[str] = field(default_factory=list)
    submodules: list[str] = field(default_factory=list)
    confidence: float = 0.0
    expected_behaviors: list[str] = field(default_factory=list)
    check_rules: list[str] = field(default_factory=list)
    coverage_points: list[str] = field(default_factory=list)
    illegal_cases: list[str] = field(default_factory=list)
    repair_hints_seed: list[str] = field(default_factory=list)
    source: str = "cli"
    feature_description: str = ""
    module_name: str = ""
    module_type: str = "combinational"
    input_ports: list[PortSpec] = field(default_factory=list)
    output_ports: list[PortSpec] = field(default_factory=list)
    key_constraints: list[str] = field(default_factory=list)
    timing_constraints: list[str] = field(default_factory=list)
    boundary_conditions: list[str] = field(default_factory=list)
    forbidden_behaviors: list[str] = field(default_factory=list)
    verification_focus: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """在统一 DSL 与旧字段之间建立兼容映射。"""

        if not self.module_name:
            self.module_name = self.target_name
        if self.ports and not (self.input_ports or self.output_ports):
            self.input_ports = [port for port in self.ports if port.direction == "input"]
            self.output_ports = [port for port in self.ports if port.direction == "output"]
        elif not self.ports and (self.input_ports or self.output_ports):
            self.ports = [*self.input_ports, *self.output_ports]
        if not self.key_constraints:
            self.key_constraints = list(self.constraints)
        if not self.timing_constraints:
            self.timing_constraints = list(self.timing_reset)
        if not self.boundary_conditions:
            self.boundary_conditions = list(self.negative_cases)
        if not self.forbidden_behaviors:
            self.forbidden_behaviors = list(self.illegal_cases)
        if not self.verification_focus:
            self.verification_focus = list(self.verification_goals)


@dataclass
class TaskPlanItem:
    """任务分解条目。"""

    task_id: str
    goal: str
    owner_role: str
    dependencies: list[str] = field(default_factory=list)
    verification_points: list[str] = field(default_factory=list)


@dataclass
class TaskPlan:
    """架构师输出的任务分解。"""

    module_name: str
    tasks: list[TaskPlanItem]


@dataclass
class RetrievalContext:
    """阶段 3 检索上下文对象。"""

    query: str
    role: str
    module: str
    retrieved_items: list[dict[str, Any]]
    selected_items: list[dict[str, Any]]
    selection_reason: list[str]


@dataclass
class AgentTraceEntry:
    """多智能体轮次摘要。"""

    round_id: int
    role_name: str
    input_summary: str
    output_summary: str
    approval_result: str
    next_action: str


@dataclass
class RunReport:
    """运行报告对象。"""

    run_id: str
    module_name: str
    command: str
    status: str
    summary: str
    repair_rounds: int
    generated_at: str
    run_path: str
    state_files: list[str]
    artifact_files: list[str]
    report_files: list[str]
    notes: list[str] = field(default_factory=list)
    input_spec_summary: str = ""
    role_collaboration_summary: list[str] = field(default_factory=list)
    compile_result: str = ""
    simulation_result: str = ""
    failure_classification: str = ""
    termination_condition: str = ""
    last_failure_round: int = 0
    primary_owner: str = ""
    primary_kind: str = ""
    rerun_plan: str = ""


@dataclass
class RunContext:
    """单次运行上下文。"""

    run_id: str
    run_dir: Path
    module_name: str
    spec_text: str
    repair_rounds: int = 0
