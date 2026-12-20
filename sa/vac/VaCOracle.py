"""VaCOracle 只依赖预期和实测，执行和报告复核共用同一判定逻辑。"""


class VaCOracle:
    """只比较声明的期望与实测，不持有设备或执行权限。"""

    @staticmethod
    def compare(rules: list[dict], observed: dict) -> tuple[str, list[dict]]:
        """遇到明确不符优先判失败，缺证不能推导为不可见。

        Args:
            rules: 保留请求顺序的断言。
            observed: 按目标和属性索引的实测值。

        Returns:
            整体判定及逐条记录。
        """
        rows = []
        for rule in rules:
            actual = observed.get((rule["target"], rule["property"]))
            if actual is None:
                result = "inconclusive"
            else:
                result = "pass" if actual == rule["expected"] else "fail"
            rows.append(dict(rule, observed=actual, result=result))
        results = {row["result"] for row in rows}
        if "fail" in results:
            return "fail", rows
        return ("pass" if results == {"pass"} else "inconclusive"), rows
