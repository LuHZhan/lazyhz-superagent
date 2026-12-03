# LazyHz SuperAgent 信源与 Agent 后端行为增量

ARCH-01、STATE-01、BACKEND-01、TRACE-01、RELATION-01、ROUTE-02 和下述修订后的 DELIVERY-01 已确认。首轮 Python 实现覆盖 CODING 受理、分派、本地问答与恢复。2026-12-01 已实现 REPO-01 读写申请及 AUTH-02 的受控 Docker 执行，通过真实容器验收；Codex 动态工具仅通过模拟协议测试，宿主原生工具完整隔离仍暂缓。交付、Trace 和通用订阅进展见 tasks.md。Router 只负责分发和必要的重新分派；Worker 负责 Task 内事务。ROUTE-01、CTX-01 与具体广播/退订机制仍为候选。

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

### Requirement: AUTH-05 官方订阅授权与凭据保护

SA SHALL 默认使用本应用独立的 Sign in with ChatGPT 授权，校验本人身份及 ChatGPT plan usage 权限后，通过专用 App Server 使用本人订阅额度。桌面 Codex SHALL NOT 是认证或续期依赖。旧 CLI 托管登录仅在显式选择时使用；SA SHALL NOT 因 SIWC 失败而切换账号、读取桌面凭据或改用其他计费路径。

#### Scenario: 在官方页面首次授权
- WHEN 用户在 SA 发起登录，并由系统浏览器完成 OpenAI 官方授权回调
- THEN SA 校验 state、PKCE、ID token 的签名及身份字段、实际授予的订阅 scope 后才允许推理；身份登录成功但缺少订阅权限时仍不执行模型请求。

#### Scenario: 保护授权凭据
- WHEN SA 保存凭据或启动 App Server
- THEN 凭据保存在仓库外的受保护目录，Windows 使用当前用户 DPAPI 和 owner ACL，Unix 使用受限目录及文件权限；App Server 子进程仅取得所需 access token，refresh token 不进入该子进程。任何令牌不得进入模型输入、浏览器存储、日志或 Git。

#### Scenario: 首次注册在身份校验阶段失败
- GIVEN 有效授权回调已返回 issued client ID，但后续兑换或身份校验未通过
- WHEN 用户在同一主机继续该未完成注册
- THEN SA 复用保存的待完成注册标识，不再次创建同名应用；该标识不代表身份或订阅授权，完整校验成功前不得激活。已有活跃账号与显式新增账号不自动合并。

#### Scenario: 校验失败后的安全诊断
- WHEN 凭据响应或身份校验失败
- THEN SA 仅持久化白名单阶段及静态原因，重启可查看；不输出响应正文、token 或 claims。旧记录缺少证据时保持原因未知，禁止重放可能已轮换的 refresh token 补采诊断。

#### Scenario: 并发回合需要刷新同一授权
- WHEN 多个 Worker 同时遇到接近到期的同一组凭据
- THEN SA 串行刷新并原子保存最新令牌，后续回合读取最新结果；不得重复使用已经轮换的 refresh token，不得因轮换自动重放已经提交的任务输入。

#### Scenario: 换账号后恢复旧会话
- GIVEN 一个原生 Session 已绑定注册 client ID 和核验后的账号身份
- WHEN 当前授权与其绑定不一致或缺少绑定证据
- THEN SA 拒绝直接恢复该会话，保留业务任务与旧会话引用，不将旧上下文交给另一个账号。

#### Scenario: 授权失效、权限拒绝或额度限制
- WHEN OpenAI 明确返回 401、403、429 或对应的授权、政策、额度错误
- THEN SA 停止受影响授权的后续请求，保存任务及已提交回合的标识，提示用户处理；不得循环授权、自动换账号或计费路径、自动重放结果不明的输入，也不得把上述错误一律判为封号。

#### Scenario: 查看授权与退出
- WHEN 用户查看授权状态
- THEN SA 只显示本地安全摘要，不触发模型推理或泄漏令牌。
- WHEN 用户退出授权
- THEN SA 停止本地使用并尝试撤销远端可续期会话；远端撤销无法确认时明确提示，不宣称已完全断开远端访问。

#### Scenario: 本人确认限额可用后恢复
- GIVEN SA 因 `rate_limited` 暂停，本人已核对官方 Usage 并明确要求继续
- WHEN 提交与当前授权版本一致的恢复操作
- THEN SA 在注册、订阅范围和刷新状态有效时仅解除本地限额暂停，保留原 client ID 和凭据；不触发网络请求、不增加额度、不重放任务。过期版本、身份/政策暂停或未完成刷新不得解禁；原投递结果不明仍先核对。

#### Scenario: 区分实现与真实验收
- WHEN 模拟认证与 App Server 协议用例通过
- THEN SA 文档仅记录已验证的模拟行为；真实授权、模型权限、自然续期和撤销另行验收，不由官方提供接入文档推导“账号绝不受限或封禁”。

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

### Requirement: REPO-01 跨仓自动修复

进入代码修复阶段后，SA SHALL 按所属项目读取 `.sa/repositories.toml` 配置的自动修复仓库名单。Worker 确认需要修改另一个仓库时，SA SHALL 同时核对该名单和本 Task 当前授权。读取和写入 SHALL 分别核验，`write` 包含 `read`；自动读取范围由 `auto_read` 指定，未配置时沿用 `auto_repair`。列出仓库元数据 SHALL NOT 自动授予源码访问权限。

#### Scenario: 第二个仓库在自动修复范围内
- GIVEN 前端和后端均在本项目的自动修复名单内，用户只说「修这张 BUG」，此前也没有限定只能修改前端
- WHEN Worker 指出后端也需要修复并说明原因
- THEN SA 直接准备该 Task 的后端工作区，在任务面板显示仓库及纳入原因，无需再次提问。Docker 模式下为独立 clone，重试复用原工作区，关闭 Trace 后仍能查看原因。

#### Scenario: 第二个仓库在自动修复名单外
- GIVEN 后端仓库未获本项目的自动修复授权
- WHEN Worker 根据排查结果请求修改后端
- THEN Worker 在任务选定渠道说明原因并问一次。SA 等待用户明确同意，在此之前不为该仓新建可写工作区，也不写入已有工作区。重复请求或重启复用原问题。
- AND 用户明确允许本 Task 修改该仓，且仓库配置可用时，SA 创建或复用对应工作区，在面板记录原因；这次答复不会把仓库加入项目的常设自动修复名单。

#### Scenario: 用户要求只改前端
- GIVEN 前端和后端均在自动修复名单内，用户对这张任务明确要求「只改前端」
- WHEN Worker 确认必须修改后端
- THEN Worker 在任务选定渠道问一次。用户拒绝或尚未同意时，SA 保留原限制；用户明确允许这张任务改后端时，SA 核对配置后创建或复用其工作区，并在面板记录纳入原因。

#### Scenario: 从读取升级为修改需要批准
- GIVEN Task 已获后端读取权限，但不在自动修复范围内
- WHEN Worker 申请后端写入
- THEN SA 保留已有读取范围，结束当前 Turn 后保存原 Task 的待答问题；待用户批准再准备可写工作区和续办。拒绝或未回答 SHALL NOT 变更写入权限。

#### Scenario: 权限申请期间连接中断
- GIVEN SA 已保存 Worker 的 pending 仓库申请
- WHEN App Server 连接在确认当前 Turn 结束前中断
- THEN SA 保留申请，取得该原生 Turn 已结束的证据后恢复原请求；证据不足时保持待核对，不把未确认结束的工具请求直接当作已完成任务输出。

#### Scenario: 用户在拒绝后给出新指令
- GIVEN 某仓权限申请此前被拒绝，原 Task 的限制仍生效
- WHEN SA 受理同一 Task 的更新指令，Worker 据此再次请求该仓
- THEN SA 按新的可信指令和当前范围重新核对授权；不因旧拒绝永久阻断，也不把 Worker 重复旧申请视为用户改变决定。

### Requirement: AUTH-02 运行时落实工作区隔离

SA SHALL 按 Task 的有效授权向 WorkerRuntime 提供工作区范围，WorkerRuntime SHALL 在实际文件和命令执行位置落实隔离。首版 Docker 路径 SHALL 按 Task、仓库准备独立 clone，并按仓分别只读或可写挂载。恢复、权限变化、工具执行和结果保存 SHALL NOT 依赖 Trace。

此要求当前验收范围为受控工作区工具和容器内项目进程；宿主 Codex 原生工具是否可以旁路访问其他资源仍暂缓验证，SHALL NOT 因 Docker 测试通过就宣称完整 Worker 已隔离。

#### Scenario: 代码已准备但容器尚不可用
- GIVEN 已获准的独立 clone 准备完成
- WHEN 本地镜像缺失或容器实际配置无法通过核对
- THEN SA 保存准备失败原因，不将工作区标为 `ready`；只有代码与容器都准备并核对成功后才进入就绪状态。

#### Scenario: 两任务使用相同容器内路径
- GIVEN Task A 和 Task B 使用同一仓库，Task A 另有一个只读参考仓库
- WHEN 两任务执行代码，Task A 尝试写入只读仓库或读取 B 的工作区
- THEN 各 Task 使用独立宿主代码目录，A 的修改不影响 B；只读写入失败，B 的工作区和 SA 管理目录未挂入 A 的容器。

#### Scenario: 工具不能扩大系统权限
- WHEN Worker 提交文件操作或命令参数
- THEN SA 依据绑定的 Task/Turn、仓库 ID 和有效授权执行，拒绝任意宿主目录、额外挂载和路径越界。固定文件工具拒绝 `.git` 与符号链接穿越；项目命令以非 root 运行，根文件系统只读，禁止提权与联网，不能使用宿主 Docker socket。

#### Scenario: 恢复或改变挂载权限
- GIVEN 已存在 Task 容器和未提交的源码改动
- WHEN SA 重启后续办，或有效挂载及读写权限改变
- THEN SA 核对实际容器归属、镜像、资源和安全配置；一致时复用，不一致时停止旧容器并重建，保留源码。归属不匹配时拒绝删除，不仅凭 manifest 操作其他容器。

#### Scenario: 命令超时或任务停止
- GIVEN 命令启动了会继续写文件的子进程
- WHEN 执行超时或任务停止
- THEN SA 停止该 Task 的容器进程，保存实际状态和已有改动；不能仅结束宿主 Docker 客户端就宣称子进程已终止。

#### Scenario: 操作结果持久化与恢复
- WHEN 工作区工具已执行并保存结果，随后 SA 或页面重启
- THEN 可查询原 Task 的真实结果及退出码，按 Task、本轮运行及调用 ID 识别重复操作；同一轮重复调用不盲目重放，不同轮相同调用 ID 不误用旧结果。结果不明时保留待核对，不依赖 Trace 推断成功或自动重做。

#### Scenario: 缺少镜像或存在旧 worktree
- WHEN 选择的环境镜像在本机不存在，或原 Task 仍绑定旧 worktree
- THEN SA 明确说明阻塞，不静默拉取镜像，不自动移动旧源码或把共享 Git 元数据挂入容器；用户可准备镜像或建立使用独立 clone 的新任务。

## 候选行为（尚未批准）

- ROUTE-01：同任务普通补充信息直接进入 Worker 队列；未知归属或必要重新分派经过 Router；任务内授权变化由 Worker 理解并经 SA 校验。验收包括 Router 调用次数、重复投递、暂停/关闭和授权限制。
- ROUTE-02 的后续机制：分发原则已确认；具体广播调度、Worker 自主退订及交回 Router 的条件仍待决定。统一交付与对外回复按 DELIVERY-01 执行。
- CTX-01：按 Inline / Spill 保存摘要与可续读引用，保留完整指令和权限约束；Chain of Recall 沿关联 ID 读取。验收包括跨任务隔离、长文本续读、失效引用、预算及持久化恢复。
