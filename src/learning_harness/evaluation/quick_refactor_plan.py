#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lh_refactor_plan.py
====================

“lh” 架构重构方案 —— 可运行的规划与校验工具（非纯文档）。

★★★ 重要声明（脱敏与假设）★★★
本文件不包含、不引用任何真实项目的源码、文件路径、类名、业务规则或现状缺陷。
所有具体数字、依赖边、风险条目均为 **可配置的合成示例数据**，仅用于演示本工具
的数据模型与算法如何工作。真实使用时，请通过 --from-json 传入你自己脱敏后的
基线数据。

已知的唯一真实约束（来自用户需求）：
    - 文件总数   = 106
    - 代码总行数 = 27464
    - 测试总数   = 896
    - 模块集合   = {memory, governance, harness, evaluation}

未知之处（现状缺陷、真实依赖关系、真实风险等级等）一律使用占位/可配置输入表达，
并在 ASSUMPTIONS 中列出假设，不得臆造。

本工具仅使用 Python 3.11+ 标准库，无第三方依赖，无网络访问，无任何密钥。

用法：
    python lh_refactor_plan.py                      # 使用内置合成示例数据，输出完整中文计划
    python lh_refactor_plan.py --to-json baseline.json   # 导出示例基线数据到 JSON
    python lh_refactor_plan.py --from-json baseline.json # 从 JSON 读取基线数据后规划
    python lh_refactor_plan.py --format text --strict    # 纯文本输出；自检失败时返回非零退出码
    python lh_refactor_plan.py --weights coupling=0.4,risk=0.3,coverage=0.2,size=0.1

退出码：
    0 = 自检全部通过
    1 = 自检存在失败项（质量门阻断）
    2 = 参数/数据错误
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Tuple, Optional, Set, Any

# ---------------------------------------------------------------------------
# 假设声明（ASSUMPTIONS） —— 在报告中会被打印出来，保持透明
# ---------------------------------------------------------------------------
ASSUMPTIONS: List[str] = [
    "本工具不包含、不引用任何真实项目源码、文件路径、类名或业务规则；所有标识符均为占位/配置项。",
    "基线总量（文件数=106，代码行数=27464，测试数=896）为用户给定的脱敏统计口径，被当作外部输入常量对待，"
    "不代表本工具凭空捏造的事实。",
    "四个模块名 memory / governance / harness / evaluation 为用户给定的脱敏模块集合；"
    "此处给出的职责描述是通用重构方法学下的合理占位定义，非真实项目的业务规则。",
    "模块间依赖边、风险条目、覆盖率代理指标、变更风险评分等均为可配置的合成示例数据，"
    "并不代表任何真实项目的现状缺陷或真实耦合关系。",
    "“防腐层 / 接缝 / 绞杀者模式 / 双写-影子验证”均为公开的通用重构方法学概念，"
    "此处以可配置规则表与阶段数据实现，不假设具体技术栈、框架或语言版本。",
    "质量门阈值（如测试数不得下降的百分比容忍度）为可配置参数，内置默认值仅为演示，"
    "真实使用时必须由使用者依据实际项目基线调整。",
    "优先级评分权重默认值（耦合/风险/覆盖率缺口/规模）为同等重要性的示例配置，"
    "不隐含对任何真实模块的现状判断。",
]

TOTAL_FILES = 106
TOTAL_LINES = 27464
TOTAL_TESTS = 896
MODULE_NAMES: Tuple[str, ...] = ("memory", "governance", "harness", "evaluation")

# 模块分层（数值越大表示越“上层”，依赖只允许从上层指向下层，即数值大 -> 数值小）。
# 这是“目标架构”的核心规则表，用来机械化检查依赖方向是否违规。
#   memory      (L0): 共享内核，承载最基础的数据/状态能力；设计目标是“共享内核最小化”，
#                      即 memory 不应再依赖任何其他 lh 模块。
#   evaluation  (L1): 对 memory 提供的数据进行评估/打分，可以依赖 memory。
#   harness     (L2): 编排/驱动评估与内存交互的执行骨架，可依赖 memory、evaluation。
#   governance  (L3): 策略与准入控制，位于最上层，可依赖其余三者，但其余三者不可依赖它。
LAYER: Dict[str, int] = {
    "memory": 0,
    "evaluation": 1,
    "harness": 2,
    "governance": 3,
}

# 接口隔离 / 防腐层占位说明：任何跨层调用都应通过模块对外暴露的“端口接口”
# （port interface）进行，而不是直接引用对方内部实现细节；这里不模拟具体代码符号，
# 只在规则表与阶段计划中体现“必须新增接口隔离层”这一要求。
ANTI_CORRUPTION_NOTE = (
    "跨模块调用必须经由目标模块导出的端口接口（抽象边界），禁止绕过接口直接访问内部实现；"
    "违反方向规则的旧调用在“接缝引入”阶段应改造为经由适配器/防腐层的调用。"
)


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ModuleBaseline:
    """单个模块的基线度量（文件/行数/测试数均为脱敏合成数据）。"""

    name: str
    files: int
    lines: int
    tests: int
    coverage_proxy: float = 0.0   # 0..1，测试覆盖率的代理指标（占位，非真实采集值）
    change_risk: float = 0.0      # 0..1，变更风险代理指标（占位，可来自历史缺陷密度等）

    def validate_ranges(self) -> List[str]:
        problems = []
        if self.files < 0 or self.lines < 0 or self.tests < 0:
            problems.append(f"模块 {self.name} 的 files/lines/tests 不可为负数。")
        if not (0.0 <= self.coverage_proxy <= 1.0):
            problems.append(f"模块 {self.name} 的 coverage_proxy 必须在 [0,1] 区间，实际为 {self.coverage_proxy}。")
        if not (0.0 <= self.change_risk <= 1.0):
            problems.append(f"模块 {self.name} 的 change_risk 必须在 [0,1] 区间，实际为 {self.change_risk}。")
        return problems


@dataclass(frozen=True)
class DependencyEdge:
    """模块间依赖边：source 依赖 target（source -> target）。"""

    source: str
    target: str
    weight: float = 1.0   # 耦合强度代理指标（占位，如调用次数/引用数的归一化值）
    note: str = ""


@dataclass(frozen=True)
class RiskItem:
    id: str
    description: str
    severity: str   # low | medium | high | critical
    mitigation: str

    VALID_SEVERITIES = ("low", "medium", "high", "critical")

    def validate(self) -> List[str]:
        if self.severity not in self.VALID_SEVERITIES:
            return [f"风险项 {self.id} 的 severity '{self.severity}' 不在允许集合 {self.VALID_SEVERITIES} 内。"]
        return []


@dataclass
class Baseline:
    modules: Dict[str, ModuleBaseline]
    dependencies: List[DependencyEdge]
    risks: List[RiskItem]

    # ---- 序列化 ----
    def to_dict(self) -> Dict[str, Any]:
        return {
            "modules": {name: asdict(mb) for name, mb in self.modules.items()},
            "dependencies": [asdict(e) for e in self.dependencies],
            "risks": [asdict(r) for r in self.risks],
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "Baseline":
        try:
            modules = {
                name: ModuleBaseline(**mb) for name, mb in data["modules"].items()
            }
            dependencies = [DependencyEdge(**e) for e in data["dependencies"]]
            risks = [RiskItem(**r) for r in data["risks"]]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"基线 JSON 结构不合法：{exc}") from exc
        return Baseline(modules=modules, dependencies=dependencies, risks=risks)


# ---------------------------------------------------------------------------
# 内置合成示例数据（演示用，数字之和精确等于 106 / 27464 / 896）
# ---------------------------------------------------------------------------
def build_default_baseline() -> Baseline:
    """构造内置合成示例基线数据。

    各模块 files/lines/tests 之和分别精确等于 106 / 27464 / 896：
        files: 22 + 30 + 28 + 26 = 106
        lines: 5000 + 8000 + 7500 + 6964 = 27464
        tests: 160 + 260 + 240 + 236 = 896
    """
    modules = {
        "memory": ModuleBaseline(
            name="memory", files=22, lines=5000, tests=160,
            coverage_proxy=0.72, change_risk=0.35,
        ),
        "governance": ModuleBaseline(
            name="governance", files=30, lines=8000, tests=260,
            coverage_proxy=0.55, change_risk=0.70,
        ),
        "harness": ModuleBaseline(
            name="harness", files=28, lines=7500, tests=240,
            coverage_proxy=0.60, change_risk=0.55,
        ),
        "evaluation": ModuleBaseline(
            name="evaluation", files=26, lines=6964, tests=236,
            coverage_proxy=0.65, change_risk=0.45,
        ),
    }
    dependencies = [
        DependencyEdge("evaluation", "memory", weight=0.6, note="评估读取内存状态（占位）"),
        DependencyEdge("harness", "memory", weight=0.4, note="执行骨架读取内存状态（占位）"),
        DependencyEdge("harness", "evaluation", weight=0.5, note="执行骨架调用评估结果（占位）"),
        DependencyEdge("governance", "memory", weight=0.3, note="策略读取内存状态（占位）"),
        DependencyEdge("governance", "harness", weight=0.7, note="策略准入控制执行骨架（占位）"),
        DependencyEdge("governance", "evaluation", weight=0.5, note="策略读取评估结果（占位）"),
    ]
    risks = [
        RiskItem("R1", "跨模块隐式耦合导致迁移时行为漂移（占位风险描述）", "high",
                 "引入特征测试固化当前对外可观察行为，迁移前后对比"),
        RiskItem("R2", "共享内核（memory）变更影响面大（占位风险描述）", "critical",
                 "冻结 memory 对外接口，新增防腐层隔离下游直接依赖"),
        RiskItem("R3", "迁移过程中测试数量/覆盖率下降未被及时发现（占位风险描述）", "medium",
                 "质量门强制校验测试数不下降，CI 阻断不达标的合并"),
        RiskItem("R4", "双写/影子验证阶段数据不一致难以定位（占位风险描述）", "medium",
                 "影子流量只读对比，先在非关键路径验证，设置回滚开关"),
    ]
    return Baseline(modules=modules, dependencies=dependencies, risks=risks)


# ---------------------------------------------------------------------------
# 基线校验
# ---------------------------------------------------------------------------
@dataclass
class ValidationResult:
    ok: bool
    problems: List[str] = field(default_factory=list)

    def merge(self, other: "ValidationResult") -> "ValidationResult":
        return ValidationResult(ok=self.ok and other.ok, problems=self.problems + other.problems)


def validate_module_set(baseline: Baseline) -> ValidationResult:
    actual = set(baseline.modules.keys())
    expected = set(MODULE_NAMES)
    if actual == expected:
        return ValidationResult(True, [])
    missing = expected - actual
    extra = actual - expected
    problems = []
    if missing:
        problems.append(f"缺少模块：{sorted(missing)}")
    if extra:
        problems.append(f"存在未知模块：{sorted(extra)}")
    return ValidationResult(False, problems)


def validate_totals(baseline: Baseline) -> ValidationResult:
    problems: List[str] = []
    for mb in baseline.modules.values():
        problems.extend(mb.validate_ranges())

    total_files = sum(mb.files for mb in baseline.modules.values())
    total_lines = sum(mb.lines for mb in baseline.modules.values())
    total_tests = sum(mb.tests for mb in baseline.modules.values())

    if total_files != TOTAL_FILES:
        problems.append(f"文件总数不匹配：期望 {TOTAL_FILES}，实际 {total_files}。")
    if total_lines != TOTAL_LINES:
        problems.append(f"代码行数总数不匹配：期望 {TOTAL_LINES}，实际 {total_lines}。")
    if total_tests != TOTAL_TESTS:
        problems.append(f"测试总数不匹配：期望 {TOTAL_TESTS}，实际 {total_tests}。")

    return ValidationResult(ok=(len(problems) == 0), problems=problems)


def validate_dependencies(baseline: Baseline) -> ValidationResult:
    """校验依赖边：无自环、无未知模块引用；检测环（若存在则报告环路径，但不视为硬失败，
    由调用方决定是否阻断——此处返回的 ok 仅针对自环/未知模块，环路单独由 detect_cycles 报告。"""
    problems: List[str] = []
    known = set(baseline.modules.keys())
    for edge in baseline.dependencies:
        if edge.source == edge.target:
            problems.append(f"依赖边存在自环：{edge.source} -> {edge.target}。")
        if edge.source not in known:
            problems.append(f"依赖边引用未知模块（source）：{edge.source}")
        if edge.target not in known:
            problems.append(f"依赖边引用未知模块（target）：{edge.target}")
        if edge.weight < 0:
            problems.append(f"依赖边 {edge.source}->{edge.target} 的 weight 不可为负数（实际 {edge.weight}）。")
    return ValidationResult(ok=(len(problems) == 0), problems=problems)


def detect_cycles(baseline: Baseline) -> List[List[str]]:
    """基于 DFS 三色标记法检测依赖图中的环，返回所有检测到的环路径（节点序列，首尾不重复列出）。"""
    graph: Dict[str, List[str]] = {m: [] for m in baseline.modules.keys()}
    for edge in baseline.dependencies:
        if edge.source in graph and edge.target in graph:
            graph[edge.source].append(edge.target)

    WHITE, GRAY, BLACK = 0, 1, 2
    color: Dict[str, int] = {m: WHITE for m in graph}
    stack: List[str] = []
    cycles: List[List[str]] = []

    def dfs(node: str) -> None:
        color[node] = GRAY
        stack.append(node)
        for nxt in graph.get(node, []):
            if color.get(nxt, WHITE) == WHITE:
                dfs(nxt)
            elif color.get(nxt) == GRAY:
                # 找到环：从 stack 中 nxt 出现的位置到末尾
                if nxt in stack:
                    idx = stack.index(nxt)
                    cycle = stack[idx:] + [nxt]
                    cycles.append(cycle)
        stack.pop()
        color[node] = BLACK

    for node in sorted(graph.keys()):
        if color[node] == WHITE:
            dfs(node)
    return cycles


def check_layer_violations(baseline: Baseline) -> List[str]:
    """按照目标架构的分层规则表检查依赖方向是否违规：
    仅允许“上层 -> 下层”（LAYER[source] > LAYER[target]）。
    额外规则：共享内核 memory 的出度必须为 0（共享内核最小化原则）。
    """
    violations: List[str] = []
    for edge in baseline.dependencies:
        if edge.source not in LAYER or edge.target not in LAYER:
            continue  # 未知模块已经由 validate_dependencies 报告
        src_layer = LAYER[edge.source]
        tgt_layer = LAYER[edge.target]
        if src_layer <= tgt_layer:
            violations.append(
                f"依赖方向违规：{edge.source}(L{src_layer}) -> {edge.target}(L{tgt_layer})，"
                f"只允许上层依赖下层（数值更大 -> 数值更小）。"
            )
        if edge.source == "memory":
            violations.append(
                f"共享内核违规：memory 不应依赖其他模块，检测到 memory -> {edge.target}。"
            )
    return violations


# ---------------------------------------------------------------------------
# 优先级算法（批次排序）
# ---------------------------------------------------------------------------
DEFAULT_WEIGHTS: Dict[str, float] = {
    "coupling": 0.3,
    "risk": 0.3,
    "coverage_gap": 0.2,
    "size": 0.2,
}


def _minmax_normalize(values: Dict[str, float]) -> Dict[str, float]:
    if not values:
        return {}
    lo, hi = min(values.values()), max(values.values())
    if hi - lo < 1e-12:
        # 所有值相同，归一化没有区分度，统一给出 0.5（中性值），避免除零
        return {k: 0.5 for k in values}
    return {k: (v - lo) / (hi - lo) for k, v in values.items()}


def compute_priority_scores(
    baseline: Baseline, weights: Optional[Dict[str, float]] = None
) -> Dict[str, Dict[str, Any]]:
    """计算每个模块的可解释优先级评分。

    评分 = w_coupling*耦合度(归一化) + w_risk*变更风险 + w_coverage_gap*(1-覆盖率代理)
           + w_size*规模(按行数归一化)

    分数越高 -> 建议越先迁移（耦合高/风险高/覆盖率低/规模大的模块优先处理，
    以便尽快降低后续迁移的不确定性——这是一个可讨论的策略，权重可配置调整为相反语义）。

    返回：{module_name: {"score": float, "components": {...}, "reasons": [str,...]}}
    """
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)

    coupling_raw: Dict[str, float] = {m: 0.0 for m in baseline.modules}
    for edge in baseline.dependencies:
        if edge.source in coupling_raw:
            coupling_raw[edge.source] += edge.weight
        if edge.target in coupling_raw:
            coupling_raw[edge.target] += edge.weight

    coupling_norm = _minmax_normalize(coupling_raw)
    size_raw = {m: mb.lines for m, mb in baseline.modules.items()}
    size_norm = _minmax_normalize(size_raw)

    result: Dict[str, Dict[str, Any]] = {}
    for name, mb in baseline.modules.items():
        coverage_gap = 1.0 - mb.coverage_proxy
        components = {
            "coupling": coupling_norm.get(name, 0.0),
            "risk": mb.change_risk,
            "coverage_gap": coverage_gap,
            "size": size_norm.get(name, 0.0),
        }
        score = sum(w.get(k, 0.0) * v for k, v in components.items())
        reasons = [
            f"耦合度(归一化)={components['coupling']:.3f}（权重 {w.get('coupling', 0.0):.2f}）",
            f"变更风险={components['risk']:.3f}（权重 {w.get('risk', 0.0):.2f}）",
            f"覆盖率缺口(1-覆盖率代理)={components['coverage_gap']:.3f}（权重 {w.get('coverage_gap', 0.0):.2f}）",
            f"规模(行数归一化)={components['size']:.3f}（权重 {w.get('size', 0.0):.2f}）",
        ]
        result[name] = {"score": score, "components": components, "reasons": reasons}
    return result


@dataclass
class MigrationBatch:
    order: int
    module: str
    score: float
    reasons: List[str]
    preconditions: List[str]
    artifacts: List[str]
    risks: List[str]
    rollback_conditions: List[str]
    exit_criteria: List[str]


def build_migration_batches(baseline: Baseline, weights: Optional[Dict[str, float]] = None) -> List[MigrationBatch]:
    """按优先级评分生成迁移批次顺序。排序规则：score 降序；分数相同时按模块名字母序，
    确保排序结果稳定、可复现（不依赖字典遍历顺序或浮点误差）。
    """
    scores = compute_priority_scores(baseline, weights)
    ordered_names = sorted(scores.keys(), key=lambda name: (-round(scores[name]["score"], 9), name))

    batches: List[MigrationBatch] = []
    for i, name in enumerate(ordered_names, start=1):
        info = scores[name]
        batches.append(
            MigrationBatch(
                order=i,
                module=name,
                score=info["score"],
                reasons=info["reasons"],
                preconditions=[
                    f"{name} 模块的特征测试（characterization tests）已补齐并稳定通过",
                    "上一批次（若存在）已完成下线验收，未遗留阻断性回滚",
                ],
                artifacts=[
                    f"{name} 模块新旧实现并行运行报告（占位）",
                    f"{name} 模块接口隔离层/防腐层代码（占位）",
                ],
                risks=[
                    f"{name} 模块变更风险代理指标={baseline.modules[name].change_risk:.2f}，"
                    "需按风险等级安排额外评审",
                ],
                rollback_conditions=[
                    "关键路径特征测试失败",
                    "线上/集成环境双写差异超过预设阈值",
                ],
                exit_criteria=[
                    "该模块测试数不低于迁移前基线",
                    "该模块所有依赖边满足目标架构分层规则（无违规）",
                    "旧路径调用量降为 0 或已明确下线排期",
                ],
            )
        )
    return batches


# ---------------------------------------------------------------------------
# 分阶段迁移计划
# ---------------------------------------------------------------------------
@dataclass
class PhaseStage:
    index: int
    name: str
    description: str
    preconditions: List[str]
    artifacts: List[str]
    risks: List[str]
    rollback_conditions: List[str]
    exit_criteria: List[str]
    toggles: Dict[str, str] = field(default_factory=dict)


def build_phase_plan(baseline: Baseline, batches: List[MigrationBatch]) -> List[PhaseStage]:
    stages: List[PhaseStage] = []

    stages.append(PhaseStage(
        index=0,
        name="阶段0：基线冻结与特征测试（Characterization Tests）",
        description=(
            "冻结当前对外可观察行为作为基线，为每个模块补充“特征测试”（记录现状行为，"
            "而非验证正确性），作为后续重构的安全网。"
        ),
        preconditions=["已获得四个模块的文件/行数/测试数基线", "已识别关键路径（占位，由使用者补充）"],
        artifacts=["基线快照（本工具的 Baseline JSON）", "关键路径特征测试清单（占位）"],
        risks=["特征测试覆盖不全导致后续阶段引入隐藏回归"],
        rollback_conditions=["基线数据校验不通过（见质量门）"],
        exit_criteria=["validate_totals/validate_module_set/validate_dependencies 全部通过",
                        "detect_cycles 返回空列表或环路已被业务确认并记录"],
    ))

    stages.append(PhaseStage(
        index=1,
        name="阶段1：接缝引入（Seam Introduction）",
        description=(
            "在不改变外部行为的前提下，为每个模块的跨模块调用点引入“接缝”"
            "（可替换的调用入口）与防腐层/接口隔离层，为后续绞杀者式迁移做准备。" + ANTI_CORRUPTION_NOTE
        ),
        preconditions=["阶段0已完成", "目标架构分层规则表已评审确认（见 LAYER）"],
        artifacts=["各模块防腐层/适配器清单（占位）", "依赖方向违规检查报告（check_layer_violations）"],
        risks=["接缝引入本身改变了调用路径，需配合特征测试回归"],
        rollback_conditions=["接缝引入后特征测试出现非预期失败"],
        exit_criteria=["check_layer_violations 对当前依赖图返回空列表（或违规已登记整改计划）"],
    ))

    stages.append(PhaseStage(
        index=2,
        name="阶段2：绞杀者式逐步迁移（Strangler Migration）",
        description=(
            "按照 build_migration_batches 给出的批次顺序，逐模块将旧实现替换为新实现，"
            "每个批次独立可回滚，新旧实现通过接缝切换。"
        ),
        preconditions=["阶段1已完成，接缝/防腐层就绪"],
        artifacts=[f"批次顺序：{' -> '.join(b.module for b in batches)}（占位示例数据得出）"],
        risks=["批次之间存在隐藏耦合，导致迁移顺序假设失效（需结合 detect_cycles 复核）"],
        rollback_conditions=["当前批次质量门判定失败（见 QualityGate）"],
        exit_criteria=["当前批次所有验收门槛（见 MigrationBatch.exit_criteria）达成后才能进入下一批次"],
    ))

    stages.append(PhaseStage(
        index=3,
        name="阶段3：双写/影子验证（Dual-write / Shadow Validation，按需启用）",
        description=(
            "对于高风险模块（change_risk 较高），在正式切换前以“影子模式”并行运行新旧实现，"
            "只读对比结果差异，不对外产生副作用；通过开关控制是否启用，并预设回滚条件。"
        ),
        preconditions=["阶段2对应批次的新实现已具备只读对比能力"],
        artifacts=["影子对比报告（占位）"],
        risks=["影子验证基础设施本身的维护成本", "对比窗口期内新旧实现数据漂移"],
        rollback_conditions=["影子对比差异率超过预设阈值（占位阈值，需使用者配置）"],
        exit_criteria=["连续 N 个观测窗口内差异率低于阈值（N 与阈值为占位配置项）"],
        toggles={
            "SHADOW_MODE_ENABLED": "true|false —— 是否启用影子双写对比",
            "SHADOW_ROLLBACK_ON_DIVERGENCE": "true|false —— 差异超阈值时是否自动回滚到旧实现",
        },
    ))

    stages.append(PhaseStage(
        index=4,
        name="阶段4：旧路径下线（Decommission Legacy Path）",
        description="确认新实现稳定运行后，移除旧实现、旧接缝与影子对比基础设施，完成重构闭环。",
        preconditions=["目标模块已连续稳定运行达到预设观察期（占位）", "无遗留回滚诉求"],
        artifacts=["下线清单与变更记录（占位）", "最终文件/行数/测试数变化报告"],
        risks=["下线后发现未被特征测试覆盖的隐藏依赖"],
        rollback_conditions=["下线后关键路径特征测试失败且无法在观察期内修复"],
        exit_criteria=["旧实现代码/配置/开关全部移除", "质量门最终判定为通过"],
    ))

    return stages


# ---------------------------------------------------------------------------
# 质量门
# ---------------------------------------------------------------------------
@dataclass
class QualityGateReport:
    passed: bool
    checks: List[Tuple[str, bool, str]]  # (检查名, 是否通过, 说明)


def gate_test_count_non_decreasing(baseline_tests: int, new_tests: int) -> Tuple[bool, str]:
    ok = new_tests >= baseline_tests
    msg = f"测试数 {new_tests} {'>=' if ok else '<'} 基线 {baseline_tests}"
    return ok, msg


def gate_dependency_rules(baseline: Baseline) -> Tuple[bool, str]:
    violations = check_layer_violations(baseline)
    ok = len(violations) == 0
    msg = "无依赖方向违规" if ok else f"存在 {len(violations)} 条依赖方向违规：" + "；".join(violations)
    return ok, msg


def gate_cycle_free(baseline: Baseline) -> Tuple[bool, str]:
    cycles = detect_cycles(baseline)
    ok = len(cycles) == 0
    msg = "依赖图无环" if ok else f"检测到 {len(cycles)} 个环：" + "；".join(" -> ".join(c) for c in cycles)
    return ok, msg


def gate_size_report(old: Baseline, new: Baseline) -> Tuple[bool, str]:
    """行数/文件数变化报告：本门槛恒为“信息性通过”（不阻断），仅用于输出变化量。"""
    old_files = sum(m.files for m in old.modules.values())
    old_lines = sum(m.lines for m in old.modules.values())
    new_files = sum(m.files for m in new.modules.values())
    new_lines = sum(m.lines for m in new.modules.values())
    msg = (f"文件数变化 {old_files} -> {new_files} ({new_files - old_files:+d})，"
           f"行数变化 {old_lines} -> {new_lines} ({new_lines - old_lines:+d})")
    return True, msg


def run_quality_gate(baseline: Baseline, new_baseline: Optional[Baseline] = None) -> QualityGateReport:
    """综合质量门判定函数：任意一项硬性检查失败即整体判定为不通过（失败即阻断）。"""
    checks: List[Tuple[str, bool, str]] = []

    total_validation = validate_totals(baseline)
    checks.append(("基线总数校验", total_validation.ok, "；".join(total_validation.problems) or "通过"))

    module_set_validation = validate_module_set(baseline)
    checks.append(("模块集合校验", module_set_validation.ok, "；".join(module_set_validation.problems) or "通过"))

    dep_validation = validate_dependencies(baseline)
    checks.append(("依赖边合法性校验（自环/未知模块）", dep_validation.ok, "；".join(dep_validation.problems) or "通过"))

    cycle_ok, cycle_msg = gate_cycle_free(baseline)
    checks.append(("依赖环检测", cycle_ok, cycle_msg))

    layer_ok, layer_msg = gate_dependency_rules(baseline)
    checks.append(("目标架构依赖方向规则", layer_ok, layer_msg))

    risk_problems: List[str] = []
    for r in baseline.risks:
        risk_problems.extend(r.validate())
    checks.append(("风险条目合法性校验", len(risk_problems) == 0, "；".join(risk_problems) or "通过"))

    if new_baseline is not None:
        base_tests = sum(m.tests for m in baseline.modules.values())
        new_tests = sum(m.tests for m in new_baseline.modules.values())
        test_ok, test_msg = gate_test_count_non_decreasing(base_tests, new_tests)
        checks.append(("测试数不下降", test_ok, test_msg))

        size_ok, size_msg = gate_size_report(baseline, new_baseline)
        checks.append(("行数/文件数变化报告（信息性）", size_ok, size_msg))

    passed = all(ok for _, ok, _ in checks)
    return QualityGateReport(passed=passed, checks=checks)


# ---------------------------------------------------------------------------
# 报告渲染（中文 Markdown）
# ---------------------------------------------------------------------------
def render_markdown_report(
    baseline: Baseline,
    batches: List[MigrationBatch],
    stages: List[PhaseStage],
    gate_report: QualityGateReport,
    weights: Dict[str, float],
) -> str:
    lines: List[str] = []
    a = lines.append

    a("# lh 架构重构方案（自动生成）\n")
    a("> 本报告由 `lh_refactor_plan.py` 自动生成。所有具体数字与依赖边均为脱敏合成示例数据，"
      "仅用于演示规划工具本身的能力，不代表任何真实项目现状。\n")

    a("## 0. 假设声明\n")
    for i, item in enumerate(ASSUMPTIONS, start=1):
        a(f"{i}. {item}")
    a("")

    a("## 1. 基线数据\n")
    a("| 模块 | 文件数 | 行数 | 测试数 | 覆盖率代理 | 变更风险 |")
    a("|---|---:|---:|---:|---:|---:|")
    for name in MODULE_NAMES:
        mb = baseline.modules[name]
        a(f"| {mb.name} | {mb.files} | {mb.lines} | {mb.tests} | {mb.coverage_proxy:.2f} | {mb.change_risk:.2f} |")
    total_files = sum(m.files for m in baseline.modules.values())
    total_lines = sum(m.lines for m in baseline.modules.values())
    total_tests = sum(m.tests for m in baseline.modules.values())
    a(f"| **合计** | **{total_files}** | **{total_lines}** | **{total_tests}** | | |\n")

    a("### 依赖边（source -> target）\n")
    a("| 来源 | 目标 | 耦合权重 | 说明 |")
    a("|---|---|---:|---|")
    for e in baseline.dependencies:
        a(f"| {e.source} | {e.target} | {e.weight:.2f} | {e.note} |")
    a("")

    a("### 风险条目\n")
    for r in baseline.risks:
        a(f"- **[{r.severity}] {r.id}**：{r.description}；缓解措施：{r.mitigation}")
    a("")

    a("## 2. 目标架构：职责边界与依赖方向规则\n")
    a("模块分层（数字越大越“上层”，依赖只允许从上层指向下层）：\n")
    for name, layer in sorted(LAYER.items(), key=lambda kv: kv[1]):
        a(f"- L{layer}：**{name}**")
    a("")
    a(f"- 共享内核最小化原则：`memory` 位于 L0，禁止依赖任何其他 lh 模块。")
    a(f"- 接口隔离与防腐层：{ANTI_CORRUPTION_NOTE}")
    violations = check_layer_violations(baseline)
    if violations:
        a("\n**⚠ 检测到依赖方向违规：**")
        for v in violations:
            a(f"- {v}")
    else:
        a("\n当前依赖边全部满足分层规则，无违规。")
    a("")

    a("## 3. 分阶段迁移计划\n")
    for s in stages:
        a(f"### {s.name}\n")
        a(s.description + "\n")
        a("- **前置条件**：" + "；".join(s.preconditions))
        a("- **产物**：" + "；".join(s.artifacts))
        a("- **风险**：" + "；".join(s.risks))
        a("- **回滚条件**：" + "；".join(s.rollback_conditions))
        a("- **量化退出标准**：" + "；".join(s.exit_criteria))
        if s.toggles:
            a("- **开关**：" + "；".join(f"`{k}`={v}" for k, v in s.toggles.items()))
        a("")

    a("## 4. 优先级算法与迁移批次顺序\n")
    a(f"权重配置：{weights}\n")
    a("| 顺序 | 模块 | 综合评分 | 评分理由 |")
    a("|---:|---|---:|---|")
    for b in batches:
        a(f"| {b.order} | {b.module} | {b.score:.4f} | {'；'.join(b.reasons)} |")
    a("")

    a("## 5. 质量门自检结果\n")
    a("| 检查项 | 结果 | 说明 |")
    a("|---|---|---|")
    for name, ok, msg in gate_report.checks:
        a(f"| {name} | {'✅ 通过' if ok else '❌ 未通过'} | {msg} |")
    a("")
    a(f"**综合判定：{'✅ 全部通过' if gate_report.passed else '❌ 存在未通过项，判定为阻断'}**\n")

    return "\n".join(lines)


def render_text_report(
    baseline: Baseline,
    batches: List[MigrationBatch],
    stages: List[PhaseStage],
    gate_report: QualityGateReport,
    weights: Dict[str, float],
) -> str:
    """纯文本（非 Markdown）版报告，内容与 Markdown 版一致，仅去除表格/标题符号。"""
    md = render_markdown_report(baseline, batches, stages, gate_report, weights)
    out_lines = []
    for line in md.splitlines():
        line = line.lstrip("#").strip()
        line = line.replace("**", "").replace("`", "")
        out_lines.append(line)
    return "\n".join(out_lines)


# ---------------------------------------------------------------------------
# 自检入口（供 CLI 与测试复用）
# ---------------------------------------------------------------------------
@dataclass
class SelfCheckResult:
    gate_report: QualityGateReport
    cycles: List[List[str]]
    layer_violations: List[str]

    @property
    def passed(self) -> bool:
        return self.gate_report.passed


def run_self_check(baseline: Baseline) -> SelfCheckResult:
    gate_report = run_quality_gate(baseline)
    cycles = detect_cycles(baseline)
    violations = check_layer_violations(baseline)
    return SelfCheckResult(gate_report=gate_report, cycles=cycles, layer_violations=violations)


def parse_weights(spec: Optional[str]) -> Optional[Dict[str, float]]:
    if not spec:
        return None
    result: Dict[str, float] = {}
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"权重参数格式错误（应为 key=value）：'{part}'")
        key, value = part.split("=", 1)
        key = key.strip()
        try:
            result[key] = float(value.strip())
        except ValueError as exc:
            raise ValueError(f"权重参数 '{part}' 的值不是合法浮点数") from exc
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="lh 架构重构方案 —— 规划与校验工具（无参数运行使用内置合成示例数据）",
    )
    parser.add_argument("--from-json", metavar="PATH", help="从 JSON 文件读取基线数据（代替内置示例数据）")
    parser.add_argument("--to-json", metavar="PATH", help="将本次使用的基线数据导出为 JSON 文件")
    parser.add_argument("--format", choices=["markdown", "text"], default="markdown", help="报告输出格式")
    parser.add_argument("--weights", metavar="k=v,k=v", help="优先级算法权重覆盖，例如 coupling=0.4,risk=0.3,coverage_gap=0.2,size=0.1")
    parser.add_argument("--strict", action="store_true", help="自检失败时返回非零退出码（默认也会返回，此参数用于显式声明意图）")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        if args.from_json:
            with open(args.from_json, "r", encoding="utf-8") as f:
                data = json.load(f)
            baseline = Baseline.from_dict(data)
        else:
            baseline = build_default_baseline()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"[错误] 读取基线数据失败：{exc}", file=sys.stderr)
        return 2

    try:
        weights = parse_weights(args.weights)
    except ValueError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2

    if args.to_json:
        try:
            with open(args.to_json, "w", encoding="utf-8") as f:
                json.dump(baseline.to_dict(), f, ensure_ascii=False, indent=2)
        except OSError as exc:
            print(f"[错误] 写出基线 JSON 失败：{exc}", file=sys.stderr)
            return 2

    effective_weights = dict(DEFAULT_WEIGHTS)
    if weights:
        effective_weights.update(weights)

    batches = build_migration_batches(baseline, weights)
    stages = build_phase_plan(baseline, batches)
    gate_report = run_quality_gate(baseline)
    self_check = run_self_check(baseline)

    if args.format == "markdown":
        report = render_markdown_report(baseline, batches, stages, gate_report, effective_weights)
    else:
        report = render_text_report(baseline, batches, stages, gate_report, effective_weights)

    print(report)

    return 0 if self_check.passed else 1


if __name__ == "__main__":
    sys.exit(main())
