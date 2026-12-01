# LazyHz SuperAgent 协作约定

项目架构、术语和文档约定见 [AGENT.md](AGENT.md)。

## Git 提交

所有提交的标题和正文统一使用英文，采用 Conventional Commits，如 `feat`、`fix`、`docs`。此规则按最新协作要求更新，取代此前的中文提交约定。

标题用一句话概括本次改动。正文必须包含以下四项：

- **改动**：具体改了哪些行为或内容。
- **原因**：是什么问题或需求促成了这次修改。
- **预期**：改动生效后，用户或调用方应能观察到什么结果。
- **回归结果**：写明实际执行的测试、命令或人工检查，以及结果。未执行的检查写明原因，失败的检查如实记录。

提交消息模板：

```text
<type>(<scope>): <English summary>

Changes: ...
Reason: ...
Expected behavior: ...
Regression: ...
```
