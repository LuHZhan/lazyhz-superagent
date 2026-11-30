---
status: accepted
---

# LazyHz SuperAgent 的个人本地运行与执行后端

## 2026-11-30 项目命名

项目定名为 **LazyHz SuperAgent**，简称 **SA**，仓库名为 `lazyhz-superagent`。项目负责跨信道的任务编排，Codex 是首版 Worker 的执行后端。CODING 用户指令以 `@SA` 开头。

## 2026-11-25 修订

BASE-02 已被用户明确修订：首版 Router 使用 DeepSeek API，Worker 使用 Codex App Server + 本人订阅额度。DeepSeek API 单独认证和计费；SA 继续独立于桌面 Codex 配置。角色、运行时与模型供应商分别建模，SA 保存任务、授权、订阅和回传记录，Codex 保存其会话历史。该取舍允许 Router 轻量独立演进，同时保留 Worker 的编码执行能力；代价是维护两类接入及统一轨迹适配。

本次只更新架构图与文档。2026-11-12 已授权的旧原型保留；新结构尚未实现。以下 2026-11-02 内容是原始决定的历史记录，其中“Router 和 Worker 都由 Codex 承担”和“尚未授权编写实现代码”不再描述当前整体项目状态。当前范围见 [overview](../../openspec/changes/establish-codex-superagent/overview.md)。

2026-11-02：用户确定系统个人本地运行，使用本人 Codex 订阅额度，Router 和 Worker 都由 Codex 承担；参考 dsh-superagent，但不要求以 dsh 为运行宿主。订阅接入需遵守官方认证方式和额度限制，这一决定不表示任何特定 SDK 或接口已验证可用。

系统必须具备在预设授权范围内主动发现并启动工作的能力。仅持续跟进用户明确交办的任务，与用户现有 Codex 使用体验重叠，不能满足本项目的主要诉求。

## 待确定

- 主动发现的信息来源与工作范围。
- 无需再次确认即可执行的动作边界。
- 具体接入接口、并发策略、持久化与恢复方案。

当前处于需求与设计讨论阶段，尚未授权编写实现代码。
