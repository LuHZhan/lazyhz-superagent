# 首轮信道原型进度

## 动态 Worker

- [x] P1 已确认创建任务时选择 Worker 类型，默认 Codex。[类型目录与创建契约](worker-types/implementation.ai.md) 已实现，覆盖本地创建、CODING 单项和批量审批、类型校验、任务记录及旧数据兼容。
- [x] P1 本地验证通过。HTTP 与 SQLite 测试覆盖并发重试、归并冲突和 v8 升级，前端测试覆盖改选和批量部分失败。浏览器使用模拟 Worker 验证创建、显示与手动重载。真实 ACP 联调留到 P3。
- [x] P2 已将委派绑定到任务类型及配置指纹。覆盖 v8/v9 升级、澄清期间重启、缓存身份校验、禁用与配置变化拒绝、验证会话隔离和原会话续办。
- [x] P3 已接入 ACP v1 stdio，覆盖取消、进程回收、发送后断线、无原生回合 ID 核对和权限应用回滚。在 Windows 上用真实的 Claude 适配器 `@agentclientprotocol/claude-agent-acp@0.120.1` 及 OpenCode `1.19.6` 对接本机模拟模型，均完成 MCP 提问、关闭进程、恢复原会话和结果提交。
- [x] P4 MCP 工具复用现有工作区和审批流程。已用模拟 Agent 验证多类型和同类型多实例并发、重复请求、迟到调用及会话冲突。真实 Docker 拒写测试通过。
- [ ] 实机验收仍需独立账户、真实模型多轮任务及目标环境的原生工具隔离验证。未验证前保持 `isolation_verified = false`。未将适配器协议联调计为真实模型验收。

<a id="verification-plan"></a>
## 串行测试阶段实现 Plan（2026-12-10）

状态更新至 2026-12-29。串行验证已接入工作台。P0～P5 已有本地实现，P6 的真实模型和设备验收仍待完成。对应 VERIFY-01—10，具体角色与完成边界见[规格](specs/task-verification/spec.md)。

- [x] 2026-12-29 [共享本体与 VaC](vac/implementation.ai.md#项目本体的首建与复用) P0–P1 统一五类对象，领域、项目分别版本化并独立发布，固定依赖，区分框架版本声明和本体版本。P2–P3 从测试流程中移出 Builder，增加独立维护入口与 Tester 按需查询。P4–P5 引入基础动作程序、独立验收规格、预检与证据复核。保留未启用本体的原有模式和旧版历史。
- [ ] P6 使用真实模型、Castloop-App 和 MuMu 验证。P7 自动演进、P8 扩展其他角色另行实施。

- [x] 2026-12-18 编码测试可独立补充白名单内的测试文件。临时 Git 仓和离线 Docker 已验证开发只读、用户禁写优先、业务文件拒写和多仓库隔离，模型使用测试替身。

- [x] 同步 proposal、overview、design、task-verification 规格与架构页，标明现有本轮完成不等于新验证通过；MR 与溯源设计分离。
- [x] 2026-12-11 记录有序节点列表 + SA 串行执行器、各仓库 commit_id、固定验收条件及带中文注释的 JSON 输入输出。以技术方案表达，不编写产品实现，不新增代码快照机制。
- [x] 按产品需求、架构设计、技术实现拆为三组 AI / Human 文档；Human 依据对话总结，原 overview/design 改为索引。接口定义见 [技术实现 · AI](task-verification/implementation.ai.md#输入与输出契约)，不改图、不编写产品代码。
- [x] 2026-12-15 确认[独立 Mock](../../../public/mock/verification.html) 的前端交互（`3dc416e`、`1bed52f`），同步三组 Human / AI 文档及 VERIFY-09。Chrome 已检查节点编辑、字段限制、拖拽、跟随、人工验收、动画及侧面板开关，使用模拟数据。
- [x] 2026-12-17 用临时 Git 仓和本地 Docker 镜像核验双仓只读挂载、测试文件受控提交、执行回执与版本检查。独立 Chrome 已跑通新增人工节点、填写依据、两步覆盖合计与草稿保存。模型使用测试替身。交付方可调用 `Verification.verified_candidate` 读取有效验证引用。
- [x] **P1 协议与持久化**：按 [技术实现 · AI](task-verification/implementation.ai.md#输入与输出契约) 已定义的数据契约建立验证计划、各仓库受测 commit、阶段尝试、人工答复及证据/产物记录；明确实际测试文件可写范围。保留旧 Task 状态含义，不补造验证成功。验收无效输出、缺失或跨 Task 证据、无依据待定及重启读回。
- [x] **P2 串行调度与上下文隔离**：由 SA 执行有序 steps 列表，节点不持有 next 或互相调度；WorkerRuntime 提供阶段独立会话。当前结果和下一节点就绪状态在同一事务保存，提交后执行下游，模型/工具调用在事务外。验收严格顺序、失败阻断、人工等待、执行异常、重复回调和重启恢复；不同 Task 保持并发。
- [x] **P3 必选编码测试角色**：使用平台 test prompt 和追加 Prompt，按固定验收条件执行测试；可写授权测试文件，不可改业务代码。消费开发环节已完成提交的候选代码及 commit_id，不在测试节点执行或复查开发提交步骤。测试阶段新增的测试经受控操作记录版本后执行，并保存真实依据。双仓验收通过、失败、越权及新 commit 使受影响结果失效。
- [ ] **P4 可选角色与产物交接**：支持场景验证 Skill、自定义 Skill 角色和固定顺序配置；配置能力不能通过 Prompt 扩大。实现完整原文保存、LLM 摘要、受控按需读取与摘要失败回退。验证大产物末尾失败证据仍可读取、结构化未覆盖项不丢失、角色独立会话及计划变化后的旧结果拒绝。
- [ ] **P5 人工验收、工作台与 Trace**：按 [VERIFY-09](specs/task-verification/spec.md#requirement-verify-09-测试工作台交互) 将横向计划、节点编辑、执行跟随、结论、证据、产物和人工验收接入 SA。验证任务隔离、权限限制、计划变化后旧结果失效、人工提交绑定版本及重复提交幂等。区分等待人工与待定、业务失败与执行异常。Trace 关闭或卸载仍可完成验证与查证，不改变历史本轮完成记录。
- [ ] **P6 整链验收与交付接口**：完成离线和 Docker 双仓验收后，用独立 SA Codex 会话跑通过链与失败链，核对上下文隔离、真实证据、长产物、重启恢复及人工阶段。对外交付候选版本和验证结果引用，与独立 chat 的交付模块对齐；此阶段不实际 push、创建或合并 MR。同步实际已实现/已验证范围，Python 修改逐项运行 Ruff 与相关回归。

顺序依赖：P1 → P2 → P3 → P4 → P5 → P6。自动返工、任意分支、动态插入角色与平台级工作流编辑器不进入首版。真实环境缺能力时如实记录受阻，不用替身结果代替真实验收。

## 工作区与交付模式

- [x] CODING 审批选择 clone/worktree，持久化并在任务展示实际工作区及 MR 目标。Docker worktree 增加 Git 元数据屏蔽及只读 Git 查询。
- [ ] 核验真实 CODING 仓库保护规则及创建、查询、版本校验和合并接口，接入有独立交付授权和回执的推送与 MR 链路。当前自动合并禁用。

## CODING 缺陷审批（CODING-REVIEW-01，2026-12-07）

- [x] 工作台展示配置范围内完整分页结果，包括已关闭与没有评论的缺陷。本人 `@SA` 评论仅预填待审批指令。
- [x] 批准时重新核对缺陷状态与处理人，任务持久受理后沿用已有 Router/Worker 调度。回归覆盖审批前无模型请求、无评论亦可批准、过期建议被拒绝、关闭后不可批准、分页失败保留上一份结果、重复批准及重启续办。
- [ ] 在真实 CODING 工作台核对列表和审批体验。离线回归使用接口与 App Server 替身。

## Worker 语义选仓（REPO-SELECT-01，2026-12-04）

- [x] 确认由现有 Worker LLM 综合 BUG、用户指令、图片/日志、可选标签及仓库职责选仓，Router 保持仅分发；同步人类概览、技术设计和行为规格。
- [x] 把 CODING 标签作为可选上下文保存并传给 Worker，保留仓库 `role`，兼容旧事件去重、归并和重启；不建立标签到仓库的硬映射或标签授权。覆盖多 CODING Thread 汇集、单个 Thread 清空标签与 localhost 续办。
- [x] 明确首次候选先申请 `read`、读取验证后申请 `write` 的 Worker 指令；协议测试核对 `workspace_request` 参数、绑定身份、pending 与原会话续办。修改前须取得 `ready + write`；Tool 不向模型返回宿主 clone 路径和远端配置。
- [x] 使用两个本地 Git 测试仓验证先读后写、只读拒写、明确禁读、范围外只问一次、批准后原 Task 续办和升级复用原目录/分支；两个活跃 Task 可同时修改同一仓库的独立 clone，无仓库级锁。执行器使用替身，不计作真实 Docker 或真实模型选仓验收。
- [x] 标签专项 7 项、两个本地 Git 仓库验收 5 项、App Server 协议及后端专项 26 项通过。全量运行 308 项，4 项环境条件跳过；唯一失败测试的 SIWC/CLI 两个子用例仍期待纯文本续办输入，更新为校验最新上下文快照后单独复测通过，其余测试无失败。修改 Python 文件通过 Ruff 0.17.6（`E4,E7,E9,F,I001,SIM102,TRY004`），文档与 diff 检查通过。
- [x] 2026-12-05 真实 Codex + Docker 双仓最小任务：Worker 自主选中 App，先 read 再 write，经 `workspace_list` 确认 ready 与实际授权后修改；原 Session 三个执行 Turn，Docker 内测试由失败转为 3 项通过。仅 Task clone 的实现文件改变，seed/另一仓/测试文件保持，未提交推送；只读验收脚本通过，4316 工作台与 640 条 Trace 可查看。
- [x] 按真实回执统一 Worker 指令：`workspace_request` 或 `workspace_list` 都可确认 ready/write，清单已确认时无需重复申请；程序层权限检查不变。修改后离线协议及后端 26 项回归通过。
- [x] 补齐 Python 开发镜像与环境示例：固定基础 digest、Ruff 0.17.6，预装 rg/Git，支持非 root、禁网、只读根与临时缓存；记录实际软件包版本。只读 Windows clone 预检通过，修正 Git 可选缓存和 CRLF 配置差异。
- [x] 最终镜像真实 Worker 验收（2026-12-05，4317）：新 Task `40ea4d30-bd39-4b8b-9f7f-7c71b1a00c1a` 选仓、read→write 正式批准与原 Session 三 Turn 续办；容器内 3 测试、Ruff、rg、Git 检查通过，最终只改 `carousel.py` 一行。read/write Docker inspect、611 条 Trace、基线和桌面文件 stat 核验通过；一次非法 timeout 被拒后由 Worker 正确重试，诊断保留。首轮发生换行归一化的旧 Task 保留，不混作最终验收。
- [ ] 为真实业务仓补齐 Node/JDK/Android 等实际开发镜像与项目测试；Python 最小测试仓验收不等于真实 App 构建通过。
- [ ] 真实 Codex 对真实 BUG 的语义选仓、App 工具链和业务仓从 CODING clone 整链验收；已准备基础 clone 不计作该项完成。

## 联调差异修复（2026-12-04）

- [x] 用户授权开始修复；前端交给现有“优化前端”Chat，DESIGN.md 为视觉参考。后台与文档由本 Chat 负责，避免同文件并行修改。
- [x] MATERIAL-01：接入官方图片下载、事务元数据与有界内容保存、Task 归并/重启、工作台安全本地访问、Codex 多模态输入。普通附件和无法核对的图片明确失败/不支持。
- [x] 真实 BUG 4617 下载 PNG 成功（2,229,218 字节）；不使用浏览器 Cookie 或复用桌面 Codex 凭据。
- [x] TRACE-03 后台：增加队列/领取/问题/答复/编辑/运行结束观察，保持 Trace 关闭与异常不影响业务；原问题可跨重启关联。
- [x] 后端全量回归 293 项通过（4 项环境条件跳过）；后续补充的附件归并失败重试、旧事件幂等等 31 项通过；Trace 扩展 23 项通过。修改 Python 文件通过 Ruff 0.17.6 指定规则，diff 检查通过。
- [x] 前端 Chat 已交付首轮消息聚合、阶段时间线、编辑区间、字号和附件展示，报告 31 项前端回归及浏览器回放；后续界面调整仍在该 Chat 继续。
- [x] 4315 后台加载更新；旧任务原表内容不变，仍 completed、6 条消息、同 Session。补齐图片返回 HTTP 200 / image/png / 2,229,218 字节，原始数据库先备份，无新增模型请求。
- [x] 工作台任务页接入 Chat / Trace 标签。4315 用已有任务验证真实事件、右侧 JSON 详情、键盘切换、材料入口及窄窗口。工作台和 Trace 共 38 项前端回归通过。
- [ ] 真实 Codex 多模态推理验收（本轮不自动重跑已完成任务）。

## 2026-12-04 真实 CODING 首轮受理与提问

- [x] 使用真实 CODING 新评论走通 SourcePipeline → TaskService → DeepSeek Router → Codex Worker；localhost 已出现任务并保存具体问题，当前为 `waiting`。
- [x] 核实首次无任务是遗漏第二位处理人配置，补齐既定范围后自动补读原评论；本人指令作者限制保留，无重复发评论或手工创建任务。
- [x] 启用 Trace 后观察到 90 条实际事件，含 DeepSeek/Codex 各一组请求与响应；无事件丢弃，保留请求截断与脱敏标记。本轮未读取或修改代码。
- [ ] 本人在 localhost 答复后，验证原 Task/Worker/Assignment/Session 续办、新 Turn 和准确复述；完整问答链尚未验收结束。
- [ ] 继续验收真实业务仓、代码修复和交付；监听范围、筛选原因与扫描进度展示为本轮暴露的待改进点，尚未实现。

## 2026-12-04 本地工作台直接访问

- [x] 本人确认暂时移除工作台随机访问密钥；同步 README、人类概览、技术设计和 UI-03 规格，保留 loopback、Host/Origin、任务授权及 SIWC 边界。
- [x] 移除 Python 和旧 Node 原型的本地 token 生成与校验，工作台及 Trace 裸 URL 直接可用；前端不保存或发送该凭据，并清理旧缓存和旧密钥 fragment。
- [x] 15 项 Python 工作台/Trace HTTP 回归、20 项 Trace 前端回归、Node 原型 HTTP 集成、TypeScript 构建、JS 语法及修改 Python 文件的 Ruff 检查通过。4314 测试后台重启后，普通 Chrome 新标签页直接读取原任务和 426 条 Trace 记录；Host/Origin 拒绝与任务续办通过回归，无新增模型请求。

## 执行基础设施目录归属

- [x] Docker 执行器、环境配置、容器文件程序迁到 `sa/execution/`，同步应用、工具层和测试引用。
- [x] Python 打包清单与人类/技术文档同步，运行逻辑及持久状态路径不变。
- [x] 迁移相关回归 50 项：49 项通过、1 项环境条件跳过；独立源码副本离线构建 wheel，新目录完整、旧模块不在包内，隔离导入通过。迁移前后可执行 AST 一致；未调用真实订阅或启动真实 Docker。

## 2026-12-03 Worker / Runtime 分层

- [x] 新增顶层 Worker，TaskService 经 Worker 执行与恢复；CodexWorkerRuntime / DemoWorkerRuntime 实现统一接口。
- [x] 每 Worker 按需创建独立 Runtime，身份与会话绑定校验，执行互斥及独立关闭。
- [x] 工具服务由 SA 持有，通过绑定身份的接口回调；保留实时权限、幂等和权限解释隔离。
- [x] 同步概览、技术设计、WORKER-01 行为规格和架构图。
- [x] 本轮全量本地回归：244 项，4 项条件跳过；随后新增的应用工厂独立实例测试及后端回归 15 项通过。真实订阅、真实 Docker 和未安装 Trace 扩展的专属验收未在本轮执行。

- [x] 同步项目命名 LazyHz SuperAgent、简称 SA、仓库名 `lazyhz-superagent` 和 CODING 输入口令 `@SA`。
- [x] 实现并验证 CODING 用新口令受理指令，覆盖本人有效评论、无正文及口令仅为其他单词前缀的情况。

## 2026-12-03 独立 Trace 扩展

- [x] `lazyhz-superagent-trace` 单独打包，包含采集器、独立 SQLite、脱敏、前端与 Rollout 导入器；SA 本体仅保留可选观察接口，无扩展依赖。
- [x] 实际构建 wheel 并在隔离 venv 从仓库外验收：安装、卸载（仍配置启用）、重装后，受理、分派、问答和重启续办均成功。缺包时隐藏入口，卸载不删除业务或轨迹数据。
- [x] 普通 Chrome 通过独立 demo 后台验证任务创建、一次问答、原任务完成及 Trace 详情；12 条记录由运行过程采集，页面明确标为模拟 Agent。已有后台、旧任务和桌面 Codex 未更改。
- [x] 覆盖异步采集、队列满和磁盘故障、脱敏与截断、鉴权和分页、Task 归并历史、协议 delta/工具/会话/用量及诊断故障隔离；已验证前端不会将缺失数据填成实际用量。
- [x] 本体完整 Python 回归 237 项，234 通过、3 条件跳过；独立扩展 Python 用例 22 项、前端用例 14 项通过。修改的 Python 文件通过 Ruff 0.17.6（`E4,E7,E9,F,I001,SIM102,TRY004`）。普通 Chrome 验证筛选、详情切换和轮询后保持选择，信源 Thread 不混计为执行 Session。本轮未额外启用真实 Docker 或模型请求。
- [x] 启用扩展后通过真实 Codex + Docker 新任务验收：CLI 0.166.0 / `gpt-6.1-sol`，工作区申请后同会话续办、2 项测试由失败变为通过。426 条观察事件包含 8 条原生模型请求、7 条响应、1 条取消、9 次工作区工具调用；普通 Chrome 核验请求、工具参数与最终输出。保留截断提示与镜像缺少 Ruff/Git 的真实错误；宿主 Ruff 与 Git 差异补验通过。
- [x] 按真实记录修复 Trace 前端嵌套工作区退出码与执行失败映射，防止传输回执覆盖实际结果；17 项前端回归和语法检查通过，普通 Chrome 验证命令退出码 `1、0、1、127` 与错误筛选。未重复调用模型。
- [ ] 启用扩展后验收真实 DeepSeek Router / CODING 整链；本轮为本地程序分派，不将其计作真实 Router 模型验收。
- [x] 真实 Trace 新任务首次续期前置校验出现 `id_token/not_yet_valid` 后，补充固定 30 秒 `iat` / `nbf` 容差并严格保持 `exp`；60 项认证与入口回归、Ruff 通过。首次失败时未进入原生会话，未重放旧刷新令牌；本人重新授权后原测试任务完成真实模型验收。

## 2026-12-03 本地真实 Worker 工作台

- [x] 新增 `worker` 模式与 `--project-dir`，使用真实 Codex、SA 独立授权和 Docker；本地明确新建任务走程序分派，不启动 CODING/DeepSeek。保留 `demo` 与 `live`。
- [x] 工作台从后端读取可选仓库项目，经受保护的 `/api/tasks` 创建任务，复用现有 TaskService、Scheduler、Store、问答和仓库批准入口；同事件同内容幂等，冲突内容拒绝。
- [x] 页面区分演示与真实订阅执行；约 2 秒刷新对话、权限及最近 30 条工具状态/结果，不将其称为完整 Trace。不同数据目录不会自动同步，未新增完成任务自由追加消息。
- [x] 同步 README、人类概览、技术设计和 UI-03 行为规格；实现状态与真实验收分开记录。
- [x] 8 项本地工作台用例通过：模型/Docker 使用替身，HTTP 和本地 Git 真实，覆盖受保护入口、项目范围、输入幂等、问答、正式仓库批准和重启恢复。完整 Python 回归 221 项，218 通过、3 条件跳过；随后新增 CLI `--project-dir` 用例单独通过，合计已运行 222 项（219 通过、3 跳过）。前 7 项包含在完整回归中，第 8 项单独运行，不重复计数；本轮 Python 改动通过 Ruff。
- [x] 按本人本轮要求放弃旧任务、新建任务：旧 Task 经本机维护事务设为 `paused`，`hold_reason` 记录本人放弃，保留历史 `uncertain` 事件和改动；未新增产品弃用接口，不承诺永久不可恢复。此前 3 次独立 SIWC 短文本探测均成功。
- [x] 重启 4311 后，经普通 Chrome 页面新建真实 Task；Web/Scheduler 完成 web 的 `strip()` 修复、2 项 unittest 通过，页面答复继续同一 Task/Session，并产生一次 api 正式写权限问题。本轮无 429；测试镜像缺少 `rg`，命令退出码为 127，Worker 改用其他方式继续。4310 演示保留。[本轮证据](design.md#local-worker-workbench)
- [x] 本人在面板正式批准 api 写权限后，Web/Scheduler 自动续办原 Task/Session，`MAX_TITLE_LENGTH` 改为 `120`，Docker 内 `test_limits` 1 项通过，页面显示本轮完成。web 保持 `strip()` 修复、可读且禁止继续修改；只批准 api，不修改测试、不提交、不推送。该结果验证本地真实 Worker 工作台，不包含 CODING/DeepSeek 整链或完整宿主沙箱。

## 2026-12-03 Worker 权限意图与独立读写

- [x] 由 WorkerRuntime 独立解释本人指令，Router 保持仅分发；真实路径移除正则语义兜底，Demo 固定规则仅供演示。
- [x] 解释采用新原生 thread，只包含本人消息、仓库元数据、现有 read/write 和 SA 权限澄清；关闭工作区工具、AGENTS、memories，不混入 BUG 或执行历史，不替换执行 Session。
- [x] SA 校验消息/仓库 ID、原文证据、状态和配置身份；schema v5 保存 `permission_batches`、`permission_progress`、`repository_permissions`，read/write 分别记录 revision，保持项目范围、意图与正式批准的边界。
- [x] 新已归属本人输入形成工具屏障；成功结果事务保存，结果不明只读核对原生解释回合，不自动重放；确认未发送的前置失败可修正后重试。迁移保留正式批准游标，防止更早的限制覆盖更新的批准。
- [x] 独立判断读写并生成 rw / ro / 无挂载；禁写保留已有读取，禁读同时禁写；正式批准 read 不恢复 write，批准 write 包含必要 read 且仅作用于指定仓库。
- [x] 工作台展示只读、禁写和待核对意图，`workspace_list` 返回 `effectiveAccess` 与 `permissionIntent`；发送前检查失败保存为可重试的 failed 并释放执行名额。
- [x] 同步 README、人类概览、技术设计、REPO-01/AUTH-02 规格及架构图。详见 [权限意图与恢复](design.md#permission-intent)。
- [x] 两个真实本地测试仓通过 Docker 用例 `test_independent_read_write_denial_and_approval_resume`：固定语义结果下，禁写仍可读、ro 写入 OSError；明确禁读后 api 不挂载；正式批准后同 Task/Worker/Assignment/执行会话引用及代码目录续办，两个源 clone 不变。权限、容器与恢复真实，模型语义为固定测试数据。
- [x] 浏览器核验 `/architecture#worker-workspace` 无重叠，权限意图详情可打开、关闭。
- [x] 两个真实 Docker 集成用例通过（43.021 秒）；本轮修改的 Python 文件通过 Ruff 全配置，`node --check public/app.js` 与 `git diff --check` 通过。全仓 Ruff 的 29 项既有告警另记于 design，不宣称全仓 lint 通过。
- [x] 完成真实 Codex 三个权限场景：禁写仍可读、明确禁读、正式批准后原 Task/Worker/Assignment/Session 跨进程续办。真实解释 3 个 Turn、执行 7 个 Turn；web 两项、api 一项测试通过，原 clone、测试文件与前端既有改动不变。只产生一个正式权限问题，批准阶段实际 `thread/resume`，桌面配置/登录元数据未变，测试进程和容器已退出。[具体证据](design.md#permission-intent)
- [x] 初次程序回归 187 项，184 通过、3 条件跳过（155.158 秒），涵盖权限解释、来源隔离、配置变化、未完成输入屏障、失败/不明恢复、批准时序及现有工作区行为。上方另行启用的两个 Docker 用例属于默认跳过项，不重复计数；当时未发出真实请求，后续联调结果另列。

## 2026-12-03 SIWC 诊断、注册复用与中断续办

- [x] 修复续期错误包装丢失具体原因；仅保存白名单阶段/原因，旧失败未知不猜测，不重放已可能轮换的 refresh。补齐 `token_type` 非字符串与响应类型检查，保留全部身份校验。
- [x] 首次有效回调立即保存待完成注册标识，兑换/校验失败后复用；验证成功前不激活、不保存未验证身份，已有账号与新增账号分开。解释 Usage 应用上限与总体订阅约束，名称不作为注册身份。
- [x] 本人通过普通 Chrome 重新授权成功；后续限额暂停经本人确认，使用 `--resume-auth-epoch` 解除本地暂停，复用原注册与凭据，不打开新 OAuth、不修改额度或自动重发任务。
- [x] Runtime 保留明确限额/授权提示；发送后仍记录 `DeliveryUncertain`。仅对本人明确继续、完整历史仅含用户输入的已中断回合开放 `retry_interrupted`，无操作记录/权限待核对且状态稳定才新建内部续办；旧原生标识保留。真实联调经过此分支后完成，10 个事件为 9 done、1 superseded，无 uncertain。
- [x] 认证与入口针对性 55 项通过，服务/运行时/权限针对性 52 项通过。最终全量 Python `Ran 214 tests in 153.666s, OK (skipped=3)`，即 211 通过、3 条件跳过；上述针对性用例包含在全量中，不重复相加。10 个本轮修改的 Python 文件通过 Ruff 0.17.6 完整生效配置，`git diff --check` 通过。
- [ ] 自然续期成功、真实撤销、CODING + DeepSeek + Web/Scheduler 整链及宿主完整沙箱继续独立验收。本轮使用固定测试 Router，没有推送或 MR。

## 2026-12-01 SIWC 官方授权与 App Server

- [x] 用户确认默认采用 SA 自有 SIWC + App Server，并以凭据保护、官方权限及额度限制为前提；不承诺账号免封。
- [x] 同步 overview、proposal、design、AUTH-05 行为规格、运行说明和架构页；旧 CLI 托管登录仅为显式兼容入口。
- [x] 实现浏览器 OAuth/OIDC + PKCE、本地回调、身份及 scope 校验、稳定客户端注册、凭据加密/权限及原子保存。
- [x] 实现跨线程/进程串行续期、授权状态、登出与撤销；失败时保留必要诊断并阻止无授权请求。
- [x] 接入 `openai_chatgpt_plan` provider；仅向 App Server 传 access token，绑定账号与原生会话，401/403/429 停止请求且不自动重放；授权 epoch 变化终止在途本机进程，界面提示重启要求。
- [x] 完成模拟 OAuth、受保护存储、CLI 入口与 App Server 协议回归。全量 Python 148 项（146 通过、2 条件跳过），包含最终补充变更；Node 4 项通过，CLI 0.166.0 strict 配置和 wheel 打包通过。测试不使用真实账号；loopback 受默认测试沙箱限制，获批准在沙箱外运行通过。
- [x] 2026-12-02 本人通过普通 Chrome 完成官方 SIWC 授权，确认订阅 scope 和独立进程读取；修复 `aud` 数组兼容并增加 `azp` 校验、安全错误分类和回调提示，49 项针对性回归通过。
- [x] 2026-12-02 使用现有 SIWC、CLI 0.166.0 和 `gpt-6.1-sol` 完成 3 轮真实文本请求；同 Task/Worker/Assignment/Session 续办、独立 Python 进程重启后恢复原问题和历史通过，3 个不同 Turn 均 completed，无重复投递。使用独立验收目录，桌面 config/auth 文件元数据前后不变。使用固定测试 Router，未覆盖 Web/Scheduler、DeepSeek 或 CODING 整链。[验收范围与证据](design.md#siwc-live-acceptance)
- [ ] 验证自然续期、真实撤销后停止及执行中异常中断恢复；本次仅验收等待答复时的正常进程退出与重启。

## 2026-12-02 真实 Worker 动态工具与 Docker 联调

- [x] 使用现有 SIWC、独立 CLI 0.166.0 和 `gpt-6.1-sol`，在 web/api 两个本地测试仓真实调用 `dynamicTools`，验证读取、patch 与 Docker 命令执行。web 两项测试由失败转为通过；api 只读阶段输出 `READ_ONLY_DENIED` 和 `ISOLATION_CHECK_PASSED`。[验收证据与范围](design.md#dynamic-tools-live-acceptance)
- [x] Worker 先遵守「只改前端」完成任务；同 Thread 的新明确指令经固定测试 Router 归并原 Task，申请 api 写权限。只产生一个权限问题，经正式 `repository_decision` 批准后，在独立 Python 新进程恢复同一 Task、Worker、Assignment 和原生 thread，api 从错误的 0 修为 120，测试由失败转为 1 项通过。
- [x] 核对总共 6 个原生 Turn（含最初 host 禁用时返回普通问题的 completed Turn，以及 3 次工具申请中断）、9 个业务事件全部 done，无重复投递。源 clone 和测试文件未变，两仓修复分支同名，无推送或 MR；桌面配置、登录文件元数据未变，本轮观察的 5 个验收相关进程（含 code-mode host）全部退出。
- [x] 修复仅工具 Worker 启用 `code_mode_host`，保留 shell 等禁用项；针对性回归 58 项（56 通过、2 条件跳过），另外启用的真实 Docker 用例 1 项通过。本次未重跑全部测试。
- [x] 修改的 Python 文件通过 Ruff 0.17.6，显式规则 `E4,E7,E9,F,I001,SIM102,TRY004`。
- [ ] 改进运行时故障诊断：host 故障曾被模型当作普通问题；不应据此判定账号授权失效。
- [x] 记录「前端已有修改保持不动」在当时误阻断读取的问题；2026-12-03 已实现独立权限意图与读写核验，当前验收进展见本页对应日期条目，不修改本轮历史证据。
- [ ] 使用真实业务仓、CODING、DeepSeek 和 Web/Scheduler 完整验收；本轮固定测试 Router 不代表这些链路通过。完整宿主沙箱、凭据自然续期及真实撤销仍按独立条目验收。

## 2026-12-01 Worker 工作区与 Docker

- [x] 增加 `.sa/environments.toml` 与仓库 `environment` 引用；环境文件存在或配置 `SA_WORKSPACE_EXECUTION=docker` 启用，`disabled` 关闭。该开关与 `SA_DOCKER_BIN`、DeepSeek、启动模式、端口和数据路径均支持项目 `.env.local`。只使用本机已有镜像并固定实际 image ID。[配置样例](../../../examples/environments.toml)
- [x] 实现 `read/write` 分别授权、`auto_read` 及任务内升级；等待批准前结束当前 Turn，保留原问题与已有权限。操作结果进入业务存储，不依赖 Trace。
- [x] Docker 模式按 Task、仓库在数据目录 `workspaces` 下准备独立 clone；保留旧 worktree、不自动迁移或容器化，跨仓修复分支尽量同名。
- [x] 实现 `workspace_list/request/read/apply_patch/exec/process`，按 Task/run ID/call ID 去重并持久化实际结果；pending 申请写入 SQLite，在核对原生 Turn 终态后恢复，更新的可信指令允许重新申请授权。
- [x] clone 准备后先调用 `prepare_environment` 核对或创建容器，成功才标工作区 `ready`；缺镜像或配置不符不宣称环境就绪。
- [x] 实现 Docker 执行器：逐仓 ro/rw、非 root、只读 rootfs、禁止提权/联网、CPU/内存/PID/临时目录限制；权限变更重建、归属核对、超时停止实际子进程并保留改动。
- [x] 通过真实 Linux Docker 验收：两个本地 Git 远端、审批到实际文件与命令、同 Task 只读依赖拒写、Task A/B 隔离、路径及 symlink 防越界、无 socket/外网、超时与重启恢复。运行 `SA_DOCKER_TESTS=1` 下的 `tests.test_workspace_docker`，不调用 LLM。[验收用例](../../../tests/test_workspace_docker.py)
- [x] Codex `dynamicTools` 注册、调用回传与申请后结束 Turn 通过模拟协议验证；后续真实订阅模型联调结果见本页 2026-12-02 条目。
- [x] 2026-12-01 Docker 阶段回归（SIWC 集成前）：103 项，101 通过、2 条件跳过；另外启用的真实 Docker 整体验收通过，约 20.2 秒。
- [x] 使用真实订阅 Worker 在双测试仓验证动态工具选择、读写、执行、权限提问与原 Task 续办，见本页 2026-12-02 条目；业务项目回归仍未验收。
- [ ] 按用户约定继续暂缓宿主 Codex 原生工具完整隔离；未验收前不宣称整个 Worker 已沙箱化。
- [ ] 后续独立设计和验收联网、其他工具链、Windows/GUI、调试接管、磁盘配额及远端交付；当前首版为离线 Linux/Python 环境，不宣称全功能或生产就绪。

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
- [x] 将 Router/Worker 轨迹采集与展示实现为独立扩展；实际 wheel 安装、卸载、重新安装均通过原任务问答与重启验收。覆盖事件关联、归并历史、分页补读、队列满、写入失败与观察者异常，Trace 不成为业务依赖。真实模型采集另行验收，见本页 Trace 条目。
- [ ] 真实联调 DeepSeek Router → Codex Worker → 提问 → 原会话续办，区别 Demo 与真实结果。

以上带日期的条目保留设计阶段的范围，Python 首轮实现和真实联调进展见本页开头。以下为 TypeScript 原型记录。

2026-11-12，用户授权创建 feat 分支并构建首版。

- [x] 创建 feat/channel-prototype 分支和 strict TypeScript 工程。
- [x] 实现 localhost 任务列表、对话和一次回复后续办。
- [x] 实现任务持久化、评论去重、等待恢复和中断待核对。
- [x] 实现调度及演示 Engine。D3 修订后移除固定并发名额，回归覆盖五个普通任务与一个人工续办同时执行、优先领取和线程启动失败后重试。
- [x] 实现 CODING 只读轮询适配器，错误显示和退避。
- [x] 实现独立目录下 Codex App Server 的 Router / Worker 会话适配。
- [x] 验证 App Server 初始化和空目录未登录提示。
- [x] 通过构建、4 项状态与 HTTP 测试、Chrome 演示问答验收。
- [ ] 联调真实 CODING 项目、两人 ID、本人评论和关闭状态。
- [ ] 验证独立订阅登录、真实 Router / Worker 推理与重启后同会话续办。
- [ ] 完成 SA 自有 Sign in with ChatGPT 授权和续期。
- [ ] 完善新指令范围变更、运行中断对账、关闭与重开后的恢复操作。

## VaC 独立编写与审查

- [x] 普通 VaC 允许只读代码检索和设备观察，Writer 提交程序，Reviewer 先独立列检查点、再审查和申请执行。
- [x] SA 校验待执行版本、独立会话和报告归属。修订不重放手势，工作台可追溯每个阶段。
- [x] 2026-12-30 将判定交给 SA Runtime。正常流程中通过后直接收尾，Reviewer 仅诊断失败或证据不足的检查，诊断不能改判或重放。独立复跑入口 `python -m sa.verification.vac_replay` 只读核对审批、版本及权限，所有结果都不调用模型。
- [x] 2026-12-30 合入多 Worker 和验证模块重构。保留任务绑定及角色隔离，SQLite v9 与 v10 均可升级至 v11。将 #4729 的 v9 任务库副本升级后连续打开两次。验收清单、运行、节点及 30 条证据记录逐行一致，完整性和外键检查通过。升级前后分别用同一已审程序离线回放 3 组记录，每组 6 项断言均通过。只将当前节点改成未选中时，仅选中状态断言失败。此次未调用模型或操作设备。
- [x] Castloop-App #4729 故事树单项在 MuMu 上实测。经 Writer 和 Reviewer 独立编写、审批的 7 步程序（摘要 `73fae232d7fd`）首次无模型执行时停在启动页。增加首步点击前的限时只读等待后，沿用原程序在受测提交 `3c9d7ab` 连续冷启动 3 次，均通过 6 项断言。每轮实际点击 2 次，Worker 调用 0 次。仅覆盖同一已登录账号和同一可继续的故事。
- [x] 在真实 MuMu 从已打开的播放页验证「点击故事树会自动选中当前节点并在下方弹出章节详情」。Castloop-App 受测提交 `3c9d7ab`，两名独立角色均为 GPT-6.3 Astra High。首次执行识别出定位缺陷并保留待定，重新准备场景后新会话独立编写和审查，实际点击一次、7 项断言通过、证据复核通过。仅覆盖该条验收要求，不代表整张工单或本体流程验收完成。
- [x] 同一验收项从应用重启开始，在已登录且有可继续故事的首页，使用独立 `real_test` 节点完成自动导航、读取基准、触发和证据复核。首次因资源加载超出等待时间而待定。将目标可见性的只读等待上限从 6 秒调整至 30 秒后，不提供项目提示、预设或本体，连续两次独立冷启动分别生成 7 步和 8 步程序，均只点击继续故事和故事树，各 6 项断言通过，工作台均为 `verified`。两组真实记录的离线反例均能拦截未选中、详情位置错误、详情预先可见和标题无法对应四种情况。

## 下一轮代码修复与 MR 交付

- [x] 实现 REPO-01 的仓库配置、授权和 worktree 准备，使用本地 HTTP 工作台及两个真实 Git 测试仓库通过三个验收场景。覆盖各仓远端基线、纳入原因、重启复用原问题、拒绝后保留前端范围，以及一次授权只对当前任务生效。[可重复运行的验收用例](../../../tests/test_repository_workflow.py)
- [x] 接入受控容器文件编辑和命令执行，验证进展见本页 2026-12-01 条目。
- [ ] 使用真实 CODING 工单和订阅 Worker 核验完整业务修复，再验收项目测试证据、产物核验和 MR 交付。
