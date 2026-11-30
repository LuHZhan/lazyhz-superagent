# LazyHz SuperAgent 信源与 Agent 后端行为增量

2026-11-26。ARCH-01、STATE-01、BACKEND-01、TRACE-01、RELATION-01、ROUTE-02 和下述修订后的 DELIVERY-01 已确认。首轮 Python 实现覆盖 CODING 受理、分派、本地问答与恢复；交付、Trace 和通用订阅的进展见 tasks.md。Router 只负责分发和必要的重新分派；Worker 负责 Task 内提问、结果和交付请求。ROUTE-01、CTX-01 与具体广播/退订机制仍为候选。

## ADDED Requirements

### Requirement: ARCH-01 统一信源入口

SA SHALL 将平台消息转换为保留来源身份、事件和 Thread 关联的统一事件。CODING SHALL 是可选信源；代码托管和回传渠道 SHALL 独立配置。

#### Scenario: 相同事项来自不同平台
- WHEN 两个信源出现同号事项
- THEN SA 按来源实例及稳定事项身份区分，不能因显示编号相同混入同一任务。

#### Scenario: 在 CODING 发起新指令
- WHEN 已核验的本人账号在监听范围内的开放 BUG 下发表评论，如 `@SA 帮我排查读档崩溃`
- THEN SA 识别正文开头的独立口令 `@SA`，受理后保留原评论身份与指令正文。同一条评论再次被轮询到时沿用已记录的受理结果。

### Requirement: BACKEND-01 分离角色和后端

SA SHALL 将 Agent 视为可识别的实体，区分 Router 的协调角色与 Worker 的执行角色。Assignment SHALL 记录 Task 和受派的 Worker 实体。执行适配器 SHALL 单独关联该 Worker 处理此 Task 的后端 Session。

首版 Router SHALL 使用 DeepSeek API。Worker 的适配器 SHALL 通过专用 Codex CLI 的 `codex app-server` 启动本地 App Server，经 stdio 驱动使用个人 Codex 订阅额度的原生会话。SA SHALL 分别管理两种后端的凭据与额度，并隔离桌面 Codex 配置。更换后端 SHALL NOT 假装恢复另一个后端的原生会话。

#### Scenario: Router 分派任务
- WHEN DeepSeek Router 返回结构化决定
- THEN SA 校验任务范围和权限后分派 Codex Worker，业务授权不由模型输出直接覆盖。

#### Scenario: 原 Worker 在 App Server 重启后继续回答
- GIVEN Task A 已委派给 Worker A，其在 localhost 提出的问题仍待用户回答
- WHEN App Server 重启，SA 核对任务状态并成功恢复原 Codex Session，用户回答该问题
- THEN SA 按原 Assignment 将答复投给 Worker A，在已恢复的 Session 中继续 Task A。

#### Scenario: 同一任务更换负责人
- WHEN SA 接受 Router 将 Task A 从 Worker A 重新分派给 Worker B 的决定
- THEN SA 更新 Assignment，并按新委派将之后的任务输入投给 Worker B，沿用 Task A 的业务身份与当前授权。

### Requirement: STATE-01 独立业务状态

任务、授权、待答问题、订阅和回传记录 SHALL 由 SA 保存，Codex 会话历史 SHALL 由 Codex 管理。

SA SHALL 按用户预设规则和已核验指令确定每个 Task 的 Authorization（任务授权）。Artifact（任务产物）SHALL 是该 Task 产生、可通过引用取回并核验的成果。

#### Scenario: 带推送限制的任务改派
- GIVEN 用户已在 Task A 的对话中明确“继续修，先别推”
- WHEN Task A 从 Worker A 改派给 Worker B
- THEN Task A 仍允许本地修复和验证，推送继续受限，直至该任务取得相应授权。

#### Scenario: 本地成果和结果说明
- GIVEN Worker 完成本地修复，提供修复提交的 SHA 及已保存的测试报告位置
- WHEN 在推送前核对该 Task 的产物
- THEN 可按引用取回并核验的提交和报告均为 Artifact。若仅收到“测试通过了”的文字，不能据此认定测试报告存在。

#### Scenario: Codex 会话恢复
- WHEN Worker 原生会话恢复成功
- THEN SA 仍核对任务和发送记录，不能据此认定评论已送达或推送获准。

### Requirement: RELATION-01 Task 与 Thread 多对多

SA SHALL 区分目标任务 Task 与信源讨论 Thread，并支持两者多对多关联。SA SHALL NOT 将同一 Thread 或 BUG 身份作为只能存在一个活动 Task 的依据。关联或订阅 SHALL NOT 本身授予执行权限；信息共享和行动目标遵循 ROUTE-02。

#### Scenario: 同一讨论中有不同目标
- WHEN 同一个 Thread 中已确定存在两个独立目标任务
- THEN SA 可以分别关联两个 Task，并保留各自的状态与授权，不因 Thread 相同而强制合并。

#### Scenario: 同一任务跨信源讨论
- WHEN 一个 Task 关联 CODING BUG 评论串、localhost 对话和 MR 讨论串
- THEN 各 Thread 保留独立来源身份，共同关联该 Task，不因新入口或执行会话恢复而复制任务。

### Requirement: ROUTE-02 信息可共享，行动须确定目标

SA SHALL 允许相关订阅任务共享其可见范围内的信息。行动指令 SHALL 确定对应的一个或多个 Task，并按各任务的授权与状态处理。能从上下文判断目标时 SHALL 直接处理，不要求用户重复确认或每次写 Task 编号；仍有歧义时 SHALL 暂停受影响行动，在选定渠道问一次。共享消息 SHALL NOT 自动给非目标任务扩权或恢复暂停任务。

#### Scenario: 共享补充信息
- WHEN 同一 Thread 上 A、B 两个相关订阅任务收到“问题只发生在 Android”的信息
- THEN 两者可以将该信息用于各自任务，共享本身不授予新的动作权限。

#### Scenario: 任务对话明确目标
- WHEN 用户在 A 的专属对话说“可以推送了”，上下文明确指向 A
- THEN SA 按既有身份、授权、状态和验证规则处理 A，不重复询问目标，B 的权限不变。

#### Scenario: 明确多个目标
- WHEN 用户在公共 Thread 中明确允许可识别的 A、B 两个任务推送
- THEN SA 分别核验这两个任务的条件，不将许可扩展到其他订阅任务。

#### Scenario: 公共讨论中目标有歧义
- WHEN 用户说“可以推送了”，讨论上下文与回复关系仍无法确定对应任务
- THEN SA 暂不执行这条指令，在选定渠道只问一次，答复后按确定目标续办，不向全部订阅任务自动发放许可。

### Requirement: TRACE-01 可选且可独立移除的执行轨迹

启用 Trace 时，观察模块 SHALL 按 Task 关联 Router API、业务调度与 Worker 公开事件，展示角色、执行回合与实际状态。在能判定历史缺失时 SHALL 标明缺口，认证信息 SHALL 不进入轨迹。SA 主程序 SHALL 可独立于 Trace 安装、启动、运行业务和恢复任务。

#### Scenario: 未安装 Trace 时跑通问答和恢复
- GIVEN SA 安装中没有 Trace 模块、轨迹存储或轨迹页面
- WHEN 用户通过 CODING 发起 BUG 任务，经分派后在 localhost 看到问题，SA 重启，用户回复
- THEN SA 根据业务记录和可恢复的 Worker 会话继续原 Task，同一问题只问一次，任务状态与授权遵循正常流程。

#### Scenario: 已启用的采集器中途失败或滞后
- WHEN SA 已保存用户答复，而 Trace 消费停滞或轨迹写入失败
- THEN SA 继续按该答复处理原任务，无须等待采集确认。轨迹缺口不触发重发、重新执行或请求用户再次回答。

#### Scenario: 用户刷新任务页面
- WHEN 已启用 Trace 且用户查看已执行任务的轨迹
- THEN 可读取已持久化轨迹，页面刷新不触发新的模型执行或重复外部操作。

### Requirement: DELIVERY-01 Worker 请求，SA 校验后执行

Worker SHALL 负责具体任务的提问、结果和交付请求；SA SHALL 校验身份、目标任务、授权、状态、验证及选定渠道后，经适配器执行并记录回执。Router SHALL 只负责分发及必要的重新分派，SHALL NOT 参与 Task 的具体事务。模型请求 SHALL NOT 自行扩权或绕过程序。

#### Scenario: 任务内提问或结果输出
- WHEN Worker 为已归属任务准备提问或结果，且通过 SA 校验
- THEN SA 按选定渠道执行发送并保存回执，无需 Router 改写或再做一次任务决策，同一问题只问一次。

#### Scenario: Worker 申请交付但推送受限
- WHEN Worker 请求推送或创建 MR，但用户未解除推送限制
- THEN SA 拒绝受限操作并保留本地改动，不因任务已完成或 Worker 请求而自动解禁。

#### Scenario: Router 暂不可用
- WHEN 已归属任务的输出满足现有授权、状态和交付条件
- THEN 输出不因 Router 不可用而额外等待；只有依赖重新分派的部分等待 Router。

#### Scenario: Turn 结束但任务尚未完成
- WHEN 一个 Turn 结束且 Task 仍有待办或待答问题
- THEN SA 保持任务真实状态，不自动结束 Task、重新委派或强制调用 Router。

#### Scenario: 已确认发送的结果不明
- WHEN 经校验的发送记录已经执行但回执不明
- THEN Outbox 按稳定发送标识核对远端，不重新生成回复或盲目重复发送。

## 候选行为（尚未批准）

- ROUTE-01：同任务普通补充信息直接进入 Worker 队列；未知归属或必要重新分派经过 Router；任务内授权变化由 Worker 理解并经 SA 校验。验收包括 Router 调用次数、重复投递、暂停/关闭和授权限制。
- ROUTE-02 的后续机制：分发原则已确认；具体广播调度、Worker 自主退订及交回 Router 的条件仍待决定。统一交付与对外回复按 DELIVERY-01 执行。
- CTX-01：按 Inline / Spill 保存摘要与可续读引用，保留完整指令和权限约束；Chain of Recall 沿关联 ID 读取。验收包括跨任务隔离、长文本续读、失效引用、预算及持久化恢复。
