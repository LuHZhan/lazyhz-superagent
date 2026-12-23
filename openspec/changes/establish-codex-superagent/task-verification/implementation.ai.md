# 测试环节 · 技术实现 · AI

2026-12-22 更新。对应 [人类三层视图](overview.human.html#implementation) 和 [架构设计](architecture.ai.md)。验证入口为 `sa/verification/engine.py`，持久化见 `sa/db/verification_dao.py`。真实模型与设备仍待联调。

## 模块接入

建议使用 `sa/verification/` 承载协议、计划、阶段状态、控制原语与交接，TaskService 负责入口协调，现有 Worker / WorkerRuntime 承载角色执行，WorkspaceTools / DockerExecutor 落实代码只读或受控测试写入隔离。涉及真机、模拟器（如 MuMu/ADB）或外部测试服务时，通过 SA 宿主侧注册的受控测试工具桥接（不放开代码容器联网或宿主机 shell），并在 `sa/verification/` 维护按设备/环境 ID 串行排队的轻量资源占用。Runtime 为每个阶段建立独立会话和执行身份，不能把编码 threadId 复用给所有角色。具体文件拆分和接口路由在实现时明确，不在本文预写完整细节。

## 前端交互与验收（VERIFY-09）

交互参考[整合工作台 Mock](../../../../public/mock/verification-workbench.html)。正式入口见 [app.js](../../../../public/app.js) 和 [verification.js](../../../../public/verification.js)。角色可编辑范围见[产品矩阵](product.ai.md#角色与自定义)。以下约束不扩展 Agent 输入输出协议。

任务列表从 `verification` 读取运行 ID、记录的受测提交、节点进度和尝试 ID。计划、验收清单或用户补充变化后，不复用旧轮次的通过结论。Test 另行核对实际仓库版本。

验证启动时，SA 在运行上下文的 `chat_handoff` 中记录交接消息 ID 和各仓库的初始提交。任务视图按任务和消息 ID 关联最近一次使用该回复的验证，返回 `messages[].handoff` 中的 `runId` 和 `commits`。旧记录缺少关联时不按正文匹配。该字段不传给测试节点。

产物侧栏按当前任务和产物 ID 读取原文件。文本和 JSON 按纯文本展示，截图使用图片预览。VaC 核验详情与普通测试产物共用原文展示逻辑。

Trace 按 `runId` 和 `attemptId` 关联节点，分别记录开始、等待人工、结束和 VaC 报告。历史跳转按任务读取 `GET /api/tasks/{taskId}/verification?run={runId}`，再按尝试 ID 选中节点。相同名称和相同序号不能用来跨轮匹配。

| 检查对象 | 可观察行为 |
| --- | --- |
| 角色与状态 | Mock 的 `code / real / custom / human` 对应协议的 `coding_test / real_test / custom / human`。按角色显示立方体或拼图，锁独立表示固定首位。切换角色后图标、可编辑项和禁用项同步更新。 |
| 选择与跟随 | 卡片展示序号、名称、状态及适用的耗时。卡片下方三角指向所选节点，详情和验收项随选择切换。手动选择停止自动跟随，蓝色高亮仍指向运行节点。恢复跟随时定位当前步骤，窄屏横向滚动。 |
| 状态展示 | Mock 使用绿色表示已通过、蓝色表示执行中、红色表示未通过、琥珀色表示待验收，待执行与演示暂停使用灰色。状态同时用图标和文字表达。真实接入时还须区分待定、执行异常及结果失效。 |
| 单击、双击与拖拽 | 单击立即显示详情，避免自动滚动在第二次点击前移走目标。双击只打开一次对应配置，拖拽排序不误开面板。展开流程时可单击打开。移动端保留编辑按钮与位置选择器。 |
| 面板与遮罩 | 右侧面板滑入并渐显 300 ms，滑出并渐隐 220 ms，遮罩同步改变透明度。保存、取消、关闭、Esc 和遮罩关闭均有退出过渡。面板内按下后拖到外侧松开不误关，删除确认与外层取消分开。尊重系统减少动态效果设置。 |
| 运行反馈 | 激活节点脉冲、连线光点向右、交接高亮移动到下一节点。保持运行中图标连续旋转，计时和日志刷新不重置动画。进度条按帧平滑推进，切换倍速不中断，暂停时保持当前位置，进入新节点后显示新进度。失败不向下游交接。 |
| 编码测试 | `execute` 固定开启，写入开关独立。写入中断结束本轮，保留已提交的改动 |
| 设备前置检查 | 依据本次 `device_session` 回执展示重启、残留会话回收和版本核对结果。准备失败不调用 VaC，本轮验证失败 |

**计划锁定**。仅对当前 Task 处理插入、改配、排序与确认删除。**正式运行期间禁止修改测试计划**（编辑入口锁定，须先中止当前运行再编辑并重跑）。Mock 在编辑时冻结播放并演示保留未变前置结果，仅用于界面体验，不代表真实运行支持热改计划。

**模拟与真实数据**。Mock 用预设时长、内存计划和示例证据演示交互，刷新重置。正式页面从 SA 获取实际进度、执行结果、授权和产物引用。人工依据按 Task、受测版本和阶段尝试提交。演示计时、权限勾选和示例报告均不能作为真实运行依据。

## 输入与输出契约

输入分两层：SA 提供不可被前序角色改写的原始需求、用户补充、附件引用、验收条件、仓库及有效权限、候选版本；前序交接固定包含**开发交接（`coding_handoff`）**与**已完成前置节点轻量列表（`prior_steps[]`）**，避免多步流转导致上游信息衰减。开发交接不表示测试通过。各角色独立会话，不默认继承编码或其他角色的完整对话。

输出字段为 `result`（`pass / fail / inconclusive`）、`description`、`evidence`、`artifacts`、`summary`、`uncovered` 和 `uncertainty`。交接摘要统一命名为 `summary`，替代此前讨论的 `handoff_summary`，不新增兼容分支。SA 绑定 Task、验证运行、阶段、尝试次数、角色、各仓库受测 commit 与时间，不接受角色自行指定其他任务的证据归属。验收条件来自任务需求及用户确认，由 SA 保存；测试节点只能设计测试方法、报告结果和提出歧义，不得自行新增、删减或降低验收标准。

#### 阶段输入（SA → 当前角色）

以下为带中文注释的 JSONC；实际传输使用无注释 JSON。ID 和结果均为说明示例。

```jsonc
{
  // ======== 第一层：固定任务输入（SA 提供，前序不可改写） ========
  "task_id": "task-4729",             // 当前任务，由 SA 绑定
  "role": "real_test",               // coding_test / real_test / custom / human
  "requirement": "修复章节详情弹层关闭交互，移除多余操作按钮",  // 原始需求
  "supplements": [                   // 用户补充，保留消息来源
    {"message_id": "message-18", "text": "其他入口行为不变"}
  ],
  "attachments": ["material-01"],     // 已保存的附件引用
  "acceptance_criteria": [            // 固定验收标准，测试节点不能改写
    {"id": "AC-1", "description": "弹层内不显示操作按钮"},
    {"id": "AC-2", "description": "点击空白处关闭弹层"},
    {"id": "AC-3", "description": "向下滑动关闭弹层"}
  ],
  "repositories": [                  // 一个 Task 可涉及多个代码仓库
    {
      "id": "castloop-app",
      "commit_id": "<完整 commit SHA>", // 编码测试提交后统一绑定该受测版本
      "workspace": "/workspace/app",   // Runtime 提供的当前角色可访问路径
      "permissions": {
        "read": true,                 // 可读取获授权仓库
        "write_paths": [],            // 仅首位 coding_test 允许非空（如 ["tests/**"]）；后续节点一律只读
        "execute": true               // 在受控环境执行测试，不能绕过写入限制
      }
    }
  ],

  // ======== 第二层：前序交接输入（替代旧版单步 previous） ========
  "coding_handoff": {                 // 固定保留的开发交接引用，不随步数衰减
    "description": "已完成候选修改",
    "artifacts": ["patch-01"],         // 完整改动产物引用
    "summary": "增加入口判断，请独立验证"
  },
  "prior_steps": [                    // 已完成前置节点轻量索引列表（首步 coding_test 时为 []）
    {
      "step_id": "code-test",
      "role": "coding_test",
      "result": "pass",
      "summary": "组件测试通过，未进行真机验证",
      "covered_criteria": ["AC-1", "AC-3"], // 本步骤已给出有效证据的验收项
      "artifacts": ["report-01"]       // 仅上游显式声明的交接产物，不含过程日志
    }
  ]
}
```

`repositories[]` 的 `id` 使用已登记的仓库 ID；权限由 SA 配置和工具/沙箱落实，节点不能通过修改输入扩权。**仅首位 `coding_test` 允许配置非空 `write_paths`**，后续节点 `write_paths` 固定为空数组（只读）。`coding_handoff` 始终传递，`prior_steps[]` 只包含 SA 已接受的前序节点轻量摘要与已覆盖验收项；原文按需读取仅限开发交接和显式交接产物（设单次读取长度上限，不对下游开放前序过程日志）。固定验收条件和原始需求始终单独提供，不被上一步摘要替换。

#### 阶段输出（当前角色 → SA）

以下为 `real_test` 引用 VaC 报告的示例。前序节点已测 AC-1 和 AC-3，当前节点只测 AC-2「点击空白处关闭弹层」。此处展示弹层未关闭的模拟失败分支。

```jsonc
{
  "result": "fail",                // 模拟失败分支，当前节点只核验 AC-2
  "description": "在真机上点击章节详情弹层外的空白处",  // 本节点实际测试范围
  "evidence": [                     // 每个已测验收项的说明与依据
    {
      "criterion_id": "AC-2",       // 对应输入清单和 VaC 判定
      "expected": "点击空白处关闭弹层",  // 节点协议要求文字说明
      "observed": "已点击弹层外的空白处，界面稳定后章节详情弹层仍可见",  // 本次实测摘要
      "references": ["vac-report-02"]  // 引用判定报告 ID，SA 再查原始证据
    }
  ],
  "artifacts": [],                  // 本例没有另行交给下游的产物
  "summary": "AC-2 失败，点击空白处后弹层仍可见",  // 节点交接摘要
  "uncovered": ["AC-1", "AC-3"],    // 本节点未测的项，即使前序节点测过也照列
  "uncertainty": null               // 仅待定时填写原因、引用和继续条件
}
```

```jsonc
{
  "reason": "两份设计稿对按钮显示要求不一致",
  "references": ["design-01", "design-02"], // 支持待定判断的实际材料
  "resume_condition": "用户确认本任务采用哪份设计稿"
}
```

`evidence[]` 各项为 `{criterion_id, expected, observed, references}`；`references`、`artifacts` 和 `attachments` 均为 SA 可解析的记录 ID 数组，原始工具回执、报告或人工材料必须真实存在且属于当前任务、当前阶段尝试及对应受测版本（下游不得引用前序节点的执行回执冒充本阶段依据）。`uncovered` 为本阶段未覆盖的验收项 ID 数组：允许单节点将超出自身验证能力的项记入 `uncovered` 并通过本阶段，但全链完成判定前 SA 必须校验**所有已通过节点给出有效证据覆盖的 `criterion_id` 并集 `⊇` 全部固定 `acceptance_criteria`**。`summary` 是字符串；长产物由 LLM 总结，完整原文和来源仍保存，可按引用读取。`uncertainty` 仅在 `inconclusive` 时为包含 `reason / references / resume_condition` 的对象。超时、工具故障和等待人工属于 SA 管理的执行状态，不塞入角色 `result`。前序组件测试通过不能替代当前节点要求的真机验证。

仅 `custom` 可显式提交 `criterion_id: null`。独立证据仍须填写预期、观察和本步有效回执，可与关联验收项的证据同时提交。`covered_ac` 仅保存有效验收项编号。仅有独立证据时，`covered_ac` 为空，`uncovered` 列出整份清单。通过或失败均须有证据。

平台先校验输出协议、证据归属与可读取性、候选版本有效性，再接受角色结论。命令退出码为零、报告存在、LLM 宣称成功均不足以单独通过业务验收。SA 核验记录的真实性和一致性。程序只判定已声明且可观察的预期，验证设计能否完整覆盖业务需求仍需审查。

<a id="vac"></a>

**真实测试接入边界**。`real_test` 通过 `vac_device` 提交设备操作。通过必须引用本次 VaC 报告，失败可以引用失败报告，或提供本次尝试、当前版本的截图、界面树、日志。已判失败的验收项必须逐项举证。下文展示与 [VaC](../vac/implementation.ai.md) 的通用交接。具体验收项和预期见上方 JSON 示例。Test 在 `run_agent_step` 中提供已授权工具。`session.run` 期间由 Tester 选择验收项并发起调用，SA 绑定本次尝试并复用同一设备，返回已保存的报告 ID。参数传递方式仅为示意。

```python
def authorized_vac_tools(step):
    if step.role != "real_test" or not device_check_allowed(step):
        return []

    def invoke(criterion_id, request):
        # SA 从本次尝试取得可信上下文，复用 Test 已独占的设备
        scope = current_attempt_context(step, criterion_id)
        return run_check(request, scope)

    return [tool("vac_device", invoke)]

# 展开同一会话内对一个验收项的核验
def tester_turn(step_input, call_tool):
    ac = choose_criterion(step_input.acceptance_criteria)
    observe_scene(step_input, ac, call_tool)  # 只观察，手势交给 VaC
    request = design_check(ac, step_input.coding_handoff)
    reply = call_tool("vac_device", criterion_id=ac.id, request=request)

    evidence = {
        "criterion_id": ac.id,
        "expected": ac.description,
        "observed": reply.summary,
        "references": [reply.report_id]
    }
    return build_step_output(step_input, result=reply.result, evidence=[evidence])
```

`tester_turn` 仅展开一次会话内的行为。`build_step_output` 补齐上方的节点输出字段。`verify_output` 先核对节点协议与证据归属，`review_reports` 再查回本次的所有判定和原始依据。已有失败不能忽略，通过时每个已测验收项都要引用本次的对应报告。示例报告 `vac-report-02` 记录点击空白处后弹层仍可见。按实提交时停止推进，改报通过则拒绝。场景操作、校验函数和报告结构见 [VaC 技术实现](../vac/implementation.ai.md)。

## 有序节点列表与串行执行器

首版采用有序列表保存节点，由 SA 串行执行器按顺序推进；不用节点持有 `next` 的链表，也不引入通用工作流框架。节点只处理输入并返回输出，不启动下一节点、不自行调整顺序。可选角色在运行前按计划加入列表，保留未启用理由；角色间不需要消息总线。

```jsonc
{
  "task_id": "task-4729",
  "steps": [
    {"id": "code-test", "role": "coding_test"}, // 必选，平台 test prompt
    {"id": "app-test", "role": "real_test", "skill": "app-verification"},
    {"id": "human-check", "role": "human"}     // 可选，通过工作台提交结果
  ]
}
```

编码测试、真实测试、自定义角色复用 Agent 节点执行逻辑，各自使用独立会话、Prompt、Skill 和权限。人工节点采用相同输出协议，由工作台收集结果，不调用 LLM 代答。

执行顺序：读取当前节点 → 组装固定输入与前序输出 → 事务外执行节点或等待人工 → SA 核验并保存输出 → 成功进入下一节点；失败停止，待定等待解除条件，执行异常立即结束本轮并记为验证失败。既定验收条件不由节点决定，全部必需节点通过且全链 AC 并集覆盖后才能完成验证。

### 核心执行伪代码骨架（语言无关）

以下伪代码表达有序串行调度、按需设备锁、三段式事务边界、单步独立会话执行、收卷核验、全链总对账及节点级恢复的预期结构（不绑定具体语言语法或表名）：

```python
# 数据结构：有序节点列表（无 next 指针）
TestPlan  = { task_id, tested_commit, steps: list[StepConfig], locked: bool }
StepState = { step_id, attempt_id, status, result, covered_ac }

def run_pipeline(run):
    for step in run.plan.steps:
        if step.status == "completed" and step.result == "pass":
            continue                             # 节点级恢复：跳过已完成前置步

        if step.role == "human":
            with sqlite.transaction():
                save_state(step, status="waiting_human")
            return                               # 等待工作台人工提交后唤醒

        # 阶段 A（短事务，毫秒级）：标记当前节点进入执行中并立刻释放库锁
        with sqlite.transaction():
            mark_step_running(run, step)

        # 阶段 B（事务外执行，不占用数据库锁）：组装两层输入并运行节点
        step_input = build_two_layer_input(run, step)
        if step.requires_device:
            device = acquire_or_continue(run, step)     # 新会话才启动 Metro 并重启应用
            verify_device_and_commit(device, step)      # 每步核对版本和前台进程
        output = run_agent_step(step, step_input)       # 独立上下文，按当前 Skill 分配工具

        # 单步收卷核验（先推进 coding_test 测试 commit，再核对本步真实证据归属）
        verify_output(run, step, output)
        reuse = output.result == "pass" and same_device_session(step, next_step)
        if not reuse:
            close_device_if_open()                      # 取消或异常退出也须回收

        # 阶段 C（短事务，毫秒级）：原子保存本步结果与下步就绪状态
        with sqlite.transaction():
            save_step_result(run, step, output)
            if output.result == "pass":
                mark_next_ready(run, step)
                if reuse:
                    claim_next_in_same_transaction(run)
            elif output.result == "fail":
                release_coding_write_lock(run.task_id)  # 释放编码写锁，保留已提交测试代码
                return
            elif output.result == "inconclusive":
                return                                  # 补充澄清后新开一轮

    # 全链结束：校验固定验收清单合集零漏测
    check_all_ac_covered(run)

def run_agent_step(step, step_input):
    session = runtime.create_isolated_session(
        role=step.role,
        prompt=compose_prompt(step.base_prompt, step.user_prompt),
        skill=step.skill,
    )
    tools = [
        workspace_read_tool(readonly=True),
        artifact_read_tool(whitelist_only=True, max_len=...), # 只开放开发补丁与成品报告
    ]
    if step.role == "coding_test":
        if step.write_paths:
            tools.append(test_write_tool(step.write_paths))
        tools.append(test_exec(network=False))                # 编码测试必开，限定在禁网容器内
    if step.requires_device:
        tools.extend(authorized_device_reads(step))          # 仅发布已授权的只读设备工具
    if step.role == "real_test":
        tools.extend(authorized_vac_tools(step))             # 按授权提供核验入口

    raw = session.run(input=step_input, tools=tools)          # 真实调用自动生成 tool-call-xx 回执
    if not is_valid_output_schema(raw):                       # 仅格式错时同会话自纠 1 次
        raw = session.retry_format_fix(error=schema_error(raw))
        if not is_valid_output_schema(raw):
            raise ExecutionError("输出格式仍不合法")
    return parse_step_output(raw)

def verify_output(run, step, output):
    if step.role == "coding_test" and has_new_test_commit(run):
        run.tested_commit = latest_authorized_test_commit(run) # 先推进受测版本再验证据

    for ev in output.evidence:
        independent = step.role == "custom" and ev.criterion_id is None
        if not independent and ev.criterion_id not in run.fixed_ac_ids:
            raise RejectOutput("引用了不存在的验收项")
        for ref_id in ev.references:
            rec = db.get_record(ref_id)
            if (rec is None
                or rec.task_id != run.task_id
                or rec.attempt_id != step.attempt_id          # 拒绝借用前序回执
                or rec.commit_id != run.tested_commit):
                raise RejectOutput("证据归属不合法或伪造")

    if step.role == "real_test":
        review_reports(load_vac_records(run, step), output, run.fixed_ac_ids)

def check_all_ac_covered(run):
    all_covered = union(s.covered_ac for s in run.steps if s.result == "pass")
    missing = run.fixed_ac_ids - all_covered
    if missing:
        mark_run_blocked(run, reason="验收清单存在漏测项", missing=missing)
    else:
        mark_run_verified(run)                                # 仅标记验证完成，不触发 push/MR
        release_coding_write_lock(run.task_id)

def update_plan(task_id, new_steps):
    assert not has_running_verification(task_id)              # 运行期间禁止修改测试计划
    save_plan(task_id, new_steps)

def on_service_restart():
    for step in interrupted_running_steps():
        fail_run_and_step(step, reason="后台执行中断")  # 同一事务写入节点异常、整轮失败和结束时间

def verify_again(task, clarification=None):
    check_plan_criteria_and_commits(task)
    run = create_new_run(task, clarification)
    enqueue(run, index=0)                            # 第一个仓库的编码测试
```

## 版本、存储与恢复

沿用主体 SQLite 保存验证运行、节点顺序、当前进度、阶段尝试、结果、人工输入和产物索引，完整产物存放在 SA 管理的数据目录（沿用当前材料存储能力时可保存于数据库）。当前数据库结构版本为 7，完整原文以 BLOB 存储。一个验证运行绑定 Task、输入修订、角色计划 / Prompt / Skill 版本和各仓库的 `commit_id`；每个阶段保存实际输入输出、受测 commit、原生 Session/Turn、开始结束时间及证据引用。

**开发交接前提**：提交任务相关源码和测试改动是开发过程的最后一步，由开发环节负责完成并交接各仓库完整 `commit_id`。测试节点消费交接的代码和版本信息，不负责执行或复查开发提交步骤；本测试方案不新增开发提交检查节点，也不另设代码快照。

**测试写代码与版本推进（方案 A）**：仅首位「编码测试」允许在授权 `write_paths` 内补充或修改测试代码，并经受控 Git 提交将当前 Run 的受测版本由开发交接 commit 线性推进至新 `commit_id`，针对该版本运行并记录结果；后续节点（真实测试、自定义角色、人工验收）对源码与测试仓一律只读，统一绑定该 `commit_id`，消除中段提交导致前置结果失效的问题。报告、缓存等运行产物通过材料存储保存。验证期间暂停同 Task 编码写入（以工具权限和阶段身份落实），验证结束（通过、失败或中止）即释放限制；失败交回修复时保留编码测试已提交的测试代码供复现与回归，SA 可向编码 Worker 附带失败依据与产物索引（非自动循环）。外部真机/测试环境经 SA 受控测试工具桥接，不给禁网代码容器开网或提权，共享有状态资源按设备/环境 ID 串行排队。本地候选 commit 不等于 push、创建 MR 或交付完成。

节点异常与整轮失败在同一个 SQLite 事务内写入。保留错误、结束时间与原始证据，不写业务结论。服务启动时将旧版等待重试的异常运行收为失败。人工输入校验不通过时仍等待有效输入。一次输出格式自纠不重新执行工具。中止与迟到回调不能覆盖终态。重新验证仅走启动接口，创建新 Run 和首个编码测试节点。

测试工具区分可纠正的请求错误与执行故障。工具参数无效时拒绝请求。设备断开、测试命令超时、容器无法回收等故障直接结束节点，Codex 不能继续调用工具或提交通过结论。正常执行但断言未通过的命令仍保留非零退出码和报告，交由节点据实判定。

## 长产物交接

完整原文先保存，再提供长度适宜的内联内容或摘要加索引。大产物调用 LLM 总结，摘要记录源产物 ID、内容摘要值和生成版本；下一角色通过受控读取工具按需读取全部原文。失败、待定、未覆盖验收项作为独立字段始终传递，不能被摘要省略。摘要错误保留原文索引并显式标记，不将摘要失败转成验证成功或业务失败。证据引用权限与 Task 归属一致，不通过摘要扩散凭据或其他任务数据。

## 状态与完成边界

严格区分节点**执行状态**与**业务结论**：
- **执行状态（SA 调度层）**：`pending`（未启动）、`running`（执行中）、`waiting_human`（等待人工输入）、`completed`（已完成，此时才携带 `result`）、`failed_execution`（执行异常：超时、工具不可用、中断或纠错后仍非法输出）、`cancelled`（已中止）、`invalidated`（因代码版本或固定验收条件变更导致旧结果失效）。
- **业务结论（节点 `result`）**：`pass`（通过）、`fail`（未通过，立即停止链路）、`inconclusive`（待定，必须附带 `uncertainty` 依据与解除条件）。等待人工与执行异常均不得冒充待定或业务失败。计划中未启用的可选角色记录理由，不产生“通过”结果；配置为必需的阶段不能因环境欠缺被静默移除。

全部必需阶段对当前有效候选版本通过、**所有已通过阶段有效覆盖的验收项并集 `⊇` 全部固定 `acceptance_criteria`**、原始依据可追溯、无未解决失败或待定、无执行异常或未完成阶段，才能写入验证完成。当前服务的 `completed` 仅表示本轮结束，需要独立验证状态和 UI 说明，历史任务无验证记录时显示未验证。分析、问答任务的普通结果不自动触发修复验证。后续交付只消费版本化的验证结果引用，仍独立检查权限、目标和实际回执；验证完成不等于 MR 创建、合并或 BUG 关闭。

## 实施与验证

### 1. 仓库 `test_paths` 配置（复用 `.sa/repositories.toml`）

工作台在已授权的任务仓库根目录检查 `__tests__/`、`tests/` 和 `test/` 是否存在。已有目录仅供查看。对通过读取校验的仓库，若 `TaskPermissions.effects()["write"] == "deny"`，则清空该仓库的可写范围。其余仓库由编码测试的 `write` 开关决定是否下发 `test_paths`，无需开发挂载为可写。执行工具写入前重新核对授权、路径和受测提交。

在现有 `.sa/repositories.toml` 的每个 `[projects.<project>.repositories.<repo_id>]` 段落新增可选字段 `test_paths`（glob 白名单数组）：

```toml
[projects.castloop.repositories.castloop-app]
# 仅首位「编码测试」节点允许写入的测试文件范围；省略或 [] 表示只读（仅可运行已有测试）
test_paths = ["tests/**", "__tests__/**", "src/**/*.test.ts", "src/**/*.test.tsx"]
```

首位 `coding_test` 读取该配置并由 `test_write_tool` 归一化校验路径（防 `../` 越界）；后续所有节点忽略该字段，固定为 `[]`（只读）。

### 2. 测试角色 Prompt 基座与 Skill 配置格式

- **平台内置基座 Prompt**：存放于 `sa/verification/prompts/{coding_test,real_test,custom_agent}.md`，与用户补充指令拼接；用户指令与 Skill 均不得覆盖输出协议、只读限制与实测举证要求。
  - `coding_test.md`：独立编码测试身份；禁改业务源码，仅在授权 `write_paths` 补充测试并经受控 Git 提交后执行；代码无法覆盖的项如实填入 `uncovered`；每条 `evidence` 须引用本阶段工具回执。
  - `real_test.md`：独立真机或场景测试身份。代码只读，通过受控工具获取本步依据，禁止借用前序回执。需求冲突按 `inconclusive` 上报。真实测试的通过条件见[接入边界](#vac)。
  - `custom_agent.md`：受控自定义检查身份；加载指定 Skill 方法论，代码只读，遵守统一 JSON 契约与本步举证约束。
- **编码测试**。仓库方案固定勾选「执行测试命令」。保存计划和启动验证都要检查 `coding_test.execute`，关闭时拒绝执行。已保存的旧版独立计划如曾关闭命令，保留原值，由用户在节点配置中显式开启。`write` 独立授权，关闭时仍可运行已有测试。
- **真实测试**。仓库节点选择器将缺少 `vac` 的 Skill 标记为「待配置 VaC」。SA 读取授权时核对目标、行为和工具，启动时再次核对。旧版独立计划如包含 `real_test` 或需要设备的自定义节点，启动时要求改选仓库方案。恢复时检查尚未执行完的真实测试节点，缺少仓库绑定或冻结的 MuMu 配置时停止，禁止回退到 `SA_VERIFY_ADB_SERIAL`。历史结果按原记录读取。
- **Skill 配置格式**：沿用标准 Markdown + YAML Frontmatter，存放于 `.sa/verification-skills/<skill-id>/SKILL.md`：

```markdown
---
id: mumu-app-verification
name: MuMu 真机交互验证
roles: [real_test, custom]
requires_device: true
device_type: android_mumu
tools: [device_status, device_screenshot, device_ui_tree, device_action, device_logs]  # 手势仅供 VaC 使用
---
# 检查步骤说明（注入到节点会话）
```

上例仅展示设备权限字段。真实测试还需提供 `vac` 目标与行为配置，见[完整示例](../../../../examples/verification-skills/android-dialog/SKILL.md)。`device_action` 暂不向任何测试会话发布，即使 Skill 已声明，直接调用也会被拒绝。该声明保留给 VaC 驱动，其他已授权的设备工具仍可读取状态。自定义 Agent 可在连续的设备会话中使用本节点 Skill 授权的只读工具，例如通过 `device_screenshot` 取得当前页面 PNG 和本节点的证据 ID。

### 3. 正式 HTTP 接口路由（沿用 `sa/web.py` 风格）

| 路由 | 用途 | 关键约束 |
| --- | --- | --- |
| `GET /api/tasks/{id}/verification` | 获取验收清单、计划、运行记录、各步状态及节点详情 | 计划预览返回 `prompts` 和 `testPaths`，查看运行时从 `run` 读取启动时保存的同名字段 |
| `POST /api/tasks/{id}/acceptance-criteria` | 保存/确认固定验收清单 | 运行中拒绝；SA 自动递增分配 `AC-N`，删项不复用旧号 |
| `POST /api/tasks/{id}/verification/plan` | 保存/修改测试计划 `steps[]` | **运行中返回 409/400 拒绝**（严格锁定） |
| `POST /api/tasks/{id}/verification/start` | 启动一次新的验证运行 | 核对清单已确认与开发 commit，待定后提交 `clarifyRunId` 与 `clarification`。新一轮从编码测试开始，加编码写锁并唤醒 `scheduler` |
| `POST /api/tasks/{id}/verification/cancel` | 中止当前运行（Cancel） | 标 `cancelled` 并释放编码写锁 |
| `POST /api/tasks/{id}/verification/steps/{stepId}/human-submit` | 提交人工验收结论与依据 | `result` 为 `pass` 或 `fail`，`covered` 至少含一项当前验收条件 ID，`evidence` 去除空白后非空。按 `attemptId` 幂等 |
| `GET /api/tasks/{id}/verification/artifacts/{artifactId}` | 读取完整报告原文或真机截图 | 校验归属当前任务，防跨任务读取 |
| `GET /api/verification/skills` | 获取本地已配置的测试 Skill 清单 | 供工作台节点编辑面板下拉选择 |

### 4. SQLite 表结构（拼入现有 `tasks.sqlite3`，6 张表）

沿用 `sa/db/store.py` 命名约定（`snake_case`、`TEXT PRIMARY KEY`、ISO UTC 时间戳、JSON 文本列、`PRAGMA user_version` 递增迁移）：

1. **`task_acceptance_sets`** 以 `task_id` 为主键。每次保存递增一次 `revision`，确认时写入 `confirmed_at`，保存草稿或清空时置空。
2. **`task_acceptance_criteria`** 以 `(task_id, id)` 为联合主键，关联清单主表。明细保存 `description`、从 0 开始的 `index` 和 `deleted`。迁移时将旧 `position` 原样写入 `"index"`，已删除的编号不再分配。
3. **`verification_plans`**：`task_id` 主键、`steps_json`、`revision`、`updated_at`。
4. **`verification_runs`**：`id` 主键、`task_id`、`plan_revision`、`criteria_revision`、`plan_snapshot_json`、`repo_commits_json`、`status`（`running/verified/failed/inconclusive/blocked_uncovered/cancelled/failed_execution`）、`error`、`started_at`、`finished_at`。
5. **`verification_steps`**：`id`（即 `attempt_id`）主键、`run_id`、`step_id`、`step_index`、`role`、`attempt_no`、`status`（7 种执行状态）、`result`（`pass/fail/inconclusive/NULL`）、`input_json`、`output_json`、`covered_ac_json`、`native_session`、`started_at`、`finished_at`、`error`。
6. **`verification_artifacts`**：`id` 主键、`task_id`、`run_id`、`attempt_id`、`commit_id`、`kind`（`coding_patch/report/screenshot/tool_call`）、`mime_type`、`content`（BLOB）、`digest`、`summary`、`summary_error`、`exposed_to_downstream`（`0/1` 控制下游原文白名单）、`created_at`。

升级到 v7 时，按任务取旧明细的最大版本（含已删除项）。仅在有效项非空且全部已确认时取这些项中最晚的确认时间。旧数据含未知状态或确认项缺少确认时间时，停止迁移并回滚，不推测确认时间。升级保留删除记录、运行快照和证据。迁移前应备份数据库，回退旧版程序时使用对应的旧版备份。

### 5. 验证计划与当前边界

能力级顺序见 [实施进度](../tasks.md#verification-plan)，正式行为场景见 [既有 OpenSpec 规格](../specs/task-verification/spec.md)。上述配置格式、接口路由、表结构与固定验收条件录入确认交互（已同步至 Mock [verification.html](../../../../public/mock/verification.html)）均已确认定稿；先用本地测试仓核验顺序、失败阻断、人工等待、角色隔离、权限、证据、commit 变化与重启，再使用独立 SA Codex 会话、Docker 与 MuMu 设备工具验证真实链路。
