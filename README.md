# Super-agent-codex

SAC 是面向个人的本地 Agent 工作台。当前 0.1.0 实现首轮信道原型，包括任务列表、任务对话、等待与续办、持久化记录，以及 CODING / Codex 适配器。

## 运行演示

需要 Node.js 22 或以上，使用 PowerShell 在本仓库目录执行。

```powershell
npm ci
npm run build
npm start
```

打开终端输出的完整 `http://127.0.0.1:4310/#...` 链接。随机访问令牌由页面保存在当前标签页的 sessionStorage 中。服务重启后使用新链接进入。默认 `demo` 模式使用本地模拟 Agent，数据保存在 `.sac/demo`。

点击“演示任务”，SAC 提问一次。填写回答后，原任务继续并显示本轮完成。关页后后台继续运行。Ctrl+C 退出后台。再次启动会保留任务与待答问题。执行中途退出的任务显示“待核对”，需要人工核对后处理，首版尚未提供自动重放功能。

## 连接真实 Codex

本版实现独立 Codex CLI 托管登录候选，使用 App Server 管理 Router / Worker 会话。产品计划中的 SAC 自有 Sign in with ChatGPT 授权页面与续期仍待实现。真实账号端到端联调仍待完成。

Windows 请将 `SAC_CODEX_BIN` 设为官方 CLI 包内的 `codex.exe` 完整路径。可以用下列命令查找独立 npm CLI 的二进制。

```powershell
Get-ChildItem "$env:APPDATA/npm/node_modules/@openai/codex" -Filter codex.exe -Recurse
```

在单独的 PowerShell 窗口中设置专用登录目录，然后执行官方登录。

```powershell
$env:CODEX_HOME = Join-Path (Get-Location) '.sac/codex-home'
codex login
```

在运行 SAC 的窗口设置以下配置。将路径替换为上述查找结果。

```powershell
$env:SAC_MODE = 'codex'
$env:SAC_CODEX_BIN = 'C:/path/to/codex.exe'
npm start
```

SAC 子进程的 CODEX_HOME 固定为项目下 `.sac/codex-home`，真实任务数据在 `.sac/codex`。运行时只继承基础系统环境变量。CODING 凭据由后台保管。首版 Codex 会话使用 read-only、approvalPolicy=never，并关闭 shell 工具。Router 整理指令，Worker 输出结构化问题或结果，答复通过同一 thread 续办。

## CODING 联调配置

适配器按现有公开文档实现，目标团队的返回结构、分页和富文本评论尚待真实接口核验。无法识别的响应会显示错误，保留已接收任务。联调前提供一个项目、本人账号 ID、两位处理人 ID，以及项目中全部关闭状态 ID。

```powershell
$env:CODING_ENDPOINT = 'https://e.coding.net/open-api'
$env:CODING_PROJECT = 'your-project'
$env:CODING_AUTHOR_ID = 'your-user-id'
$env:CODING_ASSIGNEE_IDS = 'user-id-1,user-id-2'
$env:CODING_CLOSED_STATUS_IDS = 'closed-status-id'
$env:CODING_TOKEN = '<通过本机安全方式设置>'
# 使用项目令牌时另设 CODING_USERNAME，后台采用 Basic 认证。
npm start
```

先启动监听，再由指定账号在范围内真实 BUG 下发出纯文本 `@SAC 请排查……`。首次监听跳过历史指令，后续全量扫描范围内 BUG 评论以补读离线指令。失败会退避重试。后台仅开放本地问答，CODING 评论写回和 MR 交付安排在后续迭代。

## 当前验证与限制

- 构建和状态回归测试可通过 `npm run build`、`npm test` 执行。
- 演示模式已在 Windows Chrome 验证任务创建、一次提问、回复后在原任务完成。
- 同一评论 ID 去重、待答状态重启恢复和重复回复拒绝已有自动化测试。
- 默认 3 个普通执行名额，人工续办允许总并发达到 4 个。
- 后续新 `@SAC` 指令当前记入原任务系统消息供人工核对，完整语义范围变更待完善。
- 真实 CODING 评论、独立订阅登录与 Worker 恢复需要联调。测试通过项与演示结果分别记录。
- 单进程 JSON 状态文件使用临时文件加原子替换，目录锁避免双实例。异常强杀遗留 `server.lock` 时，确认原进程已退出后删除该锁文件。
- 本版先提供问答与只读分析。BUG 工作区、代码修复、MR、Outbox、源渠道问答开关属于后续交付范围。

人类方案见 [overview](openspec/changes/establish-codex-superagent/overview.md)，工程方案见 [design](openspec/changes/establish-codex-superagent/design.md)。
