# 动态 Worker · 技术实现

## 配置与类型目录

**P2–P4 实现范围** 包括不可变委派、配置校验、ACP 会话和 MCP 工具。[Application](../../../../sa/app.py) 装配 [WorkerTypeCatalog](../../../../sa/workers/catalog.py)。内置 `codex` 继续使用现有配置和授权。没有新增配置文件时，真实模式只有 Codex。Demo 使用独立目录，不读取真实类型配置。

用项目配置目录中的 `.sa/workers.toml` 登记额外类型。示例分别采用 [Claude Agent SDK 的 ACP 适配器](https://github.com/agentclientprotocol/claude-agent-acp) 和 [OpenCode 原生 ACP 入口](https://opencode.ai/docs/cli/acp/)。路径仅说明格式。未通过本机原生工具隔离验收时，保持 `isolation_verified = false`，应用不启动该程序。通过验收的类型在启动和配置重载时探测握手及恢复能力，真实工作仍需逐次核验。

```toml
[types.claude]
name = "Claude Code"
runtime = "acp"
command = 'C:\Program Files\nodejs\node.exe'
args = ['C:\Tools\node_modules\@agentclientprotocol\claude-agent-acp\dist\index.js']
enabled = true
isolation_verified = false
env = ["ANTHROPIC_API_KEY"]
account_ref = "claude-team-a"
home = 'C:\SA\profiles\claude-team-a'

[types.opencode]
name = "OpenCode"
runtime = "acp"
command = 'C:\Tools\OpenCode\opencode.exe'
args = ["acp"]
enabled = true
isolation_verified = false
```

- `WorkerType` 为只读配置对象。表名末段是稳定的 `id`，`name` 只用于展示。类型可增加，运行时实现限定为应用已接入的协议。保留 `codex` 与 `demo`，拒绝重复、空值和未知协议。首版固定新建默认值 `codex`，不设第二个可改默认值。
- 只从本机可信配置读取程序和参数。使用绝对路径、参数数组和独立环境启动，禁止拼接 Shell 命令。凭据按类型单独获取，禁止将密钥放入参数、快照、页面或 Trace。各类型单独报告就绪情况。
- ID 为 1 到 64 个 ASCII 字母、数字、点、下划线或连字符，首位为字母或数字。`args` 默认空数组，`enabled` 默认 true。首次启动配置无效时报告错误。手动重载失败保留上次有效目录，删除文件后重载恢复为仅 Codex。
- 工作台和新任务受理共用目录的可用性判断。SIWC 模式叠加本机登录、订阅授权、暂停和重启状态。CLI 模式沿用原生认证。实际调用前仍由 Codex 执行授权校验。禁用后阻止新回合及新的宿主工具调用，保留原绑定供核对。
- `env` 仅接受宿主进程中显式声明的凭据变量名，支持 `*_API_KEY`、`*_API_TOKEN`、`*_AUTH_TOKEN`、`*_ACCESS_TOKEN`，拒绝 SA、CODING、Codex、DeepSeek 和 OpenAI 的保留前缀。配置 `env` 时必须设置不含秘密的 `account_ref`。同一账户换密钥不影响指纹，切换账户需同步变更引用。SA 无法识别同一路径下被替换的程序、同名凭据背后的账户或 Agent 内部模型设置变化。
- 不设置 `home` 时，每个 Worker 有独立数据目录。显式指定时，同类型的实例共用该登录目录，仍各自使用独立工作目录、会话和回合进程。不同类型的目录须互不重叠，禁止与 Codex 登录目录重叠。Windows 使用可直接启动的 `.exe`，脚本入口把解释器写入 `command`。
- `isolation_verified` 表示管理员在本机完成了原生工具隔离验收，默认 `false`。仅当该项与 `enabled` 均为真时，启动和重载才执行程序并验证 ACP v1 及恢复能力。握手不创建会话，不发模型请求，不校验实际模型额度。接入前在隔离环境核实 Agent 仅允许所需的 SA MCP 工具。Claude 适配器向模型展示的提交工具名为 `mcp__sa__sa_submit`，OpenCode 为 `sa_sa_submit`。不要对原生工具做全局放行。

## 工作台与 HTTP 契约

[HTTP 入口](../../../../sa/web.py) 保留创建响应格式，浏览器不接收配置指纹和凭据。

| 接口 | 增量 |
| --- | --- |
| `GET /api/state` | 增加 `defaultWorkerTypeId`、`workerTypes`。任务视图增加 `workerTypeId`、`workerTypeName`，按任务区分尚待委派与已有实例。 |
| `POST /api/worker-types/reload` | 真实模式提交 `{}`，从启动时确定的本机路径重载，返回 `defaultWorkerTypeId` 和 `workerTypes`。 |
| `POST /api/tasks` | 保留 `eventId`、`project`、`title`、`instruction` 等原字段，增加可选字符串 `workerTypeId`。 |
| `POST /api/coding/defects/{issue}/approve` | 保留 `draftId`、`instruction`、工作区和交付方式等原字段，逐项传 `workerTypeId`。两种创建入口仍返回 `taskId`。 |

状态响应示例（节选）

```json
{
  "defaultWorkerTypeId": "codex",
  "workerTypes": [
    {"id": "codex", "name": "Codex", "available": true},
    {"id": "claude", "name": "Claude Code", "available": false, "reason": "尚未确认 ACP Agent 的原生工具隔离"}
  ]
}
```

本地创建示例

```json
{
  "eventId": "create-42",
  "project": "example",
  "title": "登录后页面空白",
  "instruction": "排查登录后的页面渲染",
  "workerTypeId": "codex"
}
```

- `public/app.js` 两种本地表单共享选择，类型纳入提交内容签名。新请求缺省字段才取 Codex。空串、null、未知类型、已禁用或不满足条件的类型应明确拒绝。客户端只提交类型 ID，不接受程序、凭据或运行时覆盖。
- [统一受理](../../../../sa/tasks/service.py) 先查重，在事务外读取授权摘要，写入前再次查重并核验类型。同一来源实例与 `eventId` 的本地重试按归一化后的内容比较，缺省与显式 `codex` 等价。不同类型返回冲突，原记录不变。
- 已受理的 CODING 审批沿用原任务 ID。新审批在读取远端详情前预检类型，批量重试不再派发成功项。

## 委派、执行与数据迁移

1. **受理（P1）。** [Trigger](../../../../sa/sources/trigger.py) 可带 `worker_type_id`，省略时为 `None`，兼容旧事件缺字段。首次受理时把解析后的 ID 写入 `tasks.worker_type_id`，与首次输入同事务提交。合入已有任务时不改目标类型，显式选择冲突时先澄清。回复和续办不重新解析默认值。
2. **绑定。** 在任务记录保存 `worker_type_id` 与必要的非敏感配置标识。首次委派与 `worker_id`、`assignment_id` 原子绑定。重载改变实际程序、账户引用、模型或协议时，不用新配置替代旧绑定。内置 Codex 的非空推理强度也参与配置指纹。未设置时沿用旧算法，已绑定任务若检测到指纹变化，需恢复原配置再续办。历史配置只用来核对，启动前仍需复核当前可信目录和授权。
3. **构造。** [Workers.get](../../../../sa/workers/worker.py) 接收已绑定的类型和原身份。命中缓存时一并核验，未命中按协议选择 `CodexWorkerRuntime` 或 [ACPWorkerRuntime](../../../../sa/workers/acp.py)。工厂只构造对象，首次使用时再启动通信。验证步骤继承所属任务的类型和配置指纹，独立建立会话。
4. **迁移。** [Store](../../../../sa/db/store.py) 在启动恢复前将 SQLite 升至 v11。缺少类型列时，真实任务归为 `codex`，演示数据归为 `demo`。已有类型 ID 和 v10 的绑定保持不变。保留 VaC 分支 v9 的验收规格，仅在缺失时添加 `vac_json`。旧库按需补齐 `worker_type_name`、`worker_config_id`，旧记录缺失的配置指纹保持未知，仅内置类型允许无指纹恢复。`acp_sessions` 按类型和会话 ID 唯一登记所有 ACP 新会话，包括验证与权限解析。`worker_deliveries` 按任务、执行 ID、阶段登记工作和权限投递。

## ACP 回合与恢复

- 使用 ACP v1 和 stdio。按 [初始化规范](https://agentclientprotocol.com/protocol/v1/initialization) 协商能力。首次使用 `session/new`，续办根据声明选择 [加载或恢复会话](https://agentclientprotocol.com/protocol/v1/session-setup)，优先 `session/resume`，仅声明加载时用 `session/load`。恢复失败不另开会话。收到重放事件时不重复执行工具或发布结果。
- `session/prompt` 之前保存本次投递意图和会话标识。以 SA 的 `runId` 关联执行尝试，权限解析另加批次 ID。若 Agent 返回原生 Turn ID 则照实保存。RPC 请求 ID 与 `runId` 都不能充当原生 Turn ID。
- 工作会话通过[本轮专属的 MCP 桥](../../../../sa/workers/mcp_bridge.py)调用 [WorkerTools](../../../../sa/workers/tools.py)。`sa_submit` 映射到 [WorkerOutput](../../../../sa/workers/runtime.py) 的 `question`、`result`、`repository_request`。先登记拟提交结果，再收束当前回合，核对委派、授权和终态后只发布一次。仓库申请复用现有暂停与审批流程。仅收到 `end_turn` 不算业务成功。
- 独立权限解析会话不开放工作区工具。返回值按现有权限契约校验，无法确认时暂停。ACP 权限回调默认拒绝未授权的原生操作。取消先停用本轮工具，再发 `session/cancel` 并等待终态，必要时回收所属进程。
- [事件查询](../../../../sa/db/event_dao.py) 保留 Codex 原生核验分支。没有原生回合 ID 时，只有[投递记录](../../../../sa/db/delivery_dao.py)能同时匹配原委派、会话、配置、执行及权限批次，且具备结构化结果和成功终态，才可通过 `/reconcile` 继续处理。核对时再次检查原记录，防止重复发布。无法确认时保留 `uncertain`，权限批次执行同样规则。
- 回合结束后，Windows 用独立 Job Object 回收启动器、Agent 及其派生进程，POSIX 回收独立进程组。进程回收不能替代文件和网络访问控制。

## 分阶段验收

| 阶段 | 最小通过条件 |
| --- | --- |
| 1 · 类型与创建 | 无新配置仍可运行 Codex。两个入口默认一致。改选后快速创建转详情不丢失选择。重复提交、批量部分失败、失效类型和归并冲突均不串任务。 |
| 2 · 绑定与恢复 | 路由澄清期间重启仍保留选择。新建与续办分别使用正确类型。旧 Codex 任务、历史事件与 Demo 可恢复。禁用类型不影响其他类型。 |
| 3 · 单个 ACP Agent | 分别记录握手、真实模型调用、多轮答复与进程重启续办的结果。覆盖缺少能力、取消、发送后断线、无原生回合标识及权限解析中断。未知投递不重发。 |
| 4 · 工具与多类型 | 复验 [Codex 现有验收基线](../../../../README.md)。Codex 与 ACP 并发，两个同类型 Worker 也彼此隔离。验证 Docker 拒写、审批后继续、工具去重和迟到回调拒绝。第二个兼容 Agent 仅增加可信配置，走通同一套检验。 |

[产品需求](product.ai.md) · [架构设计](architecture.ai.md) · [离线总览](overview.human.html#implementation)
