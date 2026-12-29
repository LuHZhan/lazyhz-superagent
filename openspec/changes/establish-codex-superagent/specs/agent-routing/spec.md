# LazyHz SuperAgent 信源与 Agent 后端行为增量

ARCH-01、STATE-01、BACKEND-01、TRACE-01、RELATION-01、ROUTE-02 和下述修订后的 DELIVERY-01 已确认。首轮 Python 实现覆盖 CODING 受理、分派、本地问答与恢复。2026-12-01 已实现 REPO-01 读写申请及 AUTH-02 的受控 Docker 执行，通过真实容器验收；2026-12-02 又通过真实 Codex Worker 的双仓 dynamicTools 读取、修改、执行、只读拒写、申请升级与原任务跨进程续办。2026-12-03 已实现 Worker 权限意图、SA 持久化与独立读写核验，固定语义结果下的三个双仓真实 Docker 场景通过。本人重新授权后，真实 Codex 的三个权限场景与原会话跨进程续办已通过，见 [design](../../design.md#permission-intent)。限额中断经本人确认和只读核对后显式续办，旧记录保留；自然续期成功仍待验收，宿主原生工具完整隔离仍暂缓。交付、Trace 和通用订阅进展见 tasks.md。Router 只负责分发和必要的重新分派；Worker 负责 Task 内事务。ROUTE-01、CTX-01 与具体广播/退订机制仍为候选。

## ADDED Requirements

### Requirement: D3 Worker 调度并发

SA SHALL 允许不同 Task 的就绪回合并行执行，调度器不得因运行中的 Worker 数量达到固定名额而暂停领取。Task 的领取须保持原子性，同一 Task 只允许一个活动回合。多个回合同时就绪时，人工答复后的续办优先于普通输入，同优先级按入队顺序领取。Trace 仍记录入队与领取事件。

#### Scenario: 普通任务与人工续办并行
- GIVEN 五个不同 Task 的普通回合均已就绪
- WHEN Scheduler 领取这些回合，且另一个 Task 收到人工答复
- THEN 五个普通回合均可在前序回合完成前开始执行，人工续办也可在这些回合运行期间被领取。

#### Scenario: 线程启动资源不足
- WHEN 宿主暂时无法启动新的 Worker 线程
- THEN SA 保留尚未领取的输入并在资源可用后重试，且不得将该输入提前标为已领取。

### Requirement: UI-03 本地真实 Worker 交互

SA SHALL 在 `worker` 和 `live` 工作台提供本地真实 Worker 入口。本人明确新建任务时，SA SHALL 核对仓库项目和 Worker 类型，持久化统一输入，由 LocalRouter 直接分派。默认 Codex Worker 复用 SA 独立授权、工作区权限与 Docker 执行，不读取桌面 Codex 登录缓存。独立 `worker` 模式不启动 CODING 或 DeepSeek。

实现与验证状态（2026-12-03）：本地入口和下述业务行为已实现，HTTP/Git 程序回归通过。真实 4311 页面已完成创建、web 修复与工具展示，答复已进入原任务；续办遇到 `rate_limited` 后按本人选择保持暂停，正式批准后的真实执行仍待完成。此状态不修改下述要求，也不表示完整真实闭环已通过。[证据](../../design.md#local-worker-workbench)

2026-12-04 本地访问修订：工作台与 Trace SHALL 支持不带随机访问密钥的本地 URL，SHALL NOT 生成或要求工作台 Bearer 凭据。服务 SHALL 保留 loopback 监听和 Host/Origin 检查。当前不提供本地用户认证；本地输入的 owner 是部署约定，不是操作人身份验证。任务授权、仓库权限、CODING 作者验证和 SIWC 授权 SHALL 保持原规则。

#### Scenario: 直接打开工作台与 Trace
- GIVEN SA 在 `127.0.0.1` 启动，Trace 扩展已安装并启用
- WHEN 用户直接打开工作台或 `/trace?task=<Task ID>`，没有本地访问密钥或 Authorization 请求头
- THEN 页面可以读取对应业务和轨迹数据；同一端口的后台重启后仍可使用原 URL，不要求重新领取密钥。Trace 的查询保持只读。

#### Scenario: 在任务页新建普通任务
- GIVEN 当前工作区允许创建本地任务
- WHEN 用户在 Chat、Test 或 Trace 点击侧栏「新建」
- THEN 打开工作台「新建任务」使用的表单。取消后保留原任务及当前标签。
- AND 创建成功后进入新任务的 Chat。填写的验收条件仅保存为草稿，启动测试仍需开发交接。

#### Scenario: 从侧栏打开当前任务
- GIVEN 工作台已有任务
- WHEN 用户选择侧栏「当前任务」
- THEN 返回当前或上一次查看的任务，恢复上次打开的 Chat、Test 或 Trace。没有有效任务记录时，打开最后一条消息时间最近的任务。
- AND 同一浏览器标签页按任务记住选择。刷新任务页或从侧栏任务列表切换回来时沿用该选择。首次查看或原标签不可用时回到 Chat。
- AND 显式进入某个标签时按指定目标打开。恢复页面不会启动 Worker 或验证。

#### Scenario: 在选中的任务内打开 Trace
- GIVEN 工作台已选中任务，Trace 扩展已安装并启用，页面处于真实数据模式
- WHEN 用户使用任务顶部的切换器选择「轨迹」
- THEN 展示当前 Task 实际采集的统计、阶段时间线、事件详情和相关活动。切回 Chat 保留原对话和草稿，切换 Task 不串用轨迹。扩展不可用时任务对话可独立工作。

#### Scenario: 在 Chat 中查看任务仓库
- GIVEN 当前 Task 有已记录的仓库请求
- WHEN 用户首次打开该任务或从另一任务切换过来
- THEN 任务仓库区域默认展开，每行仅显示仓库名和状态。展开单个仓库后，展示实际申请及授权、当前指令范围、工作区类型、分支和完整工作区路径中已有的字段。后台轮询更新不关闭同一任务中已展开的仓库行。

#### Scenario: 保留本地来源限制
- WHEN 请求 Host 不匹配服务地址和端口，或 API 请求携带的 Origin 与服务 origin 不一致
- THEN SA SHALL 拒绝该请求；移除访问密钥不得改变本机监听地址或允许跨来源请求。

#### Scenario: 创建任务时查看项目仓库
- GIVEN 本地工作台已配置多个项目及其仓库职责
- WHEN 用户在快速创建或详细创建中选择项目，或切换到另一个项目
- THEN 清单显示当前项目的仓库名称、角色和职责。打开详细创建时沿用快速创建选中的项目。
- AND 新建表单沿用首页草稿，以指令首行生成可编辑的标题。验收条件按非空行计数，收起后仍随任务提交。取消保留首页草稿，成功后清空。
- AND 仓库清单仅供查看。提交任务时只指定项目，Worker 按需申请仓库，SA 按既有规则核对权限。

#### Scenario: live 同时处理 CODING 与本地任务
- GIVEN `live` 工作台已接入 CODING 并具备本地新建条件
- WHEN 用户在同一工作台批准一项 CODING 缺陷并新建一项本地任务
- THEN CODING 使用 DeepSeek Router 和信源绑定项目。本地任务使用 LocalRouter 和用户选择的项目，分派过程不调用 DeepSeek。两类任务使用同一任务列表，按信源筛选。
- AND 服务重启后，路由澄清仍按任务的初始来源分派，给 Worker 的回复继续原会话。缺少 Docker 或可选项目时关闭本地创建入口，保留已接入的 CODING 审批。

#### Scenario: 从本地创建真实任务
- GIVEN `worker` 或 `live` 已启用 Docker，当前配置中存在有仓库的项目
- WHEN 本人通过 localhost 入口选择项目并提交新任务，且本地来源检查通过
- THEN SA 创建唯一 Task、保留输入与来源关联，调度真实 Worker；页面明确标示真实执行和已授权订阅。不存在的项目、来源检查失败或缺失必要工作区配置不得开始该任务。

#### Scenario: 重复提交与内容冲突
- WHEN 客户端因响应丢失重试相同来源实例、事件 ID 和内容
- THEN SA 返回原任务，不重复派发。相同事件 ID 携带不同已接受内容时 SHALL 拒绝，而不是静默替换任务或授权文字。

#### Scenario: 查看、回答与批准原任务
- WHEN Worker 产生问题、仓库权限申请或执行结果
- THEN 工作台从同一业务数据库展示相应记录；本人答复和批准绑定原 Task 及问题，SA 核对权限后继续原任务和执行会话。关闭网页不结束后台，正常重启保留原问题和会话引用，结果不明不得自动重放。

#### Scenario: 区分业务进度和完整轨迹
- WHEN 用户在工作台查看执行过程
- THEN 页面约每 2 秒刷新业务对话、状态、授权及最近 30 条工作区操作的状态和结果，SHALL NOT 将其描述为逐字输出、完整 Codex 原生事件或完整 Trace。不同数据目录的记录不自动同步；没有 Trace 时上述业务流程仍可运行。

#### Scenario: 保留现有授权停止规则
- WHEN 真实 Worker 遇到授权或额度限制
- THEN SA 保存任务并显示实际阻塞；本地页面轮询不得触发自动重试、重新注册、切换账号或计费路径。已完成任务的自由追加消息和完整 Trace 不属于本次交付范围。

### Requirement: WORKER-TYPE-01 创建任务时选择 Worker 类型

SA SHALL 从本机可信目录读取 Worker 类型。真实模式下本地创建和 CODING 审批默认选择 Codex，演示模式独立运行。SA SHALL 保存已受理任务的类型，禁止对不可用的选择静默切换类型或认证方式。Codex 继续使用 App Server，其他类型通过 ACP 接入。

#### Scenario: 加载和刷新可选类型
- GIVEN 项目未提供 `.sa/workers.toml`
- WHEN 打开真实工作台
- THEN 目录只有默认类型 Codex。手动重载生效后显示新增类型及不可用原因，页面不接收启动配置。
- AND 重载失败时保留原目录。已选类型失效时保留表单和选择，阻止提交。

#### Scenario: 创建和重试本地任务
- GIVEN 已在快速创建中选定 Worker 类型
- WHEN 切到详细任务并创建
- THEN 表单保留选择，工作台在列表和详情显示已保存的类型，下次新建默认 Codex。
- AND 同一提交标识省略类型与显式选择 Codex 等价。改选其他类型的重试被拒绝，不会再创建任务。

#### Scenario: 批量审批与任务归属
- GIVEN 用户在 CODING 批量审批中选择一种 Worker 类型
- WHEN 部分缺陷受理成功
- THEN 已受理项沿用原任务，失败项保留选择并可单独重试。
- AND 归入已有任务时沿用目标类型。若显式选择发生冲突，先澄清，不转移对话和材料。

### Requirement: WORKER-TYPE-02 Worker 委派绑定及恢复

SA SHALL 按已受理的 Worker 类型与非敏感配置指纹绑定委派。恢复、缓存复用和执行工具前均须核对绑定。验证步骤 SHALL 继承所属任务的类型并建立独立身份及会话。

#### Scenario: 类型被替换或禁用
- GIVEN 已有任务正在等待答复或路由澄清
- WHEN 重启或重载后该类型已停用、缺失或执行配置变化
- THEN SA 阻止新投递，保留原绑定。恢复原配置后允许在原任务重试，其他类型不受影响。
- AND 若用户显式选择同名类型的新配置，合入旧配置的委派之前须先澄清。

#### Scenario: 旧数据升级
- WHEN 从 v8 或 v9 升级
- THEN 原 Worker、委派、会话和权限批次保持有效。旧内置类型允许缺少历史指纹，不从当前配置补造历史数据。

### Requirement: WORKER-TYPE-03 ACP 投递和 MCP 权限

SA SHALL 仅对已启用且确认隔离的 ACP 类型探测协议和恢复能力。SA SHALL 复用现有任务授权边界，并在发送前保存会话与投递身份。无法确认已发送回合的终态时 SHALL NOT 自动重发。

#### Scenario: 重启后核对无原生回合 ID 的结果
- GIVEN Agent 已通过本轮 MCP 提交结果
- WHEN 业务发布前服务中断
- THEN 仅当保存的终态、委派、会话和执行记录相符才允许核对发布一次。权限批次还须匹配原批次 ID，缺少证据时继续待核对。

#### Scenario: 会话和工具隔离
- WHEN 不同任务、验证步骤或权限解析新建 ACP 会话
- THEN 同一类型下禁止复用已占用的会话 ID。权限解析只开放提交工具。工作区操作复用已有审批与 Docker 权限。
- AND 相同请求不得重复产生副作用，拒绝取消后的调用和未获授权的原生操作请求。

### Requirement: ARCH-01 统一信源入口

SA SHALL 将平台消息转换为保留来源身份、事件和 Thread 关联的统一事件。CODING SHALL 是可选信源；代码托管和回传渠道 SHALL 独立配置。

#### Scenario: 工作台只展示当前接入的信源
- WHEN 工作台加载或刷新收件箱
- THEN 以 SA 当前启用的信源为准。已接入但尚无事项的信源显示 0 条，未接入的信源不参与筛选和计数。
- AND 历史任务保留原来源和对话入口。原型中的 GitHub、Slack 和邮件样例不接入正式收件箱。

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

#### Scenario: 切换 Router 深度思考
- GIVEN 工作台以真实 DeepSeek Router 运行，尚未保存思考偏好时默认为开启
- WHEN 用户在「接入状态」切换深度思考
- THEN SA 保存当前数据目录的偏好，下一次 DeepSeek 路由请求采用该设置。后台重启后继续使用该偏好。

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

#### Scenario: 本人明确续办已确认无动作的中断回合
- GIVEN 原投递结果曾不明，本人明确要求继续，且后台已只读核对精确原生回合
- WHEN 原回合为已中断、完整历史只有用户输入，业务记录没有本回合工具操作、待申请或未核对权限，核对期间状态未变
- THEN SA 保留旧投递与原生标识，再创建内部续办输入，沿用原 Task、Worker、Assignment、Session 及已核对权限；不得将此操作等同于重新授权。
- WHEN 历史不完整、有执行内容、目标不唯一、账号不匹配或后端无法提供核对能力
- THEN SA 保留原任务并拒绝重新发送，普通 reconcile 与 Scheduler 不自动重跑。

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

#### Scenario: 单独卸载 Trace 扩展
- GIVEN Trace 后端、页面和深入诊断已作为独立 distribution 安装，本体不依赖它
- WHEN 停止 SA、卸载 `lazyhz-superagent-trace` 后重启，甚至仍保留启用开关
- THEN SA 仍受理、分派、提问并依据业务数据库续办原任务；页面隐藏 Trace 入口，扩展路由返回未安装，不删除历史业务数据。

#### Scenario: 输入归并已有任务与分页补读
- WHEN 新输入的临时 Task 经 Router 归入已有 Task，用户读取已有任务的 Trace
- THEN 服务端沿可信业务别名关联早期观察记录，按游标去重补读；不因刷新、筛选或暂停跟随再次调用模型。

### Requirement: TRACE-02 可选 Codex 客户端请求诊断

深入诊断 SHALL 单独开关、固定支持版本、只作用于 SA 专属子进程。原始文件 SHALL NOT 通过页面接口直接暴露；导入 SHALL 校验路径/归属/格式并有界读取和脱敏。诊断失败或未安装扩展 SHALL NOT 改变任务授权、结果或触发重发。页面 SHALL 区分已上报用量、可观察客户端请求及未知数据，不声称获得服务端完整 Prompt 或官方 system/tools/skills 精确分账。

#### Scenario: 深入诊断不可用
- WHEN CLI 版本不匹配、诊断记录缺失、文件超限或不可解析
- THEN 忽略或标明受影响的诊断记录，业务照常进行；不改认证、不切换付费方式、不重跑 Worker。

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

### Requirement: REPO-SELECT-01 Worker 根据证据选仓

Worker SHALL 使用当前执行 LLM，结合本人明确范围、BUG 标题与描述、可读取的材料、可选标签和已登记仓库职责，确定候选仓库。Router SHALL 保持仅分发和必要的重新分派，不参与 Task 内选仓。标签 SHALL 作为可选线索，SHALL NOT 成为受理或选仓前提、确定性仓库映射或读取/写入授权依据。

首次候选尚未获得访问时，Worker SHALL 通过 `workspace_request` 申请 `read`，携带已登记的 `repository_id` 和基于证据的 `reason`；读取确认后，只有确需修改且任务要求修复时才申请 `write`。工具接口 SHALL NOT 接受模型指定的宿主路径、远端、分支或 Task 身份。SA SHALL 按绑定的 Task/Worker/运行身份及有效业务授权校验每次申请。

#### Scenario: 无标签仍可排查
- GIVEN BUG 无标签，但有复现描述或截图，项目已登记 App 和 React 仓库的职责
- WHEN Worker 判断 App 是优先检查的候选
- THEN Worker 可申请 App 读取并说明原因，SA 按授权准备；不得因标签缺失直接拒绝任务，也不得将候选判断视为已确认根因。

#### Scenario: 标签不扩大授权
- GIVEN BUG 带有“APP端”标签，但当前 Task 明确禁止读取 App
- WHEN Worker 请求 App 读取或修改
- THEN SA 保留限制，不提供代码或可写工作区；模型解释、标签及重复申请不能代替新可信指令或正式批准。

#### Scenario: 准备后继续原任务
- GIVEN 当前 Task 的 Worker 对已登记仓库发起有效读取请求
- WHEN 工具返回 pending，SA 确认当前 Turn 结束并完成准备
- THEN SA 沿用原 Task、Worker、Assignment 和执行 Session 继续工作，工具可返回 ready 与容器内路径；不得把 pending 当作已获源码，或把准备完成当作修复完成。

#### Scenario: 读取查证后升级写入
- GIVEN Worker 已在原 Task 的只读仓库查证需要修改的位置，任务要求修复
- WHEN Worker 以新原因请求 write
- THEN SA 独立校验写入授权；范围外只问一次，等待或拒绝期间保持只读。批准后复用同一仓库目录、分支和已有改动继续原任务，不通过重建目录取得写权限。
- AND Worker SHALL 在工具确认 `ready + write` 后开始修改；SA SHALL 在每次文件操作时核对当前权限，拒绝 `pending`、未准备或只有 `read` 的写入。

#### Scenario: 错误目标与参数不执行
- WHEN Worker 申请未登记仓库，或在工具参数中指定宿主路径、远端、分支或其他 Task
- THEN SA 拒绝该请求且不准备工作区；Worker 依据已登记仓库修正申请，无法确认且影响下一步时才向用户提问。

#### Scenario: 不同 Task 使用同一远端仓库
- GIVEN 两项 Task 均已获准访问同一个已登记仓库
- WHEN 各自准备并使用自己的任务工作区
- THEN 每项 Task SHALL 使用独立 clone，不共享源码目录或 Git 元数据；在调度容量允许时可以并行修改各自副本。
- AND SA SHALL NOT 仅因远端仓库相同而要求全局读写锁或仓库级独占排队；现有任务身份、有效权限及单 Worker 执行互斥继续生效。
- AND 多 Agent 共享同一工作区并发修改不在本轮范围内，留待后续单独设计。

### Requirement: REPO-01 跨仓自动修复

进入代码修复阶段后，SA SHALL 按所属项目读取 `.sa/repositories.toml` 配置的自动修复仓库名单。Worker 确认需要修改另一个仓库时，SA SHALL 同时核对该名单和本 Task 当前授权。读取和写入 SHALL 分别核验，`write` 包含 `read`；自动读取范围由 `auto_read` 指定，未配置时沿用 `auto_repair`。列出仓库元数据 SHALL NOT 自动授予源码访问权限。

Worker SHALL 理解本人指令中的仓库权限意图，SA SHALL 校验其来源引用、结构、仓库身份和配置范围，保存独立读取与写入规则；Router SHALL NOT 负责 Task 内权限审批。解释结果 SHALL NOT 代替项目配置上限或正式仓库批准，也 SHALL NOT 被视为自然语言语义正确性的程序证明。

#### Scenario: 禁止修改仍可读取
- GIVEN Task 已获前端仓库读取和写入权限，并已有未提交改动
- WHEN 本人说「前端已有修改保持不动」，Worker 将其解释为禁止写入而未禁止读取
- THEN SA 保存独立的写入限制，保留读取；工具仍可读取前端，修改失败，Docker 挂载降为只读，已有改动保留。

#### Scenario: 明确禁止读取
- GIVEN Task 已能读取前端仓库，另有获准的后端仓库
- WHEN 本人明确要求前端也不要读取，且该指令已通过权限解释和 SA 校验
- THEN SA 同时禁止前端读取和写入，不再向容器挂载前端；前端工具请求失败，后端按原授权继续。已经进入模型执行上下文的信息不能由卸载目录撤回。

#### Scenario: 正式批准只改变指定访问范围
- GIVEN 某仓库读取与写入均受限，Task 等待该仓的权限批准
- WHEN 本人经正式入口批准 `read`
- THEN SA 只恢复该仓读取，不恢复写入、不改变其他仓库；同一 Task、Worker、Assignment 和执行会话可继续读取。
- AND 本人另行批准该仓 `write` 时才恢复写入及必要读取；较早的历史限制不能覆盖较新的正式批准。

#### Scenario: 普通续办不撤销旧限制
- GIVEN 当前任务已有某仓库的写入或读取限制
- WHEN 本人只说「继续修」，没有明确解除这些限制
- THEN Worker 保持原权限意图，SA 按原范围续办；不能因收到新消息、Worker 请求或任务重启而自动解禁。

#### Scenario: 权限解释仅使用可信输入
- WHEN Worker 解释某 Task 的权限意图
- THEN 使用独立解释会话，仅提供本人输入、仓库元数据、当前权限及 SA 保存的权限澄清；BUG 正文、代码、执行历史、工具输出、自动项目指令和跨会话记忆不作为本轮授权依据，且该会话不具备工作区工具。
- AND SA 核对有序消息 ID、已登记仓库、原文证据片段及结果状态；引用错误、无效结构或配置身份变化不产生权限更新。真实路径不得以正则语义规则代替失败的解释。

#### Scenario: 新本人消息先阻断旧权限的使用
- GIVEN Worker 正在执行，SA 已为该 Task 归属一条尚未解析的本人消息
- WHEN 旧回合继续调用工作区工具或返回权限申请
- THEN SA 阻止它按旧权限继续执行或发布过期申请；解释成功并保存后再重新核验工具范围。未完成输入不得跳过，已有代码改动保留。

#### Scenario: 权限解释结果不明后恢复
- GIVEN SA 已记录解释批次、原文引用及原生会话/回合，解释请求的结果尚不明确
- WHEN SA 恢复或本人要求核对
- THEN SA 只读核对原解释回合，不自动重发；得到完成结果且通过校验后，在同一事务保存权限与输入进度，再继续原 Task 的执行会话。证据不足或校验失败保持阻塞，不替换原执行会话。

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

SA SHALL 按 Task 的有效授权向 Worker 提供工具访问范围。Runtime SHALL 通过绑定身份的工具接口请求操作，SA 工具执行层 SHALL 在实际文件和命令执行位置落实隔离。首版 Docker 路径 SHALL 按 Task、仓库准备独立 clone，并按仓分别只读或可写挂载。恢复、权限变化、工具执行和结果保存 SHALL NOT 依赖 Trace。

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

### Requirement: TRACE-03 消息与阶段耗时可核对

启用 Trace 时，系统 SHALL 以 Session/Turn/Item 关联流式片段，按消息显示并保留原始诊断。阶段耗时 SHALL 来自对应的开始、结束或持久问题与答复，不得以事件数量或事件间隔代替执行次数和执行时长。

#### Scenario: 执行、等待与本地编辑分别展示

- WHEN Router、Worker 或工具开始并结束，或任务排队、提问及收到答复
- THEN 使用稳定的运行/队列/问题标识形成各自区间，保留并发重叠，不重复累计嵌套工具事件。
- AND localhost 可报告有界的编辑活动区间，明确为浏览器估算；等待回复包含思考，均不计入模型执行耗时。

#### Scenario: 观测缺失或关闭

- WHEN 缺少时间边界、后台重启、Trace 关闭/卸载、记录器失败或客户端计时无效
- THEN 任务仍正常受理与执行；缺失时间不补造，原问题可由持久记录核对，旧执行不能无限显示为进行中。
- AND 重复答复不重复生成编辑观察，观测数据不改变业务幂等判断。

## 候选行为（尚未批准）

- ROUTE-01：同任务普通补充信息直接进入 Worker 队列；未知归属或必要重新分派经过 Router；任务内授权变化由 Worker 理解并经 SA 校验。验收包括 Router 调用次数、重复投递、暂停/关闭和授权限制。
- ROUTE-02 的后续机制：分发原则已确认；具体广播调度、Worker 自主退订及交回 Router 的条件仍待决定。统一交付与对外回复按 DELIVERY-01 执行。
- CTX-01：按 Inline / Spill 保存摘要与可续读引用，保留完整指令和权限约束；Chain of Recall 沿关联 ID 读取。验收包括跨任务隔离、长文本续读、失效引用、预算及持久化恢复。

### Requirement: WORKER-01 独立 Worker 执行生命周期

SA SHALL 通过 Worker 执行与恢复已委派任务。每个 Worker SHALL 持有独立 Runtime；共享授权或工具服务 SHALL NOT 使会话、活动进程或执行身份混用。

#### Scenario: 两个 Worker 同时执行
- WHEN 两项任务分别委派给不同 Worker
- THEN 各自创建独立 Runtime 并允许并行执行，同一 Worker 的并发执行或恢复请求被拒绝。
- AND 关闭其中一个 Worker 不关闭另一个的 Runtime；后台关闭尝试清理全部实例。

#### Scenario: 工具调用必须属于当前委派
- WHEN Worker 通过 Runtime 调用工作区工具
- THEN SA 核对 Task、Worker、Assignment、当前执行编号及有效权限。
- AND 模型不能通过参数切换到其他任务；权限改变后不能沿用旧授权快照。

#### Scenario: 后台重启恢复
- WHEN 后台重新加载已有 Worker 的任务
- THEN 按持久身份重建 Runtime 并恢复原 Session，校验 Task 与工具登记，不自动重发投递不确定的输入。

#### Scenario: 权限解释与执行隔离
- WHEN Worker 解释本人指令中的权限意图
- THEN 使用独立上下文和会话，不提供普通执行历史或工作区工具；SA 校验保存结果。
