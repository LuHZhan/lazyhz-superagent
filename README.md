# LazyHz SuperAgent

Worker 执行分层：`Worker → WorkerRuntime → CodexWorkerRuntime`。每个 Worker 独占 Runtime 实例；SA 持有工具实现与实时授权，Codex 通过动态工具回调，Docker 执行实际文件操作和命令。详见 [WORKER-01 设计](openspec/changes/establish-codex-superagent/design.md) 和 [人类概览](openspec/changes/establish-codex-superagent/overview.md)。

LazyHz SuperAgent（简称 **SA**，仓库名 `lazyhz-superagent`）是面向个人的本地 Agent 工作台。Python live 模式将监听范围内的 CODING 缺陷同步到工作台，用户在工作台批准后启动任务。

目标架构中，Router 使用 DeepSeek API，负责分发和必要的重新分派。SA 用 Assignment 记录每个 Task 由哪个 Worker 实体负责。首版执行适配器通过专用 Codex CLI 启动 App Server，使用个人订阅额度运行 Worker 会话。Worker 负责具体任务的提问、结果和交付请求，SA 校验后经适配器执行。CODING 经统一信源管线接入。SA 保存业务状态并据此续办任务，可选的 Trace 模块提供本地执行轨迹回看。详见[人类概览](openspec/changes/establish-codex-superagent/overview.md)、[技术设计](openspec/changes/establish-codex-superagent/design.md)和[模块流转图](public/architecture.html#module-flow)。

**目标后台与后续自研 Worker Harness 采用 Python。** 首版由 Python 通过 App Server 驱动 Codex Worker，Codex 负责每个 Turn 内的模型与工具循环。后续需要直接调整循环策略时，可另接自研 Python Harness。

[多信道工作台 Mock](public/mock/workbench-inbox.html) 可在浏览器离线打开，预览统一收件箱、信道筛选和模拟受理。

## 运行 Python 首轮信道

在仓库根目录使用 Python 3.11 或更高版本。演示模式只用标准库和模拟 Agent，可直接验证同一个任务的提问、重启和续办。

```powershell
python -m sa --mode demo --open
```

在工作台创建一张演示 BUG。看到问题后按 Ctrl+C 关闭后台，再运行同一命令，打开工作台并回复。结果会引用你刚输入的材料。三种模式默认分别使用 Windows 当前用户的 `%LOCALAPPDATA%\LazyHzSuperAgent\demo`、`worker` 和 `live` 目录，SQLite 持久化任务和问题。`--data-dir` 可选择独立数据目录，`--port` 可避开已运行的工作台；不同数据目录不会自动同步任务。

工作台可直接打开 `http://127.0.0.1:4310/`（指定 `--port` 时使用对应端口），不需要随机访问密钥，后台重启后仍使用同一地址。服务只监听本机 loopback，并保留 Host/Origin 检查；当前不提供本地用户认证，本机能访问该端口的程序可以调用工作台 API。任务授权、仓库读写校验和 Codex 的 SIWC 授权分别保留。

工作台自动为新建的演示任务分配 `DEMO-…` 编号。要演示同一张 BUG 对应两个 Task，可向 `POST /api/demo` 提交两条 `issue` 相同、`eventId` 不同的指令，第二条可写「另建任务：排查加载时间过长」。可参考[同一 BUG 的多任务用例](tests/test_workbench.py)。

### 在 localhost 使用真实 Worker

`worker` 模式用于直接在本地工作台创建真实 Codex 任务。它复用 SA 自己已取得的订阅授权，不启动 CODING 轮询或 DeepSeek。本人已经明确选择“新建任务”，因此入口直接建立 Task 并交给 Worker，不增加模型路由判断。

同时处理 CODING 和本地任务时，用 `--mode live` 即可。启用 Docker 工作区并在 `.sa/repositories.toml` 登记包含仓库的项目后，工作台会提供本地新建入口。CODING 审批沿用绑定项目和 DeepSeek Router。本地任务使用你选择的项目，由 LocalRouter 直接交给 Codex，仍会使用订阅额度。`live` 启动仍需配置 DeepSeek，默认不会导入独立 `worker` 的历史任务。

先配置独立 `SA_CODEX_BIN`、本人 SA 授权、`.sa/repositories.toml` 和 `.sa/environments.toml`。Docker 必须启用且所需镜像已在本机。已有有效授权时无须再次 `--login`。启动后选择项目，核对仓库及职责，再输入任务。SA 自动分配 `LOCAL-…` 编号，Worker 按需申请仓库权限。

```powershell
python -m sa --mode worker --port 4311 --open
```

4310 可继续运行 `demo`。真实入口会明确显示使用已授权订阅；无可选项目时禁止创建，不从用户正文或浏览器参数接受任意宿主路径。`--project-dir` 可选择另一份配置根目录，读取其中的 `.sa/` 和 `.env.local`；它与保存运行数据的 `--data-dir` 分开，也不会改变 Worker 的工作区范围。

任务与工作台使用同一业务数据库：页面约每 2 秒刷新任务对话、状态、仓库权限及最近 30 条工作区工具的状态和结果。Worker 提问后，在原任务回答；申请仓库权限时选择允许或拒绝，SA 校验并保存后继续原任务及会话。关闭网页不停止后台。独立 Trace 页可按下文启用；任务对话暂不支持给已完成任务自由追加消息。

### 创建任务时选择 Worker 类型

本地快速创建、详情弹窗和 CODING 审批默认使用 Codex。批量审批共用一次选择，部分失败时只重试失败项。任务列表与详情显示已保存的类型，回复和续办沿用原任务。Demo 独立运行。

首次启动会自动将任务数据库升级到 SQLite schema v10，保留旧任务的类型、委派和会话。需要回滚到旧版时，请在升级前关闭后台并备份 `--data-dir`。新任务会保存类型和执行配置指纹，回复、重启和重试都复核原绑定。更换命令、启动参数、登录目录、账户引用或模型后，原任务会提示恢复原配置，不会自动换 Agent。

Codex 继续使用 App Server，无需额外配置。其他类型通过 ACP v1 stdio 接入。在 `--project-dir` 指定的可信项目目录下创建 `.sa/workers.toml`。例如，在 Windows 上登记 OpenCode 时，把程序路径换成本机安装位置。

```toml
[types.opencode]
name = "OpenCode"
runtime = "acp"
command = 'C:\Tools\OpenCode\opencode.exe'
args = ["acp"]
enabled = true
isolation_verified = false
```

**先核实原生工具隔离。** 默认不启动新增的 Agent。MCP 只能控制经过 SA 的操作，Docker 只约束经工作区工具执行的命令。请在独立环境验证 Agent 自带的文件、终端、网络和子进程无法绕过授权，再由管理员设置 `isolation_verified = true`。这个开关仅记录人工确认，不会安装沙箱。不要信任业务仓库提供的启动配置。

启动或在侧栏「Worker 设置」中重新加载后，SA 对已启用且确认隔离的类型探测协议和恢复能力。配置解析失败会保留上次有效目录。单个类型探测失败只禁用该类型。握手成功不保证模型授权或 MCP 工具可用。登录配置可用独立的 `home`，密钥通过明确声明的环境变量传递，不要在配置或参数中填写密钥。详见[配置和 HTTP 接口](openspec/changes/establish-codex-superagent/worker-types/implementation.ai.md)。

遇到「待核对」时，在原任务执行核对。ACP 回合只有在 SA 已保存本轮结构化结果及匹配的协议终态后才能恢复发布。仅有会话、单次工具记录或断线前的文本时，SA 保留现场，不自动重发。

### 本地执行 Trace

Trace 是单独安装和卸载的扩展包，SA 本体不声明它为依赖。先在运行 SA 的 Python 环境安装：

```powershell
python -m pip install ./packages/sa-trace
```

把 `SA_TRACE_ENABLED=1` 写入项目 `.env.local` 后重启 SA，或在 PowerShell 设置 `$env:SA_TRACE_ENABLED = '1'`。在工作台打开任务，点击顶部的「轨迹」查看真实采集记录。Trace 可以独立打开，同一端口的 `/trace?task=<Task ID>` 无需本地访问密钥。原 `public/mock/trace.html` 用于界面演示。 [Trace 预期模板与试验田](public/mock/trace-4729-comparison.html) 整合了 #4729 快照、任务状态筛选和布局配色对照，可直接在浏览器离线打开。停掉 SA 后，可用 `python -m pip uninstall lazyhz-superagent-trace` 单独卸载扩展，再正常启动 SA；即使开关仍为 1，本体也继续工作，隐藏 Trace 标签，Trace 路由返回未安装。卸载不删除业务数据或已有诊断文件。

Trace 按 Task 展示分派、Worker 消息、工具参数与结果、权限解释、答复和 Session/Turn 关系。页面约每秒增量读取；筛选、刷新和暂停跟随不会请求模型或继续任务。未采集的旧历史不会自动补造。Token 只使用后端实际上报值，未知显示“—”，不把 Turn 数当成模型调用次数。

业务仍在 `<data-dir>/tasks.sqlite3`，脱敏观察副本另存 `<data-dir>/trace/trace.sqlite3`。设置 `SA_TRACE_ENABLED=0` 后关闭采集；缺少 Trace 包、队列满或存储失败都不影响业务执行。页面显示采集缺口和本进程健康计数，这些计数不代表完整历史或当前 Task 的保留率。

`SA_CODEX_ROLLOUT_TRACE=1` 可进一步启用已核验 CLI 0.166.0 的本地请求诊断，默认关闭。它只传给 SA 专属子进程，不修改桌面 Codex 环境。原始 bundle 位于 `<data-dir>/trace/codex-rollouts`，可能包含 Prompt、源码和工具输出；页面仅提供经过有界读取和脱敏的诊断记录，截断处明确标记。读取上限不代表原生文件写入配额，当前没有自动清理策略，应按诊断需要短期开启。该格式不是稳定的 App Server 公共协议，版本不匹配时停用诊断。它描述客户端构造的请求，不承诺服务端完整内部 Prompt，也不提供 system/tools/skills 的官方精确 Token 分账。[配置示例](examples/trace.env) · [官方诊断格式](https://github.com/openai/codex/blob/rust-v0.166.0/codex-rs/rollout-trace/README.md)

本地访问保留 Host/Origin 检查，不生成或传递工作台 Bearer 密钥。订阅受限后保留任务并停止请求，不因工作台刷新自动重试。此前独立脚本的验收数据库不会自动导入此工作台。

2026-12-03 已在普通 Chrome 的 4311 工作台创建真实任务：Codex 修复 web，2 项测试通过，页面显示提问、任务仓库和工具结果。页面提交申请 api 修改的答复后，输入保存在同一 Task、Worker 和 Session；续办遇到 `rate_limited`，任务保留为 `uncertain`，SIWC 暂停。按本人选择保持暂停，不继续模型请求或重新 OAuth。因此，真实 Web/Scheduler 的创建、首轮执行和答复接入已验证，正式批准后执行仍待验收；不能宣称完整双仓闭环通过。[实测与回归](openspec/changes/establish-codex-superagent/design.md#local-worker-workbench)

### 接入真实平台

日常使用可在项目根目录的 `.env.local` 设置 `SA_MODE=live`、`SA_PORT=4315`，从该目录运行 `python -m sa`。也可用 `--project-dir` 明确指定配置目录。命令行参数优先，其次为非空进程环境变量、项目配置和默认值。切换到不同于文件中 `SA_MODE` 的模式时，忽略文件中的端口和数据目录，避免混用任务库。

保留既有任务时，令 `SA_DATA_DIR` 指向原数据目录，`SA_CODEX_HOME` 指向原会话根目录（SIWC 自动追加 `siwc`）。文件中的这两个相对路径均从项目目录解析。旧会话保留创建时的工具定义，启用 Docker 后请用新会话执行工作区操作。除 CODING 账号名单外，修改后重启生效。

1. 在项目 `.env.local` 或启动 SA 的 PowerShell 中配置 `DEEPSEEK_API_KEY`，按下文「CODING 联调配置」设置项目、账号和访问凭据。Router 默认使用 `deepseek-flash`，可用 `SA_DEEPSEEK_MODEL` 指定模型。
2. 安装本项目依赖后，`SA_CODEX_BIN` 告诉 SA 去哪里找到独立安装的 `codex.exe`。默认使用 SA 自己的 Sign in with ChatGPT（SIWC）授权：在系统浏览器的 OpenAI 页面登录，并允许 SA 使用订阅额度。随后 SA 启动专用 App Server；桌面 Codex 不参与这次认证。

```powershell
python -m pip install -e .
$env:SA_CODEX_BIN = (Get-ChildItem "$env:APPDATA/npm/node_modules/@openai/codex" -Filter codex.exe -File -Recurse | Select-Object -First 1).FullName
$env:SA_CODEX_AUTH_MODE = 'siwc'
python -m sa --login
python -m sa --auth-status
python -m sa --mode live --port 4311 --open
```

3. `live` 表示用真实 CODING、DeepSeek 和 Codex 处理任务。打开的 Python 工作台地址为 `127.0.0.1:4311`。如果已有工作台占用该端口，改用另一端口；4310 的演示可继续运行。端口号由启动参数决定，不能据端口判断是否为真实模式。
4. 打开工作台首页的「CODING 缺陷」，选择缺陷，核对任务指令后点击「批准并启动 Worker」。无需先在 CODING 发评论。有效的本人 `@SA` 评论会预填待审批指令。Worker 需要补充材料时，在本地原任务回答。默认约 60 秒扫描一轮。SA 调度不同任务的 Worker 时不设固定并发上限，已就绪的人工续办优先领取。同一任务的回合保持串行。

SIWC 凭据默认保存在 `%LOCALAPPDATA%\LazyHzSuperAgent\auth-siwc`，Windows 使用当前用户 DPAPI 加密和访问权限保护；其他系统使用受限文件权限。凭据与源码、模型输入、浏览器存储、日志分离。SIWC 的 Codex 状态目录默认是同级 `codex-home-siwc`；显式配置 `SA_CODEX_HOME` 时使用其 `siwc` 子目录，不能指向桌面 Codex 目录。App Server 子进程只取得本次所需的 access token，续期由 SA 串行处理。DeepSeek 和 CODING 凭据只供各自适配器使用。四项 `SA_CODEX_*` 设置可写入 `.env.local`，进程环境优先，见[无凭据配置示例](examples/siwc.env)。

`python -m sa --auth-status` 查看本地授权摘要，不执行模型请求；`python -m sa --logout` 停止本地使用并尝试撤销远端可续期会话。订阅使用权限缺失、授权失效、权限拒绝或额度受限时，停止相关请求并保留任务，不自动重发输入、不切换账号或计费路径。登录成功不等于模型可用；真实文本请求与等待答复时的重启恢复已验收，自然续期和撤销后停止仍待联调。

只有显式设置 `SA_CODEX_AUTH_MODE=cli` 才保留旧的官方 CLI 托管登录，`--login` 此时调用 `codex login`，默认使用 `codex-home`。SIWC 失败不会回退到该模式，也不会读取桌面登录缓存。可选模型列表本身不能证明账号有权限。

内置 Codex Worker 的模型和推理强度可通过项目 `.env.local` 或同名进程环境变量设置，进程环境变量优先。下面使用 GPT-6.3 Astra 的 high 强度。

```dotenv
SA_CODEX_MODEL=gpt-6.3-astra
SA_CODEX_REASONING_EFFORT=high
```

重新启动 SA 后生效。推理强度适用于 Codex 新建和恢复会话的每次请求，包括权限解析和验证角色。留空时使用 Codex App Server 的默认值。支持的值取决于模型。以上设置不影响 ACP Worker。

模型和非空推理强度都计入 Codex 的配置指纹。已绑定指纹的任务若提示「执行配置已变更」，请恢复原模型和推理强度再重启 SA。建议在任务结束后切换配置。

2026-12-02 本人官方授权、订阅权限、独立进程读取、真实文本推理及双测试仓的动态工具联调已通过。未启用工作区工具时用于材料分析和本地问答；真实业务 BUG 修复与 MR 交付仍待验收。

运行中的 Worker 会检查本地授权变化，观察到退出、重登或暂停后终止本机 App Server。已经送达 OpenAI 的请求无法撤回。身份或刷新失效时重新授权；仅 `rate_limited` 暂停且本人已在官方 Usage 核对可用额度后，先运行 `python -m sa --auth-status`，再将显示的 `authEpoch` 传给 `python -m sa --resume-auth-epoch EPOCH`。该操作只解除对应版本的本地限额暂停，不请求模型、不扩大额度、不重新注册应用；其他授权错误、待核对刷新及过期确认均拒绝恢复。随后重启 SA，结果不明的原回合仍须先核对，不能直接重发。工作台「接入状态」显示授权及重启要求。

同账号、同主机重新登录复用已签发的 client ID 和稳定 host ID。首次回调已收到 client ID、但身份校验尚未通过时，只保存待完成注册的标识，下次继续该注册，全部校验成功才激活。应用名称是显示文字，不能靠同名合并远端记录。SIWC 应用使用订阅额度，并另受应用限额约束；Usage 页面里的 `100%` 是允许上限，不是剩余额度，也不是每条同名应用各有一份套餐。[官方账号与额度说明](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)

认证失败仅保留白名单诊断阶段和原因码，如 `token_response/token_type`、`id_token/audience`，可从 `--auth-status` 查看；不保存响应正文、令牌或 claims。旧失败未记录的具体原因保持未知，不通过重放旧 refresh token 补采证据。

ID token 的 `iat` / `nbf` 允许固定 30 秒的签发方时钟偏差，`exp` 仍严格校验；签名、issuer、audience、授权方和账号绑定保持原要求。2026-12-03 真实 Trace 联调在续期阶段记录 `id_token/not_yet_valid`，当时尚未建立原生会话；失败响应已丢弃，具体时差未知。已补时间边界回归。若刷新后的整组新凭据未通过校验，保留任务并重新授权，不重放可能已经轮换的旧 refresh token。[PyJWT 时间校验说明](https://pyjwt.readthedocs.io/en/latest/usage.html)

2026-12-01 验证：全量 Python 回归 148 项（146 通过、2 条件跳过），已包含最终停止顺序与入口集成变更；Node 原型 4 项通过。独立 CLI 0.166.0 的 SIWC 配置通过 strict 校验；wheel 构建通过。上述验证使用模拟 OAuth/stdio 与临时受保护文件，不代表真实订阅请求成功。

2026-12-02 修复：真实登录曾在 `[audience]` 校验失败。现按 OIDC 支持字符串或数组形式的 `aud`，仍匹配 issued client ID；多接收方或存在 `azp` 时严格核对授权方。49 项认证及运行时回归通过，修复后的真实登录返回 `authenticated=true`、`planAuthorized=true`，独立进程读取一致。回调页面只表示已收到请求，最终结果以终端为准；失败仅输出静态原因码，不记录令牌。

官方明确记录了[本地应用订阅授权](https://developers.openai.com/siwc/token-sharing-open-source)和[SIWC 接入 App Server](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server)。SA 按这些公开流程实现，并遵守[凭据保护](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)和[错误恢复规则](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)。独立目录隔离本机状态，同一账号的订阅额度仍共享；不能据此承诺账号绝不会被限制或封禁。此路径有 [Preview 功能限制](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)，例如不支持 Responses `tool_search`。

2026-12-02 真实文本验收：现有 SIWC + 独立 CLI 0.166.0 + `gpt-6.1-sol` 完成 3 轮。Worker 连续询问两项缺失材料，Python 验收进程正常退出后，新进程恢复原问题、只读核对前两轮历史，再续办第三轮；准确复述此前随机编号和版本。Task、Worker、Assignment、Session 保持一致，3 个不同 Turn 均完成且无重复投递。独立验收目录与桌面分离，桌面配置和登录文件元数据未变。范围为 TaskService/Store/CodexWorker 核心链路；动态工具的后续验收见下文，Web/Scheduler、真实 Router/CODING、自然续期和撤销仍待相应验收。[详细证据与边界](openspec/changes/establish-codex-superagent/design.md#siwc-live-acceptance)

### CODING 联调配置

在项目根目录的 `.env.local` 填入团队实际的项目名、CODING 用户 ID 和关闭状态 ID。下面用示例数字演示只监听分给本人（ID 为 101）的 BUG。监听另一位同事的 BUG 时，把处理人名单改成例如 `101,202`。只有指定的本人账号所发的 `@SA` 评论可成为待审批指令。

```dotenv
CODING_TOKEN=
CODING_PROJECT=your-project
CODING_ENDPOINT=https://e.coding.net/open-api
CODING_AUTHOR_ID=101
CODING_ASSIGNEE_IDS=101
CODING_CLOSED_STATUS_IDS=3
```

Python 后台每轮扫描开始时一并读取 `CODING_AUTHOR_ID` 和 `CODING_ASSIGNEE_IDS`。处理人名单去重后须有 1～2 个 ID，并且包含本人。保存文件后，新名单从下一轮生效。运行中配置有误时，本轮跳过扫描，面板显示原因，修改后后台会再试。每项配置都优先使用进程中非空的同名环境变量。如需通过文件调整账号，请仅在文件中设置相应字段。项目、接口地址和关闭状态在启动时读取。

`.env.local` 是 Git 忽略的本机明文文件。个人令牌优先取进程中的非空 `CODING_TOKEN`，其次取文件中的值，最后尝试 Windows 当前用户的 DPAPI 密文 `.sa/coding-token.dpapi`。运行 `python -m sa --save-coding-token` 可用加密文件保存个人令牌。本地核对脚本 `.sa/check_coding.py` 使用同样的个人令牌读取顺序。若用项目令牌进行 Basic 认证，请在启动进程的环境中同时显式设置 `CODING_USERNAME` 和 `CODING_TOKEN`。旧 Node.js 原型沿用环境变量。

首次监听后会补读离线期间的本人指令，失败时退避重试。列表默认只显示待审批缺陷，无评论也可审批。可通过「已关闭」查看关闭的缺陷，或通过「全部」查看含已有任务的完整清单。批准时重新读取原单，核对范围和关闭状态。一个缺陷在列表中对应一个已有任务入口，重复批准不会创建新任务。当前问答在 localhost，CODING 评论写回和 MR 交付安排在后续迭代。

启用 Docker 工作区并在 `.env.local` 设置 `SA_WORKTREE_ENABLED=1`，重启后可在 CODING 审批时选择基础仓库 worktree 或独立 clone。每个任务都从配置的远端分支创建独立任务分支，工作区模式在受理时保存。容器中的 worktree 只挂载该任务源码，Git 管理入口由只读文件覆盖；只读状态和改动摘要由 `workspace_git` 查询。独立 clone 可在 Docker 内直接使用 Git。仓库面板展示任务分支和对应 MR 目标。MR 当前记录人工 Review 方式，平台交付待接入。

轮询按处理人筛选 BUG，范围内每张 BUG 仍需读取完整评论列表并按来源评论 ID 去重。因此，评论多的项目每次扫描可能超过 60 秒。新指令先保存到 SQLite，由后台依次判断任务归属。即使上一条指令仍在等待 DeepSeek，下一条指令也可以受理。

### 配置多个代码仓库

Python 后台启动时从当前项目（或 `--project-dir`）的 `.sa/repositories.toml` 读取仓库配置。可从[双仓 TOML 示例](examples/repositories.toml)开始，使用专供 BUG 修复的本地 clone 路径、该 clone 的 `origin` 和已推送的个人开发分支。CODING 接入时，`projects` 下的项目名填 `CODING_PROJECT` 的值；本地演示使用 `demo`；本地真实 `worker` 模式在页面选择已配置且有仓库的项目。修改文件后重启 Python 后台。

每个项目的 `auto_repair` 列出可以自动准备可写工作区的仓库 ID，`auto_read` 可单独配置只读参考范围；未配置 `auto_read` 时沿用 `auto_repair`。Worker 请求第二个仓库时，SA 同时核对项目名单和本任务的约束，在面板显示具体原因。超出范围时只问一次，答复只作用于当前 Task。授权、原因、待答问题和工作区在重启后保留。

2026-12-03 已实现权限意图的独立处理：Worker 理解你对当前 Task 的要求，SA 校验并保存每个仓库的读取、写入限制，再决定工具可执行的范围。你说「前端已有修改保持不动」，禁止的是继续修改；原本获准的读取仍可保留。明确「前端也不要读取」则同时禁读、禁写。批准读取不会恢复写入，批准某个仓库的写入也不会改变其他仓库。Router 仍只分派任务。

这一步只读取本人指令和 SA 记录的权限问题，不让 BUG 正文、代码或工具输出成为授权来源。新指令尚未解析时先暂停受影响的工具；结果不明时保留原记录并先核对，不重复发送，确认尚未发送的前置失败可在修正后重试。模型提交的是结构化意图，配置范围和正式批准仍由 SA 核验，不能把模型申请当成用户授权。2026-12-03 三个双仓场景先通过固定语义结果的 Docker 回归，随后通过真实 Codex 权限解释、工具执行和跨进程续办；详见[权限意图与独立读写](openspec/changes/establish-codex-superagent/design.md#permission-intent)。

启用下述 Docker 执行后，新工作区按 Task、仓库各建独立 clone，位于任务数据目录的 `workspaces` 下，各仓尽量采用相同修复分支名。不启用 Docker 时保留此前的 `.sa-worktrees` 准备方式；已有 worktree 不移动、不自动挂入容器，须建立新任务使用独立 clone。

可用下面的命令复现三个验收场景。测试会创建两个临时本地 Git 远端、两份专用 clone 和隔离的工作台数据目录。

```powershell
python -m unittest -v tests.test_repository_workflow
```

手动演示时，将两仓登记在 `projects.demo`，在演示 BUG 描述中输入以下两行，指令填「修这张 BUG」或「修这张 BUG，只改前端」。`repo:` 行供 DemoWorkerRuntime 模拟排查依据，真实 Codex Worker 根据收到的 BUG 材料提出仓库请求。DemoWorkerRuntime 不执行真实模型修复；容器读写与命令的实际验收见下文，真实业务 BUG 的修复与 MR 交付仍待联调。

```text
repo:editor-web 编辑器需要显示生成进度
repo:novel-agent 生成接口遗漏完成事件
```

### 在 Docker 中执行工作区操作

Windows 宿主运行 SA，Docker Desktop 的 Linux 引擎运行项目命令。把[环境示例](examples/environments.toml)复制到 `.sa/environments.toml`，仓库条目的 `environment` 指向其中的环境 ID，例如 `default`。默认使用[Python 开发镜像](docker/worker-python/README.md)，预装 Python、`rg`、Git 和 Ruff 0.17.6；其他工具链需另行准备并验收镜像，镜像内须有 Python 3。

`.sa/environments.toml` 存在时自动启用，也可在启动 SA 的 PowerShell 中设置下列进程环境变量。设置 `disabled` 则显式关闭；修改后重启 Python 后台。`SA_WORKSPACE_EXECUTION` 和 `SA_DOCKER_BIN` 均可写入项目 `.env.local`。

```powershell
$env:SA_WORKSPACE_EXECUTION = 'docker'
# 可选：Docker 不在 PATH 时，指定 docker.exe 的完整路径。
# $env:SA_DOCKER_BIN = 'C:/Program Files/Docker/Docker/resources/bin/docker.exe'
```

SA 只使用本地已有镜像并记录实际 image ID，不在后台自动下载；在项目根目录先构建示例镜像：

```powershell
docker build --pull=false -t lazyhz/worker-python:3.13-ruff0.17.6-v1 docker/worker-python
```

Worker 通过 `workspace_list/request/read/apply_patch/exec/process` 查询仓库、申请读写、操作文件、执行命令和查询结果。SA 先核对 Task 权限、准备独立 clone，再创建或核对容器，成功后才将工作区标为 `ready`。各仓挂到 `/workspace/<仓库ID>`，不同 Task 使用独立宿主目录。权限申请先持久化，确认当前 Turn 结束后保存原任务的问题、等待答复；中途断开可核对原生 Turn 终态恢复该申请。结果进入业务数据库，不依赖 Trace。拒绝后原限制继续生效，收到用户新的有效指令后可以重新核对授权。

容器以非 root 用户运行，根文件系统只读，移除 capabilities，禁止提权与联网，配置 CPU、内存、PID、临时目录和执行时限。超时会停止容器内的实际子进程，源码保留。恢复时核对容器归属、镜像、挂载和权限，不符则重建；不会仅凭本地记录删除其他容器。首版没有磁盘配额、Windows 容器、GUI、端口预览或人工调试接管。

真实 Docker 验收已通过，覆盖两个真实本地 Git 远端、任务独立 clone、文件读取与修改、实际命令、只读拒写、跨任务隔离、路径越界、超时子进程终止及恢复重建。可重复运行：

```powershell
$env:SA_DOCKER_TESTS = '1'
python -m unittest -v tests.test_workspace_docker
Remove-Item Env:SA_DOCKER_TESTS
```

2026-12-02 真实工具验收：现有 SIWC、CLI 0.166.0 和 `gpt-6.1-sol` 通过 `dynamicTools` 读取、修改两个本地测试仓并在 Docker 中执行测试。Worker 先按「只改前端」修复 web，两项测试由失败转为通过；收到后续明确指令后，申请 api 写权限，只产生一个授权问题。在新的 Python 验收进程中经正式授权入口批准后，同一 Task、Worker、Assignment 和 Codex 会话继续，api 测试由失败转为通过。只读阶段的容器检查确认拒写和隔离；源 clone 与测试文件未变，两仓修复分支同名，没有推送或 MR。桌面配置与登录文件元数据未变，本轮观察的 5 个验收相关进程均已退出。[详细证据与边界](openspec/changes/establish-codex-superagent/design.md#dynamic-tools-live-acceptance)

上述 2026-12-02 联调修复了工具 Worker 的 `code_mode_host` 开关，保留原有 shell 等禁用项。它还观察到两项限制：host 故障曾被模型转成普通问题；「前端已有修改保持不动」被当时的保守权限检查解释为连再次读取 web 也拒绝。后一项已于 2026-12-03 改为 Worker 解释权限意图、SA 保存独立读写规则，程序回归与真实模型双仓验收均通过；host 故障分类仍待改进。宿主 Codex 原生工具是否可能绕过容器的完整隔离验证按约定暂缓，本次不代表整个 Worker 已沙箱化。推送和 MR 尚未实现。

2026-12-03 双仓权限验收：使用固定语义结果，真实执行本地 Git 仓库、SA 权限校验、Docker 与重启恢复。禁写后仍可读，容器内写入返回 `OSError`；明确禁读后 api 不再挂载；正式批准后，同一 Task、Worker、Assignment、执行会话引用和代码目录续办。两个源 clone 保持不变。可运行 `tests.test_workspace_docker.DockerAcceptance.test_independent_read_write_denial_and_approval_resume` 复验。

2026-12-03 真实验收已完成：本人重新授权后，真实 Codex 分别理解「前端已有修改保持不动」「后端禁止读取或访问」和「申请修改、等我批准」。web 保持可读但工具及容器拒写，api 禁读后移除挂载；只产生一个正式写权限问题。新 Python 进程批准 api 后实际 `thread/resume` 原会话，后端修为 120 并通过 1 项测试，前端两项测试通过且已有改动不变。Task、Worker、Assignment、Session、代码目录保持一致，源 clone 与测试文件不变，桌面配置/登录文件元数据未变，验收进程和容器已退出。

验收途中先遇到旧续期 `invalid_response`，具体历史字段原因无法追溯；没有重放旧 refresh，已修复静态诊断缺失并重新授权。随后收到限额类错误，按本人确认使用原注册解除本地暂停。只读核对原回合已中断且没有工具动作，再经显式恢复入口保留旧记录、继续原任务，最终完成。此过程验证了限额暂停和受约束的续办，尚未验证自然续期成功，也不证明账号永不受限。

2026-12-03 初次程序回归 187 项：184 通过、3 条件跳过，耗时 155.158 秒。另行显式启用两个真实 Docker 用例均通过（43.021 秒），覆盖新权限场景和原有隔离、超时、恢复；它们属于默认跳过项，不另计为新增测试。当时尚无真实模型请求；随后联调及认证/恢复修正的最新回归见[进度](openspec/changes/establish-codex-superagent/tasks.md)。

认证诊断、注册复用、限额恢复及显式中断续办修正后的全量 Python 回归：214 项，211 通过、3 条件跳过（153.666 秒）；本轮 10 个修改的 Python 文件通过 Ruff 0.17.6 完整生效配置检查。

### Python 首轮验证与限制

本地回归覆盖评论去重、问题与答复的关联、后台重启后续办，以及原生 Turn 的只读核对。2026-12-02 另以真实订阅验证了文本问答、双仓动态工具和核心任务服务的正常重启续办。工具联调共 6 个原生 Turn（含首次 host 故障后的完整回复及 3 次申请中断），9 个业务事件均为 done，没有重复投递。使用固定测试 Router，未覆盖 Web/Scheduler、真实 DeepSeek、CODING 整链及凭据自然续期、撤销。

2026-12-02 针对性回归为 58 项（56 通过、2 条件跳过），另行启用的真实 Docker 用例 1 项通过；这不是重新运行全量测试的结果。该轮修改的 Python 文件通过 Ruff 0.17.6，规则为 `E4,E7,E9,F,I001,SIM102,TRY004`。2026-12-03 的权限意图、禁写仍可读、明确禁读和批准后续办验证另行记录，不沿用此前结果宣称本轮通过。

2026-12-01 Docker 阶段回归记录（早于 SIWC 集成）：当时全量 Python 共 103 项，101 项通过、2 项按条件跳过；另行启用的真实 Docker 整体验收通过，耗时约 20.2 秒。当前完整回归结果见上方 SIWC 验证记录。模拟协议测试和容器测试均不能替代真实订阅模型联调。

任务暂停时可以在原问题下保存答复。若 Worker 的上一回合显示「待核对」，后续输入也会保留。有原生回合记录时，可点击「核对原会话」查询结果，确认后再继续处理。

从仓库根目录运行：

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

### 提交前自动格式化 Python

在仓库根目录激活 Python 3.11 或更高版本的虚拟环境，执行以下命令即可为当前工作树启用 Git 钩子。其他工作树可分别启用。

```powershell
python -m pip install -e ".[dev]"
git config --local extensions.worktreeConfig true
git config --worktree core.hooksPath .githooks
```

每次提交时，钩子从暂存区读取根目录的 `pyproject.toml` 和全部已跟踪的 `.py` 文件，在临时目录运行 Ruff。格式化结果会同步到暂存区和工作区。未跟踪文件、Markdown 和未暂存的配置不参与格式化。

如果需要格式化的文件还有未暂存的编辑，钩子会停止提交并保留原内容。请先整理该文件的改动再提交。Python 语法错误也会阻止提交。代码检查仍单独使用 `ruff check`。

### Python 源码导航

`python -m sa` 从 [命令行入口](sa/__main__.py) 启动，[Application](sa/app.py) 根据 `demo` 或 `live` 模式组装后台。浏览器通过 [本地 HTTP 接口](sa/web.py) 读取任务并提交答复。

| 想改的行为 | 代码位置 |
| --- | --- |
| 从 CODING 读取评论、把外部输入转成 Trigger | [信源与接入管线](sa/sources/) |
| 保存任务、安排执行名额、重启后续办 | [任务服务与调度](sa/tasks/)、[SQLite 存储与数据访问](sa/db/) |
| 判断新指令归入哪项 Task | [Router 接口与 DeepSeek 实现](sa/routing/) |
| SIWC 登录、账号与订阅权限校验、凭据保护和续期 | [认证模块](sa/auth/) |
| 启动或恢复 Codex 会话，接入另一种 Worker 实现 | [WorkerRuntime 接口与执行适配器](sa/workers/) |
| 工作区工具授权、独立 clone、执行结果持久化 | [工作区工具](sa/tasks/workspace_tools.py)、[工作区管理](sa/tasks/workspaces.py) |
| Docker 生命周期、容器读写与资源限制 | [执行器](sa/execution/docker.py)、[环境配置](sa/execution/environments.py) |

## 串行测试验证

安装项目依赖后启动 Python 工作台。点击任务顶部的「Test」标签，为本次涉及的仓库选择测试方案，在右侧逐条编辑验收条件。AI 起草会调用独立模型会话，生成后仍需人工确认。开发结束后不会自动切页或执行测试。点击「确认清单并开始测试」。

- **开发交接**　使用任务分支上已提交的候选改动。开发工作区存在未提交文件时，先由开发环节处理。验证不会代为提交业务代码，也不会推送或创建 MR。
- **编码测试**　默认只读。任务已获仓库读取权限时，配置 [`test_paths`](examples/repositories.toml) 并在编码测试节点开启写入，即可独立补充指定范围内的测试，无需给开发 Worker 增加写权限。用户明确禁写时仍为只读。测试文件由 SA 工具单独提交，测试命令在只读、禁网的 Docker 中运行，临时文件写入 `/tmp`。
- **VaC 测试**　在「测试资源」中登记 MuMu 和 Metro，准备好 `adb` 和兼容的 Android Dev Client。在[仓库测试方案](openspec/changes/establish-codex-superagent/repository-verification-plans/overview.human.html)中绑定设备、服务、包名和 Scheme。项目 Skill 可选，用来限定控件与动作。
- **项目知识**　交接后，在 Test 的「项目知识」选择仓库和公共领域，点击「构建并发布项目」。也可以先用「仅初始化领域」准备共享定义。选择 React 时，Builder 从元模型和带出处的 React 资料生成公共技术本体，再由独立会话结合仓库证据建立项目领域本体。技术本体按输入复用，项目术语无需设备映射。仓库方案双击 VaC 节点勾选「使用已发布的项目知识」。在验收清单为对应项设置 VaC 规格，再核对版本、操作与预期并启动。Tester 按需查询，SA 预检整批程序，执行并取证。见[独立维护与验收契约](openspec/changes/establish-codex-superagent/vac/implementation.ai.md#项目本体的首建与复用)。
- **视觉比对**　新建自定义 Agent 的 Skill，按需勾选截图、界面树、设备状态或日志。把节点接在VaC 测试之后并沿用其设备配置，即可对当前页面截图。两步各用独立的 Agent 会话和工具授权。点击、滑动由 VaC 驱动。
- **结果**　人工节点需勾选实际验收项并填写依据。任一节点执行异常会使整轮验证失败。点「重新验证」从编码测试开始，待定时须先补充说明。通过节点的证据共同覆盖全部确认项后，才显示「验证完成」。历史记录和原文可在验证页查看，无需启用 Trace。

## TypeScript 原型

旧原型沿用 `SAC_*` 环境变量，JSON 状态保存在项目的 `.sa/` 目录。Python 工作台单独使用 SQLite。以下 Node.js 命令用于旧原型。

### 运行旧版演示

需要 Node.js 22 或以上，使用 PowerShell 在本仓库目录执行。

```powershell
npm ci
npm run build
npm start
```

直接打开 `http://127.0.0.1:4310/`，无需随机访问密钥；重启后地址不变。旧 Node 原型与 Python 工作台均保留本机监听和 Host/Origin 检查。默认 `demo` 模式使用本地模拟 Agent，数据保存在 `.sa/demo`。

点击“演示任务”，SA 提问一次。填写回答后，原任务继续并显示本轮完成。关页后后台继续运行。Ctrl+C 退出后台。再次启动会保留任务与待答问题。执行中途退出的任务显示“待核对”，需要人工核对后处理，首版尚未提供自动重放功能。

### 原型连接 Codex

旧 Node 原型实现独立 Codex CLI 托管登录候选，使用 App Server 管理 Router / Worker 会话，未接入 SA 自有 SIWC 授权和续期。当前 Python 后台的 SIWC 实现与验证状态见上文；真实账号端到端联调仍待完成。

Windows 请将 `SAC_CODEX_BIN` 设为官方 CLI 包内的 `codex.exe` 完整路径。可以用下列命令查找独立 npm CLI 的二进制。

```powershell
Get-ChildItem "$env:APPDATA/npm/node_modules/@openai/codex" -Filter codex.exe -Recurse
```

在单独的 PowerShell 窗口中设置专用登录目录，然后执行官方登录。

```powershell
$env:CODEX_HOME = Join-Path (Get-Location) '.sa/codex-home'
codex login
```

在运行 SA 的窗口设置以下配置。将路径替换为上述查找结果。

```powershell
$env:SAC_MODE = 'codex'
$env:SAC_CODEX_BIN = 'C:/path/to/codex.exe'
npm start
```

原型子进程的 CODEX_HOME 固定为项目下 `.sa/codex-home`，真实任务数据在 `.sa/codex`。运行时只继承基础系统环境变量。CODING 凭据由后台保管。首版 Codex 会话使用 read-only、approvalPolicy=never，并关闭 shell 工具。Router 整理指令，Worker 输出结构化问题或结果，答复通过同一 thread 续办。

### 旧原型的验证与恢复

在仓库根目录运行 `npm run build` 和 `npm test` 检查 TypeScript 构建、状态与 HTTP 回归。这个版本在 Windows Chrome 验证过演示任务的提问和续办。同一张单后续收到的新指令会记录为原任务的系统消息，供人工核对。

旧原型使用 JSON 文件和 `server.lock` 目录锁。异常退出后若仍提示目录加锁，确认占用该数据目录的 Node 进程已退出，再清理遗留的 `server.lock`。
