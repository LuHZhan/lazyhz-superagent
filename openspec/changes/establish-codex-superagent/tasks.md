# 首轮信道原型进度

- [x] 同步项目命名 LazyHz SuperAgent、简称 SA、仓库名 `lazyhz-superagent` 和 CODING 输入口令 `@SA`。
- [x] 实现并验证 CODING 用新口令受理指令，覆盖本人有效评论、无正文及口令仅为其他单词前缀的情况。

## 2026-11-30 后台语言

- [x] 选定 Python 作为目标后台与后续自研 Worker Harness 的语言，明确首版 Codex Worker 的内层循环由 Codex 管理。
- [x] 实现 Python 首轮链路，用本地用例核对输入去重、答复与原问题关联、重启恢复和结果不明时的处理。
- [ ] 使用指定的真实 CODING BUG、DeepSeek API 和本人订阅完成首轮现场验收。

## 2026-11-26 术语与职责同步

- [x] 在架构图与双文档区分 Agent 实体、Task 的受派 Worker 和后端 Session，明确首版由专用 Codex CLI 启动 App Server。
- [ ] 按 BACKEND-01 验收原 Worker 恢复会话及同一 Task 改派给另一 Worker 的两种情形。

- [x] 同步已认可的 Source/Channel、Assignment、Session/Turn、Outbox/Delivery Receipt。
- [x] 修订 DELIVERY-01：Worker 负责提问、结果、交付请求，SA 校验后执行；Router 只分发和必要重新分派。
- [x] 替换人类概览、技术设计、增量规格、提案和架构图中的旧职责，Turn 结束不强制汇报 Router。
- [ ] 细化必要重新分派的触发、状态通知、接口及幂等；本次未默认确定这些机制。
- [x] 进入首轮实现，接入 DeepSeek Router、Codex Worker 和本地问答。真实平台验收继续单列。

## 2026-11-25 图与文档更新

- [x] 修正纵向职责层级：上层 Router → 下层执行适配层 / Worker；Fast Path 从侧边接入执行层，持久化保持侧边支撑。

- [x] 同步可选信源、统一管线、DeepSeek API Router、Codex Worker 和状态归属的架构图与双文档。
- [x] 对照用户提供原文和 SAD 模型，记录 Fast / Slow Path 与 Inline / Spill 候选；区分已确认与待确认范围。
- [x] 对照本地原文 HTML 与 SAD 领域模型，记录 RELATION-01 多对多关系及 ROUTE-02：信息可共享、行动须明确目标、上下文明确不追问、歧义只问一次。
- [ ] 实现 RELATION-01/ROUTE-02；验证同 Thread 多 Task、同 Task 跨 Thread、共享信息不扩权、明确单/多任务目标及歧义澄清后续办。
- [ ] 确认 ROUTE-01 的受控直通与 CTX-01 受控续读；具体广播调度、自主退订及重派另行决定；DELIVERY-01 按 2026-11-26 修订职责执行。
- [x] 按批注重排架构图：侧边持久化、纵向 Router/Worker 层级及 Worker 经 SA 校验输出，并同步 DELIVERY-01。
- [ ] 实现 DELIVERY-01 Worker 请求 → SA 校验 → 交付/发送 → 回执；验证超权拒绝、已归属输出不依赖 Router 可用、一问一次和重试去重。
- [x] 实现 DeepSeek Router 适配、结构化决定校验和两类凭据隔离，使用模拟协议对端覆盖调用与错误。真实 API 验收见本页开头。
- [ ] 实现统一信源事件、任务订阅及执行后端能力声明；验证去重、身份与权限隔离。
- [ ] 确认后实现 Fast / Slow Path；验证普通补充消息直通、授权变化不绕过 SA 程序检查、恢复不重复执行。
- [ ] 确认后实现上下文只读接口、Inline / Spill 和引用关联；验证续读、预算、越权、失效引用及恢复。
- [ ] 作为可选模块实现 Router/Worker 轨迹采集与展示。先在未安装 Trace 的环境验收受理、分派、问答与重启续办，再验证启用时的事件关联、补读，以及采集停滞或写入失败时主流程继续且无重复执行。
- [ ] 真实联调 DeepSeek Router → Codex Worker → 提问 → 原会话续办，区别 Demo 与真实结果。

以上带日期的条目保留设计阶段的范围，Python 首轮实现和真实联调进展见本页开头。以下为 TypeScript 原型记录。

2026-11-12，用户授权创建 feat 分支并构建首版。

- [x] 创建 feat/channel-prototype 分支和 strict TypeScript 工程。
- [x] 实现 localhost 任务列表、对话和一次回复后续办。
- [x] 实现任务持久化、评论去重、等待恢复和中断待核对。
- [x] 实现 3+1 调度及演示 Engine。
- [x] 实现 CODING 只读轮询适配器，错误显示和退避。
- [x] 实现独立目录下 Codex App Server 的 Router / Worker 会话适配。
- [x] 验证 App Server 初始化和空目录未登录提示。
- [x] 通过构建、4 项状态与 HTTP 测试、Chrome 演示问答验收。
- [ ] 联调真实 CODING 项目、两人 ID、本人评论和关闭状态。
- [ ] 验证独立订阅登录、真实 Router / Worker 推理与重启后同会话续办。
- [ ] 完成 SA 自有 Sign in with ChatGPT 授权和续期。
- [ ] 完善新指令范围变更、运行中断对账、关闭与重开后的恢复操作。

代码修复、工作区和 MR 交付列入下一轮验收，见 overview 的阶段范围。
