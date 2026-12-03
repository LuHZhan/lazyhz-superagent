# LazyHz SuperAgent

面向个人的主动式工作助手。这里记录讨论中已经明确的领域用语，不规定技术实现。

## Language

**LazyHz SuperAgent（SA）**：
面向个人的本地 Agent 工作台，跨信道接收请求，在预设授权范围内分派和持续推进任务。项目简称 SA，仓库名为 `lazyhz-superagent`，CODING 评论中的触发口令为 `@SA`。

**Agent（智能体）**：
SA 能识别、能按职责与之协作的实体。Router 和 Worker 是 Agent 在系统中承担的两种角色。Agent 表示由谁负责，Session 保存它执行时的上下文，运行时提供具体的执行能力。

**Router**：
负责理解事件归属、任务分发和必要重新分派的 Agent 角色，不参与单个 Task 的具体事务。
_Avoid_：将 Router 与保存状态、执行调度的全部基础设施混为一谈，或默认每个执行回合都必须由 Router 决定下一步。

**Worker**：
承担执行角色的 Agent 实体。SA 通过 Assignment 将 Task 委派给具体的 Worker。它负责该任务的提问、结果和交付请求，保有自己的执行身份和会话关联。
_Avoid_：将 Worker 的一次执行等同于任务的完整生命周期。

**Scheduler（任务调度器）**：
SA 中依据任务状态、队列和并发名额安排执行时机的程序组件。
_Avoid_：与判断任务归属和分派的 Router 混同，或作为另一个 LLM Agent。

**Task（任务）**：
SA 持续管理的一项工作，具有目标、授权范围和处理状态。任务的身份不依赖某个外部 BUG 单、事项消息串或模型执行会话，跨入口交流或执行会话恢复不自动产生新任务。
_Avoid_：将 Task 等同于 BUG 单、Thread、单条 Trigger 或 Worker Session；首版按 BUG 管理任务不表示任务只能来自 BUG 单。

**Authorization（任务授权）**：
根据用户预设规则和已核验的指令，某个 Task 当前获准执行的动作及其范围。更换负责的 Worker 后，仍按该 Task 的有效授权执行。
_Avoid_：将账号登录、运行时权限或模型的建议当作用户对任务的许可。

**Artifact（任务产物）**：
某个 Task 产生、可以通过引用取回并核验的工作成果，例如本地修复提交或已保存的测试报告。
_Avoid_：仅凭一句结果说明认定产物存在，或把推送成功当作产物成立的前提。

**SAD**：
Super-agent 的 DeepSeek 版本，特指参考项目 dsh-superagent-prototype。

**Source（信源）**：
SA 接收消息或变化的来源，例如 CODING BUG 评论及 localhost 输入。
_Avoid_：将 Source 当作代码仓库，或把收到事件等同于获得执行授权。

**SourceAdapter（信源适配器）**：
把一种 Source 接到 SA 的输入组件。它读取或接收该来源的消息，映射事件、发送者和所属讨论串，形成统一的 Trigger，交给公共接入管线。

**Thread（事项消息串）**：
一个信源内可独立识别的一条讨论串，例如一张 BUG 的评论串、一个 IM 话题或一个 MR 讨论串。Thread 标识消息发生在哪里，即使 SA 只收到其中一条评论也能引用它。Task 与 Thread 多对多关联，跨信源的 Thread 各自保留身份。
_Avoid_：与操作系统线程、Codex 执行会话混淆，将一个 Thread 限定为一个 Task，将跨信源消息合称一个 Thread，或每收到一条评论就创建新的 Thread。

**Trigger（触发事件）**：
从信源接收并转换为统一格式的一次消息或变化，保留来源、发送者及所属 Thread 的关联；例如一条指令、一次补充材料或 BUG 状态变化。
_Avoid_：将事件到达等同于必须创建任务、调用 LLM 或获得新的执行授权；事件也可以被过滤、用于更新状态或送入已有任务。

**Subscription（订阅关系）**：
Task 与 Thread 之间可多对多建立的持续接收关系；用于将后续事件送往订阅任务的执行者。订阅表达持续接收意图，仅供历史查阅的关联不自动构成订阅。
_Avoid_：把订阅等同于动作授权、每条事件都必须启动执行，或仅绑定一次临时执行会话；具体投递和广播策略由路由规则另行规定。

**Assignment（任务委派）**：
记录哪个 Worker 实体负责哪个 Task。原 Worker 恢复会话继续工作时沿用原委派。把同一任务交给另一个 Worker 时更新委派关系。
_Avoid_：将 Assignment 当作 Agent、Router 内部的能力或任务本身；补充一条消息不等于重新委派。

**Session（执行会话）**：
某个 Agent 执行时保留的上下文及交互历史；Worker Session 指 Worker 的执行会话，任务可以在会话恢复或更换后继续存在。
_Avoid_：与 Source 的 Thread 或 BUG 任务身份混同。

**Turn（执行回合）**：
Session 中的一轮处理，可以包含多次模型请求与工具调用。
_Avoid_：等同于一次模型请求、完整 Task，或必须向 Router 汇报的固定节点。

**Trace（执行轨迹）**：
按 Task 关联、供人回看的可观察事件序列，例如分派、提问、收到答复和继续执行。Trace 是独立的可选观察能力，SA 依据自己的业务记录运行和恢复任务。

**Outbox（待发箱）**：
SA 对外消息的发送记录集合，记录哪些结果待发送、已发送或仍需核对。
_Avoid_：将进入 Outbox 当作已经送达平台。

**Delivery Receipt（投递回执）**：
接收平台确认的消息投递结果，例如已创建评论的 ID。
_Avoid_：把平台接收当作用户已读、任务完成，或把本地待发送记录当作回执。

**Channel（回传通道）**：
向目标讨论或对话发回消息的通道，例如回复 CODING BUG 评论串或 localhost 任务对话。
_Avoid_：与覆盖接收和回传两端的广义“信道闭环”混淆。

**ChannelAdapter（信道适配器）**：
面向发送端的适配组件，将 SA 已核准的消息投递到选定的 Channel，并返回发送结果。例如向 CODING 发表评论成功后，返回该评论 ID 作为投递回执。

**开发主分支（Development base branch）**：
用户持续开发新需求并整合修改的个人开发分支；SA 修复工作的分支基线及 MR 目标应指向它。
_Avoid_：默认等同于仓库默认分支、main、master 或发布分支；具体分支名称与基线版本另行配置。
