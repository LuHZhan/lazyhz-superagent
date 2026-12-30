# 串行测试与完成判定

本文定义修复任务的验证阶段。现有 `completed` 仍是本轮结束，不自动满足本规格。产品说明见 [overview](../../overview.md)，实现约束见 [design](../../design.md#task-verification)。

2026-12-11 补充确认有序节点列表、SA 串行执行器、受测 commit 及输入输出契约。

2026-12-15 新增 VERIFY-09，确认[工作台交互](../../task-verification/product.ai.md#测试工作台交互verify-09)。2026-12-17 工作台与本地验证服务已接入，真实模型、设备联调待完成。

## ADDED Requirements

### Requirement: VERIFY-01 有限自定义的串行角色

SA SHALL 在编码 Worker 提交候选修改后执行已固定的验证计划，包含必选编码测试角色，以及按计划配置的场景验证、自定义 Skill 和人工角色。SA SHALL 逐阶段核验后串行触发下游。角色对等，任何 Agent SHALL NOT 单独覆盖其他角色的失败或扩大权限。首版 SHALL NOT 引入消息总线、任意流程分支或自动返工循环。

验证计划 SHALL 使用有序 `steps[]`，节点声明 `id / role` 和按需使用的 `skill`。尚未保存计划时，SA SHALL 默认提供编码测试和真实测试两个节点，编码测试固定在首位。用户可调整或移除真实测试。保留的真实测试节点 SHALL 在启动前选定有效的项目 Skill。默认值不得覆盖用户保存的计划或历史记录。

SA 串行执行器 SHALL 统一决定下一节点。节点 SHALL NOT 持有 `next`、互相调度或自行修改顺序。Agent 角色复用执行逻辑，以 Prompt、Skill、权限区分，人工角色通过工作台提交同样结构的结果。

#### Scenario: 顺序通过
- GIVEN 计划为编码测试、场景验证、人工验收
- WHEN 编码测试结论和证据被 SA 接受为成功
- THEN 仅场景验证成为就绪；人工验收必须等待前序成功，不得提前判定全链完成。

#### Scenario: 可选角色未启用
- GIVEN 验证计划记录某个可选角色不适用及理由
- WHEN 流程执行
- THEN 该角色不执行且不伪造成功结果；缺环境不得作为静默移除必需验证的手段。

### Requirement: VERIFY-02 固定输入与独立上下文

SA SHALL 为各 Agent 阶段创建独立会话，提供原始需求、用户补充、附件、验收条件、候选代码和有效权限，以及上一步结果、依据、产物索引和摘要。前序角色 SHALL NOT 改写固定验收目标。首阶段读取编码交接；编码结束不表示验证成功。

验收条件 SHALL 来源于任务需求及用户确认，并由 SA 保存，测试节点 SHALL NOT 自行决定、增加、删除或降低标准。输入 SHALL 包含 `task_id / role / requirement / supplements / attachments / acceptance_criteria / repositories / coding_handoff / prior_steps`；验收项使用 `{id, description}`，仓库使用 `{id, commit_id, workspace, permissions}`，权限使用 `{read, write_paths, execute}`。`coding_handoff` 固定保留开发交接，`prior_steps` 只包含已接受的前序结论、覆盖项、摘要和明确交接的产物引用。具体 JSONC 定义见 [技术实现 · AI](../../task-verification/implementation.ai.md#输入与输出契约)。

#### Scenario: 交接与目标不一致
- GIVEN 前序摘要遗漏原始验收条件
- WHEN 下游角色启动
- THEN 原始验收条件仍由 SA 独立提供，完整产物可按需读取，完整编码对话不会默认继承。

### Requirement: VERIFY-03 结果与依据协议

每个角色 SHALL 输出成功 / 失败 / 待定之一、描述、依据、产物引用和交接摘要。依据 SHALL 关联验收项、预期与实际观察及真实执行或人工证据；未覆盖项 SHALL 单独结构化保留。最后一个角色同样 SHALL 为自身 result 提供论据。SA SHALL 核验结构、证据归属和可读取性、角色及候选版本，而非信任一句成功声明。

输出 SHALL 使用 `result / description / evidence / artifacts / summary / uncovered / uncertainty`，`result` 为 `pass / fail / inconclusive`。每条依据为 `{criterion_id, expected, observed, references}`；`expected` SHALL 解释固定验收要求而非重新定义标准。材料引用 SHALL 指向可解析的真实记录；`uncovered` SHALL 列出未覆盖验收项 ID，SA 在末尾核对所有通过节点的有效证据是否共同覆盖全部已确认验收项。待定的 `uncertainty` SHALL 包含 `reason / references / resume_condition`，通过或失败时为 null；等待人工和执行异常 SHALL 独立记录，不作为角色结论。

#### Scenario: 只有成功描述
- WHEN Agent 返回成功但没有所需依据，或引用其他 Task 的证据
- THEN SA 拒绝该输出作为有效通过结果，记录协议/证据异常，不触发下一阶段。

### Requirement: VERIFY-04 角色权限与 Skill 扩展

编码测试角色 SHALL 使用平台 test prompt，可追加用户 Prompt；允许补充和修改授权测试文件及执行测试，业务修复 SHALL 交回编码 Worker。场景验证默认 SHALL NOT 修改源码。新增角色 SHALL 以 Skill 描述方法并声明顺序、协议及能力需求；能力由 SA 配置授予。Prompt 和 Skill SHALL NOT 覆盖必需检查、输出协议和工具权限。

#### Scenario: 编码测试独立补充回归用例
- GIVEN 任务对仓库有有效读取授权，开发 Worker 仅申请了读取，用户未明确禁止写入
- WHEN 仓库配置了 `test_paths` 且用户开启首位编码测试节点的写入开关
- THEN SA SHALL 仅允许该节点通过受控工具写入匹配路径，保持开发 Worker 的权限和容器的只读挂载不变。
- AND 用户明确禁写、节点关闭写入或白名单为空时，SA SHALL NOT 允许写入该仓库。

#### Scenario: 测试角色试图修改业务代码
- WHEN 编码测试角色发起业务文件写入或通过命令绕过文件限制
- THEN 受控工具/执行环境拒绝操作，保留证据，不能仅依靠 Prompt 限制。

### Requirement: VERIFY-05 原始产物与摘要

SA SHALL 完整保存产物，以内联或 LLM 摘要加索引交接大内容，并提供受控原文读取。摘要 SHALL 绑定来源及版本，不替代原始证据；失败、待定和未覆盖项 SHALL 始终结构化传递。摘要失败 SHALL 保留原文及索引，不改变角色验证结论。SA SHALL NOT 静默截断后将内容标为完整。

#### Scenario: 失败证据位于长产物末尾
- WHEN 产物超出内联预算且摘要遗漏末尾细节
- THEN 下游仍能获取结构化失败项和按引用读取完整原文，不能因摘要遗漏判定通过。

### Requirement: VERIFY-06 失败、待定与执行状态

任一阶段失败 SHALL 立即停止验证链。待定 SHALL 包含具体依据、证据缺口或冲突和解除条件。超时、工具故障、非法输出 SHALL 记为执行异常，人工未答复 SHALL 记为等待输入，二者 SHALL NOT 冒充测试待定。首版失败后由用户发起继续修复，旧证据保留。

#### Scenario: 无依据待定
- WHEN 角色只说没有信心而未提供依据和解除条件
- THEN SA 不接受有效待定结论，要求按协议处理；不得推进下游。

#### Scenario: 人工尚未验收
- WHEN 人工角色等待用户操作
- THEN 显示等待人工输入，持久保留材料与阶段，不生成 LLM 代答的结论。

### Requirement: VERIFY-07 版本绑定与恢复

开发环节 SHALL 在开发收尾完成任务相关改动的本地提交，并交接各仓库完整 `commit_id`。测试节点 SHALL 消费该交接，不执行或复查开发提交步骤，也不新增开发提交检查节点。SA SHALL 将验证计划、输入修订、阶段结果和证据绑定交接的受测版本，不另设代码 `snapshot_id`。验证期间 SHALL 禁止同 Task 编码 Worker 并行写入。测试文件新增或修改后 SHALL 经受控 Git 操作提交，再针对该 commit 运行验证；代码变更 SHALL 使受影响结果失效。本地 commit SHALL NOT 被视为 push、MR 或交付完成。SA SHALL 持久化节点顺序、进度、阶段尝试及原生会话，并在同一事务内保存当前结果和下一节点就绪状态，事务提交后再启动下游；模型和工具执行 SHALL 位于事务外。重启 SHALL 核对进行中节点的实际状态，不能盲目从头重跑、副作用重放或接受迟到结果。

#### Scenario: 测试节点补充测试代码
- GIVEN 编码候选已经提交，测试节点新增测试文件
- WHEN 准备接受验证结果
- THEN 测试代码已提交，真实测试针对新 commit 执行，结果绑定该 commit；旧提交的通过结果不得覆盖新增代码。

#### Scenario: 验证后代码又变化
- GIVEN 上一候选版本已通过
- WHEN 任一关联仓库的相关内容改变
- THEN 旧证据保留但不再证明新版本通过，不能触发该新版本的交付。

#### Scenario: 保存结果后重启
- WHEN SA 在记录阶段结论后、启动下一阶段前重启，或收到重复人工提交
- THEN 从持久状态恢复，下一阶段只被有效领取一次；无法核实的执行标为异常待处理。

### Requirement: VERIFY-08 完成与交付边界

只有当前有效候选版本的全部必需阶段通过、证据合计覆盖全部固定验收项、依据可追溯、无未解决失败或待定、无执行异常和未完成阶段时，SA SHALL 标记验证完成。验证事实及原始证据 SHALL 属于 SA 主体，Trace 卸载 SHALL NOT 影响验证。历史本轮完成记录 SHALL NOT 自动转为已验证。后续 push/MR SHALL 独立消费受测 commit 与验证引用并核验权限和回执，不将验证完成解释为合并或关闭 BUG；验证后再次修改代码并提交 SHALL 按 VERIFY-07 重验受影响阶段。

#### Scenario: Trace 不可用
- GIVEN Trace 未安装或采集失败
- WHEN 所有必需验证满足完成条件
- THEN SA 仍可判定验证完成并查看业务证据，Trace 故障不影响推进。

#### Scenario: 历史任务与交付隔离
- GIVEN 历史 Task 状态为 completed 且无验证记录
- WHEN 用户查看任务或交付模块查询资格
- THEN 不显示新验证链已通过，也不自动生成 MR；验证成功的新任务仍须独立确认实际交付结果。

### Requirement: VERIFY-09 测试工作台交互

工作台 SHALL 按 Task 从左到右展示串行计划，区分角色、执行状态和选中节点，按[节点配置范围](../../task-verification/product.ai.md#角色与自定义)提供查看与编辑。页面 SHALL NOT 通过编辑、模拟计时或播放动画改变实际授权、降低验收标准或直接判定通过。

#### Scenario: 查看已完成节点
- GIVEN 真机测试正在执行，组件回归已通过
- WHEN 用户单击组件回归
- THEN 暂停跟随并展示该节点的可修改项、只读项、日志、输入输出、产物与验收依据，执行标记仍指向真机测试；恢复跟随后显示当前节点。

#### Scenario: 区分角色与可编辑范围
- GIVEN 流程包含编码测试、真实测试、自定义 Agent 和人工验收
- WHEN 用户查看节点或切换可选节点的角色
- THEN 内置用立方体、自定义用拼图，均为带说明的 SVG；编码测试另有锁，固定首位且不可删除。可修改项能定位控件，只读项不能编辑。

#### Scenario: 调整当前任务的计划
- GIVEN 用户在 Task A 的连线上点「＋」或通过「添加节点」选择位置
- WHEN 用户添加节点、修改配置、拖拽排序或确认删除
- THEN 仅 A 的计划变化。空白或重复名称不能保存。按 VERIFY-07 核对受影响结果，旧结论不能直接证明新计划通过，Task B 的计划和证据不变。

#### Scenario: 放弃面板编辑
- WHEN 用户双击节点打开配置，修改后点击遮罩、取消、关闭或按 Esc
- THEN 侧面板滑出并渐隐，遮罩同步淡出，未保存改动丢弃。面板内点击或从内向外拖选文字不会触发取消。

#### Scenario: 观察执行与人工交接
- WHEN 节点执行并刷新时间和日志，随后进入人工验收
- THEN 进度平滑推进，旋转图标不因刷新重置；人工节点等待本人填写依据，空白不能提交。通过后继续或按 VERIFY-08 判定完成，未通过时阻断后续节点。

### Requirement: VERIFY-10 共享知识与 VaC

SA SHALL 独立发布领域本体与项目知识。启用 ontology 的 VaC 节点 SHALL 只查询固定版本，在整批程序通过验收规格校验后才发送测试手势。

#### Scenario: 技术领域与项目领域分层构建
- GIVEN 用户选择 React 并指定已授权的任务仓库
- WHEN 维护项目知识
- THEN SA SHALL 先以元模型和受信资料生成或复用独立的 React 本体，再在隔离会话中基于该本体与仓库证据构建业务关系。项目可没有设备映射。无有效来源或缺少业务与 React 实现之间的关系时，SA SHALL NOT 发布这次构建。

#### Scenario: 初始化与复用
- GIVEN 两个已授权仓库依赖同一个领域
- WHEN 用户先单独初始化公共领域，再分别构建项目并启动验证
- THEN 单独初始化领域不应读取业务代码。领域可共享，映射和来源按仓库隔离。运行中发布新版 SHALL NOT 改变本轮快照，验证不得启动 Builder。

#### Scenario: 证据不足
- GIVEN 未初始化、源码摘要失效或缺少已确认的设备规格
- WHEN 本次没有可靠检查
- THEN SA SHALL 提示缺口并停止该节点操作，不自动发布或降低要求。

#### Scenario: 触发方式与预期
- GIVEN AC-2 要求点击外部一次并验证弹层消失
- WHEN Tester 替换为返回键、追加手势、修改选择器或反转预期
- THEN SA SHALL 在首个测试手势前拒绝整批程序，其他节点不得替代该规格。

#### Scenario: 重新取证
- GIVEN 新检查使用上一轮通过的同版知识
- WHEN 执行指定操作
- THEN SA SHALL 仅依据本次记录判定。弹层仍明确可见时失败，无法确认观测时待定。

### Requirement: VERIFY-11 独立编写与审查

SA SHALL 分隔 Writer 与 Reviewer 的会话、任务权限和输出协议，并保留运行记录。普通 VaC 从自然语言验收要求开始，无需预填控件、本体或测试规格。

#### Scenario: 审查退回
- GIVEN 验收要求产品自动完成一个动作
- WHEN 程序代替产品执行该动作或遗漏关键断言
- THEN Reviewer SHALL 退回程序，SA 在退回期间禁止发出测试手势，修订后重新审查。

#### Scenario: 冻结版本执行与复核
- GIVEN Reviewer 已经独立列出检查点并审查候选程序
- WHEN 执行请求引用相同程序摘要
- THEN SA SHALL 执行已预检的固定程序。审查结果、报告或会话归属不匹配时禁止通过，已经执行的手势不得自动重放。

#### Scenario: 机器通过无需模型再确认
- GIVEN Reviewer 已批准本次程序，Runtime 完成设备操作
- WHEN 所有已执行检查均通过
- THEN SA SHALL 校验审批、执行参数和原始证据后直接提交节点结果，无需执行后模型回复。全链仍按原规则计算未覆盖项。

#### Scenario: 失败和证据不足只做诊断
- GIVEN 已有 Runtime 判定失败或待定的报告
- WHEN SA 请求 Reviewer 诊断
- THEN SA SHALL 仅提供未通过检查的归档证据，单独保存意见。模型不可用、诊断无效或要求改判都不能更改机器结果或触发额外手势。

#### Scenario: 显式独立复跑
- GIVEN 本地任务已有审批通过且完成的 VaC 节点
- WHEN 指定原任务、尝试和程序摘要发起独立复跑
- THEN SA SHALL 从原审批恢复程序并复核版本和授权。启动新设备会话，使用相同驱动执行，按本次证据独立判断，不调用模型、不更新任务状态。摘要或权限不符时禁止执行。
