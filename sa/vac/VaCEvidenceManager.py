"""VaC 使用 SA 的原始记录作为依据，报告引用一次调用内的全部记录。"""

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from sqlite3 import Row
from uuid import uuid4

from .VaCIR import VaCIR
from .VaCOracle import VaCOracle


class VaCEvidenceManager:
    """每次核验持有一个报告编号，原始依据随执行持久化。"""

    def __init__(self, criterion_id: str, write: Callable[[str, dict, str | None], str]):
        """绑定验收项和当前尝试的写入函数。

        Args:
            criterion_id: 当前已确认的验收项编号。
            write: 保存一条记录并返回存储编号，报告使用预分配的编号。
        """
        self.criterion = criterion_id
        self.write = write
        self.report_id = str(uuid4())
        self.references: list[str] = []

    def begin(self, plan: VaCIR) -> None:
        """在首个设备操作前保留计划，未完成的调用也能追溯。

        Args:
            plan: 已通过整体验证的请求。
        """
        self.save("request", plan)

    def save(self, kind: str, data: Mapping) -> str:
        """立即保存一份原始依据。

        Args:
            kind: 请求、操作、界面、步骤或异常。
            data: 本次采集到的内容。

        Returns:
            SA 分配的原始记录编号。
        """
        document = dict(report_id=self.report_id, criterion_id=self.criterion, data=data)
        key = self.write("vac_" + kind, document, None)
        self.references.append(key)
        return key

    def finish(self, history: list[dict], assertions: list[dict], verdict: str, reason: str) -> dict:
        """保存完整报告，将业务判定与工具调用状态分开。

        Args:
            history: 已执行行为与逐步回执。
            assertions: 有序的逐条判定。
            verdict: 本次验收项的整体结论。
            reason: 前提不成立的原因，正常采集时为空。

        Returns:
            Tester 可直接引用的报告摘要。
        """
        summary = reason or "，".join(
            f"{r['target']}.{r['property']} 预期 {json.dumps(r['expected'])}，实测 {json.dumps(r['observed'])}"
            for r in assertions
        )
        reply = dict(report_id=self.report_id, criterion_id=self.criterion, result=verdict, summary=summary)
        document = dict(reply, steps=history, assertions=assertions, references=self.references)
        self.write("vac_report", document, self.report_id)
        return reply


def _check_originals(report: dict, originals: dict) -> None:
    """逐份核对报告的请求、步骤和最终采集，不重放设备操作。

    Args:
        report: 当前尝试的判定报告。
        originals: 按记录编号索引的本次调用原始材料。

    Raises:
        ValueError: 引用缺失、错配或判定与固定请求不符。
    """
    refs = report["references"]
    if not refs or refs != list(originals) or originals[refs[0]][0] != "vac_request":
        raise ValueError("VaC 原始依据缺失或归属不符")
    plan = originals[refs[0]][1]
    steps = report["steps"]
    if len(steps) > len(plan["steps"]) or any(
        originals.get(step["ref"], (None,))[0] != "vac_step"
        or step != dict(expected, ref=step["ref"])
        or originals[step["ref"]][1]["step"] != expected
        for step, expected in zip(steps, plan["steps"])
    ):
        raise ValueError("VaC 步骤引用与请求不符")
    if report["result"] != "inconclusive" and (
        len(steps) != len(plan["steps"]) or originals[refs[-1]][0] != "vac_source"
    ):
        raise ValueError("VaC 缺少步骤或最终依据")
    observed = {(r["target"], r["property"]): r["observed"] for r in report["assertions"]}
    if VaCOracle.compare(plan["expect"], observed) != (report["result"], report["assertions"]):
        raise ValueError("VaC 断言和判定不一致")


def review_reports(rows: Iterable[Row], output: dict, criteria: set[str]) -> None:
    """从存储核对整个尝试，防止只引用通过的记录。

    Args:
        rows: SA 按任务、运行、尝试和版本过滤的 VaC 记录，按写入顺序排列。
        output: 已通过通用节点协议的输出。
        criteria: 本次固定验收项编号。

    Raises:
        ValueError: 记录不完整、验收项错配或节点结论与报告冲突。
    """
    reports, groups = {}, {}
    for row in rows:
        if hashlib.sha256(row["content"]).hexdigest() != row["digest"]:
            raise ValueError("VaC 记录摘要不匹配")
        data = json.loads(row["content"])
        key, criterion = data["report_id"], data["criterion_id"]
        if criterion not in criteria:
            raise ValueError("VaC 验收项不属于本次清单")
        if row["kind"] == "vac_report":
            if row["id"] != key:
                raise ValueError("VaC 报告编号不符")
            reports[key] = data
        else:
            groups.setdefault((key, criterion), {})[row["id"]] = (row["kind"], data["data"])
    for key, report in reports.items():
        _check_originals(report, groups.pop((key, report["criterion_id"]), {}))
    if groups:
        raise ValueError("存在未完成的 VaC 核验")
    results = {report["result"] for report in reports.values()}
    if output["result"] == "pass" and results != {"pass"}:
        raise ValueError("真实测试通过需要本次全部 VaC 核验通过")
    if "fail" in results and output["result"] != "fail":
        raise ValueError("不能忽略本次失败的 VaC 核验")
    for entry in output["evidence"]:
        matched = [reports[k] for k in entry["references"] if k in reports]
        if any(r["criterion_id"] != entry["criterion_id"] for r in matched):
            raise ValueError("VaC 报告与举证验收项不符")
        if output["result"] == "pass" and not matched:
            raise ValueError("每个已测验收项都需要本次 VaC 判定报告")
