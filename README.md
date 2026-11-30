# LazyHz SuperAgent

LazyHz SuperAgent（简称 **SA**，仓库名 `lazyhz-superagent`）是面向个人的本地 Agent 工作台。在 CODING 的 BUG 单下发出 `@SA 请排查……` 是首版约定的任务入口。

目标架构中，Router 使用 DeepSeek API，负责分发和必要的重新分派。SA 用 Assignment 记录每个 Task 由哪个 Worker 实体负责。首版执行适配器通过专用 Codex CLI 启动 App Server，使用个人订阅额度运行 Worker 会话。Worker 负责具体任务的提问、结果和交付请求，SA 校验后经适配器执行。CODING 经统一信源管线接入。SA 保存业务状态并据此续办任务，可选的 Trace 模块提供本地执行轨迹回看。详见[人类概览](openspec/changes/establish-codex-superagent/overview.md)、[技术设计](openspec/changes/establish-codex-superagent/design.md)和[模块流转图](public/architecture.html#module-flow)。

**目标后台与后续自研 Worker Harness 采用 Python。** 首版由 Python 通过 App Server 驱动 Codex Worker，Codex 负责每个 Turn 内的模型与工具循环。后续需要直接调整循环策略时，可另接自研 Python Harness。

## 运行 Python 首轮信道

在仓库根目录使用 Python 3.11 或更高版本。演示模式只用标准库和模拟 Agent，可直接验证同一个任务的提问、重启和续办。

```powershell
python -m sa --mode demo --open
```

在工作台创建一张演示 BUG。看到问题后按 Ctrl+C 关闭后台，再运行同一命令，打开新的访问链接并回复。结果会引用你刚输入的材料。演示与真实任务默认分别保存在 Windows 当前用户的 `%LOCALAPPDATA%\LazyHzSuperAgent\demo` 和 `live` 目录，SQLite 持久化任务和问题。`--data-dir` 可选择独立数据目录，`--port` 可避开已运行的工作台。

要演示同一张 BUG 对应两个 Task，沿用同一 BUG 编号，再提交一条演示指令，如「另建任务：排查加载时间过长」。此后若模拟 Router 询问一条新指令属于哪个任务，可直接回复列出的 Task ID。真实模式由 DeepSeek Router 理解自然语言。

### 接入真实平台

1. 在本机配置 `DEEPSEEK_API_KEY`，按下文「CODING 联调配置」设置项目和只读访问凭据。Router 默认使用 `deepseek-flash`，可用 `SA_DEEPSEEK_MODEL` 指定模型。
2. 把 `SA_CODEX_BIN` 设为独立 Codex CLI 可执行文件的绝对路径。Windows 可用下面的命令查找独立 npm 安装，再登录 SA 专用目录。

```powershell
$env:SA_CODEX_BIN = (Get-ChildItem "$env:APPDATA/npm/node_modules/@openai/codex" -Filter codex.exe -File -Recurse | Select-Object -First 1).FullName
python -m sa --login
python -m sa --mode live --open
```

3. 开始监听后，由本人在指定项目、分给两名指定处理人之一的开放 BUG 下发 `@SA 请排查读档崩溃`。面板中遇到真正需要补充的材料时，直接在原任务回答。默认每 60 秒轮询一次，普通执行名额由 `SA_WORKERS` 设置，默认 3 个，人工答复另有 1 个名额。

此入口使用单独的 CLI 托管订阅登录。默认 Codex 状态目录为 `%LOCALAPPDATA%\LazyHzSuperAgent\codex-home`，可用 `SA_CODEX_HOME` 指定 SA 专用目录。DeepSeek 和 CODING 凭据只供各自适配器使用。真实 BUG、本人订阅推理和凭据续期仍需联调，SA 自有 Sign in with ChatGPT 授权属于另一条接入路径。首轮只读排查及本地问答，代码修复和 MR 留待下一轮。

### CODING 联调配置

适配器按现有公开文档实现，目标团队的返回结构、分页和富文本评论尚待真实接口核验。无法识别的响应会显示错误，保留已接收任务。联调前提供一个项目、本人账号 ID、两位处理人 ID，以及项目中全部关闭状态 ID。

在项目根目录打开或新建 `.env.local`，把 CODING 个人访问令牌填在等号右侧并保存。此文件是本机明文配置，Git 已忽略它。

```dotenv
CODING_TOKEN=
```

Python 后台和本地核对脚本 `.sa/check_coding.py` 都按这个顺序取个人令牌：先用当前进程中非空的 `CODING_TOKEN`，其次用 `.env.local` 中的值，最后读取 Windows 当前用户的 DPAPI 密文 `.sa/coding-token.dpapi`。偏好加密保存时，可在项目根目录运行 `python -m sa --save-coding-token`。

`.env.local` 当前只读取 CODING 个人令牌。下列连接参数仍通过 PowerShell 设置。使用 CODING 项目令牌进行 Basic 认证时，另在环境中显式设置 `CODING_USERNAME` 和 `CODING_TOKEN`。旧 Node.js 原型沿用环境变量。

```powershell
$env:CODING_ENDPOINT = 'https://e.coding.net/open-api'
$env:CODING_PROJECT = 'your-project'
$env:CODING_AUTHOR_ID = 'your-user-id'
$env:CODING_ASSIGNEE_IDS = 'user-id-1,user-id-2'
$env:CODING_CLOSED_STATUS_IDS = 'closed-status-id'
```

配置变量后按对应版本的命令启动。由指定账号在范围内真实 BUG 下发出纯文本指令，如 `@SA 请排查读档崩溃`。首次监听跳过历史指令，后续扫描补读离线期间的指令。失败会退避重试。当前问答在 localhost，CODING 评论写回和 MR 交付安排在后续迭代。

轮询按处理人筛选 BUG，范围内每张 BUG 仍需读取完整评论列表并按来源评论 ID 去重。因此，评论多的项目每次扫描可能超过 60 秒。新指令先保存到 SQLite，由后台依次判断任务归属。即使上一条指令仍在等待 DeepSeek，下一条指令也可以受理。

### Python 首轮验证与限制

本地回归覆盖评论去重、问题与答复的关联、后台重启后续办，以及原生 Turn 的只读核对。测试通过模拟平台响应验证协议行为。真实 BUG、个人订阅和凭据续期待联调。

任务暂停时可以在原问题下保存答复。若 Worker 的上一回合显示「待核对」，后续输入也会保留。有原生回合记录时，可点击「核对原会话」查询结果，确认后再继续处理。

从仓库根目录运行：

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

### Python 源码导航

`python -m sa` 从 [命令行入口](sa/__main__.py) 启动，[Application](sa/app.py) 根据 `demo` 或 `live` 模式组装后台。浏览器通过 [本地 HTTP 接口](sa/web.py) 读取任务并提交答复。

| 想改的行为 | 代码位置 |
| --- | --- |
| 从 CODING 读取评论、把外部输入转成 Trigger | [信源与接入管线](sa/sources/) |
| 保存任务、安排执行名额、重启后续办 | [任务服务、调度与存储](sa/tasks/) |
| 判断新指令归入哪项 Task | [Router 接口与 DeepSeek 实现](sa/routing/) |
| 启动或恢复 Codex 会话，接入另一种 Worker 实现 | [WorkerRuntime 接口与执行适配器](sa/workers/) |

## TypeScript 原型

旧原型沿用 `SAC_*` 环境变量，JSON 状态保存在项目的 `.sa/` 目录。Python 工作台单独使用 SQLite。以下 Node.js 命令用于旧原型。

### 运行旧版演示

需要 Node.js 22 或以上，使用 PowerShell 在本仓库目录执行。

```powershell
npm ci
npm run build
npm start
```

打开终端输出的完整 `http://127.0.0.1:4310/#...` 链接。随机访问令牌由页面保存在当前标签页的 sessionStorage 中。服务重启后使用新链接进入。默认 `demo` 模式使用本地模拟 Agent，数据保存在 `.sa/demo`。

点击“演示任务”，SA 提问一次。填写回答后，原任务继续并显示本轮完成。关页后后台继续运行。Ctrl+C 退出后台。再次启动会保留任务与待答问题。执行中途退出的任务显示“待核对”，需要人工核对后处理，首版尚未提供自动重放功能。

### 原型连接 Codex

本版实现独立 Codex CLI 托管登录候选，使用 App Server 管理 Router / Worker 会话。产品计划中的 SA 自有 Sign in with ChatGPT 授权页面与续期仍待实现。真实账号端到端联调仍待完成。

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
