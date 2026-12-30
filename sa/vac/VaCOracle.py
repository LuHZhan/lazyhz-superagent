"""执行和报告复核共用同一套断言判定逻辑。"""

from .VaCIR import AssertionResult, ExpectedAssertion, Observations, Verdict


class VaCOracle:
    """只比较声明的期望与实测，不持有设备或执行权限。"""

    @staticmethod
    def compare(
        rules: list[ExpectedAssertion],
        observed: Observations,
    ) -> tuple[Verdict, list[AssertionResult]]:
        """逐条比较预期和实测，明确不符优先于缺少证据。

        Args:
            rules: 按请求顺序排列的预期断言。
            observed: 按目标和属性名索引的实测值。

        Returns:
            本次核验的综合判定及按原顺序保留的逐条断言结果。
        """
        assertion_results: list[AssertionResult] = []
        for assertion in rules:
            target = assertion["target"]
            property_name = assertion["property"]
            observed_value = observed.get((target, property_name))
            verdict: Verdict
            if observed_value is None:
                verdict = "inconclusive"
            elif observed_value == assertion["expected"]:
                verdict = "pass"
            else:
                verdict = "fail"
            assertion_results.append({**assertion, "observed": observed_value, "result": verdict})

        verdicts = {assertion["result"] for assertion in assertion_results}
        if "fail" in verdicts:
            return "fail", assertion_results
        if verdicts == {"pass"}:
            return "pass", assertion_results
        return "inconclusive", assertion_results
