# 首轮信道原型进度

- [x] 同步项目命名 LazyHz SuperAgent、简称 SA、仓库名 `lazyhz-superagent` 和 CODING 输入口令 `@SA`。
- [x] 实现并验证 CODING 用新口令受理指令，覆盖本人有效评论、无正文及口令仅为其他单词前缀的情况。

## 2026-12-03 SIWC 诊断、注册复用与账号恢复

- [x] 修复续期错误包装丢失具体原因；仅保存白名单阶段/原因，旧失败未知不猜测，不重放已可能轮换的 refresh。补齐 `token_type` 非字符串与响应类型检查，保留全部身份校验。
- [x] 首次有效回调立即保存待完成注册标识，兑换/校验失败后复用；验证成功前不激活、不保存未验证身份，已有账号与新增账号分开。解释 Usage 应用上限与总体订阅约束，名称不作为注册身份。
- [x] 本人通过普通 Chrome 重新授权成功；后续限额暂停经本人确认，使用 `--resume-auth-epoch` 解除本地暂停，复用原注册与凭据，不打开新 OAuth、不修改额度或自动重发任务。
- [x] ID token 时间边界与认证入口回归 60 项通过，修改文件通过 Ruff；保留严格 exp、签名及身份检查。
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

## 2026-12-01 Worker 工作区与 Docker

- [x] 增加 `.sa/environments.toml` 与仓库 `environment` 引用；环境文件存在或进程变量 `SA_WORKSPACE_EXECUTION=docker` 启用，`disabled` 关闭。该开关与 `SA_DOCKER_BIN` 不读取 `.env.local`。只使用本机已有镜像并固定实际 image ID。[配置样例](../../../examples/environments.toml)
- [x] 实现 `read/write` 分别授权、`auto_read` 及任务内升级；等待批准前结束当前 Turn，保留原问题与已有权限。操作结果进入业务存储，不依赖 Trace。
- [x] Docker 模式按 Task、仓库在数据目录 `workspaces` 下准备独立 clone；保留旧 worktree、不自动迁移或容器化，跨仓修复分支尽量同名。
- [x] 实现 `workspace_list/request/read/apply_patch/exec/process`，按 Task/run ID/call ID 去重并持久化实际结果；pending 申请写入 SQLite，在核对原生 Turn 终态后恢复，更新的可信指令允许重新申请授权。
- [x] clone 准备后先调用 `prepare_environment` 核对或创建容器，成功才标工作区 `ready`；缺镜像或配置不符不宣称环境就绪。
- [x] 实现 Docker 执行器：逐仓 ro/rw、非 root、只读 rootfs、禁止提权/联网、CPU/内存/PID/临时目录限制；权限变更重建、归属核对、超时停止实际子进程并保留改动。
- [x] 通过真实 Linux Docker 验收：两个本地 Git 远端、审批到实际文件与命令、同 Task 只读依赖拒写、Task A/B 隔离、路径及 symlink 防越界、无 socket/外网、超时与重启恢复。运行 `SA_DOCKER_TESTS=1` 下的 `tests.test_workspace_docker`，不调用 LLM。[验收用例](../../../tests/test_workspace_docker.py)
- [x] Codex `dynamicTools` 注册、调用回传与申请后结束 Turn 通过模拟协议验证；这不代表真实订阅模型联调通过。
- [x] 2026-12-01 Docker 阶段回归（SIWC 集成前）：103 项，101 通过、2 条件跳过；另外启用的真实 Docker 整体验收通过，约 20.2 秒。
- [ ] 使用真实订阅 Worker 验证动态工具选择、读写、执行、权限提问与原 Task 续办，再接业务项目回归。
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

## 下一轮代码修复与 MR 交付

- [x] 实现 REPO-01 的仓库配置、授权和 worktree 准备，使用本地 HTTP 工作台及两个真实 Git 测试仓库通过三个验收场景。覆盖各仓远端基线、纳入原因、重启复用原问题、拒绝后保留前端范围，以及一次授权只对当前任务生效。[可重复运行的验收用例](../../../tests/test_repository_workflow.py)
- [x] 接入受控容器文件编辑和命令执行，验证进展见本页 2026-12-01 条目。
- [ ] 使用真实 CODING 工单和订阅 Worker 核验完整业务修复，再验收项目测试证据、产物核验和 MR 交付。
