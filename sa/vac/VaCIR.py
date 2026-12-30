"""VaC 请求、执行记录与报告的字段约定。所有结构在运行时均沿用原有字典格式。"""

from collections.abc import Mapping
from typing import Literal, NotRequired, TypedDict

Verdict = Literal["pass", "fail", "inconclusive"]
# 同一控件可以检查不同属性。None 表示无法可靠读取，不能当作 False。
Observations = dict[tuple[str, str], bool | None]


class ActionStep(TypedDict):
    """单个动作。目标、坐标是否必填由驱动按动作类型校验。"""

    action: str
    target: NotRequired[str]
    coordinates: NotRequired[list[int]]
    exclude: NotRequired[str]
    direction: NotRequired[str]


class AcceptanceSpec(TypedDict):
    """用户确认的设备验收规格。没有触发动作时只核对当前状态。"""

    step_id: str
    screen: str
    target: str
    prepare: list[str]
    trigger: ActionStep | None
    property: Literal["visible", "position_unchanged"]
    expected: bool


class ExpectedAssertion(TypedDict):
    """声明最终检查哪个目标的哪项属性，例如 dialog 的 visible 应为 False。"""

    target: str
    property: str
    expected: bool


class VaCIR(TypedDict):
    """通过预检的执行计划，按顺序执行所有步骤后统一核对预期。"""

    steps: list[ActionStep]
    expect: list[ExpectedAssertion]


class ExecutedStep(ActionStep):
    """完成的步骤。ref 指向 vac_step 记录，设备手势回执另存为 vac_receipt。"""

    ref: str


class AssertionResult(ExpectedAssertion):
    """单条断言的实测值和判定，缺少实测值时为待定。"""

    observed: bool | None
    result: Verdict


class EvidenceRecord(TypedDict):
    """单份原始证据，具体内容由记录类型决定。"""

    report_id: str
    criterion_id: str
    data: Mapping[str, object]


class ReportSummary(TypedDict):
    """单次核验返回给测试流程的摘要，result 汇总本次所有断言。"""

    report_id: str
    criterion_id: str
    result: Verdict
    summary: str


class CheckReport(ReportSummary):
    """持久化的完整核验报告，references 按写入顺序列出全部原始证据 ID。"""

    steps: list[ExecutedStep]
    assertions: list[AssertionResult]
    references: list[str]
