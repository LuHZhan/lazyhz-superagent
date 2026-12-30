"""VaCRuntime 串联预检、行为执行、统一采集、判定和报告保存。"""

from .VaCCompiler import validate_and_bind
from .VaCContext import StateValue, VaCContext
from .VaCDriver import PreconditionNotMet, Snapshot, VaCDriver, collect_observations
from .VaCEvidenceManager import VaCEvidenceManager
from .VaCIR import ReportSummary
from .VaCOracle import VaCOracle


def run_check(
    request: object,
    driver: VaCDriver[Snapshot, StateValue],
    evidence: VaCEvidenceManager,
) -> ReportSummary:
    """VaCRuntime 按计划执行一次，报告落库成功后才返回。

    Args:
        request: 未信任的核验请求。
        driver: SA 绑定到当前尝试的驱动。
        evidence: 仅本次调用使用的证据管理器。

    Returns:
        验收项、判定、报告编号与摘要。

    Raises:
        ValueError: 请求无效、授权失效或采集故障，交由测试环节处理。
    """
    plan = validate_and_bind(request, driver)
    context = VaCContext[StateValue]()
    driver.check_active()
    evidence.begin(plan)
    try:
        for step in plan["steps"]:
            driver.check_active()
            execute_action = driver.actions[step["action"]]
            action_result = execute_action(step, context.state)
            step_record_id = evidence.save("step", {"step": step, "detail": action_result})
            context.history.append({**step, "ref": step_record_id})

        driver.check_active()
        observations = collect_observations(driver, context, plan["expect"])
        report_result, assertion_results = VaCOracle.compare(plan["expect"], observations)
        reason = ""
    except PreconditionNotMet as error:
        # 前提不成立时保留已完成的步骤，不能把未采集的属性当作 False。
        report_result, assertion_results = VaCOracle.compare(plan["expect"], {})
        reason = str(error)
    driver.check_active()
    return evidence.finish(context.history, assertion_results, report_result, reason)
