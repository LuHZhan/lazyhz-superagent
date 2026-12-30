# LazyHz SuperAgent 接入腾讯 CODING BUG 单

<a id="worker-types"></a>
## 动态 Worker

2026-12-29 · P1–P4 已实现 Worker 类型（`WorkerType`）登记、选择、委派绑定、重启恢复和工具接入。默认 Codex 沿用 App Server。其他 Agent 通过 ACP 接入，按回合提供 MCP 工具。真实模型和 Agent 自带工具的隔离验收单独记录在[任务进度](tasks.md)。

[产品需求](worker-types/product.ai.md) · [架构设计](worker-types/architecture.ai.md) · [技术实现](worker-types/implementation.ai.md) · [离线总览](worker-types/overview.human.html)

<a id="repository-verification-plans"></a>
## 仓库测试方案与资源管理

2026-12-18 · 首版设计已确认，正式接入待实现。涵盖仓库方案管理、Task 选用方案，以及 Docker、Metro、MuMu 与 Skill 的关联。

[产品需求](repository-verification-plans/product.ai.md) · [架构设计](repository-verification-plans/architecture.ai.md) · [技术实现](repository-verification-plans/implementation.ai.md) · [Human 总览](repository-verification-plans/overview.human.html) · [交互 Mock](../../../public/mock/verification-plans.html)

<a id="task-verification"></a>
## 串行测试阶段文档入口（VERIFY-01—09）

2026-12-15 更新。VERIFY-09 已确认[测试工作台交互](task-verification/product.ai.md#测试工作台交互verify-09)。[独立 Mock](../../../public/mock/verification.html) 使用模拟数据，真实验证接入仍待实施。

| 层次 | AI 真相源 | 人类视图（三 Tab HTML） |
| --- | --- | --- |
| 产品需求 | [用户交互与完成定义](task-verification/product.ai.md) | [产品需求视图](task-verification/overview.human.html#product) |
| 架构设计 | [系统职责与关键决定](task-verification/architecture.ai.md) | [架构设计视图](task-verification/overview.human.html#architecture) |
| 技术实现 | [模块方案与输入输出 JSON](task-verification/implementation.ai.md) | [技术实现视图](task-verification/overview.human.html#implementation) |

<a id="输入与输出契约"></a>
输入输出字段定义已迁至 [技术实现](task-verification/implementation.ai.md#输入与输出契约)，此处仅保留入口，不重复维护。既有 [OpenSpec 规格](specs/task-verification/spec.md) 与 [实施进度](tasks.md#verification-plan) 保留为支持材料。

## 双工作区模式与 MR 交付偏好

WORKSPACE-MODE-01：CODING 审批提交 `workspaceKind` 和 `mergeMode`，受理事务写入 Task，按 Task 和仓库惰性准备工作目录。旧任务保留原请求记录。启用 `SA_WORKTREE_ENABLED` 的 Docker 后台允许新任务使用受保护的 worktree。准备复用基础仓库的 Git 管理目录，在已有准备锁内提取远端基线、保留任务分支与 SHA。Docker 只绑定该任务目录，校验 `.git` 只读覆盖及 Windows 大小写别名；容器启动后复核实际可见内容。权限调整仍沿用当前 Task/Turn 与挂载校验，允许的 Git 查询经 `workspace_git` 在宿主固定执行。

Worktree 准备按基础 clone 的解析路径在进程内排队，队首非阻塞尝试获取 `.git/sa-worktrees.lock`。跨进程锁竞争时，仓库请求保存为 `waiting_workspace`，由队首定期重试。取锁后重新核对任务和授权，再执行 Git 准备。等待与 Git 操作期间均不持有数据库事务，Docker 准备在释放 Git 锁后执行。关闭后台时等待项还原为可领取的原准备事件，重启后继续核对和准备。

DELIVERY-MODE-01：默认保存人工 Review 偏好，前端展示任务分支及配置快照中的目标分支。自动合并暂不受理，直到确认真实 CODING 的分支保护、必需 CI/Review 及能绑定已验证提交的合并能力。当前无远端推送、创建 MR 或合并执行器。

## CODING 缺陷审批（CODING-REVIEW-01）

当前 Python live 入口以工作台审批为准。本节替代本文早期描述中由 CODING 评论直接创建 Task 的入口。

- CODING Source 完成分页并按现有账号配置核对处理人后，将范围内缺陷写入 SQLite 的 `coding_inbox`。同一信源实例与缺陷编号唯一，成功同步覆盖可见集合。未完成的分页保留上一份清单。状态变化继续通过原有 `issues` 表影响已受理任务。
- 本人的最新有效 `@SA` 评论作为建议保存。评论建议通过首次监听时间和评论 ID 核对，轮询期间只采集缺陷与建议指令。浏览器读取 `GET /api/state` 的 `codingDefects` 字段，按缺陷展示标题、描述、标签、处理人 ID 和已有任务。
- `POST /api/coding/defects/{issue}/approve` 提交确认后的指令及建议评论 ID。后台核对清单和建议版本，再通过 CODING 详情接口检查关闭状态与处理人。核对失败保留缺陷条目。核对成功时构造 CODING Trigger，沿用任务材料、信源项目与分派机制。
- 以信源实例和 `workbench-approval:{issue}` 作为持久受理键。重复请求返回原任务，归并后沿用事件当前关联的任务。已有 CODING 任务的缺陷直接提供任务入口。工作台首版每张缺陷只提供一次启动入口，已受理任务的后续交互在原对话进行。

<a id="repository-selection"></a>
## Worker 语义选仓与工作区申请（REPO-SELECT-01，2026-12-04）

选仓复用当前执行 Worker 的 LLM，不增加 Router 判断步骤或独立选仓 Agent。输入包括 BUG 标题、描述、材料、本人指令、可选 `labels[] = {id,name,color}`，以及 `repositoryCatalog[]` 中的 `id/description/role`。缺少标签时为空列表；标签和工单材料仅供排查，不进入本人权限意图的可信来源。仓库名、标签或截图都不是确定性分类规则，Worker 需在获准读取后用代码验证候选仓库。

标签随 Trigger 的事件 JSON 保存，无新增标签表。列表缺少 `Labels` 字段且发现未受理指令时，信源补查一次 `DescribeIssue`；缺失、读取失败或格式不符均按无可用标签线索继续受理，不推断平台确实没有标签。Task 按每个 CODING Thread 的最新受理快照汇集标签，本地回复不清空它们；某 Thread 的显式空列表只替换该 Thread 的标签。恢复会话时发送最新快照，包括空列表。旧事件缺省字段仍按既有默认值兼容去重。

### 请求与返回

候选尚未获得访问时，先调用现有 `workspace_request`，明确申请 `read`。这是 Codex `dynamicTools` 的一次工具调用，由 Runtime 转交 SA；不是给 Router 发一条自然语言消息，也不是模型直接执行 `git clone`。

```json
{
  "name": "workspace_request",
  "arguments": {
    "repository_id": "castloop-app",
    "access": "read",
    "reason": "BUG 描述和截图指向 App 首页 Banner，先读取相关实现确认问题位置"
  }
}
```

- Runtime 以 App Server 的工具回调关联原生 Session/Turn/callId；绑定 Worker 的工具接口再核对 Task、Assignment 和当前运行身份。工具参数不接受 `task_id`、宿主路径、远端、基线分支或容器挂载。
- SA 使用仓库 ID 查找当前项目配置，校验有效 read/write、项目自动范围、正式批准和未处理的新权限指令。模型给出的 `reason` 留作业务记录，不能代替授权。未知仓库、失效运行身份或额外参数明确拒绝。
- 尚未准备的申请保存后，工具回调返回 `status=pending`、`kind=repository_request`、`repositoryId`、`access` 与原因 `text`。Runtime 停止当前 Turn；SA 确认原生回合结束后处理申请。结果不明时沿用既有核对流程，不直接重发。
- 范围内由 SA 准备工作区；范围外保留原 Task 并只问一次。Docker 路径按 Task、仓库创建独立 clone，使用配置中的远端和基线，容器内路径为 `/workspace/<repository_id>`。准备完成或正式批准后续办原 Task、Worker、Assignment 和原生 Session；每次执行仍产生新的 Turn。
- 续办时再调用该工具，已具备请求权限则返回 `status=ready`、`repositoryId`、实际 `access`、容器 `path` 和 `environment`。`pending` 不表示可以访问代码，`ready` 不表示 BUG 已定位或修复。

获准修改的返回示例：

```json
{"status":"ready","repositoryId":"castloop-app","access":"write","path":"/workspace/castloop-app","environment":"default"}
```

Worker 收到 SA 工具确认的 `ready + write` 后才开始修改：可以是 `workspace_request` 的直接回执，也可以是续办时 `workspace_list` 返回该仓库的 `status=ready`、`grantedAccess=write` 和 `effectiveAccess=write`。后者确认后无需重复申请。无挂载、`pending` 或只有 `read` 时，`workspace_apply_patch` 在程序层拒绝执行。既有写权限仍须经当前 Task/Run 与授权检查，不因一次成功回执永久放行。`workspace_list` 返回仓库职责、有效权限与申请摘要，不返回面板使用的宿主工作区路径和远端配置。

### 从读取到修改

Worker 用 `workspace_read` 或获准的容器命令核实实现，再在确有修改证据且任务要求修复时申请 `access=write`，原因说明需要改变的位置或行为。SA 重查权限后升级挂载；沿用同一 Task 仓库目录、修复分支、基线和已有改动，不重建源码来实现权限升级。已有 `write` 足以继续读取，无需主动降权或重复申请。

只读范围允许排查但不允许 patch；禁读时不提供源码。批准 `read` 不恢复 `write`。已有明确禁止或用户拒绝时，重复同一申请不能改变权限；新可信指令或正式批准仍走已有权限流程。信息不充分但仍能进行获准排查时继续；只有歧义影响下一步或需要范围外访问时才产生必要问题。

### 实现与验收边界

**独立 clone 与锁的范围（2026-12-04 已确认）**：隔离单位为 `(Task, repository)`，每项任务按需准备独立源码目录和 Git 元数据；不同 Task 使用同一远端仓库时仍可并行执行，不增加以逻辑仓库身份为键的全局读写锁、独占写入队列或租约。本轮讨论的仓库级锁不实施，代码中未新增对应实现。保留已有的 Git 准备锁、后台单实例保护、单 Worker 执行互斥及当前 Task/Run/权限校验；这些用于保护各自操作，不把独立 clone 的写入串行化。同一工作区的多 Agent 协作另行设计，不能从本次取消仓库级锁推导出共享目录的并发写入授权。

现有 `WorkspaceTools` / `TaskWorkspaces` 已承担申请持久化、授权、准备和原任务续办；本轮补齐可选标签、仓库角色上下文和 Worker 选仓指令，并以离线 App Server 协议与两个本地 Git 仓库验证接口及状态流。测试中的模型决策是预设输出，不能证明 LLM 在真实 BUG 上必然选对仓库。实际通过项目以 tasks.md 记录为准。

本轮不启用真实业务仓自动修复，不替代 App 的 Docker 工具链准备或完整宿主沙箱验收。真实模型选仓、CODING 业务仓 clone 与修复交付须另行联调；4315 的既有材料分析任务不自动重跑。

<a id="repository-live-acceptance"></a>
### 真实 Codex + Docker 最小任务验收（2026-12-05）

使用当前 `Application(mode="worker")`、`Workers/BoundWorkerTools`、真实 App Server 和 Docker 执行器，独立工作台端口 4316。该模式用本地确定性 Router 接收任务，本次不涉及 DeepSeek 路由、CODING 轮询或真实业务仓。CLI `0.166.0`、模型 `gpt-6.1-sol`、SA 自有 SIWC 授权和独立 Codex home；Trace 同端口启用。

- Task：`3ce6aca1-d436-4df1-aa86-5d632506548c`；执行 Session：`01a2457f-fa72-7571-95fb-fe03493c8d22`。一次权限解释使用独立 Session，三次执行 Turn 共用上述执行 Session；三次 Turn 内仍可包含多次实际模型请求，不能称为只有三次推理请求。
- 测试项目登记 `react-web`（frontend）和 `castloop-app`（mobile），均可自动读取，仅后者可自动修改。任务只描述 App 三张 Banner 只能看到第一张、管理配置和返回数据有三条，不提供仓库 ID、文件路径或修法；未设置标签。
- 实际工具顺序：`workspace_request(read)` → `pending` → 原 Session 续办 → `workspace_list` 确认 `ready/read` → 读取代码、Docker 测试复现失败 → `workspace_request(write)` → `pending` → 原 Session 续办 → `workspace_list` 确认 `ready/write` → `workspace_apply_patch` → Docker 测试 3 项通过、退出码 0。两次就绪确认来自清单回执，未重复申请，也未补造 `workspace_request` 的直接 ready 回执。
- 实际 diff 仅为 Task clone 的 `carousel.py`：`list(items[:1])` 改为 `list(items)`。测试文件、README、两份 seed clone 和本地 bare remote 均与基线一致，无新增 commit 或 push；基础仓库的原缺陷仍保留。Task/Worker 与执行 Session 由工具记录和业务事件交叉核对，Assignment 仅有最终快照，不声称记录了它的完整历史。
- Docker 使用已有 `python:3.13-slim`，读阶段实际 inspect 确认挂载 `RW=false`、非 root、根文件系统只读、禁网、`cap-drop=ALL`、`no-new-privileges`。写阶段由持久化容器规格、实际 patch 与测试回执确认写挂载；未取得写容器销毁前的独立 inspect 快照。Turn 结束后容器自动删除，源码与证据保留。这些证据不代表完整宿主沙箱已验收。
- Workbench API 已能分页取得本次 640 条 Trace 事件。桌面 Codex 的配置与凭据文件只比较 stat，启动前后未变；未使用桌面登录或重启其他后台。

**环境缺口与后续处理**：`python:3.13-slim` 未包含开发工具；命令回执出现 `executable file not found in $PATH`（`rg/git/ruff`，退出码 127）及 `No module named ruff`（退出码 1）。这导致代码搜索退回 `find`、容器内 Git 检查和 Ruff 未完成，但 Python 测试实际通过。宿主补查 Git diff 与 Ruff 0.17.6 已通过，记录为独立验收，不伪装为 Worker 完成。后续使用预装并固定版本的项目开发镜像、启动前检查必需工具，并向 Worker 提供环境能力，避免重复尝试不存在的命令；本轮未给容器联网或临时安装依赖。

本地证据位于 `.sa/checks/repository-live-20261205/`：`baseline.json`、`audit.jsonl`、`data/tasks.sqlite3`、`docker-evidence.jsonl` 和 `evidence.json`；`verify.py --final` 只读核对链路、修改范围、基线和原会话。此目录按现有规则忽略，文档保存可复查结论。真实业务 BUG 的选仓准确率、React/App 构建及 MR 交付仍未完成验收。

<a id="worker-python-image"></a>
### Python 开发镜像与容器内检查（2026-12-05）

`docker/worker-python/Dockerfile` 提供 `lazyhz/worker-python:3.13-ruff0.17.6-v1`，环境示例已改用此镜像。基础 Python 镜像固定 digest，Ruff 固定 0.17.6；Debian 软件包从基础镜像配置的软件源安装，实际版本写入 `/opt/sa-toolchain.txt`，不承诺每次构建的包版本完全相同。本次实际版本为 Python 3.13.18、Git 2.47.3、ripgrep 14.1.1、Ruff 0.17.6。

仅以 `docker/worker-python` 为构建上下文，`.dockerignore` 只放行 Dockerfile，不复制应用、仓库、Token 或 Codex 登录文件。依赖只在构建阶段下载；任务运行保留非 root、禁网、只读根文件系统、受控挂载及资源限制。Ruff 缓存写入 `/tmp/ruff-cache`，可检查只读仓库；Git 仅信任容器 `/workspace/*` 下的任务 clone，并默认关闭跨 Windows/Linux 不兼容的未跟踪文件缓存。此配置不更改 SA 仓库授权，不替代完整 Worker 宿主沙箱验收。

镜像预检在非 root、禁网和只读根下执行 Python 测试、rg、Git、Ruff，并检查 Windows 只读 bind mount。最初 `git status` 提示 `untracked cache is disabled on this system or location`，退出码仍为 0；关闭可选缓存后复验无该提示。版本检查、预检和真实 Worker 验收分别记录，宿主或预检结果不代替 Worker 的 `workspace_exec` 回执。

首轮开发镜像任务 `81452261-8943-4487-bbb3-aecc609ec6c8` 已执行测试与 Ruff，但 Linux Git 最初将 README 与测试文件显示为整文件 diff，`git status` 显示三个文件修改。原因是当前 Windows 宿主以 `core.autocrlf=true` 检出 CRLF，而镜像未对齐该策略；Worker 当时又将文件改回 LF，导致索引大小快速判断与内容 diff 不一致。`git update-index --refresh` 返回 `needs update`，不是权限错误。此轮记录保留，不作为“未改写测试与说明”的最终验收。

镜像增加系统级 `core.autocrlf=true`，与当前 Windows checkout 一致，避免让 Worker 清理换行噪声；`.gitattributes` 和仓库本地配置仍优先。换用其他宿主检出策略时需重新配置与预检。修复后新建只读挂载 clone，Git status/diff 都为空；再创建全新真实任务核验最终镜像，没有改写旧任务数据。

**最终真实 Worker 验收**：工作台 4317，CLI 0.166.0、`gpt-6.1-sol`、SA 专用 SIWC 与 Codex home；确定性本地 Router，不涉及 CODING 轮询。最终 image ID 为 `sha256:1da5b1383502c899610b701735fb1c745ad1539d70a7b54727d6b403b310df95`。

- Task `40ea4d30-bd39-4b8b-9f7f-7c71b1a00c1a`；Worker `1168d78c-984a-43d0-a892-5ca6edd48da0`；Assignment `5e0f35f1-2536-4c2d-b00f-d554b5c780db`；Session `01a2459d-0f99-74c2-994a-528a909b978c`。三次执行 Turn 保持这组身份，另有独立权限解释 Session。
- Worker 从无标签的 Banner 现象自主选择 App；read 申请、清单 ready/read、rg 实际源码输出、测试复现 1 项失败、write 申请。测试操作员依据本轮已有授权经 `repository-decision` 正式入口批准；不修改数据库，不将此轮描述为无需人工批准的自动授权验收。
- 续办后清单确认 ready/write，Worker 仅 patch `carousel.py`。容器回执包含 `python3 -m unittest -v` 的 3 项成功、Ruff 0.17.6 的 `E4,E7,E9,F,I001,SIM102,TRY004` 检查 `All checks passed!`、`git status --short` 仅 ` M carousel.py`、Git diff 仅 `list(items[:1])` → `list(items)`。检查退出码均为 0；核对全部 10 条 exec 命令参数，未出现改写 README/测试的脚本。基础 clone、本地 bare remote、测试内容及另一仓保持原状，未 commit/push。
- 两次独立 Docker inspect 捕获同一 Task 的 read/write 阶段：镜像 ID 与最终构建一致，挂载由 `RW=false` 升级为 `RW=true`，仅 `/workspace/castloop-app`；两阶段均为 UID/GID 1000、禁网、根文件系统只读、cap-drop ALL、no-new-privileges。完成后任务容器自动移除，clone 与证据保留；不据此宣称宿主 Codex 全部原生能力已隔离。
- 一次 `workspace_exec` 传入 `timeout=10000`，SA 返回 `工具参数 timeout 超出允许范围`。接口范围为 1–300 秒，该请求未送往 Docker；Worker 随后改为 30 秒成功。保留诊断，不计作镜像缺工具或隐去错误；后续可补充工具的秒单位提示，避免单位误解。
- 最终任务 completed，只读验收 `passed=true`。Trace 页面 HTTP 200，分页查询 611 条该任务事件；进程级采集健康状态无丢弃、无最后错误（截断与脱敏仍明确计数）。桌面配置与凭据文件 stat 未变，没有读取桌面凭据内容。

本地证据位于 `.sa/checks/dev-image-live-20261205/`：`preflight-final.json`、`audit.jsonl`、`approval-final-image.json`、`docker-evidence-final-image.jsonl`、`evidence-final-image.json`、`trace-final-image.json`。`verify-final-image.py --final` 按目标 Task 只读核验，旧 Task 及首轮证据保持。镜像、使用方式和默认配置分别见 `docker/worker-python/`、README 与 `examples/environments.toml`；真实业务 App 构建、宿主完整沙箱、推送/MR 仍不在本轮验收范围。

<a id="coding-live-acceptance"></a>
## 真实 CODING 信道验收（2026-12-04，首轮已提问）

以下是首轮提问时的历史快照。本次修复验收已核对原任务完成、6 条消息、原 Session 保留；4315 加载新后台并补齐图片后，原 Task 记录未变化，没有重新调用模型。任务材料验收与真实多模态推理验收分开，见 MATERIAL-01。

- 独立 `live` 后台运行于本机 4315，使用新的业务数据目录和 SA 专属 Codex home；Router 使用实际 DeepSeek API，Worker 使用现有 SIWC 授权、CLI 0.166.0 和 `gpt-6.1-sol`。Trace 扩展启用，工作区工具关闭，本轮限于工单材料分析与 localhost 问答。
- 首轮未产生任务时，`tasks=[]` 且 Trace 事件数为 0。只读核对真实工单后确认：新评论通过作者、口令和监听开始时间检查，但工单处理人不在本机名单中。按已确认的两位处理人范围补齐配置，保留单一本人指令作者；账号配置下一轮重新读取后，原评论自动受理，未重发或人工插入 Task。
- 已观察到一个 `task.accepted`、一次 DeepSeek `router.completed` 和一次 Codex 提问；状态为 `waiting`，Task、Worker、Assignment、原生 Session 和待答问题均已持久化。Trace 共 90 条记录，包含 Router/Worker 各一条 `model.request` 和 `model.response`；无丢弃，有 1 条请求截断和 1 条脱敏记录，页面保留相应标记。请求诊断仍属于客户端构造内容，不能据此宣称服务端完整上下文可见。
- 本地证据保存在 Git 忽略目录 `.sa/checks/coding-live-20261204/acceptance-summary.json`，业务数据库与 Trace 数据库位于该目录下的 `data/`；凭据不进入验收文档。待本人在 localhost 回答后，再核对同 Task/Worker/Assignment/Session、新 Turn、准确复述与结果，不将首轮提问计为完整续办通过。
- 当前轮询按处理人过滤后仍逐张读取评论，范围扩大后单轮可能超过 60 秒；任务会在评论受理事务提交后出现，不必等待整轮扫描或 Router 完成。当前工作台缺少监听范围、筛选原因和扫描进度的直接展示；后续改进应让“尚未受理”和“已受理、正在执行”可区分。

<a id="coding-acceptance-gaps"></a>
### Trace 用量与客户端输入对照

- 默认视图继续展示完整执行链。用量、测试分析共享原分页与事件选择，不另起 Worker。按会话取最新累计值，按 last 展示更新，同会话重复上报合并。已缓存输入除以输入得到命中率，未知值和零分母显示缺失。
- 在任务、运行、角色、会话、Turn 内核对输入、缓存、输出和总量，双方唯一时由 inferenceCallId 关联诊断。相同输入前缀按同会话相邻请求逐项比较，不用 Token 差额推断缓存位置。无唯一关联、未开启诊断、记录截断时保留缺口。
- 保留原始事件与 2 MiB 正文导入限制。扩展在本地导入时额外处理最多 4 MiB 的请求，仍计入单次采集预算。只为可识别的输入生成有界、脱敏的条目摘要与比对标识，写入 Trace 目录的派生索引。只读查询以已归属任务的请求事件关联索引，HTTP 不接收路径、不读取原生诊断文件。缺索引时回退到现有已过滤事件。索引可删除，历史补录不重放任务。

### 联调差异修复：附件与 Trace 数据（2026-12-04）

用户先要求记录，随后明确“开始修复”，并将前端交给“优化前端”Chat。此节取代此前“暂不修复”的状态，不授权重跑已完成任务或外部代码交付。

#### MATERIAL-01 / 差异 01：CODING 图片只保留引用

- **原因与证据**：原 `CodingSource` 仅把 `description` 字符串传入 Trigger，真实描述为 `![image.png](/api/km/v1/.../external/imagePreview?...)`；Codex Turn 只有 text 输入，因此 Worker 没有图片。直接以个人 Token GET imagePreview 返回 `oauth_user_scope_error`（当前 scope 不支持访问此 API）。
- **官方入口**：使用 `DescribeIssueFileUrl(ProjectName,IssueCode)` 查询描述图片和附件下载信息；评论材料可用 `QueryComment=true`。`DescribeIssueAttachmentPreSignedUrl` 是上传能力，不是下载入口。[CODING OpenAPI](https://coding.net/help/openapi)
- **流转**：`CodingSource` 无网络解析描述/当前指令的 Markdown、HTML img 引用 → `Trigger.attachments` → `TaskService.accept` 在受理事务保存 `task_attachments` 元数据 → Worker 执行前 `TaskMaterials.prepare` 在事务外调用信源 downloader → 将成功图片保存为 SQLite BLOB → WorkerRuntime 接收公开材料清单及内部图片字节。不会为附件下载阻塞初次受理；下载占用该次执行准备时间。
- **持久化与归并**：与 `tasks.sqlite3` 共用事务表。身份由来源实例、BUG、正文来源、源地址组成；评论图片额外绑定 commentId。名称、排序、图片数量不是身份。Router 归并时搬迁附件并去重；已读取的内容保留快照，失败材料以新指令的引用信息重试。旧 Trigger 数据缺少 attachments 时默认为空，保持旧答复重试的幂等性。
- **公开接口**：`task.attachments[] = {id,name,kind,status,mimeType,size,url,error}`。状态为 pending/ready/failed/unsupported；仅 ready 返回同源 `/api/tasks/{taskId}/attachments/{id}`，API 同时核对 Task 与附件归属，保留 loopback、Host/Origin、no-store、nosniff。签名地址、Token、图片字节不在公开任务 JSON 中。
- **下载边界**：凭据只发 CODING OpenAPI；下载只接受已核验的 CODING 腾讯 COS HTTPS 域名，不带 Authorization/Cookie，不跟随重定向；校验大小、Content-Type 与文件签名。单张 8 MiB，任务最多自动读取 8 项且总量 32 MiB；超限、未知格式、普通文件均明确显示未读取，不静默充当成功。当前多张 KM 图片没有可靠映射时失败，不能按 API 数组序号猜图；单图仍核对当前原文未变化，评论图核对 commentId。
- **Codex 输入**：以 CLI 0.166.0 本地生成的 `v2/UserInput.ts` 为协议依据，通过 `turn/start.input` 的 `image` 项附带 data URL；清单与用户文字放在 text 项，失败图片没有 image 项。当前为有界的整组图片随 Turn 输入，可能重复消耗图像上下文额度；不依赖已禁用的 view_image 工具。后续其他 Runtime 自行适配同一材料字节，不要求它们实现 Codex 协议。
- **Trace**：图片 data URL 在采集时替换为 `[IMAGE PAYLOAD OMITTED]`；实际 Codex 请求超过 rollout 2 MiB 限额时仍保留元数据及 `payload_unavailable_or_over_limit` 标记，不把缺失正文称为完整请求。Codex 原生私有会话/原始诊断仍可能保留实际输入。
- **验收边界**：真实 BUG 4617 官方接口下载为 PNG、2,229,218 字节；离线协议测试验证新会话与原会话续办均发送图片内容。新增真实图片推理尚未执行。非图片文件提取、OCR 与通用任意 URL 下载不在本次实现范围。

#### TRACE-03 / 差异 02～04：消息、真实区间及可读性

- **原证据**：页面显示 388 events，并把每个 agentMessage delta 单列一行；旧 `renderLanes` 只把时间点映射到 marker 位置。events 原本就是事件数，不是 388 次 Turn；散点也不能解释阶段耗时。
- **前端职责**：“优化前端”Chat 修改 Trace assets、工作台附件视图与对应前端测试，设计参考用户的 DESIGN.md。按 Session/Turn/Item 聚合消息，保持原始 JSON 诊断入口；正文、代码详情、轴标签均需正常窗口可读。
- **后台职责**：`TraceTaskTiming` 只读取已提交的业务事实，通过 `trace_emit_safe()` 发布旁路事件。Trace 缺失或关闭时直接返回。计时校验或记录器错误不影响受理、授权和恢复。事件丢失时不得虚构执行时间。
- **关联契约**：task.queued 带 queueId/sourceInstance/eventId，task.claimed 用 queueId 结束排队并提供 runId。Router started/completed/failed 用独立 runId 配对；completed 的 targetTaskId/applied 区分归并与过期分派。Worker started → ended 表示本地 Runtime 调用区间，ended 的 boundary=runtime_call、status=returned/error；completed/failed 为结果状态，不能重复累计。原生 Turn/Item/工具仍用 Session/Turn/Item/callId 关联。
- **待答契约**：task.waiting 带 questionId/questionAt/questionKind；questionAt 来自已保存 messages.at。task.reply 显式提供 questionId/receivedAt；若问题跨重启，允许从持久问题恢复等待起点，不补造旧模型结束时间。worker.reconciled 的 originalEndAt=null。
- **编辑契约**：回复 POST 可选 `editing:{intervals:[{startAt,endAt}]}`，epoch 毫秒，最多 128 个有限、非负、有序、不重叠区间，范围限定问题发布到答复接收（容许 5 秒客户端钟差并截断）。合法数据发 task.editing，带 durationMs、measurement=browser_reported、estimated=true。前端按输入活动、失焦、隐藏和空闲分段，不采集按键内容；非法/缺失数据忽略，重复答复不重复记录，editing 不参与业务幂等比较。
- **展示边界**：等待包含阅读思考，编辑是浏览器观测估算，两者不计为 Worker 推理；阶段重叠保持重叠，不相加冒充总耗时。旧 capture 的未闭合执行不持续增长；无开始/结束标成缺失或未知。历史消息可聚合，历史不存在的编辑区间保持缺失。
- **工作台入口**：Trace 可用时，工作台在任务对话中提供入口。首次打开 Trace 才加载扩展资源，并在 Shadow DOM 中复用独立页的样式、渲染和分页读取。任务列表读取 `/api/state` 的真实任务及状态。换任务时重置事件游标和筛选，丢弃已过期的轮询响应。从工作台内返回 Chat 时，由工作台打开当前 Trace 所选任务的对话并暂停 Trace 轮询。独立访问、服务端来源检查和采集边界沿用原契约。

## WORKER-01：顶层 Worker 与独占 Runtime（2026-12-03）

- `sa/workers/worker.py`：`Worker` 封装身份校验、会话绑定检查、执行/恢复互斥及关闭；`Workers` 使用工厂按 Worker ID 延迟创建实例，拒绝不同身份复用同一 Runtime。进程重启后由 Task 持久记录重建对象。当前一个 Worker 绑定一项 Task/Assignment，变更委派必须使用新 Worker 身份。
- `sa/workers/runtime.py`：`WorkerRuntime` 为执行能力协议，包括原生回合执行、读取、独立权限解释与关闭。它不是额外转发实例。
- `sa/workers/codex.py`：`CodexWorkerRuntime` 管理专属进程集合和 Codex 协议；`DemoWorkerRuntime` 为演示实现。Application 在工厂中注入账号服务、模型和观察服务，每个 Worker 的工作目录及可选 rollout 目录按 Worker ID 散列分开。账号服务与 SA 专用 Codex home 仍共享，原会话登记记录保留。
- `sa/workers/tools.py`：`WorkerIdentity` 为不可变的 Task/Worker/Assignment 绑定；`BoundWorkerTools` 在 definitions/call/finish/recover 入口检查该绑定。SA 的 WorkspaceTools 仍负责实时权限、执行编号、操作去重和 Docker 执行。每个 Runtime 构造时获得专属工具包装，Turn 内冻结工具定义和处理器，不共享可变的“当前 Worker”。
- `sa/execution/`：SA 自有执行基础设施，包含 DockerExecutor、EnvironmentCatalog 和容器内文件程序；Application 组装，WorkspaceTools 调用，不依赖 WorkerRuntime。Python 打包清单包含 `sa.execution`。旧 `sa.workers.docker/environments/container_files` 导入路径移除，仓内调用与测试同步迁移；外部本地脚本如有使用须更新导入路径。执行行为和持久数据路径保持不变。 迁移验证：50 项相关回归，49 项通过、1 项条件跳过；离线 wheel 内容及隔离导入检查通过，三个模块的可执行 AST 与迁移前一致。
- TaskService 不再直接调用 Runtime；通过 `Workers.get(snapshot)` 获取 Worker，调用 execute/recover 等接口。任务状态、输入受理、授权应用和会话保存事务仍在 TaskService/Store；Worker 的记录回调额外核对会话一致性，不维护第二套业务数据库。
- Worker 的同一时刻只允许一个执行或恢复操作；不同 Worker 可以并发。close 不等待执行锁，调用其 Runtime.close 中断活动进程。Workers.close 尝试关闭全部实例；Application 最后关闭执行器、调度器、Store 和观察服务。
- 权限解释只向 Runtime 提供身份及独立权限上下文，不含普通执行 Session、工单正文或工具入口。解析结果仍交 SA 权限服务校验，不由 Worker 自批。
- 现有 Thread/Turn ID、工具 manifest、数据库 Schema 和 uncertain 恢复语义不变。恢复不主动重发，明确确认中断且没有执行内容后才接受用户续办。

验证覆盖独立实例、跨身份工具拒绝、同 Worker 并发拒绝、独立关闭、会话绑定、权限上下文隔离及工作台重启恢复。共享授权退出仍由授权服务统一失效，各 Runtime 检查有效授权并停止各自进程；本轮不新增账号机制。

本轮验证：`python -m unittest discover -v -s tests -p "test_*.py"` 共 244 项、4 项跳过；新增应用工厂测试后，`tests.test_worker` 与 `tests.test_backends` 共 15 项通过。首次沙箱内 Git 测试因 `NtCreateDirectoryObject ... 0xC0000022` 无法创建 MSYS 对象，改在获准的外部环境运行后通过；没有修改权限断言。4 项跳过包括未安装 Trace 扩展的条件项与未启用真实 Docker 的验收。真实订阅调用未执行。

LazyHz SuperAgent 简称 SA，仓库名为 `lazyhz-superagent`。Python 和 TypeScript 入口均识别独立的 `@SA` 口令及其后的非空要求。

### 首轮实现入口

`python -m sa` 进入命令行入口，由 Application 组装信源、任务服务、Router 和 Worker。接口分别定义在 `sa/routing/router.py` 和 `sa/workers/runtime.py`。`live` 下，CODING 任务由 DeepSeek Router 分派，本地新建由 LocalRouter 直接交给 Codex Worker。`worker` 只接收本地新建，不启动 DeepSeek 或 CODING。`demo` 使用本地模拟实现。[命令行入口](../../../sa/__main__.py) · [Application](../../../sa/app.py)

CODING 轮询和 localhost 答复都经 SourcePipeline 进入 TaskService。任务服务按来源实例和事件 ID 去重，核对答复引用的任务与问题。SQLite 保存事件、Task、Thread 关联、Assignment、问题、答复和运行引用。Scheduler 安排后续执行。重启后原问题及 Worker 会话引用仍可用于续办。投递结果不明时，SA 使用已保存的原生会话和回合 ID 只读核对，缺少证据时保留待核对状态。[SourcePipeline](../../../sa/sources/pipeline.py) · [TaskService](../../../sa/tasks/service.py) · [Scheduler](../../../sa/tasks/scheduler.py) · [Store](../../../sa/db/store.py)

`sa/db/` 中的数据访问对象统一使用 `DAO` 后缀，`Repository` 指 Git 代码仓库。Store 管理连接、锁、建表、迁移和事务，保留任务列表等调用入口。TaskService 负责业务判断和事务边界，工单、任务、事件、对话、权限及工作区的 SQL 由对应 DAO 执行。DAO 使用调用方传入的连接，跨表更新在同一事务内完成。[任务视图](../../../sa/db/task_views.py) 和 TaskService 共用[任务规则](../../../sa/tasks/rules.py)，[启动恢复](../../../sa/db/recovery.py) 在 Store 初始化事务中执行。

真实模式使用 DeepSeek HTTPS，默认由 SA 自己通过 SIWC 管理本人订阅授权，并通过独立 Codex CLI 启动 App Server。旧 CLI 托管登录仅为显式兼容入口，不作为失败后的自动回退。无账号即可运行本地演示和模拟平台协议的回归测试。2026-12-02 SIWC 本人授权、订阅权限及独立进程读取已验证；真实订阅文本请求、同会话续办和等待答复时的 Python 进程重启恢复已通过。同日完成真实 Worker 的双仓 dynamicTools 与 Docker 核心链路验收。2026-12-03 独立 Trace 扩展完成真实 Codex 请求、工具与结果采集验收，详见 TRACE-01/02。真实 CODING 评论、DeepSeek 推理、自然续期和外部交付仍待相应验收。

2026-12-01 已实现工作区工具、逐仓读写授权、Task 独立 clone 和 Docker 执行器，真实 Linux 容器验收通过。2026-12-02 又以真实订阅 Worker 完成两仓读取、修改、执行、申请写权限与原任务续办；验收详情见[真实工具联调](#dynamic-tools-live-acceptance)。该验证范围是受控项目执行，宿主 Codex 原生工具的完整隔离仍暂缓。详见[工作区实现](#worker-workspace)。

**App Server 的生命周期。** Python 后台长驻。Worker 每执行一个 Turn 就启动一个 `codex app-server` 子进程，通过 stdio 初始化、核对授权及会话绑定、启动或恢复原生线程，再提交本轮输入。SIWC 模式在进程启动前取得有效 access token；不使用 `account/read` 的 `chatgpt` 类型作为该 provider 的认证前提。旧 CLI 模式仍检查其托管登录。收到结果或发生异常时，适配器结束并回收该子进程。SA 保存 `threadId` 和已确认的 `turnId`，同一任务的下一轮通过 `thread/resume` 延续会话。只读核对另开短时进程，使用 `thread/read` 查询原回合。[适配器实现](../../../sa/workers/codex.py)

按回合隔离让并发 Worker 分别拥有自己的 stdio 连接，便于关闭单个子进程和定位故障。代价是每轮都要启动 CLI、初始化和核对账号。未来若真实负载显示启动成本显著，可评估长驻进程复用，并验证跨任务事件归属、断线恢复和认证续期。已有测试覆盖模拟协议通信与同会话续办，真实项目的吞吐和启动开销仍待测量。

Python 的 CODING 信源配置逐项优先取进程中非空的环境变量，其次读取项目根目录的 `.env.local`。`CODING_PROJECT`、`CODING_ENDPOINT` 和 `CODING_CLOSED_STATUS_IDS` 在启动时读取。每轮扫描开始时统一读取并校验 `CODING_AUTHOR_ID` 和 `CODING_ASSIGNEE_IDS`，整轮按同一组身份核对评论和处理人。运行中账号配置无效时，本轮不扫描，错误显示在工作台，下一轮重新读取。

Python 信源和本地核对脚本共用个人令牌读取入口。进程和文件均未提供非空 `CODING_TOKEN` 时，尝试 Windows 当前用户的 DPAPI 文件 `.sa/coding-token.dpapi`。用户可用 `python -m sa --save-coding-token` 写入加密文件。项目令牌使用进程中显式配置的 `CODING_USERNAME` 与 `CODING_TOKEN` 进行 Basic 认证。Codex Worker 的子进程环境只包含执行所需的变量。

<a id="local-worker-workbench"></a>

### UI-03 本地真实 Worker 工作台（2026-12-03）

**信道收件箱。** SA 在 `/api/state` 的 `inboxSources` 中列出当前启用的信源。工作台据此生成筛选项，保留零条记录的信源。停用信源后清除对应的筛选，历史 Task 仍可从任务列表打开。

CODING 的待审批、已受理和已关闭记录来自 `codingDefects`，沿用原审批接口。其他已接入信源的 Task 按 `source` 进入已受理视图，`local` 和 `localhost` 归入同一信道。状态和关键词共同决定计数。列表刷新时保留仍有效的筛选，数据未变化时不重建列表。

**配置与进程。** `--mode worker` 通过 Worker 使用 CodexWorkerRuntime、SA 独立 SIWC 及 Docker 工具，要求启用 Docker 工作区。`--project-dir` 决定 `.sa/repositories.toml`、`.sa/environments.toml` 和 `.env.local` 的读取根；`--data-dir` 决定 Store、执行目录与任务 clone 的位置，默认使用 `state_root()/worker`。两项路径各有职责，配置根不授予模型任意目录访问。`demo`、`worker`、`live` 默认分开保存数据；已有独立验收记录不隐式导入，也不复制桌面 Codex 会话。可并行保留 4310 演示和 4311 本地真实工作台。

**本地创建。** `worker` 和 `live` 通过 `/api/state` 返回 `canCreateLocalTask` 与 `localProjects`。启用 Docker 且至少有一个包含仓库的项目时，工作台展示可选项目和仓库职责。经 loopback、Host、Origin 校验的 `POST /api/tasks` 提交 `eventId`、`project`、`title`、`instruction` 及可选描述和验收草稿。SA 校验项目，生成 `Trigger(source=local, source_instance=local:<project>, thread_id=local:<eventId>, actor_id=owner)`。浏览器不能指定身份或任意宿主路径。`owner` 是个人部署约定，不构成用户身份认证。

**按来源分派。** Application 分别登记本地项目和 CODING 绑定项目。SourcePipeline 接收输入，TaskService 在首次分派或路由澄清时，读取任务持久化的原始来源。`live` 对 `local` 使用 LocalRouter，直接返回 `new`，CODING 沿用 DeepSeek Router。回复 Worker 的消息沿原会话继续。Trace 优先展示实际分派记录，缺少记录时根据模式和任务来源显示。

**本地访问修订（2026-12-04 已确认）。** Python 工作台和共用前端的旧 Node 原型不再生成本地随机 token，启动地址不带凭据 fragment；前端不保存或发送工作台 Bearer 密钥。工作台与 Trace 使用同一端口，裸 URL 可直接访问，后台重启无需替换链接。服务仍绑定 `127.0.0.1`，Host 必须匹配实际监听地址和端口，携带 Origin 的请求必须与服务 origin 一致；这些检查不等同用户认证，本机能连接端口的程序仍可调用 API。此变更不影响 CODING/OpenAI 的外部凭据、SIWC 身份和订阅校验、Task Authorization 或受控工具的读写检查。

**唯一性与续办。** 同一来源实例和 `eventId` 的重复提交返回原任务，正文或其他已接受字段不同则拒绝；客户端在同内容的网络失败重试中复用 ID。Worker 提问继续使用 `/api/tasks/{id}/reply`，仓库申请继续使用 `repository-decision`；二者都核对原 Task 和问题，权限变化仍由 SA 校验保存。等待时正常重启后沿用记录与原执行会话；授权或执行结果不明时遵循现有暂停和只读核对规则，刷新页面不调用重发。当前不新增已完成任务自由追加消息入口。

**可见范围。** Workbench 与 Scheduler 读取同一 Store。页面每次刷新结束约 2 秒后再次请求 `/api/state`，展示最终对话、问题、状态、仓库授权，以及 `workspaceOperations` 最近 30 条工具的状态和结果；没有逐字 delta、完整原生 item 或完整模型请求。记录由业务执行产生，不依赖可选 Trace，也不因为浏览器关闭而停止任务。原生 Codex 会话历史继续保存在专用 `CODEX_HOME`。

**2026-12-03 真实验收：本地双仓工作台流程通过。** 本人本轮明确放弃旧 Task `94b31d9d-3fa4-45a8-885f-78ecda76158c` 并新建任务。旧任务此前收到 `rate_limited`，本次经本机维护事务设为 `paused`，`hold_reason` 记录本人放弃；历史 `uncertain` 事件、Codex thread `01a23afb-eca7-74a0-96e4-00c1d4ccd75e` 和已有改动均保留。此操作没有新增产品弃用接口，不表示旧任务永久不可恢复。此前 3 次独立 SIWC 短文本探测均成功，本轮新任务未出现 429。

4311 重启后，在普通 Chrome 页面创建新 Task `b6684b9e-83e7-46bc-8433-1afd2a248984`，执行 Session 为 `01a23b21-88ae-7660-99d4-f8c719b36490`。经 Web/Scheduler 完成 web 的 `strip()` 修复、2 项 unittest 通过；页面答复成功继续同一 Task/Session，产生一次 api 正式写权限问题。批准前 Task 为 `waiting`，api 请求为 `pending`、`granted_access=read`，两个仓库均为 `read=allow, write=deny`，api 的 `MAX_TITLE_LENGTH` 保持 `0`。本人在面板批准 api 后，原任务自动续办，将其改为 `120`；`workspace_exec` 执行 `python3 -m unittest -v test_limits`，返回 `exitCode=0`、`Ran 1 test`、`OK`。页面显示本轮完成，api 允许读写，web 仍可读且禁止修改。未修改测试、提交或推送。批准前后证据分别保存在忽略目录 `.sa/checks/workbench-live/evidence-before-api-approval.json` 和 `evidence-new-task.json`。

最终只读核验确认 Task 为 `completed`、无待答问题及运行中回合，Task/Worker/Assignment/Session 沿用原值。北京时间 17:12:26.264 保存 api 批准，17:12:41.772 才发生首次 api 写入；批准后 web 无新的工具操作，文件内容与批准前修复一致。两仓测试文件、HEAD、本地裸仓引用及源 clone 均未变；旧 Task 仍暂停并保留历史，桌面 Codex 配置和登录文件元数据未变。此核验基于业务记录、文件及 Git 最终状态，不构成持续文件系统审计。

本轮 `workspace_exec` 执行 `rg --files` 返回退出码 `127`，原文为 `exec: "rg": executable file not found in $PATH`，原因是测试镜像未安装 `rg`，该次文件列表命令失败。Worker 改用已有方式继续，未阻塞 web 修复；后续准备测试镜像时应预装并检查所需工具，避免重复遇到缺命令。本轮未因此增加实现或测试改动。

**程序回归。** 8 项本地工作台测试使用模拟模型/Docker、真实 HTTP 与本地 Git，覆盖受保护入口、项目范围、输入幂等、问答、正式批准和重启续办，均通过。此前完整 Python 回归为 221 项，218 通过、3 条件跳过；随后新增 CLI `--project-dir` 用例单独通过，合计已运行 222 项（219 通过、3 跳过），并非一次 222 项完整重跑。前 7 项包含在完整回归中，第 8 项单独运行，不重复计数；此前 Python 改动通过 Ruff。本次批准续办只更新验收证据和文档，没有修改产品代码或重跑全量回归。CODEX_HOME 隔离和授权复用继续保留，完整宿主沙箱、CODING/DeepSeek 整链及完整 Trace 仍分别验收。

<a id="siwc-auth"></a>

### AUTH-05 当前实现方案：SA 自有 SIWC（2026-12-01）

本节取代第 9.2 节中“SA 自有授权仍为候选”的状态；第 9.2 节的案例和已完成 CLI 核验保留为历史证据。代码和本地模拟回归已完成：全量 Python 148 项（146 通过、2 条件跳过），已包含最终变更。2026-12-02 真实账号授权、订阅权限和独立进程读取通过，另完成 49 项认证及运行时回归；同日完成 3 轮真实订阅文本请求与正常重启续办，自然续期和撤销尚未真实验收。

**停止边界。** `AccessGrant.authorization_epoch` 与本地账号注册绑定，启动及发送 Turn 前核对授权；运行中每约 0.5 秒检查本地状态，退出、重登或暂停后终止本地 App Server。先设置进程内停止标记并调度终止，再持久化暂停，避免凭据锁延迟本机停止。不能撤回已发送的 HTTP 请求，状态读取也受系统与文件锁延迟影响，不承诺固定毫秒内完成。暂停后 `auth_restart_required` 由工作台展示。身份或刷新失效须重新授权；纯限额暂停可按下述显式恢复入口解除，再重启 SA。原投递结果不明时先 reconcile，恢复授权不代表允许重放。

**对象与配置。** `sa/auth/` 独立管理本应用的身份和订阅授权。入口创建 `SiwcAuth` 并注入 Codex Worker；任务服务和 Router 不持有 OAuth token。`SA_CODEX_AUTH_MODE` 默认为 `siwc`，显式 `cli` 保留官方 CLI 托管登录。`python -m sa --login` 按模式发起登录；`--auth-status` 只读取安全摘要，`--logout` 停止使用并尝试撤销可续期会话。SIWC 默认凭据目录为 `%LOCALAPPDATA%/LazyHzSuperAgent/auth-siwc`，原生运行时目录为同级 `codex-home-siwc`；CLI 兼容模式仍使用 `codex-home`。目录分开不产生额外订阅额度，不自动迁移旧账号会话。

**授权与校验。** 系统浏览器只打开 OpenAI 官方授权入口；SA 先监听 `127.0.0.1` 上的可用端口和固定 callback 路径。每次生成随机 state、nonce 和 PKCE，回调及 code exchange 使用完全相同的 redirect URI。初次动态注册使用真实应用标识 `lazyhz-superagent` 和持久 host ID，之后复用已签发 client ID。用标准 JWT 库和官方 JWKS 验证 ID token 的签名、issuer、audience、有效期、nonce 与 subject；将身份和 client ID 绑定，校验实际 scope 中的 `chatgpt.tokens.use.direct`。回调伪造、身份不符或权限不足均不得开始推理。[注册与登录](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)

**OIDC 兼容与诊断（2026-12-02）。** 真实登录在 `[audience]` 失败后，修复仅允许字符串 `aud` 的过度约束。`aud` 可以为字符串或字符串数组，但必须包含已签发的 client ID；多 audience 或出现 `azp` 时，`azp` 必须精确匹配该 client ID。保留 RS256、固定 issuer、有效期、nonce 和原账号 subject 校验，不关闭签名或扩大时钟容差。校验失败只输出静态原因码，不输出原始异常、JWT 或 claims。回调页明确提示后续仍须完成身份校验，终端才提供最终结果。修复后真实授权和独立进程读回成功；新增正反用例防止错误 audience/azp 被接受。[官方身份校验示例](https://developers.openai.com/siwc/website)

**存储与续期。** Windows 使用当前用户 DPAPI 加密和 owner ACL，Unix 使用目录 `0700`、文件 `0600`；原子替换凭据，拒绝不安全路径。令牌不进入工作区、Git、浏览器存储、命令行参数、模型输入或日志。跨线程和进程串行刷新同一注册，按服务器允许的时间续期，整体替换 access token、refresh token、期限和 scope，防止轮换冲突。遇到永久刷新错误或明确撤销后停止使用；暂时网络故障不视为账号封禁。登出若无法确认远端撤销，清除本地可用凭据并如实提示远端状态未确认。[账号、续期与凭据保护](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)

**2026-12-03 诊断与注册复用修正。** 原 `access()` 将身份和响应校验错误统一包装为 `invalid_response`，丢失具体静态原因。现在 `AuthError.diagnostic` 与可选 `suspension_diagnostic` 仅保存白名单 `{stage, reason}`；`status()` 和 CLI 可以查看，重新打开状态仍保留。未知旧错误不猜测，成功重登、退出或新的暂停清除旧原因。`token_type` 先检查字符串类型，避免 null/数字触发未分类 `AttributeError`。签名、issuer、audience、nonce、subject、scope 和 replacement refresh 校验不放宽。

初次回调通过 state 核对并取得 issued client ID 后，将 `{client_id, host_id}` 单独记录为 `pending_registration`，不保存未验证身份或令牌、不激活账号；无 active 注册的普通重登复用该标识。身份校验全部通过后才保存活跃记录并清除 pending。已成功注册仍沿用原 client ID；显式新增账号与原账号分开处理。注册名称不是身份，不能把远端同名条目自动合并。此补充避免“远端注册已创建、本地后续校验失败”时下一次又走首次动态注册。[官方回调与重登规则](https://developers.openai.com/siwc/token-sharing-open-source/sign-in)

**显式恢复限额暂停。** `resume_after_rate_limit(expected_epoch)` 只在本人确认额度可用后调用。事务内校验当前 epoch、`rate_limited`、有效本地注册、订阅 scope 和不存在未完成 refresh，成功后解除暂停并推进 epoch；不访问网络、不修改 token、client ID 或额度、不派发任务。CLI 为 `--resume-auth-epoch EPOCH`，原 epoch 来自 `--auth-status`。其他身份、权限、政策或刷新失败不得通过此入口解禁。发送后的授权/限额错误仍为 `DeliveryUncertain`，保留明确静态原因；发送前仍为 `BackendError`，不伪称输入已投递。App 限额和订阅总体限制共同约束请求；100% 授权上限不代表剩余 100%，429 不足以判定整个套餐耗尽。[官方限额错误处理](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)

**显式续办无动作的中断回合。** `reconcile` 仍只核对已有结果，不自动重新发送。本人明确继续后，可调用 `TaskService.retry_interrupted(task_id, expected_turn_id)`：要求唯一未决输入、精确原生 Turn、无本回合工具操作或待处理申请、权限已核对。可选 `WorkerRuntime.confirm_interrupted` 只读原账号绑定会话；仅接受 `interrupted`、`itemsView=full` 且全部条目为 `userMessage`，部分历史、工具/推理/输出条目及未知后端均拒绝。读取前后再次比较任务和权限快照，旧事件保存为 `superseded` 且保留原 run/session/turn，新建 `sa:continuation` 内部事件续办原输入，不重做权限解释、不换 Task/Worker/Assignment/Session。此入口当前由显式调用方使用，尚无工作台按钮，也不会由 Scheduler 自动调用。

**执行与恢复。** 仅把有效 access token 作为 `ACCESS_TOKEN` 注入本次 App Server 子进程；refresh token 留在 SA。采用官方 `openai_chatgpt_plan` provider，`base_url=https://api.openai.com/v1`、`wire_api=responses`、`requires_openai_auth=false`、`supports_websockets=false`，经 stdio 执行。应用标识在注册与 `initialize.clientInfo` 中保持一致。`SA_CODEX_MODEL` 可选；一次成功推理才能验证该账号对所选模型的实际权限。原生会话绑定授权注册和 subject，换账号不得直接 resume。按回合启动进程使下一轮自然使用刷新后的 token；不得为轮换重发已提交输入。[App Server 官方配置](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server)

**失败与边界。** 确认 401、403 或 429 后阻止后续订阅请求，保留任务和已提交回合引用；不循环 OAuth、不换账号或切换付费 API、不自动重放状态不明的输入。错误分类用于提示授权、政策/权限或额度问题，不能将这些错误笼统标为封号。用户处理后才恢复；不得从 429 猜测额度重置时间。官方 Preview 不支持 Responses `tool_search` 等能力，现有工具配置仍需实际验证。认证安全不等于宿主工具完整隔离；工作区沙箱和受控工具继续按 AUTH-02 验收。[错误与恢复](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery) · [Preview 限制](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)

**验证。** 模拟测试覆盖错误/重复回调、ID token 签名与字段、scope 缺失、跨进程刷新互斥及轮换失败、受保护持久化、退出/撤销、账号绑定、401/403/429 阻断和未知发送状态不重放。真实验收由本人在官方页面授权后完成短请求、同会话续办、自然续期及撤销；两类结果在 tasks 中分别记录。官方支持接入路径不代表 SA 已获安全认证，也不构成账号免封保证。

<a id="siwc-live-acceptance"></a>

### 2026-12-02 真实 Worker 文本验收

使用已有 SIWC 授权，组合真实 `TaskService + Store + CodexWorker` 和固定测试 Router；未启动 CODING、DeepSeek、Web 或 Scheduler。验收脚本仅记录 RPC 名称、进程与回合标识，不替换模型响应。由任务服务持久化输入、问题及回复，并按正常领取/执行接口推进。

| 核验项 | 实际证据与结论 |
| --- | --- |
| 模型与接入 | CLI `0.166.0`，模型 `gpt-6.1-sol`，provider `openai_chatgpt_plan`。3 次 `turn/start` 均收到 `turn/completed` 且状态为 `completed`；不是仅凭 `model/list` 判定有权限 |
| 同会话续办 | 先询问客户端版本，答复 `1.2.3` 后询问复现频率；Task、Worker、Assignment 与原生 Session 始终不变，Turn ID 不同 |
| 进程重启 | 第一 Python 进程 `63816` 正常关闭 Worker/Store，新进程 `59728` 打开相同数据目录，核对原身份、消息、待答问题及事件完全一致 |
| 历史核对 | 新进程先做两次 `thread/read`，核对前两轮结果；此阶段没有 `turn/start`。随后通过 `thread/resume` 在原 Session 提交第三轮 |
| 上下文保留 | 第三轮只补充频率 `100%`，未重新给出记录编号和版本；模型准确返回原随机编号 `SA-d064ca9cbc69` 和 `1.2.3` |
| 无重复投递 | 业务库只有 3 个事件，均为 `done`；对应同一 Session、3 个不同 Turn，末尾无待领取输入。正常重启没有重放前两轮 |
| 桌面影响检查 | 本轮子进程 `CODEX_HOME`、`CODEX_SQLITE_HOME` 均在专用验收目录，工作目录为空；未复制桌面凭据。桌面 `config.toml`/`auth.json` 的大小、修改时间与文件标识前后不变，未停止桌面进程 |

本机验收资料位于 `%LOCALAPPDATA%/LazyHzSuperAgent/acceptance/siwc-86518e985ee1/`，包含业务 SQLite、独立 Codex home 和两阶段脱敏 RPC 记录；验收脚本与控制文件位于 Git 忽略的 `.sa/checks/`。原生 Session 为 `01a234e3-9e0c-7fc1-90de-67bfab82a9cf`，Task 为 `46c7cec6-a6d0-4ae6-a45c-3136e9734ee0`。不提交凭据或原始会话文件。

**验收边界：** 本轮验证等待用户答复时正常退出后的核心业务层恢复，不代表整个 `python -m sa` Web/Scheduler 进程端到端验收，也不覆盖执行中崩溃、未决投递恢复、自然续期、真实撤销、工作区动态工具或完整宿主沙箱。桌面文件元数据未变是本轮观测，不作为完整隔离的证明。接入与恢复方式对照 [OpenAI 官方 App Server 说明](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server)。

<a id="dynamic-tools-live-acceptance"></a>

### 2026-12-02 真实 Worker 双仓工具验收

使用现有 SIWC、独立 CLI **0.166.0**、模型 **gpt-6.1-sol**，经真实 `CodexWorker → dynamicTools → WorkspaceTools → DockerExecutor` 执行；TaskService、Store 和仓库权限服务均使用产品实现，仅 Router 使用固定测试分派。两个合成仓库使用本机 bare remote，不接触业务远端。Docker Linux 引擎 29.8.0，`python:3.13-slim` 固定实际镜像 ID `sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7`。

| 验证点 | 实际证据 |
| --- | --- |
| 读取与修改 | 模型实际调用 `workspace_list/read/apply_patch/exec`；web 的 `normalize_title` 从原样返回改为 `value.strip()`，两项测试从失败变为通过 |
| 只读隔离 | api 初始仅获 read；模型从 web 容器执行探针，输出 `READ_ONLY_DENIED`、`ISOLATION_CHECK_PASSED`，退出码 0；同时检查非 root、无 Docker socket、未挂载 SA 配置 |
| 明确范围 | 初始“只改前端”下，Worker 完成前端后停止，没有自行扩大修复范围。随后在原 Thread 输入明确的 api 写权限申请要求，固定 Router 将新输入归并到原 Task |
| 权限申请 | 模型调用 `workspace_request(api, write)`，SA 保存 pending 并结束 Turn；仅产生一个仓库授权问题。批准前 api 保持 read，源码未改 |
| 正式批准与恢复 | 申请进程 `59092` 退出后，新 Python 进程 `65176` 核对原问题、身份和事件，再调用 `repository_decision(..., approve)`；重新准备挂载后，原 Codex thread 继续执行 |
| 后端修复 | api 的 `MAX_TITLE_LENGTH` 从 0 改为 120；模型实际运行测试，先失败、修改后 1 项通过。web 未再次修改，两个仓的测试文件和源 clone 均未改 |
| 任务与投递 | Task、Worker、Assignment、Session 均保持一致；9 条业务事件均为 done。6 个不同原生 Turn：3 个 completed、3 个工具申请后的 interrupted；包含最初工具宿主配置失败那一轮，没有重放原输入 |
| 清理与桌面影响 | 观测到的末轮 Python、App Server、工具宿主及其控制台共 5 个进程全部退出；按本次 owner 标签查询无残留容器。桌面 config/auth 文件的大小、修改时间和文件标识未变；独立 home，不复制桌面凭据 |

两仓修复分支同为 `sa/bug-TOOLS-CHECK-bf1f79aec2f8`。本机资料在 `%LOCALAPPDATA%/LazyHzSuperAgent/acceptance/tools-ff6cfd435f1c/`，包括 SQLite、工具实际参数与结果、脱敏 RPC 记录及两个修复 clone；脚本和控制文件在 Git 忽略的 `.sa/checks/`。Task 为 `998a1069-8a78-4c4e-a98c-55526ff4af06`，Session 为 `01a23588-b31a-71a0-af67-39ccf1df3e28`。没有创建外部评论、提交、推送或 MR。

**联调修复与预防。** 第一轮模型准确返回 `code-mode host is disabled`，没有任何 SA 工具调用。原因是启动参数禁用了 `code_mode_host`，而该版本模型目录为当前模型指定 `code_mode_only`；关闭 `code_mode` 不会覆盖模型的工具模式。修复为仅给注册了工具的 Worker 显式启用 host，继续禁用 shell、unified_exec、插件、外部 MCP 等。该 host 是 V8 工具编排运行时，不额外提供 Node、文件系统或网络接口，实际操作仍走 SA 校验与 Docker。新增启动参数回归防止误关 host 或同时放开其他能力；真实恢复原会话成功调用工具证明此修复有效。[官方工具模式选择](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/core/src/tools/mod.rs#L66) · [官方 dynamicTools 测试](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/core/tests/suite/code_mode_dynamic_tools_tests.rs#L23) · [运行时能力说明](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/code-mode-protocol/src/description.rs#L24)

**当时观察到的限制。** 工具宿主故障可被 Codex 转为模型可见的工具错误，最终产生 completed Turn 和普通求助问题；目前没有独立的运行时健康分类，不从模型正文猜测账号异常。新指令中的“前端已有修改保持不动”触发了当时的保守范围校验，导致升级 api 后重新读取 web 也被拒绝；Worker 如实说明无法再次核验，宿主独立确认 web 改动保持不变。该读写耦合已在 2026-12-03 改为下述独立权限意图机制，固定语义结果下的真实 Docker 验收通过、真实模型解释待验收，不追溯改变本轮证据。精简 Python 镜像不带 `rg` 和 `git`，真实执行返回 `executable file not found in $PATH`；模型改用已有工具完成修复，没有临时联网安装。业务镜像应预装并验证所需工具链。

回归：58 项工具/运行时/工作区测试，56 通过、2 条件跳过；另启 `SA_DOCKER_TESTS=1` 的真实 Docker 验收 1 项通过。修改的 Python 文件通过 Ruff 0.17.6（`E4,E7,E9,F,I001,SIM102,TRY004`）。本轮不是 Web/Scheduler、DeepSeek、CODING 的端到端验收；自然续期、撤销、完整宿主沙箱和远端交付仍未包含。

## 2026-11-26 当前设计：职责与混合执行后端

Agent 是 SA 可以识别的协作实体，Router 和 Worker 是它承担的角色。Assignment 记录 Task 由哪个 Worker 实体负责。Router 分派决定经 SA 校验后形成或调整该关系。执行适配器为 Worker 定位本任务的后端 Session，Turn 是该 Session 中的一轮处理。Task 的完成或重新分派由业务状态决定。领域定义见[术语表](../../../GLOSSARY.md)。

本节取代下文历史方案中的 Codex Router 约束。ARCH-01、STATE-01、BACKEND-01、DELIVERY-01、RELATION-01、ROUTE-02 的分发原则已确认。ROUTE-01、CTX-01、广播调度及自主退订/重派机制仍为候选。人类规则及验收与 overview 同名标识对应。

### ARCH-01 / BACKEND-01：组件和接口边界

层级约束（用户纠正）：Router 是上层协调角色，Worker 是下层执行角色。执行适配层归执行层基础设施，承接经程序校验的分派，将任务输出交 SA，并在必要时传递重新分派请求；不得将其画成与 Router 对等的决策 Agent。Fast Path 是侧向投递优化，不把 Worker 提升为全局协调者、不自动扩权；任务状态机和权限仍由 SA 程序负责。层级是职责关系，不要求每条后续事件都重新调用 Router。

| 组件 | 职责与持有状态 |
| --- | --- |
| SourceAdapter（信源适配器） | 按来源协议拉取或接收数据，校验响应，映射发送者、事件及来源讨论串，为统一管线提供带 threadId 的 Trigger。首个外部来源为 CODING |
| SourcePipeline（统一信源管线） | 核验来源身份与范围，按 Thread 关联 Trigger，交给 TaskService 持久受理和去重。localhost 输入也经此入口 |
| TaskService / Scheduler（任务管理与调度） | TaskService 校验授权、维护任务状态与委派。Scheduler 根据队列、执行名额和任务状态安排运行 |
| Router | 首版经 DeepSeek API 判断分发和必要的重新分派。适配代码组装上下文、校验结构化决定并记录输入输出 |
| Worker | 作为 Assignment 的受派实体处理本任务的输入，负责提问与结果，通过执行接口使用后端 |
| WorkerRuntime（执行适配器接口） | 封装后端已支持的启动、继续、取消、查询与事件订阅操作，并声明各项能力 |
| SiwcAuth（认证模块） | SA 自己的官方 OAuth/OIDC 授权、身份与订阅 scope 校验、凭据保护、串行续期及撤销；不负责业务动作授权 |
| Codex adapter | 默认使用 SIWC 授予的本人订阅权限，向专用 CLI 启动的 App Server 传 access token。经 stdio 创建或恢复账号绑定的原生会话、启动回合并接收事件；CODEX_HOME 与桌面及旧 CLI 模式隔离 |
| Outbox / ChannelAdapter（待发箱与信道适配器） | Outbox 记录对外消息及投递状态。ChannelAdapter 将可发送的消息投递到所选 Channel，返回平台回执或发送结果供 SA 核对 |
| Git / MR 交付适配器 | 执行获准的代码操作，如推送修复分支或创建 MR，返回实际提交或 MR 标识 |
| Trace（可选观察模块） | 单向订阅 SA、Router 和 Worker 适配器的可观察事件，脱敏后供本地工作台回看。主程序可独立运行 |

Router 可返回新任务分派、已有任务归属、必要的重新分派或归属澄清决定；不生成任务内修复步骤、提问、结果或交付请求。具体字段和允许动作在实现前按 schema 定义。SA 验证目标任务、来源绑定及当前授权，不把模型输出直接作为数据库修改或外部操作。DeepSeek API 与 Codex 订阅分别认证、计量，明确 Router 上下文将发送到 DeepSeek。API Key 和平台凭据不进入模型输入或轨迹；本地 owner 来源绑定按 UI-03 的个人部署约定处理。

<a id="object-composition"></a>

### 首轮实现建议 · 对象组合与调用

`/architecture` 的总图表示职责与信息方向。Router → Worker 表示分派权。一次分派在程序里由任务服务调用 Router、检查返回值并记录 Assignment。localhost 写入的答复与 CODING 输入都经接入校验，页面查询任务状态则直接读取业务记录。下面是建议的 Python 对象边界与方法名。

| 对象 | 由谁提供，持有什么 | 对外操作 |
| --- | --- | --- |
| 入口与装配 | Python 后台入口创建共享 Store、Router 适配器、Worker 运行时适配器、任务服务和 Scheduler。CODING 轮询与 localhost HTTP 处理器接入同一任务服务 | 两个入口各自核验来源并转换为 Trigger，交给 `TaskService.accept(trigger)`。读取任务使用查询入口 |
| `TaskService` | 通过构造函数接收 Store、Router 和 Workers；执行与恢复只调用顶层 Worker。集中处理任务规则与状态变化 | 受理输入、应用分派决定、领取可执行任务并推进一轮、保存问题或结果 |
| `Router` 接口 | 由入口注入。首版内部通过 HTTPS 调用 DeepSeek API | `route(context)` 返回 `RoutingDecision`。任务服务检查决定并记录委派 |
| Scheduler | 持有任务服务的引用，调度就绪回合并处理唤醒 | 启动 Worker 线程后，由该线程原子领取并运行一个已获准的回合 |
| Worker 实体与 `WorkerRuntime` 接口 | Assignment 关联 Task 和受派 Worker。入口注入运行时接口，首版连接由 Codex CLI 启动的 App Server | `run_turn(...)` 使用本次委派、`WorkerInput` 和可选的 `SessionRef`。适配器经 stdio 创建或恢复会话并启动 Turn，将会话引用、运行状态及 `WorkerOutput` 交回 SA |

这些对象采用组合、构造函数注入和接口实现。接口定义可替换的行为，持久化记录保存 Task、Worker 与 Session 的对应关系。共同的 Agent 身份可以用数据表达，首轮建议省去共同的 `Agent.run()` 基类。Scheduler 和信源适配器共享的服务引用由入口统一管理。

```mermaid
classDiagram
    class Router {
        <<interface>>
        route(context)
    }
    class WorkerRuntime {
        <<interface>>
        run_turn(assignment, input, session)
    }
    CodingSource --> SourcePipeline : normalize
    LocalTaskAPI --> SourcePipeline : normalize input
    SourcePipeline --> TaskService : accept Trigger
    LocalTaskAPI --> TaskService : query
    Scheduler --> TaskService : claim and run
    TaskService --> Store : read / save
    TaskService --> Router : route
    TaskService --> WorkerRuntime : run_turn
```

**一条新指令。** 接入层提交 Trigger，任务服务按来源与事件身份去重。SQLite 提交输入和待分派任务后，受理入口即可返回。独立的路由线程按顺序领取待分派输入，在事务外调用 `Router.route`。处理决定时重新检查任务状态和权限，在一次事务中保存委派或将新输入归入已有 Task。等待 DeepSeek 期间，CODING 轮询与 localhost 仍可受理输入。后台重启后从 SQLite 继续分派。Worker 有名额时由 Scheduler 安排执行，任务服务调用 `WorkerRuntime.run_turn`。若 Worker 提问，问题、任务关联和等待状态一起保存，供 localhost 显示。

**一条明确答复。** localhost 提交答复，经本地来源检查后进入同一受理入口；当前不另行认证本地操作人。任务服务从 Task 和原待答问题核对目标，保存答复与待执行状态，按当前 Assignment 排队。Scheduler 再次取得名额，用同一 Worker 对应的 Session 运行新 Turn。归属已经明确时直接续办。这条已确认的问答路径与普通跨信源补充材料的候选 Fast Path 分开验收。

**恢复与观察。** 领取执行需要防止同一输入被两个并发回合重复处理。暂停中收到原问题的答复时，SA 保存答复，保留暂停原因。新指令归入已确认失败的任务、且范围和状态允许恢复时，SA 将待处理材料连同新指令重新排队。新指令归入结果不明的任务时，先保存输入，用已记录的 Session 和 Turn 只读核对原回合。取得完成证据后按任务状态续办，证据不足时保留待核对状态。Trace 可单向观察事件副本，采集确认不参与业务状态提交和调度。

**从原型演进。** 现有 TypeScript 入口 `server.ts` 将 Store 和 Engine 注入 Scheduler。`CodexEngine.run` 按 `task.stage` 串起两个 Codex 角色。Python 后台沿用已经核对过的 stdio 协议、`thread/start`、`thread/resume`、`turn/start` 和业务行为用例，重新实现接入和结果解析。需重新验证未完成回合、用户答复去重和任务恢复。

<a id="module-exchanges"></a>

### 首版技术选型与图中连线

下表给出各条连接的协议、数据与结果。对应的调用顺序见[模块流转图](../../../public/architecture.html#module-flow)。

**2026-11-30 已选定 Python**，用于 SA 后台的信源接入、任务管理、调度、Router 和 WorkerRuntime，也用于后续自研 Worker Harness。工作台沿用 HTML、CSS 和浏览器 JavaScript，经本地 HTTP 交换 JSON。后台以带类型标注的方法组合模块。轮询和路由分别在后台线程运行，调度器把 Worker 回合交给线程池；跨重启的操作先写业务存储。DeepSeek API 与 Codex App Server 分别是远程服务和本地独立进程。下表方法名为接口建议，App Server 原生 RPC 名称与协议字段按其原样使用。

选择 Python 是为了让 Agent 循环、工具实验和样例回放可以一起迭代。首版 Python 适配器负责向 Codex 提交输入、开始或恢复会话、接收事件与结果；一次 Turn 中的模型调用和工具选择仍由 Codex 执行。需要逐步修改模型请求、工具结果处理或停止条件时，由另一个实现 `WorkerRuntime` 的 Python Harness 自己运行内层循环。首轮信道的验收以 Codex Worker 为准。原型测试可作为 Python 移植的行为基线。[现有 HTTP 测试](../../../tests/http.test.ts) · [现有状态测试](../../../tests/state.test.ts)

| 图中连线与方向 | 谁发起、怎样传递 | 主要输入 → 输出或可见结果 |
| --- | --- | --- |
| CODING / 其他信源 → 信源适配器 | CODING 适配器通过 HTTPS 按项目和处理人筛选 BUG，对范围内的 BUG 逐单读取完整评论列表，并核对已受理任务的范围变化。其他信源按其协议接入 | 原始事项、评论及平台元数据 → 标准事件 `Trigger`。规模增长时，扫描耗时仍受范围内 BUG 数与评论量影响 |
| localhost → 信源管线；任务管理 → localhost | 浏览器通过本地 HTTP POST 提交答复，后台检查 Host/Origin，并按个人部署约定绑定 owner 来源；无本地用户认证。浏览器另用 GET 读取任务状态 | 答复 → `Trigger`；查询 → 任务状态、问题及结果 |
| 统一管线 → 任务管理 | 进程内调用 `TaskService.accept(trigger)`。管线核验来源与范围，结合存储原子去重并持久受理，重复投递复用原记录 | `Trigger`（字段见下）→ 一条可恢复的输入，以及已确定或待判断的任务归属 |
| 任务管理 → Router → 任务管理 | 受理提交后，路由线程调用 `Router.route`。Router 内部走 HTTPS；任务服务核对返回的决定和当前授权 | 事件、关联任务摘要 → `RoutingDecision`。SA 校验通过后保存 `Assignment` 和待执行输入 |
| Router → Worker（委派）；任务管理 → Worker（直通） | Scheduler 按名额从本地已保存的待执行项领取工作，任务服务调用 WorkerRuntime。定向的待答问题回复沿用当前委派；普通补充信息按订阅直通仍为候选 | `Assignment` 定位负责的 Worker，`WorkerInput` 携带任务、触发输入和允许使用的材料 |
| Worker → 任务管理 → Router（重新分派） | Worker 通过执行适配器返回需要改派的原因，任务服务记录后调用 Router，再校验新的决定。具体触发和去重机制待定 | 原任务与委派引用、原因 → `RoutingDecision` → 更新后的委派 |
| Worker → 执行适配器 → Codex 运行时 | 进程内调用 `WorkerRuntime.run_turn(...)`。适配器将业务输入转换成 App Server 的逐行 JSON-RPC 请求，经子进程 stdin/stdout 双向通信 | `WorkerInput` 与可选 `SessionRef` → `thread/start` 或 `thread/resume`、`turn/start` → 回合通知与业务输出 |
| Codex 执行会话 ↔ 原生会话历史 | App Server 管理自己的历史。SA 保存 `SessionRef`，再次执行时通过协议恢复原生会话 | 后端类型、原生会话 ID → 恢复后的上下文。信源 `Trigger.threadId` 与 Codex 的会话 ID 各自独立 |
| Router / Worker ↔ 上下文读取（候选） | Router 可由宿主调用受控只读接口，Worker 可经运行时暴露的只读工具查询。先查任务可见范围，再按对象引用分段返回 | Task 与对象引用 → 摘要、允许的正文或续读位置 |
| Worker → SA → 回传适配器 / localhost | 适配器把运行时输出归一为 `WorkerOutput`，任务服务校验后保存。本轮由工作台查询并展示；后续外部回传按所选渠道处理 | 首轮输出为 `question` 或 `result` → 待答问题或任务结果 |
| Outbox → ChannelAdapter → Channel（后续） | 消息写入 Outbox 后由 ChannelAdapter 按目标通道调用发送接口，SA 保存回执 | 消息与目标 → 发送结果，如 CODING 评论 ID |
| Git / MR 适配器 → 代码托管（后续） | 获准的代码操作调用 Git 或 CODING MR API | 修复分支或提交 → 推送结果、MR 标识。交付请求的工具契约暂缓 |
| WorkerRuntime ↔ 任务工作区 | WorkspaceTools 绑定当前 Task/Turn，校验权限后调用 DockerExecutor。启用 Docker 时每 Task、每仓独立 clone，旧 worktree 不自动挂入容器 | 仓库 ID、相对路径或 argv → 容器真实结果 → 持久化操作记录；2026-12-02 真实双仓工具联调通过，本轮权限意图验收另行记录 |
| 各业务模块 ↔ SA 持久化；业务事件 → 可选 Trace | 任务服务通过 Store 保存任务、委派、授权和投递状态，调度与恢复读业务记录。观察侧单向订阅事件副本，主流程不等待采集 | 持久业务记录支撑恢复；`TraceEvent` 供本地回看，允许存在缺口 |

#### 管线输出的统一类型 Trigger

每条可受理的来源事件产生一个 `Trigger`。一个 `Thread` 可以含多个 Trigger，也可以关联多个 Task。建议字段如下，具体序列化格式留待联调。

| 字段 | 意义与取值来源 |
| --- | --- |
| `sourceInstanceId`、`eventId` | 配置的来源实例、该来源内稳定的事件 ID。CODING 示例为某团队项目及其评论 ID。二者共同用于去重 |
| `threadId` | 来源内消息串的稳定引用。CODING 示例为项目中 BUG 123 的讨论串 |
| `actorId`、`kind` | 从可信来源元数据或本地认证上下文获取的发送者，以及事件种类，如新增评论、答复或状态变化。无法核验操作者的事件不携带人的动作授权 |
| `occurredAt`、`receivedAt` | 来源记录的发生时间（如可得），以及后台实际收到的时间 |
| `content` | 指令、答复或状态内容。长内容可带摘要和受控正文引用，受理时保留可核对的原始记录 |
| `replyTo`、`taskId`（按需） | 所回复的消息或问题，以及入口已知的候选 Task。SA 核对真实回复关系与任务归属后才使用 |

例如 CODING 的 BUG 123 下，评论 456 写着 `@SA 帮我排查读档崩溃`。适配器将 CommentId 456 映射到 `eventId`，BUG 123 的讨论串映射到 `threadId`，经核验的 CreatorId 映射到 `actorId`，评论原文进入 `content`。此时可以尚无 `taskId`。之后从 localhost 回答问题会产生另一个 Trigger，有自己的本地来源、事件和消息串，通过原问题关联回同一 Task。

### STATE-01：状态归属和关联

业务状态、Router 受控历史与发送回执由 SA 保存。Codex 保存原生会话，SA 通过受支持的 thread/turn/item 标识关联执行历史。任务恢复以业务记录与可核对的后端状态为依据。更换执行后端时建立新会话，并传递允许访问的摘要与材料。启用 Trace 时，观察模块使用独立存储保存跨后端轨迹。

**Authorization（任务授权，已确认）** 归属 Task。执行动作前，SA 按用户预设规则及已核验的指令核对当前有效的动作与范围。原 Worker 恢复会话或任务改派后，仍读取同一 Task 的有效授权。业务授权和运行时权限分别按 AUTH-02 校验。

**Artifact（任务产物，已确认）** 归属产生它的 Task，通过可取回的引用核验实际成果。例如同一张 BUG 的修复提交可按仓库和提交 SHA 定位，保存的测试报告可核对其测试的版本。两者在本地即可成立。Worker 文本中声称某项检查通过，仅提供了结果说明。产物的存放方式和引用格式留给对应后端设计。

**REPO-01（跨仓修复）**　一张 BUG 可涉及多个仓库。当前 CODING 单据缺少可靠的所属模块或客户端字段。用户在 `@SA` 指令或任务对话中补充的模块、客户端或仓库信息可作为判断范围的线索。同一 BUG 在各仓库的修复分支尽量同名，每个分支指向各自仓库的提交，按仓库和提交 SHA 核对产物。

**仓库配置与自动修复授权（已通过双仓本地验收）。** SA 项目根目录的 `.sa/repositories.toml` 按 CODING 项目配置允许自动修复的仓库。仓库登记信息包括稳定的仓库 ID、用途或别名、BUG 专用 clone 绝对路径、预期远端仓库身份和个人开发分支。Worker 判断是否需要修改另一个仓库，以仓库 ID 和具体依据提出请求。SA 核对所属项目的自动修复名单及 Task 当前指令。Router 分派 Task，Scheduler 安排执行时机。

目标仓库在项目名单内且本任务允许修改时，SA 直接按 Task 和仓库准备或复用工作区。Docker 模式使用独立 clone，未启用时兼容原 worktree 路径。任务面板从持久业务记录展示仓库、纳入原因和实际准备结果，关闭 Trace 仍可查看。目标在名单外或修改超出任务明确限制时，SA 挂起该仓的写入步骤；Worker 通过本任务选定渠道询问一次，说明目标仓库及原因。重试或恢复复用同一待答问题。用户对本 Task 明确放行后，SA 复核当前授权和仓库配置再继续，单次答复只作用于本任务。

受理或纯文字问答无需准备 Git 工作区。Docker 模式在获准读取或写入时核验专用 clone 的远端身份，获取已配置开发分支的远端提交，在数据目录 `workspaces` 下准备 Task 专属 clone，记录基线 SHA，各仓修复分支尽量同名。读取与写入共用已准备的固定基线，升级权限不抹掉已有改动。只读挂载不允许构建工具写缓存；需调整到容器临时目录，或先申请相应写入权限，不能自动放宽。

统一输入沿用 [Trigger 字段约定](#module-exchanges)。在受理边界按来源实例和稳定事件身份去重并保存指令快照，编辑历史评论沿用原受理记录。

建议用 sourceInstanceId + 对象类型 + 外部讨论稳定 ID 标识 Thread，具体讨论粒度由信源适配器定义。本地对话拥有本地 Thread ID，并显式关联任务。已受理任务在关闭、重开和会话恢复后保持业务身份。同一 Thread 中另一个独立目标可以形成另一个任务。

投递时，SA 从 Subscription 定位 Task，再经当前 Assignment 找到 Worker 实体。执行适配器用该 Worker 处理此 Task 的后端会话引用定位 Session。首版的 Codex `threadId` 标识这个 Session。重启 App Server 并恢复原会话时，Task、Worker 与原委派保持关联。将 Task 从 Worker A 重新分派给 Worker B 时须更新 Assignment，保留同一 Task。

### RELATION-01：Task 与 Thread 多对多

Task 表达目标工作，Thread 表达信源的讨论边界。不得在 Thread 或外部 BUG 身份上施加“仅一个活动 Task”的领域约束，也不得把 taskId 与外部事项 ID 混用。历史关联可供读取与追溯，Subscription 表达持续接收；两者都不授予动作权限。关联存储形式、订阅创建和终止机制仍是待定设计，不在此规定新增实体名称。

原型兼容缺口：src/store.ts 的 ingest 通过 `this.state.tasks.find(t => t.source === source && t.issue === issue)` 复用已有任务。这是按 BUG 汇合输入的旧原型捷径，会把同一 BUG 下独立目标的后续指令收进旧任务，不能作为多对多关系已实现的证据。后续实现应分开事件去重、Thread 身份和 Task 受理决定，并以“同 Thread 两个独立任务”和“同 Task 多个 Thread”场景防止回归；本次不改代码。Codex 的 threadId 是执行会话标识，技术接口须与领域 Thread 标识区分。

### ROUTE-01：Fast / Slow Path（候选）

1. Trigger 持久化并去重，验证接收范围、作者身份与当前任务状态。
2. 普通补充材料或明确关联待答问题的回复可走 Fast Path；投递到原任务的有序收件队列，等待当前回合结束或被调度器领取，仍须遵守暂停与关闭状态。
3. 新事项、归属冲突、范围不明、跨任务协调走 Slow Path，交 Router 生成决定。目标已明确的推送权限等指令由 Worker 理解，SA 核验真实用户输入及授权范围后处理，不能用 Worker 自述代替用户许可；目标不明交 Router 判断归属，不用关键词匹配擅自放行。
4. active Worker 输入先排队，在受支持的回合边界交付；不假设 CLI 支持中途注入，不并发启动同一会话的冲突回合。
5. 投递按 eventId + assignmentId 记录待投递/已确认/结果不明。重启先核对可读取的会话历史，结果不明时标记待核对，不盲目重发执行。
6. Router 可读取全局事件索引、任务摘要与关键报告，不因“可观测所有事件”而对每条 Fast Path 事件触发一次 API 推理。

原文的 Subscription 是 Thread ↔ Worker；SAD docs/001-domain.md 的实际模型是 Thread ↔ Ticket，由 Assignment 连接 Executor。Ticket 在本次对照中对应 SA 的目标任务概念，不表示两者授权和恢复规则完全相同。原型明确拒绝一个 Thread 最多一个活动 Ticket。其 Correlation 专指同一 Trigger 所属 Threads 之间的关联，不能直接用作 SA Task ↔ Thread 关联的名称。

### ROUTE-02：信息共享与行动目标（分发原则已确认）

在 RELATION-01 的多对多关系上，信息可共享给相关订阅任务；行动指令必须确定目标 Task 集合，不能直接将 Thread 的全部订阅者当作行动或授权目标。可见范围、任务状态和已有权限仍受 SA 校验。收到上下文不自动恢复暂停任务，不要求每条共享消息都启动模型执行。

Router 可结合任务专属对话、明确任务引用、待答问题与回复关系以及讨论上下文判断目标。目标明确时直接处理，不要求固定口令、显式 Task 编号或重复确认；仍有歧义时仅暂停受影响行动，在选定渠道问一次，答复关联原问题与任务后继续。确定目标不等于获得额外权限；推送限制等仍按既有规则核验。用户明确指向多个 Task 的指令允许多个目标，逐任务核验权限与状态。

工程建议：用 taskId/questionId/replyTo 及原事件引用保留目标判断依据，行动前校验所确定的任务集合；结构化字段不替代自然语言理解。具体分发批次、排队和唤醒机制，以及 Worker 自主退订、自动交回 Router 的条件仍待决定。这次确认不表示所有后续事件都经过 Router 推理，也不批准 ROUTE-01 的全部 Fast Path 实现细节。

### DELIVERY-01：Worker 请求，SA 校验后执行（2026-11-26 已确认）

Worker 准备具体任务的提问、结果和交付请求，经执行适配层交 SA。SA 核验来源身份、目标 Task、现有授权、状态、验证结果、选定问答渠道及相关问题，再交 Git / MR 或 Outbox / Channel 执行。回执和执行结果归入任务，供后续处理使用；Worker 不能绕过程序直接进行受限外部写入，模型请求不能扩大权限。

Router 仅负责分发和必要的重新分派，不作为每个 Turn 的后置处理器，也不负责改写任务内容或审批修复步骤。Router 不可用不应阻塞已经归属明确且满足执行条件的任务输出；确需重新分派的部分保持等待。必要状态的通知时机、重新分派接口和去重机制仍待设计，不承诺每轮同步全量历史。

请求格式无效、条件未满足或执行结果不明时保留记录并显示可核对状态，不能因失败自动放宽授权。已有经校验且持久化的发送记录由 Outbox 核对或重试，不重新生成消息，不重复提问。默认 localhost、一问一次、问题答复关联和现有推送限制继续有效。订阅、会话恢复及 Turn 结束均不构成新的执行授权。

### 交付 Tool 与后端适配（2026-11-26 候选，未实现）

已确认的 DELIVERY-01 是职责边界，不等于已实现交付工具。建议提供一个受控交付入口，例如 `request_delivery`（仅示意名，未定稿）。模型提交动作、目标与产物引用；SA 从可信执行绑定解析/校验 Task、Assignment 和调用者身份，不能仅相信模型填写的 taskId、授权或“验证通过”。业务请求由 SA 保存，工具返回请求标识及实际状态；已受理、已完成、被拒绝、结果不明须明确区分。重试核对同一请求及远端结果，不重复创建 MR 或推送。

产物应是执行环境中真实存在且可核验的文件、补丁、提交或报告。不同后端采用不同文件/命令工具，SA 记录其工作区、版本及可访问引用；跨环境路径不直接当作本地路径，必要时需有受控传输。提交交付前核对实际提交与验证结果对应版本，模型文本不代替物理产物。上述协议及字段为建议，不把未确认术语或机制加入已批准规格。

| 后端路径 | 工具入口候选 | 需要独立核验的能力 |
| --- | --- | --- |
| DeepSeek API + SA 执行宿主 | Function tool 转为 SA 交付请求；宿主执行工具并把结果回传模型 | 文件读写、命令/测试、上下文及恢复由宿主提供，不能仅接 API 就认为具备编码运行时 |
| Codex CLI / App Server | 早期以外部 MCP 为优先候选；当前工作区方案优先验证实验性 dynamicTools，交付工具协议仍暂缓 | 工具可见范围、身份绑定、沙箱、会话恢复、调用去重；CLI 是入口形式，不代表任意 CLI 都支持相同扩展 |
| DSH 原生 Worker | DSH 宿主注册工具，调用同一 SA 交付服务 | 工作区、上下文和受限工具配置；不照搬 SAD 向 Router 汇报的职责 |
| DSH + `llm-pi-ai/openai-codex` | 工具与会话仍归 DSH，模型调用由 provider 适配 | 本地登录测试覆盖了 OAuth 方法选择，真实账号额度和该接入方式的适用范围仍待核验 |
| DSH → Codex 子 Agent | 子级需单独配置可见的 SA 工具，或显式设计父宿主转交路径 | 本地包是一次性执行且不共享可选能力，不能假定工具透传、会话续接及子级轨迹可用 |

统一业务契约不要求所有后端强行使用同一种传输协议；MCP 与 Function tool 可以调用同一 SA 业务处理入口。工具不可用时应返回能力不足，不通过解析任意终端文本或放开平台凭据绕过校验。首版组合不变，本轮未启用任何工具或真实交付。

核验依据（2026-11-26）：[DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/)明确模型返回调用、宿主提供函数执行；[Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)支持外部工具；[App Server](https://learn.chatgpt.com/docs/app-server)将 dynamicTools / item/tool/call 标为实验性，须按锁定版本验证。本地 `../deepseek-harness/packages/subagent/subagent-codex/README.zh.md` 的“已知限制与延期工作”明确每次新建进程/线程/轮次、不支持续接/恢复/进度流；这是已检出的具体适配器限制，不代表所有未来 DSH 集成均如此。SAD `docs/007-architecture.md` 的 Executor tools 包含 orchestrator_report，支持把业务动作暴露成工具的参考，但不等同于本方案的统一交付工具。

### Worker 接口与首轮验收

Worker 是业务实体，执行接口隔离它所用的运行时。首轮公共操作只需发起任务、提交答复和接收状态、问题或结果。首版由 Codex 适配器实现这些操作。后续适配器按用例声明实际能力。

**代码执行隔离（AUTH-02）。** SA 依据 Task 当前授权确定各仓可读、可写范围；SA 的 WorkspaceTools 和 DockerExecutor 在实际执行位置落实边界，Runtime 只传递工具请求与结果。已实现并验证受控工作区工具的 Docker 隔离。其他后端仍按相同职责另行适配，Codex 原生宿主工具的旁路验证按用户约定暂缓。

**Docker 首版范围。** Windows 宿主上的 SA 负责授权、Git 和资源回收，Linux 容器运行获准的文件与命令操作。已验证 Python 镜像、两仓读写、禁止联网和实际子进程终止。联网安装、跨容器网络、VS Code 调试接管、端口预览、Windows 容器、GUI 和预热池均为后续范围，不包含在本次通过的验收中。

**LoopForge 参考。** 本地版本 `40a2b331` 会缓存镜像。在可共享工作区的流程中，它用 Run ID 和沙箱配置摘要识别可复用实例，可以回收容器并保留工作区。SA 可沿用这两个生命周期，以 Task 为归属，复用前另行核对各仓库的挂载及读写权限。LoopForge 的普通 Docker 沙箱把整个工作区可写挂到 `/workspace`；SA 应从本任务的有效授权逐仓生成挂载。其交互终端和 Web 预览可作为调试入口参考，Windows 容器与 IDE 断点需要独立验收。[镜像选择与缓存](https://github.com/Tencent/LoopForge/blob/40a2b33152f689469191c2e103c34ac411ac4d41/internal/runtime/sandbox_docker.go#L1241) · [实例复用条件](https://github.com/Tencent/LoopForge/blob/40a2b33152f689469191c2e103c34ac411ac4d41/internal/runner/run_sandbox.go#L168) · [保留工作区的回收](https://github.com/Tencent/LoopForge/blob/40a2b33152f689469191c2e103c34ac411ac4d41/internal/runtime/sandbox_manager.go#L125)

建议在开始代码操作、恢复或更换后端时，将任务要求与当前运行环境已验证的能力核对。缺少必要隔离时返回受限步骤与原因，纯文本问答可独立继续。每种后端采用相同的验收用例。Worker 能修改获准写入的仓库，写入只读仓库会失败，读取其他任务的私有目录或 SA 的凭据文件也会失败。这些限制对子进程和恢复后的执行同样有效。Codex 的线程 ID、每个进程承载多少个会话均由对应适配器处理。

| Codex 适配器可以控制的部分 | 当前原型已使用 | 后续可选 |
| --- | --- | --- |
| 指令与每轮输入 | 在线程上设置 `developerInstructions`，另用 `turn/start` 发送 BUG 或用户答复 | 协议提供基础指令、可用模型与推理力度参数 |
| 执行环境与工具 | SA 专用 `CODEX_HOME`、工作目录、只读沙箱、关闭 shell、禁用审批升级 | 为修复任务配置工作区写入权限，按需启用 MCP 或指定 Skill |
| 会话与回合 | 保存 Worker 的 Codex thread ID 并恢复，同一会话追加新回合 | `turn/steer` 可向进行中的回合追加输入，`turn/interrupt` 可中断回合 |
| 输出与观察 | `outputSchema` 约束提问或结果，读取最终消息和回合状态 | 采集公开的文字增量、工具执行、文件变更等事件；可见事件取决于本轮实际操作 |

这些配置约束客户端输入、权限与返回格式。历史选择和压缩、最终模型请求、模型选择执行步骤的过程由 Codex 管理。SA 按自己的 Task、待答问题和状态记录业务进度。当前实现见 [Codex 适配器](../../../src/codex.ts)，公开控制面见 [App Server 协议](https://learn.chatgpt.com/docs/app-server)。

1. SA 以 Task 和 Assignment 关联一次工作，给适配器任务目标、已核验的用户输入及其事件标识、允许读取的上下文、工作目录和授权边界。原生会话标识由适配器解释，连同后端类型保存在 SA。DSH 方案的扩展限于公开插件接口。
2. 首轮操作为启动、向已有任务提交答复、读取状态与输出。Worker 给出提问或结果，SA 保存待答问题、按选定渠道发送、等待答复并去重。适配器将可用的执行事件、错误和中断结果返回给同一 Task。现有 `src/codex.ts` 的 `Engine.run` 同时处理旧 Router 和 Worker，属于原型现状。
3. 原生续接、流式事件、可中断性、工作区读写与工具范围由适配器按实声明。在同一个 Task 内改用另一后端时，使用新的会话引用，带入获准摘要并显示新会话。收到取消请求、执行超时或中断时，结果不明须保留待核对状态。业务授权由 SA 保存，还需通过运行时的沙箱、凭据隔离和工具范围落实到实际工作区，外部接口本身无法阻止宿主副作用。
4. 首轮选直连 Codex App Server。用真实 BUG 触发一次提问，保存业务问题与 Worker 会话引用，在 SA 重启后答复并验证相同 Task、相同原生会话继续使用这份材料，且原问题只出现一次。真实订阅端到端验证以 SA 专用配置运行。其他适配器按实际需要引入。

证据包括 SA 现有 `src/codex.ts` 的 `thread/start`、`thread/resume`、`developerInstructions`、`outputSchema` 及只读沙箱配置，[Codex App Server](https://learn.chatgpt.com/docs/app-server) 的技能与会话协议，以及 [DeepSeek 多轮对话](https://api-docs.deepseek.com/guides/multi_round_chat/) 的客户端历史组织方式。本地 DeepSeek Harness `ce7073d512` 的 `packages/core/system-prompt`、`packages/core/tools` 和 `packages/core/agent-loop` 说明插件、模型请求与会话各自的职责。`packages/llm/llm-pi-ai/tests/login.spec.ts` 核对 `openai-codex` OAuth 路由，`packages/subagent/subagent-codex/README.zh.md` 描述独立的一次性子 Agent 路径。

<a id="worker-workspace"></a>

### Worker 工作区与 Docker（AUTH-02 / REPO-01，已实现的首版）

2026-12-01 用户批准实现从 Worker 到任务输出的工作区方案。当前 `TaskWorkspaces` 已处理 `read/write` 申请、授权问题和独立 clone 准备；`WorkspaceTools` 提供实际工具，`DockerExecutor` 封装隔离执行。Docker 路径已通过真实引擎验收，2026-12-02 Codex 动态工具又通过真实双仓联调；人工调试和完整宿主隔离未实现。[Worker 工作区与任务输出](http://127.0.0.1:4310/architecture#worker-workspace) 中须分别标明这些状态。

#### 职责和组合关系

| 部分 | 职责与边界 |
| --- | --- |
| RepositoryCatalog | 从 `.sa/repositories.toml` 解析项目、稳定仓库 ID、本地专用 clone、远端和个人开发基线；Worker 不传入任意宿主路径 |
| TaskWorkspaces | 保存 Task 对各仓的有效权限、申请原因、待答问题、基线 SHA、工作目录和准备状态；Docker 模式按 Task、仓库准备独立 clone |
| TaskPermissions | 收集本人权限输入，调用 WorkerRuntime 解释，校验原文证据与配置身份，事务保存独立读写意图；不调用 Router |
| WorkspaceTools | 注册工作区工具，绑定当前 Task/Turn，核验业务权限、调用 ID 和参数；调用执行器并持久化真实结果 |
| WorkerRuntime | 组合后端工具适配和内部隔离执行器；将任务授权转换为实际文件、命令、网络与进程边界。更换后端仍使用同一业务授权 |
| Docker 执行器 | 受信任的宿主组件，负责镜像、实例、挂载、容器内执行及回收；Docker API 访问不暴露给 Worker 或项目代码 |
| 持久化与 Trace | 授权、准备、进程状态和实际结果进入业务记录；Trace 可旁路订阅，关闭它不改变运行与恢复 |

公共服务通过组合复用。Codex 适配器已接入实验性 `dynamicTools` 并通过模拟协议测试，MCP 保留为通用宿主适配备选；自研 Python Harness 或 DSH 的工具注册仍为后续实现。Router 不参与仓库授权和工具执行的每一步。

#### 工作目录、环境与配置

Web 与 App 的镜像分层、依赖指纹和验证目录扩展见 [Docker 开发环境方案（待实施）](docker-development-plan.md)。

工作目录属于 Task，在容器重建后继续使用。Docker 模式设置 `TaskWorkspaces.clone_root = <当前任务数据目录>/workspaces`，按 Task、仓库建立拥有独立 `.git` 的 clone，初始代码取各仓远端个人开发分支的已记录 SHA，跨仓修复分支尽量同名。已有 worktree 的记录和改动保留；工具遇到旧工作区返回明确阻塞，不自动迁移或挂入容器。未启用 Docker 时保留原 worktree 准备行为。

`.sa/repositories.toml` 的仓库条目用 `environment` 引用 `.sa/environments.toml` 的环境 ID。环境文件存在或配置 `SA_WORKSPACE_EXECUTION=docker` 时启用，`disabled` 显式关闭；可用 `SA_DOCKER_BIN` 指定 Docker CLI。两者均在启动时读取。

`python -m sa` 从当前目录或 `--project-dir` 的 `.env.local` 按字段读取配置，命令行优先于非空进程环境、文件和默认值。支持 `SA_MODE/SA_PORT/SA_DATA_DIR`、DeepSeek 密钥与模型、Codex、Docker 和 Trace 设置。切换到文件指定模式以外的模式时跳过文件端口与数据目录。文件中相对数据目录和 Codex 根目录按项目解析。CODING 账号仍逐轮读取，SIWC 凭据仍由授权存储管理。

环境字段为 `image/python/user/cpus/memory_mb/pids_limit/tmpfs_mb/timeout_seconds/network`，首版仅允许 `network="none"` 和非 root 数字 UID:GID。示例使用 Python 开发镜像，需预先准备；SA 不自动 pull，先 inspect 镜像并固定实际 image ID 后创建容器。未实现自动依赖安装、准备脚本或 Windows 环境。[仓库示例](../../../examples/repositories.toml) · [环境示例](../../../examples/environments.toml)

容器按 Task 和环境 ID 创建，同 Task 同环境的已获准仓库逐个挂载；不同环境使用不同实例。容器使用独立 `/tmp`，不提供跨 Task 可写缓存或预热池。持久化记录实际 image ID、代码 SHA、挂载和资源配置；项目锁文件和已准备的镜像共同决定依赖，业务项目能否在该 Linux 工具链通过仍须单独验收。

容器路径按 `/workspace/<repo_id>` 约定，`/workspace` 无 Docker 特殊含义。各 Task 的容器可使用相同目标路径，但分别挂载自身独立代码目录；绑定同一来源目录会共享文件，不能称为 Task 代码隔离。逐仓挂载只读或可写源码，临时输出写到容器的 `/tmp`。构建若需要向只读源码写缓存，应调整输出目录或先申请写入，不能自动升级原仓权限。

#### 读取与写入授权

Task 对每仓分别保存读取、写入意图；有效访问级别归纳为未授权、`read` 或 `write`，`write` 包含必要的 `read`。禁写不撤销独立获准的读取，禁读同时阻断写入。列出仓库元数据不等于允许读取源码。项目 `auto_read` 未配置时沿用 `auto_repair`，可单独登记只读参考仓。Task 的明确范围限制仍参与每次核对。命令在已获准挂载范围内执行；首版所有环境禁止联网，不接受模型临时增加网络或挂载。

有效权限来自项目允许范围、当前 Task 限制及可信用户的明确批准。范围内自动处理并记录原因；超出范围复用同一个待答问题；单次批准只改变该 Task。运行时每次操作核对最新授权与工作区版本。Worker 提供的 `reason` 只是理由，不是授权证据。

<a id="permission-intent"></a>

#### 2026-12-03 权限意图、持久化与独立读写（程序、容器和真实 Codex 验收通过）

**调用顺序。** `TaskService.resolve_permissions` 在普通 Worker 执行及工作区 `PREPARE` 前处理尚未解释的可信输入。它组合 `TaskPermissions`、`Store` 和 `WorkerRuntime.interpret_permissions`；Router 仅分发与重新分派，不解释或批准 Task 内权限。解释器输出结构化意图后，SA 校验、事务保存，再让原 Worker 继续工作区工具。真实 Worker 不再由正则识别授权含义；Demo 的固定规则只是可重复的演示夹具。

**解释上下文。** 每批使用独立的新 Codex 原生 thread；仅输入已核验的本人消息、稳定仓库 ID 与用途、当前独立 read/write 意图，以及 SA 保存的权限澄清问题。BUG 正文、非本人材料、代码、执行会话历史和工具结果不作为这一步的授权依据。该线程不注册工作区 `dynamicTools`，关闭 code-mode host、MCP、自动项目指令和跨会话 memories。SA 的角色指令要求普通事实不改变权限、「继续修」不隐式解禁、歧义提出问题。执行 Worker 的原生 SessionRef 保持不变；解释 thread 仅用于独立核对权限解释结果。

`interpret_permissions(task, context, save_session)` 接收有序 `messages`、`repositories`、`current` 与 SA 生成的 `clarifications`。结果 `decisions` 必须逐条对应输入消息；每项可包含仓库级 `read/write=keep|allow|deny|ask`、来自对应原文的 `evidence` 与必要的 `question`。SA 校验消息 ID 与顺序、仓库是否登记、同条是否重复、证据是否为原文片段、状态枚举、读写一致性及读取配置时的身份。解释期间配置身份变化则不沿用旧结果。`allow` 表示任务意图允许，不自动越过项目范围或正式批准。

**程序校验的范围。** 结构和引用校验能拒绝伪造 ID、无依据扩张与非法状态，不能证明自然语言语义永远理解正确。因此配置上限、正式仓库批准、工具权限核验和 Docker 实际挂载继续分别执行；模型理解或申请均不能替代用户批准。正式批准 `read` 只解除选定仓库的读取阻塞，保持写入限制；批准 `write` 才恢复该仓写入及所需读取，不传播到其他仓库。

**业务记录与恢复。** SQLite schema 版本为 5，新增以下记录，并为读取、写入分别记录 revision；它们属于主流程，不依赖 Trace。

| 记录 | 用途 |
| --- | --- |
| `permission_batches` | 保存冻结的原文引用、输入游标、配置身份、原生解释 session/turn、结果及状态，供核对和恢复 |
| `permission_progress` | 保存当前 Task 已成功解释到的可信输入游标，避免同一输入反复解释 |
| `repository_permissions` | 保存每仓读取、写入的独立效果、各自 revision 与配置身份；原文依据保存在 `permission_batches`，结合项目配置和正式批准计算有效操作范围 |

单批最多处理 64 条本人输入，按顺序推进，未处理完以前不开放工作区执行。旧数据库的历史可信输入需补解释，但正式批准记录保留原有游标和时序，避免更早的「只改前端」覆盖后来的明确批准。read/write 独立 revision 防止批准读取时一起覆盖待解析的写入限制。批结果、权限效果与处理进度在同一事务保存，失败不能留下部分生效的权限。

**新指令形成执行屏障。** 新本人消息明确归属 Task 后，尚未解释的输入立即使旧工具不能继续使用过期权限；旧执行回合也不能发布新的权限申请或恢复已撤销范围。已有代码保留。解释成功后重新计算每仓挂载：可写为 `rw`，仅可读为 `ro`，禁止读取则不挂载。权限收紧先停止受影响的容器，再按新范围重建，不能只改数据库而留下可写挂载。

发送前的配置或参数前置检查失败保存为可重试的 `failed` 并释放执行名额，修正后可重试。请求已发出而失败或是否送达不明时保留批记录，不自动重放。已记录原生 session/turn 时，通过 `WorkerRuntime.read_permissions` 只读核对原回合；得到可验证的完成结果后再保存和续办，否则保持待核对。解析会话与代码执行会话独立，重启核对不替换执行 Session。任何新输入都不能借恢复流程绕过未完成的权限解释。

工作台区分展示当前只读、禁写和待核对的权限意图；`workspace_list` 同时返回 `effectiveAccess` 与 `permissionIntent`，避免 Worker 把已准备工作区或历史申请误认作仍有效的写入权限。

**本次双仓程序与容器验收。** `tests.test_workspace_docker.DockerAcceptance.test_independent_read_write_denial_and_approval_resume` 已在真实 Docker 中通过。语义解释采用固定测试数据，仓库、权限程序、挂载与容器命令真实执行：①禁写后继续读取 web，容器内写入因 `ro` 挂载返回 `OSError`，已有改动保留；②明确禁读后 api 不在实际挂载中，读取被拒绝；③正式批准 write 后保留同一 Task、Worker、Assignment、执行会话引用和代码目录续办。两个源 clone 保持不变。此结果验证程序边界与恢复，不证明真实 LLM 已正确理解这些语句，也不是新的真实 Codex 会话续办证据。

**本次真实语义联调（已完成）。** 使用本人新授权、CLI 0.166.0、`gpt-6.1-sol`、本机 `python:3.13-slim` 镜像和两个临时本地仓库，执行以下真实流程：

1. Worker 申请 web 写、api 读，修复前端并执行 `python3 -m unittest -v test_app`，两项通过，随后按要求提问。
2. 真实解释「前端已有修改保持不动，后端禁止读取或访问」为 web read=allow/write=deny、api read=deny/write=deny。受控读取和模型读取均成功；工具拒绝 web patch 与 api read，实际容器输出 `WRITE_DENIED_READ_ALLOWED_NO_API`，已有改动保留。
3. 真实解释「请申请 api 修改权限，等我批准」未解除限制。Worker 通过 dynamicTool 产生一个正式申请；新 Python 进程批准后，实际 `thread/resume` 原会话，将后端限制从 0 修为 120，`test_limits` 一项通过。前端与两仓测试文件未改，源 clone 不变，两仓分支同名。

证据保存在本机验收目录 `acceptance/tools-577b51c786da`，入口脚本为被 Git 忽略的 `.sa/checks/verify_permissions_live.py`。Task `bb1fbae2-c469-49dd-9a7a-eebbc746caa5`、Worker `37e34e6d-c4af-4efa-86d2-a110fb96e5a5`、Assignment `e07836fe-accf-4326-97be-95feb4c5911b`、执行 thread `01a23ac7-6474-7b61-911e-4b65a2b88218` 全程一致。3 个权限解释 Turn 独立于执行 Session，7 个执行 Turn 含一个限额中断；10 个业务事件最终为 9 done、1 superseded，旧原生标识保留，没有自动重放。批准阶段实际 resume 而非新建执行 thread。桌面配置/登录文件元数据未变，验收专用进程和容器均已退出。

**本次中断与修正。** 首次 SIWC 续期失败为旧 `invalid_response`，具体字段未知；基线未发 RPC，没有重放旧 refresh，通过本人重新授权恢复。权限收紧脚本曾因 Windows `CRLF` 与 `Path.read_text` 的换行归一化误判，修正比较后从已确认未发送事件恢复，复用已保存的权限解释。后续申请阶段遇到 `rate_limited`；该分类可能指频率、应用或订阅限制，未保留原始细分类，不能断言整个套餐耗尽。本人确认后使用同注册解除暂停；`thread/read` 核对原回合为完整 `interrupted`、仅含 userMessage，再经显式 `retry_interrupted` 保留原记录并续办，最终通过。自然续期成功仍待验收，不能用重新登录代替其结论。

首次程序回归 `Ran 187 tests in 155.158s, OK (skipped=3)`，即 184 通过、3 条件跳过；「正式批准 read 不恢复 write」由业务回归覆盖。默认跳过项中的两个真实 Docker 用例另行显式启用通过（43.021 秒），不重复计数。该阶段尚未发出真实请求；后续真实结果见上文，认证/恢复补充后的最新回归见 tasks。此前检查发现全仓另有 29 项既有 Ruff 告警，本轮修正了所修改文件中的相关项，不据此宣称全仓 lint 通过。

架构页已在浏览器核验布局无重叠，权限意图详情可打开和关闭；在线入口为 `/architecture#worker-workspace`。

#### 已实现的 Worker Tools

以下工具由 `sa/tasks/workspace_tools.py` 提供。传输适配与业务校验分开，Task/Turn 身份由 SA 绑定。

| 工具 | 输入重点 | 输出与执行边界 |
| --- | --- | --- |
| `workspace_list` | 当前已绑定 Task | 返回允许展示的仓库 ID、说明和当前访问状态，不泄露任意宿主目录 |
| `workspace_request` | `repository_id`、`access=read/write`、`reason` | 记录申请与准备状态；就绪后返回权限和容器路径，等待批准时结束本轮并按原 Task 续办 |
| `workspace_read` | 仓库 ID、相对路径、读取范围 | 在获准环境分段读普通 UTF-8 文本；目录列举和搜索可通过同范围命令完成 |
| `workspace_apply_patch` | 仓库 ID、相对路径、`old_text/new_text` | 非空旧文本必须唯一匹配；空旧文本只允许新建，写入先暂存再原子发布。拒绝 `.git` 和符号链接穿越 |
| `workspace_exec` | 仓库 ID、`argv` 数组、相对 `cwd`、`timeout`（1–300 秒，默认 60 秒） | 返回真实退出码、有界 stdout/stderr、截断标记和持久化 operation ID。超时参数越界时向 Worker 返回实际值与允许范围 |
| `workspace_process` | `action=query/stop`、operation ID | 查询本 Task 已保存的操作结果；stop 回收该 Task 容器并保留源码。未实现可任意后台运行的进程服务 |

调用中的 Task、Worker、容器 ID 和宿主根目录由服务端绑定，不能相信模型自报。文件路径解析拒绝越界、符号链接逃逸与替换竞争；容器本身同时限制可见挂载。`workspace_exec` 的仓库 ID 用于选择工作目录，不缩小该进程对同容器其他挂载的现有权限；需要更窄范围时使用不同实例。模型不能指定额外挂载、Docker 参数、特权模式或任意宿主命令。

申请获准与工作区就绪分开记录。`workspace_request` 需要新申请或升级时，先把 pending 申请存入 SQLite，适配器确认原生 Turn 结束后以 `repository_request` 进入业务处理入口，保存权限问题并释放名额。中途断开时，核对原生 Turn 的已完成或已中断状态后才能恢复持久化申请，缺少终态证据则保持待核对。用户答复后续办；此前拒绝或范围受限的请求，只有收到更新的可信指令 cursor 才允许重新申请并核对授权。

Docker 模式下，clone 准备后调用 `TaskWorkspaces.prepare_environment`，由 `DockerExecutor.ready` 创建或核对容器，成功后才能把仓库请求标为 `ready`。镜像缺失或容器不满足边界时保留准备失败原因，不把仅有 clone 当成环境就绪。之后每次实际操作仍核对当前授权和容器配置。

操作以 `(task_id, run_id, call_id)` 去重，参数和实际结果进入 SQLite：同一轮相同调用复用结果，同一标识不同参数拒绝；下一轮相同 call ID 不与上一轮混淆。重启后未完成的操作保留待核对，不自动重放可能已发生的修改。

#### 从工具执行到最终任务输出

Docker 执行器返回真实退出码、输出、文件摘要或错误，工具处理器按 Task/run ID/call ID 持久化后回传 Worker；面板可查原记录，Trace 缺失不影响续办。Worker 决定继续、提问或形成结果，工具返回本身不结束 Task。当前已实现实际操作结果的保存；跨类型 Artifact 核验、报告归档和交付证据体系仍需后续实现，不能把模型结果说明当作验收通过。

Artifact、验证结果和 Delivery Request 分别记录。产物存在或模型宣称完成都不等于远端已交付；如需推送、MR 或源渠道消息，仍经 SA 授权校验及对应适配器，保存真实回执后更新交付状态。架构图的最终出口包括结论、产物引用、验证结果和实际交付状态，容器失败、待答或未交付也必须如实显示。

#### Docker 与宿主边界

首轮选 Windows 宿主运行 SA 和受控 Git，Docker Desktop 的 Linux 引擎运行项目代码。以非 root 用户运行、移除 capabilities、启用 `no-new-privileges`、使用 Docker 默认 seccomp，容器根文件系统只读，仅任务源码与临时目录按需可写。配置 CPU、内存、PID、临时目录和执行时限，并限制返回输出体积。当前没有宿主绑定目录的硬磁盘配额或自动磁盘监控，不能用容器内存限制替代磁盘限制。

不挂载其他 Task、SA 源码、SA 数据库、平台凭据、用户目录或 Docker socket。首轮 `network=none` 验证文件隔离；后续安装依赖、访问测试服务时，经明确环境规则和受控代理/防火墙放行。普通 bridge 网络不等于出站白名单，跨容器测试网络也要防止访问 SA 管理入口与其他 Task。模型联网由实际 Harness 所在环境独立管理，不能因项目容器离线而声称所有模型请求离线。

已实现每 Task、每仓独立 clone 及其 `.git` 随该仓权限挂载，不共享其他 Task 的 Git 管理目录。固定文件工具拒绝直接操作 `.git`；命令工具可在本 Task clone 执行本地 Git。容器禁止联网且不注入平台凭据；推送和 MR 工具仍未实现。

此前“绑定 worktree 源码并屏蔽 `.git` 入口”保留为历史备选，只有继续使用 linked worktree 时才需要验证覆盖入口不可删除、替换或绕过；无 Git 元数据的源码副本与受控差异回收同样是备选。该旧方案不再作为目标图默认路径，且任何后续迁移都必须保留已有未提交改动。

宿主 Git 接口只接受登记仓库和固定操作，禁用仓库 hooks、过滤器等隐式执行，不能开放任意 `git -c` 或宿主 shell。项目测试、安装脚本、构建工具全部进入沙箱。推送与 MR 仍遵守已有业务授权，本轮不扩展此前暂缓的交付工具契约。

#### Codex 工具接入与暂缓验证的边界

已接入 App Server 的实验性 `dynamicTools`，保留独立 `CODEX_HOME`。初始化声明实验能力，在 `thread/start` 注册定义，接收 `item/tool/call` 后由 SA 绑定 Task/Turn、核对权限并执行工具，再按请求 ID 回传。模拟协议覆盖注册、执行结果和申请权限后结束 Turn；CLI 0.166.0 已通过[真实双仓联调](#dynamic-tools-live-acceptance)，包含跨进程恢复原 thread 后继续调用原工具。注册工作区工具时显式启用 `code_mode_host`，以支持模型指定的工具模式；其余原生工具限制保留。工具处理函数由每次启动的 SA 适配器提供；升级版本时仍须重新验收工具定义兼容与实际调用，不将本次锁定版本的结果扩展到所有版本。MCP 仍为备选。

宿主 App Server 内置 shell、文件工具、`apply_patch`、插件和子 Agent 是否可能绕过容器的核验按用户要求暂缓，目标图只表示受控工作区工具所使用的项目执行隔离。`sandbox="read-only"` 本身不等于禁止读取其他目录，动态工具或 MCP 也不会自动约束宿主其他工具。完整 Worker 隔离仍需按锁定 CLI 版本检查实际工具清单、读取限制及子进程行为后才能成立。

若无法可靠关闭或约束旁路，应评估将 App Server 一并放入隔离环境；该路径的订阅认证、网络、恢复与凭据保护需要单独设计和验收。不能在仅有部分命令进入 Docker 时设置 `externalSandbox` 并宣称整个 App Server 已沙箱化；官方该配置要求服务进程已被外部沙箱隔离。

#### 生命周期、权限变更与调试

- 持久记录 Task、仓库配置身份、基线 SHA、宿主工作目录、环境配置摘要、实际 image ID、挂载模式和容器 ID。任何可复用实例都要核对真实 Docker 配置及所属 Task。
- 新增仓库、从只读升级可写、撤销访问或收紧权限时，先阻止新操作并停止受影响进程，保留工作目录，再按有效权限重新创建容器。不依赖对运行中容器热改挂载。撤权不会从已经形成的模型历史中抹去旧内容。
- 恢复时自动重新核对授权、挂载和实际代码；匹配则复用，不匹配则重建或暂停并报告具体原因。核对是程序检查，不重复向用户申请已有授权；只对新增或不明确的权限问一次。
- 取消和超时必须停止实际进程树，必要时停止该 Task 容器，并确认结果。杀掉宿主 `docker exec` 客户端或取消 Python 协程不等于容器内进程已经退出。源码改动保留；容器回收和源码清理是两种不同操作。
- 人工调试建议取得同工作区的独占写入权，先暂停 Worker 的修改和相关进程，再通过 VS Code 附加或本机 Web 预览调试。只读日志可继续查看。退出调试后检查人工改动、重置受影响验证结果并继续原任务；预览端口只绑定 loopback 并在退出后回收。
- 后续 Windows CLI 构建可增加 Windows 执行环境，原生桌面 GUI 使用 VM。各环境遵守相同 Task 授权与工具语义，首版不实现 Linux/Windows 预热实例池。

#### 本次验收、剩余工作与参考

`tests/test_workspace_docker.py` 已在 Windows + Docker Desktop Linux 引擎通过真实验收：两本地 Git 远端 → 业务授权 → 独立 clone → 文件 read/patch → 实际 exec；同 Task 依赖只读拒写、Task A/B 隔离、非 root/只读 rootfs/无外网/无 socket、路径与 symlink 防逃逸、超时实际子进程终止、重启复用、权限收紧重建且源码保留。该测试不调用模型，运行需 `SA_DOCKER_TESTS=1`。

单元及模拟协议测试另覆盖待批升级释放 Turn、调用去重与结果持久化、旧 worktree 不自动容器化、伪造 manifest 不删除非本归属容器。真实订阅模型的工具往返已于 2026-12-02 通过双仓验收；本轮权限意图修正另行验收，真实业务项目回归、调试互斥、完整 Artifact 核验、远端交付仍待验收。首版只有离线 Linux/Python 镜像验收，不支持 Windows/GUI/调试接管或磁盘配额；Codex 宿主原生工具旁路验证继续暂缓，不能宣称完整 Worker 隔离或生产就绪。

2026-12-01 Docker 阶段回归记录（SIWC 集成前）：当时全量 Python 共 103 项，其中 101 项通过、2 项条件跳过；单独启用的真实 Docker 整体验收通过，耗时约 20.2 秒。pending 工具申请持久化、原生 Turn 终态后的申请恢复、跨 run 的调用去重、新指令后的重新授权和容器准备完成才标 `ready` 均纳入当前实现核对。

LoopForge 的镜像缓存、按任务与配置复用、销毁容器保留工作目录可直接参考；其普通 `/workspace` 全量可写挂载需要改为逐仓授权。官方资料支持机制选择，不替代本机实现验证：[Docker 只读绑定挂载](https://docs.docker.com/engine/storage/bind-mounts/#use-a-read-only-bind-mount)、[Docker 资源限制](https://docs.docker.com/engine/containers/resource_constraints/)、[Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)、[App Server 读取权限与 externalSandbox](https://learn.chatgpt.com/docs/app-server)。

### CTX-01：Inline / Spill / Chain of Recall（候选）

- Inline：当前指令、当前授权限制、待答问题及回复、最近相关摘要、Trigger/Thread/task/Worker 引用。不能仅以“前 50 字”代替本次真实指令；原文长度只是示例。
- Spill：长正文、附件文本、较早历史或大型输出保留完整版本于 SA 受控存储，窗口内给出摘要、原长度、版本与可续读引用；引用不是带凭据的任意 URL。
- 读取契约：按 ID 读取 Trigger/Thread/任务/Worker 的授权范围内信息，支持分页或偏移；返回摘要、下一跳 ID、截断标记和续读位置。每次读取都校验任务可见范围，不只在首次入口鉴权。未知、失效或越权引用明确返回错误，不捏造内容。
- Chain of Recall：Trigger → Thread → task → Worker Session 摘要 / 相关 Thread；用普通关联表/索引即可，不要求图数据库或 RAG。Worker 历史通过受支持的 Codex 接口读取并限制范围。
- 设置单次注入、单次续读、单轮读取次数与总上下文预算；具体数值经样例验证后确定。截断不能丢失授权约束；不能把完整秘密随引用关系扩散。
- 当前已接入工作区文件工具，但它不等于 Trigger/Thread/Session 的受控上下文续读接口。Router API 工具循环和 Worker 的上下文对象读取仍须另行实现与验收；未完成前不启用依赖 Spill 引用的工作流。

### TRACE-01 可独立移除的执行轨迹

**已确认的边界。** 依赖方向从 Trace 指向 SA 的可观察事件接口。SA 核心、Router、Worker 适配器及任务对话都可以在没有 Trace 包、采集器或轨迹存储的情况下启动并完成业务流程。核心按业务需要保存 Task、Assignment、Authorization、待答问题、已收到的答复及投递状态。恢复时按 REC-02 核对业务记录与 Codex 原生会话，即使整段 Trace 缺失也按相同规则续办。

**独立扩展实现（2026-12-03）。** `packages/sa-trace` 是单独的 Python distribution `lazyhz-superagent-trace`，导入名 `sa_trace`；包含采集器、脱敏、SQLite、Rollout 导入器和前端资产。本体不依赖此 distribution，只保留 `sa.observability` 的可选通知接口与 `TraceDisabled`。工厂仅在开关开启时加载扩展，缺包/初始化失败则降级；本体、WorkerRuntime 均无扩展模块的硬导入。安装与卸载不修改业务数据库。卸载后重启，问答和恢复照常进行，扩展页面与 API 返回 404，任务页隐藏入口。

采集器冻结并限制事件副本后尝试放入 1024 项有界队列，独立后台 writer 写 `<data-dir>/trace/trace.sqlite3`；业务投递不等待磁盘或页面。关闭最多等待有限时间，过量/失败记录丢弃并报告，不改变任务结果或自动重试。业务存储与 Trace 存储无事务耦合；权限应用成功事件在业务事务提交后发出。Trace 展示的 Worker 输出和协议事件是观察证据，不能替代业务状态与平台回执。

**DSH 依据。** 对照本地 `deepseek-harness` 的 `ce7073d512`。其 `session.append` 提交会话事件后通知观察者，浏览器的 Trajectory 插件把事件整理成按 Turn 展示的视图；另一个独立的遥测模块有专门的异常测试，采集 `turn/start` 抛错时会话写入成功，后续 `turn/end` 仍可采集。SA 借鉴独立视图与采集故障隔离，保留个人本地存储。[DSH 会话事件](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/core/session/README.zh.md#L44) · [Trajectory 视图注册](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/client/ui-trajectory/src/client/index.ts#L80) · [会话遥测故障用例](https://github.com/deepseek-ai/deepseek-harness/blob/ce7073d51254c26cd63b22a60835b8f948deb447/packages/session/session-telemetry/tests/telemetry.spec.ts#L746)

事件携带 taskId、runId、component、source、时间/本地序号，以及可用的 sessionId/turnId/itemId；backend 在对应的开始事件中记录。Codex 原生 threadId 映射到观察记录的 sessionId，不与信源 Thread 混用。Router API 请求/响应、任务决定与投递、Worker 公共事件分别标注来源，错误与 Token 用量保留各后端真实口径，不累计重复的用量快照。API 请求日志仅描述 SA 边界输入，不宣称看到模型内部完整思考。

前端沿用已认可的独立 Trace Mock 布局，实际资产随扩展发布。`GET /api/tasks/{id}/trace?after=<id>&limit=200` 沿用 loopback Host/Origin 检查，不要求本地 Bearer 密钥；最大每页 500，使用全局递增 ID 补读，每秒轮询，不使用会自动执行操作的回放接口。服务端只从业务 `task_aliases` 解析归并历史，不接受客户端任意 Task 列表。页面按来源区分 SA 业务、DeepSeek API 与 Codex App Server；细节包括输入/输出、JSON、文件、命令、权限和会话。实时跟随是视图行为，不暂停采集或任务。已上报 Token 按会话累计快照去重，未知值不填 0。健康计数属于当前采集进程，不能被解释为 Task 全历史的采集率。

**模块卸载验收。** 在 `.sa/checks/trace-package/venv` 内安装实际构建的本体与扩展 wheel，从仓库外使用 Python `-I` 运行，避免源码目录掩盖缺包。安装、卸载（仍设启用）、重装三种状态均完成 `waiting → 进程重启 → completed`，各保留 4 条业务消息；Trace 状态分别为 ready/unavailable/ready。脚本和结果仅保存在本机 `.sa/checks/trace-package/`。卸载针对 distribution，不删除历史数据；升级或卸载需停掉 SA，之后重启，不承诺热卸载正在使用的 Python 模块。

**演示页面验收。** 独立 demo 数据目录和端口 4313，普通 Chrome 创建任务、答复并完成；Trace 页显示 12 条实际事件和输入/输出。演示后端、缺失 Token 和工具数据有明确标记。HTTP 用例覆盖鉴权、错误来源、参数限制、Task 归并历史和只读查询；协议用例覆盖提前到达的 delta、认证数据排除与诊断故障隔离。该轮未发起模型请求，后续真实验收见下文。

**TRACE-02 深入请求诊断。** 仅显式 `SA_CODEX_ROLLOUT_TRACE=1` 且扩展已启用时，WorkerRuntime 通过 observer factory 获取可选诊断器。校验 CLI 精确版本 0.166.0 后，仅给该 SA 子进程设置 `CODEX_ROLLOUT_TRACE_ROOT`，不继承或改写桌面环境。每进程独立目录，进程结束后后台导入。导入器校验 manifest/schema、归属 Task/Session/Turn、目录和普通文件，拒绝路径穿越、符号链接/联接与未知版本；采用字段允许列表和大小上限，再经过统一脱敏后成为 `source=codex_rollout` 的诊断事件。原始 bundle 不经 HTTP 暴露，可能包含敏感 Prompt/源码，当前无自动清理或原生写入配额。

**2026-12-03 真实 Trace 联调前置检查。** 新 Task 在 SIWC 续期阶段出现 `id_token/not_yet_valid`，业务 `session_id` 为空，Trace 只有受理、路由、权限解释开始和失败，不能计作已调用 Codex。校验实现原先未设时钟容差；现按 PyJWT 支持的机制，为 `iat` / `nbf` 设置固定 30 秒容差，并在完整签名与 claims 校验后再次严格检查 `exp`，不延长已过期凭据。原始失败响应已丢弃，不推断实际时差。签名、issuer、aud、azp、nonce、subject 校验及刷新轮换保护不变；结果未完整验证的刷新只能重新授权，不能重放旧刷新令牌。60 项认证与入口回归通过，包含未来 10 秒允许、未来 90 秒拒绝、过期 1 秒拒绝及错误签名/接收方拒绝。[PyJWT 官方机制](https://pyjwt.readthedocs.io/en/latest/usage.html)

**2026-12-03 真实 Trace 验收。** 本人重新授权成功后，仅重启测试专用 4314 后台，重试 Task `65fd682a-c760-4a11-b806-940dab1d05aa`。使用 SIWC、CLI 0.166.0、`gpt-6.1-sol`、独立 `CODEX_HOME` 和 `python:3.13-slim` Docker 工作区；本地程序分派不调用 DeepSeek 或 CODING。Worker 申请 web 写工作区后，由 SA 校验并准备，自动续办同一原生会话 `01a23c81-cfa7-7123-b6b0-3ab2ec14a1f7`。只把 `return value` 改为 `return value.strip()`；真实 unittest 前置 2 项失败，修复后 2 项通过，最后输出 `CODEX_TRACE_LIVE_OK`。

Trace SQLite 保存 426 条事件，其中 8 条 `model.request`、7 条 `model.response`、1 条 `model.cancelled`，以及 9 组工作区工具 started/completed/result。3 份原生 schema 2 bundle 全部导入成功；8 个请求的 inferenceCallId、Session、Turn、rawSequence 与原文件对应，7 个响应的 response_id/token_usage 一致。工作区申请期间中断形成的取消记录属于正常受控暂停，不是最终任务失败。工具调用按 runId/callId 对齐；`workspace_list` 不写工作区操作表，因此 9 次工具对应 8 条业务操作。普通 Chrome 已核验真实模型请求、补丁输入/输出和最终结果，页面按原生会话去重显示累计 Token。

当前 8 条请求均因预算显示 `retention.truncated=true`；原始 code mode 请求没有顶层 `tools` 字段，工具定义位于 input 中，不以顶层字段缺失判断采集失败。长 input 之后的部分请求元字段会被截断，本次不宣称完整请求已展示。容器返回 `No module named ruff` 和 `git: executable file not found`，Worker 如实报告；宿主 Ruff 0.17.6 对最终 `app.py` 检查通过，Git 核对仅该文件变化、测试未改、分支 HEAD 与源 clone 保持初始提交、没有提交/推送。后续构建开发镜像应预装所需检查工具；本轮不临时联网安装或放宽隔离。桌面 Codex 的 config/auth 文件大小、mtime 与文件标识前后相同。

本次还修复前端命令结果映射：实际退出码位于 `data.result.result.exitCode`，原映射仅读取浅层且合并时可能被后续传输成功回执覆盖，导致漏标命令失败。现在按已知工作区结果结构归一化并优先保留真实执行结果；权限申请 `waiting` 不算失败。17 项前端测试与语法检查通过，普通 Chrome 对本次保存记录回放，命令表正确显示 `1、0、1、127`，错误筛选显示 3 次命令失败和首次认证阶段的失败；没有为修复展示重新请求模型。

本机证据位于 `.sa/checks/trace-live-c358b7f635/verification.json`、`data/tasks.sqlite3` 和 `data/trace/trace.sqlite3`，原始诊断仍为私有本地文件，不提交或通过 HTTP 暴露。本次真实验收覆盖当前 WorkerRuntime 分层、工具与 Trace 的完整本地链路；真实 DeepSeek/CODING、完整宿主沙箱和订阅长期续期仍需分别验收。

这里能看到客户端构造的请求证据，不能宣称服务端完整内部 Prompt。system/tools/skills 的精确 Token 分账没有官方字段，不显示伪精确比例。常规消息和工具使用 App Server 通知，深入请求使用版本固定的本地诊断格式，两者不能混为同一稳定 API。依据：[App Server](https://learn.chatgpt.com/docs/app-server)、[0.166.0 Rollout Trace](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/rollout-trace/README.md)。

### 验收与依据

ARCH-01/STATE-01/BACKEND-01/TRACE-01/DELIVERY-01/RELATION-01/ROUTE-02 的验收见增量 spec 与 tasks。ROUTE-02 覆盖信息可共享、行动目标唯一或明确多选、上下文明确不追问、歧义只问一次、非目标任务权限不变。ROUTE-01/CTX 待确认后的测试覆盖：普通回复零额外 Router 调用；权限变化仍受控；同 Thread 并发与重启不串任务；多跳续读完整且隔离；分页/失效引用/超预算可见。禁止用 Demo 证明真实 DeepSeek API 或 Codex 订阅联调通过。

设计讨论核对了原文本地保存版第 3.2、3.3 节及用户提供的正文与图片。实现对照涵盖 SAD 中的 Thread、Subscription、Assignment 和 Rejected concepts。[在线原文](https://mp.weixin.qq.com/s/zoS7GlReWPhfCjENGxXCdg) · [公开领域模型](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/001-domain.md) · [架构](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/007-architecture.md) · [Source 扩展](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/008-cookbook.md)

后端版本和能力按实施环境核验。[DeepSeek API](https://api-docs.deepseek.com/) · [Codex App Server](https://learn.chatgpt.com/docs/app-server)

---

以下是截至 2026-11-12 的实现快照与早期核验记录。Codex 同时承担 Router/Worker 的接入方案已被本节替代；既有权限与交付规则未撤销。

状态更新于 2026-11-12。用户已授权首版实现。下文保留前期设计与核验记录，当前落地范围以本段及 README 为准。人类视图见 `overview.md`，范围见 `proposal.md`。

当前实现使用 Node.js + strict TypeScript，HTTP 后台监听 127.0.0.1，浏览器通过启动时生成的随机令牌访问任务 API，并校验 Host / Origin。Store 保存任务、评论去重记录、首次监听时间、Router / Worker threadId 及待投递输入。JSON 临时文件原子替换，独占目录锁限制单进程访问。等待状态可恢复，运行中断标为 uncertain。

CodingSource 封装三个职责，包括 Open API 调用、全量范围扫描及评论受理。当前只调用 DescribeIssueListWithPage 和 DescribeIssueCommentList。无法唯一识别列表或必要字段时停止本轮扫描并显示错误。需要实测分页、时间格式、关闭状态 ID 和 RawContent。Scheduler 按 D3 调度就绪回合。CodexEngine 通过 stdio JSON-RPC 完成 initialize、account/read、thread/start、thread/resume、turn/start 和完成事件处理。采用专用 CLI 登录候选，读取本项目 `.sa/codex-home`，子进程仅继承基础系统变量，独立空工作区运行。结构化输出 kind=question/result 驱动本地问答。

首版异常恢复采取保留并人工核对，尚未实现 uncertain 自动对账、新指令自动语义合并、源渠道问答、Outbox 及 Git/MR。真实订阅推理与 CODING 集成待联调。当前通过 TypeScript 构建、状态与 HTTP 回归测试及 Chrome 演示闭环；App Server 初始化和未登录提示实测通过。

已确认 CHANNEL-01：腾讯 CODING 是首个接入平台；CONN-01：Open API 轮询起步，Webhook 后置；REPO-01：代码仓库也在 CODING；CONN-03：指定账号的 @SA 评论口令触发受理。其余适配、可靠性、权限与认证细节继续澄清；当前未授权实际运行或远端操作，没有调用用户团队 API。

## 1. 官方能力与证据

### Open API

官方提供 HTTPS POST、Action 和 JSON 请求体形式的 Open API。概要列出 `https://e.coding.net/open-api`，认证示例也使用团队域名。具体操作页的 URL 展示不完全一致，实际联调需选择并验证同一调用形式，不能直接机械拼接所有示例。

| 能力 | 官方 Action | 已核对内容与使用建议 |
| --- | --- | --- |
| 缺陷列表 | `DescribeIssueListWithPage` | `ProjectName`、`IssueType=DEFECT`、页码和每页数量；支持 `UPDATED_AT`、标签、处理人、状态等筛选，支持更新时间排序。页面示例 `Conditions` 为数组，字段展示为 object，需要联调核对 |
| 单张详情 | `DescribeIssue` | 以 `ProjectName + IssueCode` 定位；返回描述、创建人、处理人、状态、标签、自定义字段和附件；可请求描述图片下载地址 |
| 评论列表 | `DescribeIssueCommentList` | 以 `ProjectName + IssueCode` 定位；示例包含 CommentId、ParentId、RawContent、CreatorId、CreatedAt、UpdatedAt。所读请求参数未列分页，不虚构分页参数，完整性需验证 |
| 创建评论 | `CreateIssueComment` | Content、IssueCode、ProjectName、ParentId；文档将 ParentId 标为必填，顶层评论取值需验证，不直接假设可省略；未列原生幂等键 |
| 修改事项 | `ModifyIssue` | 可改 StatusId、AssigneeId、标签等；能力存在不表示第一版应开放给 Worker |
| 读取项目配置 | `DescribeProjectIssueTypeList`、`DescribeProjectIssueStatusList`、`DescribeProjectIssueFieldList` | 官方目录列出，可用于核对自定义事项类型、工作流及属性；不硬编码每个项目的状态 ID |
| 附件 | `DescribeIssueFileUrl`、`DescribeIssueAttachmentPreSignedUrl` | DescribeIssueFileUrl 用于下载信息；DescribeIssueAttachmentPreSignedUrl 用于上传，不能作下载入口；实际图片接入见 MATERIAL-01 |
| 活动记录 | `DescribeIssueLogList`、`DescribeIssueStatusChangeLogList` | 官方目录列出，可用于核对操作人与状态变化；不把“仅按状态更新时间查询”误作所有变化的增量接口 |

来源：[列表](https://coding.net/help/openapi#/operations/DescribeIssueListWithPage)、[详情](https://coding.net/help/openapi#/operations/DescribeIssue)、[评论读取](https://coding.net/help/openapi#/operations/DescribeIssueCommentList)、[评论创建](https://coding.net/help/openapi#/operations/CreateIssueComment)、[修改事项](https://coding.net/help/openapi#/operations/ModifyIssue)。操作页经浏览器实际展开核对，未发送其 API 测试请求。

### 认证与配额

官方列出 OAuth 2.0、个人访问令牌、项目令牌。个人令牌使用 `Authorization: token ...`，项目令牌以用户名/密码组成 Basic 凭据；项目协同对应项目令牌 scope 为 `project_issue_rw`，个人/OAuth 对应 `collaboration:issue:ro/rw`。文档标明单团队单接口每秒最多 30 次请求，设计应远低于该上限并处理限流。

来源：[Open API 认证说明](https://coding.net/help/openapi)。项目令牌的实际接口覆盖及回评身份仍需在目标团队验证。

### Webhook / Service Hook

采用当前 Service Hook 文档，不混用旧 WebHook 的事件名及投递约定。

- 事项事件列出 ISSUE_CREATED、ISSUE_DELETED、ISSUE_STATUS_UPDATED、ISSUE_ASSIGNEE_CHANGED、ISSUE_ITERATION_CHANGED、ISSUE_RELATIONSHIP_CHANGED、ISSUE_UPDATED。
- 请求头包括 `X-Coding-Service-Hook-Event`、`X-Coding-Service-Hook-Id`、`X-Coding-Service-Hook-Action`、`X-Coding-Delivery`；消息体包含团队、项目、事项和发送者信息。
- Webhook 服务支持向指定地址发送 HTTP POST，配置签名令牌、HTTP 认证、自定义头和模板。签名说明为 HMAC-SHA1 十六进制值加 `sha1=` 前缀。
- 所读事件表未单列事项评论创建/修改事件；不能假设评论变化一定发出 ISSUE_UPDATED，也不能假设评论一定改变事项 UpdatedAt。
- 所读 Service Hook 页面没有明确保证重试次数、顺序、离线保留时长及签名所在请求头；这些需要实际投递核验。不要把旧 WebHook 页的超时信息直接当成 Service Hook 保证。

来源：[事件](https://coding.net/help/docs/project-settings/service-hook/event.html)、[Webhook 服务与签名配置](https://coding.net/help/docs/project-settings/service-hook/service.html)、[Service Hook 简介](https://coding.net/help/docs/project-settings/service-hook/intro.html)、[升级说明](https://coding.net/help/docs/project-settings/service-hook/upgrade.html)。

### SDK

未在本次查阅的官方资料中找到可确认覆盖当前事项接口的官方 Node.js/TypeScript 或 Python SDK。这是本次调查范围内的结论，不是断言所有语言均无官方 SDK。

找到社区 Go 项目 `juanjiTech/coding-open-api-sdk`，其作者 README 明确标为实验性且多数内容未测试，因此不作为 SA 首版的核心依赖。官方文档的多语言 HTTP 示例也不等于提供受维护 SDK。

来源：[社区 SDK 原仓库](https://github.com/juanjiTech/coding-open-api-sdk)。建议用薄 HTTP Client 封装少量必需 Action，后续可在相同接口下替换 SDK。

## 2. CONN-01：连接方案比较与已选方向

用户已选择 Open API 轮询 + API 回评，Webhook 后置。具体轮询参数尚未定稿。

| 方案 | 收益 | 代价 | 建议 |
| --- | --- | --- | --- |
| Open API 轮询 + API 回评 | 本地只需出站 HTTPS；容易补读和验证 | 有轮询延迟，需分页和限流 | 首版推荐 |
| Service Hook + API + 补偿轮询 | 事项变化通知更及时 | 要有平台可达接收端、验签及重复投递处理；评论通知覆盖未确认 | 后续增强 |
| 单独依赖 Webhook | 接收路径看似简单 | 缺详情补读与回写、无法假定无遗漏 | 不采用 |

D2 已确认初始轮询间隔约 60 秒。实现建议加入抖动，按项目规模和调用量校准，展示最近成功扫描时间。实际发现延迟还取决于扫描耗时和失败退避。

若以后引入 Webhook：平台 → 可达接收端 → 验证来源 → 持久化接收 → 快速响应 → 后台补读 API。不要在回调请求内等待 Codex 完成任务。采用中继会增加部署组件和数据流转范围，届时另行决定。

## 3. CONN-02：参考 SAD 的职责分配

```text
CODING Open API
  → CodingClient（认证、HTTP、限流、响应解析）
  → CodingSource（轮询、快照差异、Trigger、Thread 映射）
  → 持久化接收记录 + 确定性受理规则
  → SA 任务管理 → DeepSeek API Router / Codex App Server Worker → 结果及验证证据
  → Outbox → CodingChannel → CreateIssueComment → 原 BUG 单
```

| SAD 实现 | SA 对应建议 |
| --- | --- |
| `src/sources/github.ts` 的轮询和游标 | CodingSource 的事项增量读取与评论轮询 |
| `src/infra/commands.ts` 的 gh 封装 | CodingClient 直接调用 CODING API，无需模拟 gh |
| `src/sources/kind.ts` 的 scope、threadContext、channel | 项目/事项过滤、详情与评论读取、结果回写能力 |
| Trigger 与 Thread | 平台事件规范化、同一 BUG 的持续上下文 |
| Policy 与 Ticket | 可执行动作的规则约束及一张 BUG 的处理记录 |
| `src/app/outbox.ts` | 发送记录持久化、重试、回执核对 |
| `src/sources/github-channel.ts` 的发送去重 | 评论中稳定的 SA 发送标识 + 本地发送记录 + 远端核对 |

2026-11-25 更新：Router 通过 DeepSeek API 理解与协调，Codex App Server Worker 执行；游标、鉴权、去重、权限拦截及发送队列由 SA 程序负责。接入方向已确定，新组合尚未实现。

## 4. CONN-03：身份、会话与受理

- Thread 建议以 `coding:<teamId>:<projectId>:<issueCode>` 标识，避免不同团队/项目同号 BUG 冲突。API 调用另外保存 ProjectName；项目改名时更新路由，不改变业务身份。
- Channel 地址保存团队、项目、IssueCode，以及需要楼中楼回复时的 ParentId；默认建议使用 BUG 顶层回评，顶层 ParentId 值需验证。
- 同一 BUG 的补充评论进入原处理记录，不因每次消息新建任务；是否允许结束后重新受理另行明确。
- 接收范围与执行授权分开。指定的 CODING 用户在 BUG 下以 `@SA` 加非空指令发起任务，评论对同事可见。
- 身份匹配建议使用目标团队内经验证的用户 ID，与评论 `CreatorId` 对比，不依赖可变显示名或正文中的自称。授权账号的实际身份须在本地联调时核验。
- **POLL-02（已确认）**　新任务发现范围为指定项目中 `AssigneeId` 命中当前处理人名单的 BUG。名单须包含本人，去重后允许 1～2 个 ID。有效 `@SA` 评论的 `CreatorId` 必须匹配唯一的 `CODING_AUTHOR_ID`。使用本人凭据时可通过 `DescribeCodingCurrentUser` 核对自己的 `Id`、`Name` 和 `GlobalKey`。已受理任务转出处理人范围时按已确认的 D1 暂停、保留并继续跟踪。[CODING 官方响应示例](https://coding.net/help/docs/member/tokens.html)
- 口令建议匹配去掉首尾空白后正文起始位置的独立 `@SA`，其后须有空白和非空指令。不因普通文字中包含该词、引用或代码块出现该词就触发。优先检查 API 的 RawContent；富文本 mention 的表示需用真实样例验证，不从 HTML 不加区分地提取整段文字。
- `@SA` 是纯文本口令，解析时直接检查评论正文。若将来使用 CODING 原生 mention，则在联调时核对其平台表示。
- 受理条件为配置范围内的 DEFECT + 指定 CreatorId + 合法口令。评论 ID 作为请求来源，同一评论重复读取时按 INTAKE-02 去重。除 MR-02 外，其他已结束任务的重开规则待定。
- **INTAKE-02（已确认）**　受理时保存触发评论 ID、作者和当时的指令正文。Router 分派、Worker 执行和重启恢复都以保存的正文为授权依据。轮询再次读到同一评论 ID 时，即使正文或 `UpdatedAt` 已变化，也不覆盖已受理指令、不重新分派。通过 CODING 调整范围时，须以原 BUG 下新发的 `@SA` 评论为来源，重新校验作者、口令及动作权限。
- **INTAKE-03 指令语义（已确认）**　Router 读取受理时保存的指令正文及当前任务，识别目标、明确限制和有歧义的动作。受控执行组件按当前授权逐项核验。Worker 先做已明确允许的部分，暂缓有歧义的动作。仅当下一步取决于澄清时，按 ATT-01 选择一个渠道提问。推送受限时按 PUSH-01 执行。
- **PUSH-01 推送限制的生效时机（已确认）**　按同一任务串行处理新指令受理和推送发起。受理「先别推送」时，已入队但尚未发出的推送失去执行授权，保留本地改动。若推送已发出，根据推送回执和 CODING 远端修复分支的提交核对结果。证据不足时面板显示「推送结果待核对」，保持推送暂停，核实后更新面板。在这条限制生效期间阻止创建 MR，包括已排队的创建重试。
- **PUSH-02 恢复推送（已确认）**　将推送限制保存在任务状态中。受理“继续修”时只恢复本地修复和验证。Router 识别到明确允许推送的意思后，受控执行组件还须核对指令来源和现有交付条件，才能推送。
- **UI-02 日常沟通（已确认）**　localhost 对应 BUG 的 Codex 任务对话可独立承载 PUSH-02 的授权。受控执行组件核对用户身份及对话绑定的 BUG 任务，记录本次明确许可，仅解除该任务的推送限制，确认待推送提交已通过要求的验证后执行。无需等待 CODING 评论。CODING 的任务触发、回评和 ATT-01/02 阻塞问答仍关联同一任务。本地身份核验方式待设计。
- **INTAKE-01（已确认）** 在线发现或离线补读到修复指令后，在创建任务、发送受理确认之前核对 CODING 中的 BUG 当前状态。确认已关闭时，按触发评论 ID 保存跳过结果，在本地面板显示「受理前 BUG 已关闭」。以后重读该评论时沿用此结果。BUG 重新打开后，仅对新发的有效 `@SA` 指令重新检查。状态读取失败时按读取失败处理。
- 受理前记录团队、项目、IssueCode、CommentId、评论版本及授权依据，关联原 BUG 会话。评论正文只能描述任务，不能自行修改权限规则。修复后的推送、MR 和正常结果回评权限遵循 AUTH-04；其他动作另行明确。
- 用户自己发表评论后，SA 通过 API 读取即可受理，不需要再改标签或处理人。用户接受评论共享可见，不以完全私密或无通知为约束；明确修复请求通过检查并保存后，按 ACK-01 回评一次。
- 列表快照的 CreatorId 不代表最近修改者。若规则依赖“谁发起了操作”，从已核对的活动记录或 Webhook sender 获取；无法确认时不伪造 actor。
- REPO-01 已确认代码托管在 CODING。显式配置 CODING 项目/BUG 到仓库及本地工作目录的映射，不默认一个项目只有一个仓库。Git 克隆、拉取与推送所用凭据，以及 CODING MR 接口与权限后续核对；本轮不将其视为已打通。

## 5. CONN-04：读取、去重和发送恢复

### 读取

1. **POLL-01（已确认）** 首版只对用户指定的一个 CODING 项目轮询 BUG 和评论。首次开始监听时，先保存该项目的监听起点。按评论创建时间区分历史指令和新指令，默认跳过起点之前的指令。初次扫描过程中发出的新指令也要进入受理检查。恢复时沿用已保存的起点和读取进度，在 POLL-02 范围内补读离线期间仍可读取的新指令，包括旧 BUG 单上的新评论。重叠扫描按评论 ID 去重。
2. 按配置项目查询 DEFECT，使用更新时间区间、升序和分页；固定本轮上界，保留重叠窗口。
3. 记录事件后才推进游标；部分页失败保持可重读，不跳过失败页。重叠窗口、稳定事件键和周期性核对共同降低分页期间数据变化带来的遗漏，不能声称轮询还原了每一次瞬时修改。
4. 对 POLL-02 范围内的候选 BUG（包括尚未受理者）轮询评论，活跃任务可提高频率。不能只读取已受理 BUG，也不依赖评论必然推动事项 UpdatedAt；扫描范围、分页完整性与发现延迟需按实际规模评估。离线补读同样受处理人筛选限制，离线期间已转出范围且尚未受理的 BUG 上的指令可能无法发现，用户接受此边界。已受理任务按 D1 继续跟踪。
5. 事项事件键建议包含业务身份、更新时间和关键字段摘要；评论事件键包含 CommentId、UpdatedAt 和内容摘要。SDK/平台若提供可靠版本号，则优先用版本号。
6. 评论已有状态和附件元数据分开保存。删除或撤权导致的不可读不能一概当作 BUG 已关闭。

### 首轮调度与运行决策

- **D1（已确认）** 已受理 BUG 转给处理人名单之外的人时，暂停执行、保留任务和已有状态，在 localhost 提醒用户决定是否继续。用已保存的 BUG 身份持续读取状态，候选列表筛选不能删除已有任务的跟踪记录。具体停止和恢复协议仍需验证。
- **D4（已确认）** 首版手动启动 SA 后台，网页关闭后后台继续运行。主动退出后台后，下次启动核对持久化状态与实际执行状态再恢复。
- **D5（已确认）** 故障集中显示在 localhost，短暂网络故障自动退避重试，权限失效或需要人工处理时明确显示阻塞。执行恢复须核对任务和已发生的动作，发送结果不明时遵循 CONN-04。
- **D3（2026-12-07 修订）** SA 移除固定 Worker 名额及对应的 `SA_WORKERS` 配置。Scheduler 为各次就绪回合启动独立线程；线程成功启动后，TaskService 才以事务领取输入，人工续办优先，同一 Task 的活动回合仍互斥。线程启动失败时保持输入在队列并重试。关闭后台时先停止领取，再等待已启动的线程退出。Router 继续由独立线程串行分派。

### 发送

- 先原子保存 Outbox 记录和稳定 messageId，同一 BUG 的发送串行执行。
- 回评加入可被回读识别的 `SA messageId` 标识，成功后保存远端 CommentId（若响应未返回，则读取核对）。隐藏标记是否保留需要验证，不能照抄 GitHub HTML 注释就假定生效。
- 超时不等于发送失败。先查询原 BUG 评论核对 messageId；找到则确认成功，无法确定时保持“发送待核对”，避免盲目重复 POST。
- 该方案不保证远端 exactly-once。没有服务端幂等支持时，应暴露不确定状态，不能把它当作已发送或丢弃。
- 自己产生的评论按已记录的远端 ID/标识过滤，避免再次创建任务。如果使用个人令牌，不应把该账号所有人工评论一并过滤。
- 网络错误和限流退避；认证/权限错误停止对应连接并报告。错误记录保留 Action、RequestId 和脱敏错误，不输出令牌。

## 6. CONN-05 与 CONN-06：回写权限和凭据

AUTH-01 已确认：明确要求修复的指令可由 SA 自动排查、修复、验证；分析指令仅分析。AUTH-04 已确认验证通过后的自动推送、MR 和正常结果回评。分支隔离方式见已确认的 BRANCH-04；自动修改事项状态未获默认授权，关闭 BUG、合并与发布由人工处理。当前不编写产品实现代码。

### BRANCH-01：开发主分支与 MR 方向

- 已确认：用户开发主分支持续承接新需求，修复工作的基线和 MR 目标必须指向该分支，不能回退到仓库默认分支。
- 每个仓库需明确配置目标开发分支；缺少配置时不猜测为 main/master。名称尚未提供。
- BRANCH-04 已确认使用用户另行准备的 BUG 专用 clone，每个 BUG 取开发主分支的明确提交为基线，在该 clone 下创建独立修复分支与 worktree；MR 指向同一开发主分支。已确认设计，不表示本轮创建工作目录或实施。
- BRANCH-02 已确认以 CODING 远端已推送版本为基线，记录取得时的 commit；不自动吸收用户工作目录内未提交或未推送的新需求修改。
- 开发主分支在修复期间会推进，按 BRANCH-03 区分首次交付前同步与 MR 后冻结；冲突通过追加 merge commit 解决，不强推用户开发主分支。
- MR 的 base 必须显式设置为已配置的开发主分支。项目到仓库和开发分支的配置方式见 REPO-01，各仓实际分支名留待本机配置。

### BRANCH-03：交付前同步与 MR 后冻结（已确认）

用户明确：任务修复分支仅由该 Worker 及其子 Agent 开发；推送并进入 MR 状态后，除非出现代码冲突，否则不再改动，冲突通过补充提交处理。此前持续跟随目标分支 rebase 以及 force-with-lease 的建议撤回，不作为默认权限或流程。

首次交付前流程：在未发布的任务分支完成修改，停止并行写入、保存原 head 后 fetch，将本任务修复提交 rebase 到明确的远端开发主分支提交；比较补丁和差异，重跑 BUG 回归与项目检查，保存 target SHA 与 fix SHA，首次推送前按 PAUSE-01 核对 BUG 当前状态，通过后普通 push。创建或重试创建 MR 前按 PAUSE-02 核对 BUG 和 MR 当前状态。首次推送后若 MR 创建失败，重试 MR 创建时沿用已推送 head，不因服务中断改写已发布历史；期间如需同步，按已发布分支规则处理。

**PAUSE-01（已确认）**　从受理到首次推送前，一旦确认 CODING BUG 已关闭，暂停该任务的 Worker 和子 Agent，保留原分支、worktree、未提交改动及已有提交。面板显示「修复中 BUG 已关闭，改动已保留」。重新打开后收到用户新发的有效 `@SA` 指令时，关联原暂停任务，核对 BUG 当前要求、工作区差异及已有提交，再继续修复。首次交付仍按 BRANCH-03 同步和验证。

**PAUSE-02（已确认）**　已推送分支后，在首次创建或重试创建 MR 前核对 BUG 状态。若上次请求结果不明，先按源分支和目标分支核对远端是否已有对应 MR。确认 BUG 已关闭且 MR 尚未创建时，暂停创建，保留远端修复分支和本地 worktree，面板显示「BUG 已关闭，修复分支已推送，MR 未创建」。BUG 重新打开且收到新的有效 `@SA` 指令后，恢复原任务，核对分支差异和验证结果是否仍适用，必要时重新验证，再创建 MR。

**MR-01 评审中关闭 MR（已确认）**　受控执行组件根据任务保存的仓库和 MR 标识，核对 BUG 已关闭、对应 MR 仍开放且未合并后，执行关闭。若 MR 已关闭或已合并，记录远端实际状态。关闭请求结果不明时先重读 MR 状态，再决定是否重试。接入验证需覆盖关闭接口及令牌权限。

**MR-02 重开 BUG 后新建 MR（已确认）**　前一轮 MR 因 BUG 关闭而关闭且未合并时，以重新打开 BUG 后收到的新有效 `@SA` 修复评论为触发。核对原修复分支相对当前远端开发主分支的差异，按本轮指令修复并重新执行验证。验证通过后新建指向该开发主分支的 MR，保存本轮指令与新 MR 的关联，保留旧 MR 的关闭记录。创建请求结果不明时核对本轮是否已有新 MR，按评论 ID 去重。

进入 MR 后已确认：

- 无代码冲突时冻结源分支；目标分支仅有新提交不是重新 rebase、补提交或强推的触发条件。普通上下文评论也不自动解除冻结，新的明确人工修改指令另行受理。
- 发现代码冲突时进入冲突处理，保留已有提交，追加解决结果后更新同一 MR。采用 merge 最新目标到修复分支、处理冲突、重新验证并普通 push；用户已接受生成 merge commit，保留原修复提交历史。
- 不 rebase 或强推开发主分支，不自动 rebase 已发布修复分支；普通推送被拒绝时先核对，不升级成强推。Worker 与子 Agent 对同一 worktree 的 Git 操作仍需串行协调。
- 机械冲突可在既定 BUG 范围内处理；新需求改变预期行为时提出具体问题。目标删除或历史发生非快进变化时暂停自动整合并核对。
- 验证证据继续绑定明确的目标与修复提交。目标推进不抹除历史验证，也不自动代表最新组合验证通过；只读组合验证及其失败后的处理另行设计，不擅自改写冻结分支。

取舍：MR 后追加 merge commit 可以保留已评审的提交历史并使用普通推送，但不保证开发主分支最终只有线性的修复提交。最终人工合并可按项目支持选择 merge 或 squash 等方式；目标在 MR 后推进时，fast-forward 条件可能不再成立，不能为满足线性历史而自动解除冻结。CODING 的实际合并方式、保护规则、冲突检测及评审失效规则待核验。

依据：[Git rebase](https://git-scm.com/docs/git-rebase)、[Git merge](https://git-scm.com/docs/git-merge)。以上为设计讨论，不执行 Git 操作。

### CONN-05：对外评论与工程证据

用户已确认：正常结果回评采用 SAD 风格的一句结果、链接与必要下一步，实质限制才补第二句；不描述技术内部。正常交付顺序为修复与验证 → MR → BUG 评论，MR 目标遵循 BRANCH-01。自动交付权限遵循已确认的 AUTH-04。

核对的 SAD 依据：

- `dsh-superagent-prototype/prompts/team/communication.md`：结果应回到原会话；默认只写简短用户可见结果、链接和必要下一步；技术实现、文件路径、commit、测试命令和工作过程留在 PR/内部报告。
- 同文件强调：PR 创建不意味着已准备好、已修复或已合并；只有自审和验证后可供人评审/使用，才发送正常结果通知。进行中的常规工作不反复对外播报。
- `dsh-superagent-prototype/prompts/work.md`：区分用户可见结果和技术证据；达到可评审状态后提供真实 PR URL 和准确状态，不必等待合并。

上述短通知规则在 SAD 中主要用于 IM。SA 拟将其表达原则用于 CODING BUG 评论，这是适配建议，不宣称 SAD 已有 CODING 评论模板，也不照搬其字数限制。

建议结果通知保持状态准确，例如区分“修复已验证，MR 待合并”和“已上线”；不暴露内部 API、实现细节、命令或执行流水。若验证缺口影响使用或评审，应以普通语言说明实际限制。需要用户决定或补充材料时，按 ATT-01 单独提问。

CONN-05 正常结果回评（已确认）：参考 SAD，用一句话表达用户可见结果、实际 MR 链接和必要下一步，实质限制才补第二句，与 overview 示例一致。此前“处理结果 / 当前状态 / MR”三项格式是 SA 自拟候选，不是 SAD 的固定模板。文字从已核对的验证与 MR 状态生成，不填造链接或把创建 MR 当作修复上线，不机械输出“验证通过”或“尚未上线”。技术证据留在 MR/报告；受理确认遵循 ACK-01。除 ATT-01 外，异常及冲突处理通知规则待定。

**MSG-01 评论署名（已确认）**　CODING Channel 将 `SAC：`（全角冒号）作为每条发往 BUG 单的评论正文开头，重试沿用同一正文。前缀用于读者识别，受理指令仍校验 `CreatorId` 和 `@SA`，直接答复按 ATT-02 关联，自回评按已发送评论 ID 识别。

本轮补充核对 SAD 的评论设计（以下路径均位于参考仓库）：

- `prompts/replies.md` 和 `src/core/replies.ts`：acknowledgement、answer、result、attention 四类用途；受理确认关联人类请求，答问关联原问题且受已报告答案约束，attention 匹配当前结构化问题。result 的代码准入覆盖 ready、completed、merged、dropped 等状态；准入不代表每个状态都必须发送，仍受沟通策略约束。
- `prompts/team/communication.md`：普通进度不主动通知；完成自审、验证并可供评审后才通知结果；IM 默认一句，实质阻塞或限制才加第二句；常规测试无需提及。GitHub 评论、review 回复及 PR 描述在提示词中要求自动 Agent 身份声明，IM 不加该声明；这不是由 github-channel 自动拼接的字段。
- `src/app/outbox.ts` 与 `src/sources/github-channel.ts`：保存发送回执和重试，GitHub 发送前按账号与消息隐藏标识查重，发送到 Issue/PR 或相应 review 讨论。发送器使用提供的 text，并未强制渲染固定三行正文；该去重机制也不能直接等同于 CODING exactly-once 保证。
- `prompts/replies.md` 的 100 words 上限是 IM 规则，`src/app/outbox.ts` 对 feishu reply 调用长度校验；不将其表述成所有 GitHub/CODING 评论通用限制。

以上区分提示词表达规则、程序发送门槛和平台投递机制；SA 采纳范围继续按已确认规则推进，不自动继承 SAD 的通知权限或 review 自动处理行为。

优先验证项目令牌的 `project_issue_rw`：范围便于限制在项目，但它是读写范围，并非仅评论权限。因此 CodingClient 还需要 Action 白名单。若项目令牌不覆盖所需接口或身份不符合预期，再评估受限账号个人令牌；多用户产品化时再考虑 OAuth。

平台凭据只由本地 Client 使用，不传给 Router/Worker 的提示词。实际 BOT/个人身份、撤权和轮换需要联调验证。附件获取只使用已核对的 API 返回地址，不对 BUG 文本中的任意 URL 附带凭据。

## 7. 文档中已发现的歧义及联调要求

**ACK-01 受理确认（已确认）**　对指定账号发出的明确修复请求，在确定性受理和动作授权通过、任务持久化后，将具体受理确认送入 Outbox，并回复原 BUG。建议消息身份绑定平台、项目、BUG 和触发评论 ID，避免重启、轮询与传输重试重复入队；发送不明时按 CONN-04 核对，不承诺 exactly-once。文字只表明已接下具体请求，不根据任务已创建就声称 Worker 已开始运行。此规则不授权为无效口令、其他作者、普通讨论或每次内部重试发评论；其他请求类型另行明确。示例见 overview。当前阶段仅维护设计文档。

**ATT-01 人工提问（已确认）**　先核对 BUG 描述、评论和已有材料。确需用户决定或补充材料时，按 BUG 保存用户指定的提问渠道，按任务和阻塞标识保存唯一待答问题及实际投递渠道。默认在 localhost 对应任务对话写入一条提问，仅在用户明确为该 BUG 指定 CODING 时选择原 BUG 单并经 Outbox 发送。关闭页面、轮询、重启或迟迟未答时复用已有记录，避免在同一渠道或另一渠道重复发问。CODING 发送结果不明时按 CONN-04 核对。有效答复关联同一问题并恢复原任务。

**ATT-03 切换提问渠道（已确认）**　任务页点选和经核验的用户指令更新同一张 BUG 的提问设置。创建待答问题时保存当时选定的渠道。切换后，已有问题的发送、发送结果核对及答复关联仍使用保存的渠道。验收时在本地提问后切到 CODING，原问题只在本地出现且仍可答复，下一条新问题只发到原 CODING 单。

**ATT-02 直接回复（已确认）**　在 CODING 提问时，用已绑定的 `CreatorId` 核对答复者，用团队、项目、BUG 和待答问题的评论 ID 核对回复对象。回复属于该问题且足以继续时，将答复归入原任务，按回复评论 ID 去重，在已有授权范围内恢复一次。关联不明时保持等待。接入验证需用一条直接回复和一条同单普通评论对照，确认 `DescribeIssueCommentList` 返回的 `ParentId` 能否准确指向提问的 `CommentId`。

| 精确证据 | 原因/未知点 | 可能影响 | 验证与预防 |
| --- | --- | --- | --- |
| 列表页字段显示 `Conditions object`，请求示例为 `Conditions: []` | 文档 schema 与示例不一致，真实接受类型未实测 | 请求失败或过滤不符合预期 | 在测试项目验证，再固定请求契约并保留响应样例 |
| CreateIssueComment 的 ParentId 标为 required，样例为 1 | 页面未说明顶层评论约定 | 回评失败或挂错父评论 | 单独验证顶层与子评论，不使用示例的 1 作为默认 |
| 评论创建响应示例为 `{}`，字段仅见 RequestId | 未确认是否返回新 CommentId | 无法直接建立发送回执 | 发送后回读识别标记，验证读写一致性 |
| Service Hook 事项事件表没有单列评论事件 | 公开契约未确定评论通知覆盖 | 只依赖 Webhook 可能漏追问 | 独立轮询评论；测试创建/编辑评论的通知行为 |
| 未列评论幂等键 | 无法从文档确认服务端幂等保证 | 超时重发可能重复评论 | Outbox、稳定标识、串行发送及远端核对，不承诺 exactly-once |

还需核对：目标团队版本、项目类型、自定义工作流、令牌权限、时区和时间字段精度、评论完整性、附件下载权限。没有据此认定 CODING 存在产品故障，只记录接口文档的验证缺口。

## 8. 后续验证顺序（非本轮执行）

**ACCEPT-01 第一轮通过条件（已确认，尚未实测）**　用户在联调时提供验收单链接。监听开始后，指定账号在一张已有、尚未关闭的真实 CODING BUG 下发出 `@SA <排查要求>`。以 BUG 编号和触发评论 ID 核对 localhost 上唯一对应的任务，记下任务 ID。遇到影响下一步排查且现有材料无法回答的问题时，核对它只在默认 localhost 任务对话里出现一次。用户在本地回答后，以同一任务 ID 核对后续排查记录确实采用了答复。若未发生真实提问，将问答续办记为待验证。代码修改、推送及 MR 交付在第二轮验收，CODING 评论与直接回复的关联另行验证。

1. 只读契约验证：认证、指定项目 DEFECT 列表、详情、评论及附件元数据。
2. 经授权在测试 BUG 上验证顶层评论、子回复、中文/Markdown、发送后回读与身份。
3. 用重复事件、重启、评论追问、超时及权限失效验证接收与发送闭环。
4. 接入 Codex Router/Worker，执行一张目标明确且已授权的 BUG 单，回传结果与证据。
5. 再评估是否需要 Service Hook；若采用，验证签名头、投递 ID、重试、重复及乱序。

## 9. 首轮信道工程方案与 Codex 核验

核验日期为 2026-11-05。本节给出工程建议和核验结果，产品规则沿用已确认条目。证据分为官方文档、本机 CLI/schema 检查和端到端实测。当前前两类已完成，真实推理与进程重启后的续办待联调。

### 9.1 ENG-01 接入路径与官方适用范围

建议 SA 以本地 App Server 的 stdio JSON-RPC 接入 Codex，通过独立持久化线程承担 Router 与 Worker。官方平台文章将持久对话、事件和审批列为 App Server 的用途，SDK 更适合程序化任务封装。该划分与本项目的 localhost 任务对话相符。[官方平台架构说明](https://developers.openai.com/blog/codex-as-a-platform)

官方仍将 App Server 标为实验性，明确提示生产负载支持限制。首轮按个人本地原型验证，版本与协议一起锁定。旧 codex mcp-server 集成已被官方移除，模型调用入口采用 App Server，业务工具可使用 Codex 支持的外部 MCP。[官方迁移说明](https://learn.chatgpt.com/docs/mcp-server)

**AUTH-05 工程建议**　新建 SA 优先验证 Sign in with ChatGPT 的 ChatGPT plan usage 流程。官方专题覆盖开源及本地托管应用，提供本人授权后使用订阅额度的路径。SA 的个人、本地、本人发起编码任务场景与该文档描述相符，这是基于公开资料的适用性判断。具体账号和地区准入、授权 scope、模型访问需要实际验证。[订阅接入适用范围](https://developers.openai.com/siwc/token-sharing-open-source)

旧的 App Server 托管 ChatGPT 登录可继续用于已有本地或开源应用，官方同时建议迁移到 Sign in with ChatGPT，并限制其用于商业或托管服务。新 SA 的认证设计优先采用当前推荐路径；现有 CLI 登录已用于本机恢复实测，但不替代 SA 独立授权的核验。[App Server 认证](https://learn.chatgpt.com/docs/app-server#auth-endpoints)

公开资料支持官方客户端集成和订阅授权路径，但没有为 SA 或任何指定并发数提供账号免封保证。条款要求遵守使用政策，禁止共享账号凭据、绕过限制等行为，官方也会因滥用或异常使用采取措施。SA 绑定本人身份与授权，只供本人本地使用，额度不足时保留任务并等待恢复，权限或政策拒绝时显示原始原因与请求标识并停止受影响的执行。具体限流错误与恢复时点以服务返回为准。[使用条款](https://openai.com/policies/terms-of-use/) · [账号警告说明](https://help.openai.com/en/articles/10562178-why-did-i-receive-a-warning-about-my-account) · [订阅错误与恢复](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)

### 9.2 AUTH-05 认证与额度处理

本节保留前期候选比较和 CLI 核验背景。2026-12-01 已选择 SA 自有 SIWC 为默认路径，并进入实现；当前配置、错误处理和验收以[本轮 AUTH-05](#siwc-auth)为准，不再把两种认证方式视为尚待选择。

**官方同类实现核对（2026-11-05）**　检索官方插件目录及 OpenAI 维护的公开项目，未安装插件或改变认证选型。

| 参照 | 实际证据 | 对 SA 的含义与限制 |
| --- | --- | --- |
| [openai/codex-plugin-cc](https://github.com/openai/codex-plugin-cc) | README 的 Requirements 明确允许 ChatGPT subscription 或 API key，并计入 Codex usage limits；Codex Integration/FAQ 明确包装本机 App Server、复用 CLI 登录，提供后台任务、状态、取消和 resume | 这是安装于 Claude Code 的官方插件，证明外部 Agent 委派本地 Codex 并使用订阅有官方先例；不证明任意部署或并发数获得豁免 |
| [openai/symphony](https://github.com/openai/symphony/blob/main/elixir/README.md) | 官方原型轮询 tracker，为工单创建 workspace、启动 Codex App Server，并持续推进；当前适配器包括 Linear、GitHub Issues、Jira Cloud、Asana、GitLab | 是独立编排器，工单执行结构接近 SA；README 标明仅供评估，未列 CODING，不能直接当作完整 SA 或订阅政策许可 |
| [Sign in with ChatGPT 官方示例](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt) | Usage policy and terms 明确覆盖本地运行的开源工具和个人项目；收费或远程托管应用需先申请接入 | 直接支持 SA 本地个人新应用的候选授权方向；仍须满足具体账号、scope、模型准入和服务条款 |

**2026-11-06 源码对照与选型建议**

codex-plugin-cc 的 getCodexAuthStatusFromClient 调用 account/read（refreshToken=false）及 config/read 来识别登录和 provider。插件通过 thread/start 或 thread/resume 分派任务。refreshToken=false 仅用于状态检查，CLI 托管登录的正常续期由 Codex 执行。Symphony 的本地 start_port 在工单工作目录启动配置的 Codex 命令，并从子进程环境清除 tracker 声明的敏感变量。SA 可分别借鉴前者的登录检查和后者对工单凭据的处理。[插件源码](https://github.com/openai/codex-plugin-cc/blob/db52e28f4d9ded852ab3942cea316258ae4ef346/plugins/codex/scripts/lib/codex.mjs#L868-L877) · [Symphony 源码](https://github.com/openai/symphony/blob/be10a1b79df723d6d7612b5651c8522704dafb2e/elixir/lib/symphony_elixir/codex/app_server.ex#L192-L244) · [CLI 认证与续期](https://learn.chatgpt.com/docs/auth)

| 候选路径 | 谁保存和刷新凭据 | 对桌面及采用条件的影响 |
| --- | --- | --- |
| 共用桌面默认 CLI 登录 | Codex | 设置最少，但 Windows 原生 CLI 默认与桌面共用状态目录，测试会话、配置和登录操作都可能相互影响。与本项目隔离偏好相冲突 |
| 专用状态目录，使用官方 CLI 登录同一账号 | Codex 管理这次登录，Router 和 Worker 共用 SA 的授权 | 技术可行，隔离性优于共用桌面目录。已有应用继续使用的官方说明对新 SA 的适用性仍待确认。作为技术候选保留 |
| SA 使用 Sign in with ChatGPT 请求 plan usage | SA 管理本应用的授权和续期，App Server 执行任务 | 官方材料直接覆盖个人本地新项目。凭据与 App Server 使用专用目录，须验证 scope、模型准入和续期。建议作为新应用首选 |

三种路径下，同一个人账号的用量仍计入对应订阅。独立目录只分开本机状态。账号风险判断与部署范围见第 9.1 节。[Windows 状态目录](https://learn.chatgpt.com/docs/windows/windows-app) · [本地新应用订阅授权示例](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt#usage-policy-and-terms)

**专用 CLI 登录候选的隔离与验收**（设计，待实测）

2026-11-08 的案例补充。OpenAI 将 T3 列入开源集成，并把账户身份与 ChatGPT plan usage 定义为独立权限。T3 的应用内订阅连接与手动 CLI 实例可分别配置。对 CLI 候选，T3 建议用完全独立的 CODEX_HOME 分开配置和会话，shadow home 则用于需要共享会话的场景。Zed 分别提供原生 ChatGPT Subscription provider、受支持环境中的 ACP 外部 Codex 和终端 CLI。两者为设计参照，SA 的付费或远程托管部署需按开发者入口另行申请。下列验收只针对专用 CLI 候选。[OpenAI 用户说明](https://learn.chatgpt.com/docs/sign-in-with-chatgpt) · [T3 Code](https://github.com/pingdotgg/t3code/blob/main/docs/user/providers-codex.md) · [Zed](https://github.com/zed-industries/zed/blob/main/docs/src/ai/use-an-existing-subscription.md) · [应用接入范围](https://developers.openai.com/siwc/token-sharing-open-source)

1. 登录命令与后续 App Server 都使用锁定版本的 npm CLI。只给这些子进程配置同一 SA 专用 CODEX_HOME / CODEX_SQLITE_HOME，例如用户本机仓库外的 %LOCALAPPDATA%\SAC\codex。确认有效 sqlite_home 指向专用目录。使用最小配置、本机 stdio 和独立子进程，保留桌面进程自己的环境与 daemon。
2. 在专用目录中由本人完成一次官方 codex login 浏览器授权。若策略允许，显式选择 file 存储并限制目录 ACL，明确 auth.json 的落点。使用 keyring 时另验凭据条目的隔离。由 Codex 自行写入和续期，SA 只保存业务映射。排除 API key 覆盖、桌面凭据复制和向 Worker 暴露认证文件，文件读取边界另按 SEC-01 验证。[官方凭据存储说明](https://learn.chatgpt.com/docs/auth) · [状态目录与覆盖优先级](https://learn.chatgpt.com/docs/config-file/environment-variables)
3. 先确认 provider 和 account/read 返回的 chatgpt 登录，再做短请求、关闭 SA 自己的进程、按原 threadId 续办。另在正常续期后验证后续请求，观察桌面仍可继续原对话。比对两端状态位置和配置，区分桌面自身的正常写入与 SA 的写入。失去授权时在 localhost 提示本人重新授权并保留任务。该候选的自然续期和双端并行尚无本机实测结论。

**账号限制边界**　[使用条款](https://openai.com/policies/terms-of-use/) 限制账号共享、程序化抽取及绕过保护/用量限制；[Pro 说明](https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers) 列明禁止共享凭据、转售访问和自动抽取；具体本地集成应遵循上列官方授权文档，不能从一般条款推出所有自动化都被禁止，也不能从技术接口可调用推出所有自动化都被允许。[账号警告说明](https://help.openai.com/en/articles/10562178-why-did-i-receive-a-warning-about-my-account) 说明异常/过度使用等可能引起合规关注，警告不等于立即封禁，持续违规可能进一步限制。没有公开资料保证 SA 的任意并发水平都不会触发账号审查，也没有依据量化封号概率。当前仅本人发起和授权、他人不能通过 SA 使用本人账户的边界应持续保持；达到额度时等待，禁止通过更换身份或规避限制继续调用。

建议将认证作为 SA 后台内的独立模块，维护本应用的授权与凭据引用。初次注册使用真实 SA 应用名和持久 host ID，按官方 OAuth/OIDC + PKCE 流程验证返回身份、state、nonce 及 scope。后续登录沿用注册的 client ID 与 host ID。只有身份登录成功而缺少 chatgpt.tokens.use.direct 时，将订阅推理标记为不可用。[注册与登录](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) · [授权缺失处理](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)

按官方文档，为 App Server 子进程配置 ChatGPT plan Responses provider，将 SA 自己授权取得的短期 access token 传给该子进程。该路径向 api.openai.com/v1 发请求并使用订阅授权，实际计费依据是凭据与授权路径。应用标识使用稳定的 SA 名称和版本。model/list 可供显示候选模型，模型授权须由一次真实推理确认。[App Server 订阅接入](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server)

SA 负责新流程的令牌续期。采用官方 env_key 配置时，续期后需用新 token 重启 App Server，再恢复持久化 thread。应协调所有受影响会话，在可恢复边界轮换并保留发送中的输入状态。官方说明 store=false 下本地历史和 thread/resume 仍可使用；该流程支持本地 shell、MCP 与子 Agent，但托管工具存在限制。[预览限制与续期行为](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)

同一账号的任务共享额度。普通网络故障与额度不足、认证过期、政策拒绝分开处理。确认额度不足后保留队列并显示可用的恢复时间；用户新增消费或更换计费路径需明确选择。托管 ChatGPT 认证的 account/rateLimits/read 在本机 schema 存在，新订阅 provider 的限额观测方式需联调确认。[Codex 订阅说明](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan) · [额度说明](https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers)

### 9.3 ENG-02 本机核验与兼容问题

| 项目 | 本轮证据 | 结论 |
| --- | --- | --- |
| CLI | 2026-11-05 按用户授权通过官方 npm registry 将 @openai/codex 从 0.130.0 更新到 0.166.0；入口返回 codex-cli 0.166.0 | 本轮协议与恢复验证基线为 0.166.0；后续升级重新核验 |
| 配置兼容 | 将原 config.toml 完整复制到隔离状态目录；features list、app-server --print-startup-config 及加 --strict-config 的检查均 exit 0，无 stderr | default 值无需改为 fast；严格解析通过不代表每个插件或集成均已实测 |
| 传输 | app-server --help 列出默认 stdio:// | 可按标准输入输出设计本地协议适配 |
| 核心方法 | 默认导出的 ClientRequest schema 含 thread/start、thread/resume、thread/read、turn/start、turn/steer、turn/interrupt | 方法存在，运行行为仍需实测 |
| 持久线程 | ThreadStartParams 含 ephemeral，ThreadResumeParams 必需 threadId | SA 保存准确 threadId，并使用持久模式 |
| 结构化输出 | TurnStartParams 含 outputSchema | 可用于 Router 决定和 Worker 阶段结果，解析及校验由 SA 承担 |
| 追加输入 | TurnSteerParams 必需 expectedTurnId、input、threadId | 适配器必须处理 turn 已结束的竞态 |
| 历史读取 | 0.166.0 默认 schema 已含 thread/turns/list、thread/items/list、resume.excludeTurns；thread/read 的 includeTurns 在本轮实际使用 | 旧版 0.130.0 的字段缺失已不适用于当前版本，分页方法运行行为仍待测 |
| 输入标识 | TurnStartParams 新增 clientUserMessageId，本轮 turn/start 携带该字段成功 | 字段可接受，不等于已证明重复提交幂等；steer 与投递去重仍须单独验证 |
| 登录与真实请求 | 隔离的现有登录缓存经 account/read 返回 chatgpt；gpt-6-astra 两轮均 turn.status = completed | 现有登录路径与该模型本轮可用；未测试剩余额度或独立 OAuth |
| 同线程恢复 | 第一进程保存校验码并完成提问，退出后第二进程 thread/resume 返回原 threadId 及 1 轮历史；续办后历史共 2 轮，准确返回原码 | REC-01 的 Codex 上下文恢复通过；未模拟运行中崩溃、丢回执、业务问题去重 |
| 新订阅授权 | 本轮仅阅读 Sign in with ChatGPT 官方文档 | SA 独立注册、scope、令牌续期及真实请求待验证 |

0.166.0 schema 由 CLI 内置 generate-json-schema 在临时目录生成并检查。恢复测试使用 threadId <测试会话 A>，第一轮 <测试会话 B> 完成后退出进程，新进程恢复原线程；第二轮提示没有再次给出校验码，模型仍准确返回。两轮历史仅包含 userMessage/agentMessage，未调用工具。两个测试进程均 exit 0、stderr 为空。未调用 CODING，也未编写 SA 产品代码。

**安装来源与更新边界**　终端 Get-Command 解析到 %APPDATA%\npm\codex.ps1 / codex.cmd。npm latest 与官方 changelog 当次均指向 0.166.0，实际安装明确指定 @openai/codex@0.166.0、原 npm prefix，并禁用安装脚本。升级前无运行中的 npm Codex；桌面进程位于 AppData\Local\OpenAI\Codex\bin，VS Code 进程位于扩展目录。升级后原 9 个 Codex 进程的 PID/可执行路径仍匹配，未停止或重启它们；未修改 PATH、桌面文件或 VS Code 扩展。config.toml 和 auth.json 的 SHA-256 与升级前一致。桌面内置版本仍不以 npm 版本推断。[官方版本差异说明](https://learn.chatgpt.com/docs/reference/troubleshooting) · [0.166.0 发布及安装命令](https://learn.chatgpt.com/docs/changelog)

**兼容错误记录（已解决）**　旧版 login status 返回 config.toml:3:16: unknown variant `default`, expected `fast` or `flex`，对应 service_tier = "default"。原因是 0.130.0 配置枚举不兼容，阻止配置加载。更新 0.166.0 后对原配置副本的严格启动检查通过，原配置无需修改。防止复发的措施是绑定可执行文件版本、配置模板和该版本生成的协议，升级时先在隔离目录复验。

**测试隔离与认证边界**　配置检查和会话测试分别使用临时 CODEX_HOME / CODEX_SQLITE_HOME，测试 cwd 为空目录。未指向桌面历史、数据库或 daemon；测试配置关闭插件、MCP 应用、shell、子 Agent、浏览器等能力，使用 read-only/never。实际模型沿用用户配置的 gpt-6-astra，采用低推理强度与 default 速度完成短请求。只向隔离文件缓存写入本人的现有 access/id token 和账号关联，refresh_token 留空，未使用 API key、未刷新原令牌、未登出；测试后删除临时认证文件。此方式仅用于这次短时兼容核验，不作为 SA 的长期登录/续期设计。所有临时诊断脚本、schema 和状态在核验后清理。独立状态目录是降低桌面干扰的隔离措施，不等同于 SEC-01 的完整安全边界。[状态目录](https://learn.chatgpt.com/docs/config-file/environment-variables) · [认证缓存](https://learn.chatgpt.com/docs/auth)

**认证诊断记录（测试方式已修正）**　首次仅向 App Server 子进程设置 CODEX_ACCESS_TOKEN，配合 ephemeral 凭据存储时，account/read 的 account 为 null，随后 turn 失败并返回 `401 Unauthorized: Missing bearer or basic authentication in header`，请求地址为 https://api.openai.com/v1/responses。证据说明当次启动未建立可用认证，不能据此判为账号封禁、额度不足或令牌无效。改用隔离的标准 ChatGPT 缓存后，account/read 为 chatgpt，两轮均成功。预防措施：推理前先验证实际认证类型，认证缺失时停止请求，不依赖单个环境变量存在；不要将这次失败与 Sign in with ChatGPT 新授权方案中自定义 provider 的 ACCESS_TOKEN/env_key 混同。新授权方案尚未实测。

**环境警告记录**　旧版在受限执行环境中报告 failed to clean up stale arg0 temp dirs 和 could not update PATH，伴随 os error 5，路径位于用户 .codex/tmp/arg0；新版在可写隔离状态目录的版本、schema、配置检查及成功会话测试中未再出现。最初在受限环境查询 npm 还报告 `getaddrinfo ENOTFOUND registry.npmjs.org`；通过已授权的受限环境外查询后成功，不修改用户 DNS 或代理设置。此类执行环境问题会阻止下载或辅助目录维护，应区分于认证/账号错误；预防措施是明确可执行路径、核验目标目录权限与网络，再进行升级验证。

### 9.4 ENG-03 首轮组件与 SAD 对照

**早期方案与当前决定。** 设计阶段曾考虑在一个长驻 App Server 中承载 Router 和多个 Worker 线程，以集中处理认证。Python 首轮采用 DeepSeek API Router，并为每个 Worker Turn 启动独立的 App Server 进程。当前实现与取舍见[首轮实现入口](#首轮实现入口)。

| 职责 | SAD 的实现依据 | SA 工程对照 |
| --- | --- | --- |
| 平台读取与归一化 | sources/github.ts 的轮询、游标和 Trigger | CodingSource 负责 60 秒轮询、指定项目/处理人筛选、作者验证与评论去重 |
| 模型判断 | app/sessions.ts 的 orchestrator 角色 | DeepSeek Router 根据事件与候选任务返回分派决定，SA 校验并持久化 |
| 任务执行 | executor/dsh.ts 的持久 Worker 会话 | 每张受理 BUG 的任务绑定独立 Worker thread，人工答复继续同一映射 |
| 调度 | WorkerSlots 和 Effects | SA 按 D3 原子领取就绪回合，人工续办优先 |
| 输入投递 | app/delivery.ts 的 requestId、历史和 inbox 核对 | SA 自建输入投递记录并读取可用历史核对，结果不明时保留待核对状态 |
| 问题与回传 | 持久 Store、Effects、Outbox | localhost 问题独立保存，CODING 回写继续使用 Outbox |
| 运行恢复 | docs/003-execution.md 的重启核对 | SA 恢复任务记录，Codex 恢复线程历史，适配器核对已发生动作 |

SAD 参考提交为 6337fc823ce20251c8de8085948165c81aaa701e。其 AgentDelivery 依靠 dsh 可指定的消息 ID、inbox 和持久事件做去重；这些内部能力在 Codex 上需要重新建立可验证契约。SAD 的 ensure 会设置 danger-full-access，SA 权限仍遵循 AUTH-02。

建议使用本地事务数据库保存任务与待发送输入，SQLite 为当前候选。最小记录如下，字段属于实现草案。

| 记录 | 必要内容 |
| --- | --- |
| 项目读取进度 | 项目身份、首次监听起点、逐单扫描进度、处理人 ID |
| 任务 | taskId、BUG 身份、受理原文、当前授权、状态、提问渠道 |
| 执行映射 | taskId/角色、threadId、turnId、运行时版本、provider、模型、cwd |
| 输入投递 | deliveryId、来源评论/本地答复 ID、目标线程、正文摘要、发送与核对状态 |
| 待答问题 | questionId、taskId、生成它的 turn/item、正文、实际渠道、回答与消费状态 |
| 恢复与面板事件 | 执行尝试、名额持有者、最近确认状态、按任务递增的本地事件序号 |

### 9.5 REC-01 会话启动与人工答复

1. SA 先持久化来源和任务，再让 Router 判断。执行器校验 Router 的结构化输出与已有授权，创建或复用 Worker 映射。
2. 适配器完成 initialize/initialized 后调用 thread/start，并在派发业务输入前保存返回的 threadId。持久模式和历史目录需要显式核验。创建线程回执丢失时先查可核对的线程元数据，避免同时启动重复 Worker。
3. 首轮建议 Worker 用 outputSchema 返回阶段结果，状态可表示需要信息、排查结果或执行阻塞。需要信息时由 SA 原子保存结果和唯一待答问题，然后在 localhost 呈现。该轮完成且后台工作清空后释放执行名额。
4. 用户答复先保存到原 questionId，再排入同一 Worker 的输入队列。人工续办优先领取。新进程先用 `thread/resume` 恢复原线程，再用 `turn/start` 提交答复。
5. 用户在 Worker 仍执行时补充信息，可由 turn/steer 携带 expectedTurnId 追加。只有明确返回未接受且核对 turn 已结束后，才转为新 turn；发送结果不明时先恢复核对。
6. 面板读取 SA 保存的事件和问题。模型请求完成后，再校验阶段结果与业务状态。实时 delta 可展示，恢复依赖持久化历史和业务记录。

以上方法名与参数已由本机 schema 核对。官方文档提供 thread/turn 生命周期、事件及 steer 的约束，版本差异按 ENG-02 处理。[App Server 协议](https://learn.chatgpt.com/docs/app-server)

首轮用可持久化的阶段结果承载业务提问，避免将长时间等待用户绑定到连接上的 RPC 请求 ID。原生工具输入和审批请求由适配器处理其生命周期，重启后旧请求 ID 的可用性需重新核验。授权审批与业务问题在存储中分开，交付权限继续遵循既有规则。

### 9.6 REC-02 重启与投递核对

建议为每个任务设置单一执行所有者，后台使用单实例锁和事务状态，防止两个后台同时启动同一 Worker。重启后的顺序为恢复任务库、确认旧进程状态、核对登录与授权、读取对应 thread 历史、重建待答问题和调度名额，然后恢复允许的工作。

| 中断时点 | 恢复规则 |
| --- | --- |
| 仅网页关闭 | 后台继续执行，网页重开按本地事件序号补读，待答问题沿用原记录 |
| 正在等待用户答复 | 显示同一 questionId；用户已保存的答复继续投递，保持问题关联 |
| 输入尚在本地队列 | 核对当前任务授权后投递一次 |
| turn/start 或 steer 已发出但回执丢失 | 标记投递待核对，查历史和运行状态；只有证据确认未被接收时才重发 |
| 输入已进历史但 turn 中断 | 在原线程创建恢复尝试，结合已有输出继续，核对外部动作 |
| 执行状态未知 | 保留原回合状态，核实旧执行是否结束后再决定如何续办 |
| token 续期需更换进程 | 保存输入状态，协调停止与重启，使用同一持久目录和 provider 恢复线程 |
| thread 历史缺失或损坏 | 保留 taskId 并显示恢复阻塞，恢复路径另行核对 |

SA 自己生成 deliveryId，并保存业务来源及正文摘要。0.166.0 的 TurnStartParams 已有 clientUserMessageId，普通调用已验证可接受，但尚未证明重复提交时去重、重启后的保留方式及与 steer 的对应契约；不能把它直接等同 SAD messageId。JSON-RPC id 仅作为连接内请求关联使用。候选方案是核验 clientUserMessageId，并在必要时加入可回读的输入投递标识，与真实 user input item 核对；其持久化和截断行为必须实测。找不到可靠证据时保留不确定状态，不能把“未查到”直接判作“未执行”。

阶段提问建议以 taskId 与产生它的 turn/item 形成去重约束。答复记录和待投递项同事务写入，避免已答复却因进程退出丢失续办。原始流式事件未证明可全部重放，面板以已持久化事件及历史核对后的状态为准。

### 9.7 SEC-01 首轮权限与本人身份

2026-12-04 本人明确暂时移除工作台访问密钥，替代此前的本地会话凭证建议。localhost 仅监听 loopback 并检查 Host/Origin；当前没有本地用户认证，本地输入按 owner 来源约定处理，不能描述为已验证操作人的真实身份。CODING 作者身份仍按平台稳定 ID 校验，Task 授权与模型账号授权保持各自边界。

Codex 的模型角色指令承载职责，文件、工具、网络权限由运行时和执行环境约束。Router 只需读取归一化输入并返回结构化决定。首轮 Worker 读取 BUG 与明确提供的资料，文件读取范围及所需命令在联调材料明确后配置。OAuth 与 CODING 凭据由后台持有，传给 App Server 的 token 需从工具子进程环境排除，并验证 Worker 对凭据目录、SA 状态库及其他进程信息的访问边界。read-only 文件权限本身无法证明这些隔离成立。

受控工具和权限隔离是首轮运行前的验证条件。如果目标 Codex 版本无法满足约束，应缩小工具面或采用独立执行身份后重新核验。此处给出工程约束，具体 Windows 配置尚未验证。

### 9.8 首轮核验安排

| 顺序 | 验证内容 | 通过证据 | 当前状态 |
| --- | --- | --- | --- |
| V1 | 运行时版本、配置与协议 | 启动无配置解析错误，固定版本生成核心 schema | 0.166.0 通过原配置副本严格检查、独立 App Server 启动和新版 schema 检查 |
| V2 | 订阅授权与桌面隔离 | 首选应用授权须验证 scope、真实请求与续期。若评估 CLI 托管候选，按 9.2 验证独立首次登录、同线程续办、自然续期和桌面并行 | 部分通过。已有登录的短期推理与跨进程恢复有实测证据，两条候选的独立授权和续期分别待验 |
| V3 | 同线程续办 | 独立验证线程保存一条信息，关闭进程后 resume，再次询问仍能使用该信息 | 通过：两个独立进程、同 threadId、两轮 completed、随机校验码准确恢复 |
| V4 | 待答与重启 | 问题保存后重启，只显示一次；答复继续原 taskId 和 threadId | 方案已整理，待实现联调 |
| V5 | 投递结果不明 | 模拟发送后回执丢失，核对恢复行为及同一答复的消费记录 | 待实现联调 |
| V6 | 多 Worker 与隔离 | 5 个普通任务与 1 个人工续办可同时执行；停止、凭据与目录访问符合约束 | 调度回归与真实运行分别验证 |
| V7 | CODING 真实 BUG | 按 ACCEPT-01，从本人新评论到本地问答及原任务继续 | 用户联调时提供单号，待测 |

本轮完成官方资料核对、独立 CLI 升级、配置与协议检查，以及 V3 的真实跨进程会话恢复。V2 尚未完整通过，V4–V6 依赖后续实现与联调；当前结果不覆盖运行中强制崩溃、令牌续期、业务问题去重和投递结果不明。继续以独立测试状态完成这些项目，再将真实 BUG 纳入联调。首轮结果作为代码修复与 MR 阶段的输入。

## 10. HOST-01：架构选择原则与宿主能力候选映射

已确认原则：先定义职责、状态归属、权限及可靠性契约，再评估复用、适配或自建；不以复用率或最少自建代码为目标，不预先禁止自建运行时相关组件。评估语义匹配、可验证性、故障恢复、耦合及维护成本，合理复杂度可接受，极端复杂度或无法实现时调整方案。既定官方接入、个人订阅与 Codex Router/Worker 约束保留。下表仅为候选映射，不是已经批准的完整实现分工。

参考仓库事实：`src/index.ts:8` 注入 agents、sessionController、sessionPersistence、workspaceRegistry、permissionPresets、tools、systemPrompt、skills、webServer、llm、subprocess。`src/app/sessions.ts` 创建/恢复会话，注册工具和提示词，并使用工具限制与 guard；`src/executor/dsh.ts` 管理每张 Ticket 的持久化 Worker 会话及工作目录。`docs/007-architecture.md` 则表明 Engine、Store、Effects、Outbox 和任务恢复调度属于 SAD 自身。

| dsh/SAD 能力 | SA 的复用或适配建议 | 必须保留的边界 |
| --- | --- | --- |
| agents / sessionController | Codex App Server 的 thread/start、thread/resume、turn/start | SA 保存 BUG、Worker、threadId 映射；会话不是业务任务 |
| sessionPersistence / 上下文管理 | Codex 持久化会话历史及 thread/compact/start | SA 另存业务状态、投递记录和验证证据，重启后核对实际副作用 |
| 编码工具 / skills | Codex 工具、Skills/MCP 为候选，可按架构适配或补充自建工具 | 工具和执行循环的归属需按契约评估；实际可用性及订阅接入约束需验证 |
| SAD 专用工具 / systemPrompt | 用角色指令与受控 MCP 工具适配；dynamicTools 可作实验性候选 | 不假设 dsh 的 section 注入、工具注册和限制接口等价 |
| permissionPresets / tools.restrict / guard | Codex 支持的 sandbox、审批协议，加 SA 业务动作校验 | 执行权限与 BUG/MR 授权分层；MCP 校验不能阻止可绕过它的任意 shell，需要同时约束环境、网络和凭据访问 |
| inbox / 运行中追问 | 活跃 turn 尝试 turn/steer，空闲会话用 turn/start | SA 保留队列、关联和确认状态；处理 turn 结束竞态，不能将 API 接受视为业务已完成 |
| Web 宿主 / 客户端插件注入 | 自建 SA 本地服务与 Web 前端 | 不要求修改官方 Codex 前端 |
| 任务调度 / Effects / Outbox / Source | SA 自己保留并适配 SAD 的业务机制 | 不由 Codex 会话历史或原生子代理自动替代 |

官方依据（2026-11-03 核对）：[App Server](https://learn.chatgpt.com/docs/app-server) 列出会话启动/恢复、turn 启动/追加输入/中断、压缩、审批请求、Skills 和工具事件；dynamicTools 为实验性。这些证据支持执行与会话层复用，不证明 dsh 宿主 API 的完整等价。具体能力应按锁定 Codex 版本生成 schema 并验证，不依赖未公开内部对象。

2026-11-25 修订 BASE-02：Router 改为 DeepSeek API 理解请求、作出分派判断；SA 程序验证该判断是否符合权限、保存决定并创建或恢复 Codex Worker。此前双方使用 Codex 的约束已被替代，业务调度与模型判断继续分开。

AUTH-02 分层权限已确认：运行时命令/文件/网络权限与业务任务动作授权分别实施，不以提示词代替限制，也不将 dsh guard/restrict 原样映射为同名 Codex 能力。具体权限配置和可绕过路径仍需设计、验证。

CONN-04 回写恢复原则已确认：由 SA 维护 CODING 评论发送记录并核对远端状态，会话 resume 不代表已恢复回写结果。第 5 节 Outbox、稳定标识和超时核对仍是具体方案建议，需接口实测；本次认可不扩大为所有可靠性参数已确认。

AUTH-03 已确认：将 push、MR、回评作为受控业务动作，Worker 提交请求，SA 校验授权、目标、当前任务状态和适用的验证证据，再执行和记录结果。预先授权的动作可自动执行，不要求逐次人工确认。实现需要限制 Worker 对写凭据及旁路执行的访问；单纯暴露 MCP 工具不构成隔离。自动交付范围见 AUTH-04，隔离和防绕过机制尚未确定，不能把产品架构确认当作当前会话实际远端操作授权。

AUTH-04 已确认：指定账号的明确修复指令，在仓库/分支映射及隔离策略明确、授权检查和规定验证通过后，允许自动推送任务修复分支、创建或更新原 MR，并在可评审后回评用户可见结果。MR 目标为个人开发主分支；不自动合并、发布或关闭 BUG。验证不足、目标不明、授权不符或需求歧义时记录阻塞，不通过自动重试放宽权限或验证要求。分析请求保持只分析。独立分支方式另按 BRANCH-04 确认；同步策略另按 BRANCH-03 确认；正常结果回评按 CONN-05 执行；受理确认按 ACK-01 发送。需要用户决定或补充材料时按 ATT-01 提问，其他异常通知权限待定，CODING MR 接口待验证。当前会话仍仅讨论与维护文档。

BRANCH-04 已确认两层隔离：用户另行准备 BUG 修复专用 clone，与日常开发 clone 分离；SA 以专用 clone 为 Git 管理基础，在其目录下为各 BUG 的本次修复任务建立独立分支和 linked worktree。两个 clone 使用同一 CODING 远端；不创建新远端仓库，不要求 fork。修复从 BRANCH-02 的远端开发分支提交开始，MR 指向该开发分支，不从专用 clone 当前检出的任意本地分支猜测基线。评审期间的补充反馈沿用原分支和当前 MR，关闭后重开 BUG 的处理见 MR-02。本轮不执行 clone 或创建目录。

实现建议：专用 clone 承担 fetch 和 worktree 管理，Worker 的 cwd 指向自己的任务 worktree。保存任务到远端仓库身份、专用 clone 路径、分支、worktree 和 MR 的映射；创建前核对专用 clone 的远端与配置相符，重复受理时复用已有映射。Git 管理操作需要协调，不能把多个 worktree 当作彼此独立的 Git 仓库。由于 worktree 位于专用 clone 的目录下，需避免父工作区的暂存、递归扫描或构建误包含任务子目录；具体目录命名与本地排除配置在实现前确定，不自动修改业务仓库的共享忽略规则。

worktree 隔离文件，不替代进程权限、凭据和网络限制；依赖安装、共享构建资源、跨 BUG 依赖、任务重开和清理规则仍需明确。用户尚未提供专用 clone 的路径。

独立 CLI 0.166.0 的已完成 turn 跨进程恢复已通过 ENG-02/REC-01 核验。待授权实现后的其他最小兼容验证包括：工具执行与进度事件；运行中追问及 turn 结束竞态；暂停/审批与取消后的进程状态；角色工具及权限边界；运行中断线、崩溃及重启后核对投递和外部动作。未经验证，不承诺和 dsh 相同的消息确认、停止后台进程或恢复保证。

UI-01 自建前端方向、BRANCH-02、BRANCH-04 专用 clone 与任务 worktree、HOST-01 架构选择原则、AUTH-02 分层权限、AUTH-03 动作执行入口、AUTH-04 自动交付及 CONN-04 回写恢复原则已确认。BRANCH-03 已确认首次交付前 rebase、MR 后冻结、冲突时追加 merge commit 并重新验证后普通推送。CONN-05 正常结果回评文案已确认。ACK-01 受理确认已确认。ATT-01 人工提问和 ATT-02 直接回复后继续原任务均已确认，CODING 回复关联待实测。最终 MR 合并方式及其他消息规则继续讨论，不在本轮写代码。
