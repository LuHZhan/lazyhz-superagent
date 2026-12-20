"""VaCRuntime 串联预检、行为执行、统一采集、判定和报告保存。"""

from .VaCCompiler import validate_and_bind
from .VaCContext import VaCContext
from .VaCDriver import PreconditionNotMet, VaCDriver, collect_observations
from .VaCEvidenceManager import VaCEvidenceManager
from .VaCOracle import VaCOracle


def run_check(request: dict, driver: VaCDriver, evidence: VaCEvidenceManager) -> dict:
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
    ctx = VaCContext()
    driver.check_active()
    evidence.begin(plan)
    try:
        for step in plan["steps"]:
            driver.check_active()
            detail = driver.actions[step["action"]](step, ctx.state)
            ref = evidence.save("step", dict(step=step, detail=detail))
            ctx.history.append(dict(step, ref=ref))
        driver.check_active()
        observed = collect_observations(driver, ctx, plan["expect"])
        verdict, assertions = VaCOracle.compare(plan["expect"], observed)
        reason = ""
    except PreconditionNotMet as error:
        verdict, assertions = VaCOracle.compare(plan["expect"], {})
        reason = str(error)
    driver.check_active()
    return evidence.finish(ctx.history, assertions, verdict, reason)
