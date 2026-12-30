# VaC · 技术实现 · AI

2026-12-27 · 本地已接入，真机待联调。下文的伪代码说明职责，函数签名以源码为准。 [Human 实现页](overview.human.html#implementation) · [测试节点的接入边界](../task-verification/implementation.ai.md#vac)

## 双 Agent 执行协议

`real_test` 依次完成独立列出验收点、编写、预检、审查、执行与机器判定。Writer 提交受限 JSON 测试程序。Reviewer 只提交审查决定和说明，执行请求必须指明 SA 下发的版本摘要。审查前的盲评输入排除开发交接、测试代码和其他会话记录。每个角色通过只读工具检索受测提交和观察设备。

预检或审查退回最多修改两次。`review_criteria`、`review_draft`、`review_decision` 绑定独立会话和已审摘要。对照所有实际请求和报告校验证据。通过路径不再生成 `review_evidence`。只有已执行的失败和待定报告进入 `diagnosis`，只允许 `artifact_read`。诊断另存为 `review_diagnosis`，模型不可用或回复越权记为 `unavailable`。不改写节点结果，不再要求 Writer 修改或重放操作。

### 无模型复跑

在独立进程运行 `python -m sa.verification.vac_replay --project-dir <配置根目录> --data-dir <任务数据目录> --task <任务ID> --attempt <节点尝试ID> --digest <已审程序SHA-256> --output <新目录>`。沿用本机工作区权限，使用 worktree 时保持 `SA_WORKTREE_ENABLED=1`。数据目录须未被后台占用。复跑只接受本地任务最近一轮已完成的 VaC 节点，核对验收清单、方案版本、提交、设备、镜像及 Skill 权限。启用本体时要求知识与受测提交一致。没有从外部 JSON 注入动作的入口。

一次调用只执行一次，启动新 MuMu 应用会话，写入 `source.json`、`program.json`、逐条原始记录、`result.json` 和获准采集的截图。禁止覆盖已有目录。退出码 0 表示节点通过，1 表示业务失败，2 表示证据不足，3 表示执行错误。复跑永远不调用模型，也不推进工作台节点。

## 本次要验证什么

每次核验都从一条已确认的验收条件开始。AI 选择操作和要检查的属性，VaC 按请求执行。具体操作、检查目标和预期值都由请求提供。

**示例 · 任务 `task-4729` 的 AC-2「点击空白处关闭弹层」**

- **前提**　打开章节详情弹层，确认它已显示。否则无法证明是这次点击关闭了它。
- **操作**　点击弹层外的空白处一次。
- **通过条件**　在原页面确认这个弹层已关闭。只有一条断言，弹层的 `visible` 应为 `false`。

下文用这条要求演示请求和报告。为说明点击回执与验收判定的区别，报告采用「点击已执行，弹层仍可见」的模拟失败分支。

## 项目本体的首建与复用

### 初始化与维护

单独准备领域使用 POST `/api/tasks/{task}/verification/ontology/domains`，例如 `{"domains":["react","web"],"previous":{"react":null,"web":1}}`。基线来自 `knowledge.domainVersions`。React 的构建输入为公共模板、内置文档摘要与出处。模型提交 terms、relations、constraints，来源只能引用平台提供的资料编号。SA 校验命名空间和关系，保存来源与输入指纹。生成前后复核权限与版本，不向该会话开放仓库工具。

构建项目使用 POST `/api/tasks/{task}/verification/ontology`，例如 `{"repository_id":"app","domains":["react","react-native"],"previous":null}`。首次传 `previous: null`，更新传工作台显示的项目版本。可选 `focus` 最长 1000 字。Builder 使用 `source_search(query,path_filter)` 搜索只读导出，并以 `source_context(ref)` 展开本轮命中附近的源码。临时 S 编号由 SA 解析为文件位置与摘要。项目 Builder 的 Codex 回合包含多轮只读检索与最终成图，上限为 900 秒。公共领域与普通任务仍为 300 秒。超时不自动重发，不发布不完整的图。拒绝伪造来源、未选择的领域和悬空引用。

项目候选仍包含 terms、mappings、relations、constraints。选择 React 时，术语还须给出 kind，区分 entity、capability、state、event、component 和 service。项目内关系描述业务与实现，跨层关系指向所选领域中的既有术语。mappings 允许为空。已发布仓库的维护信息通过 counts 返回 terms、relations、constraints 的数量。技术领域不能反向引用项目，设备运行状态不写入知识库。React 项目候选返回了非空术语但未通过图校验时，在原会话反馈错误，仅允许修正一次。重新核对授权及提交，沿用本轮来源。空候选、回合中断或修正失败均不发布。

可选字段 `frameworks` 用已选领域名关联来源，例如 `{"react":"S5","react-native":"S6"}`。SA 从对应 `package.json` 的命中行提取项目声明，按原文保留版本范围，未查证的项留空。会话清单里的 `frameworks` 只说明项目声明，`dependencies` 固定公共领域本体版本，`version` 固定项目知识版本，`metamodel` 标识结构版本。

`sa.ontology` 校验对象和依赖，`sa.db.ontology_dao` 在 SQLite 追加不可变版本。项目与领域分别以范围和版本为键，校验内容摘要。项目依赖精确版本，运行计划记录项目版本。工作台将预览返回的 `knowledgeVersions` 随提交清单发给启动接口。任一启用仓库的版本发生变化，均需重新确认。SQLite v11 合并项目知识和多 Worker 两条升级路径。升级时保留 v9 已有的 `vac_json` 规格和 v10 已有的 Worker 绑定，仅补缺失字段。缺少规格的验收项迁移后该列为空，历史页面记录保留供回看。Tester 收到 manifest、可执行项和缺口，使用 `browse_semantics(query)` 查候选、`resolve_semantics(id)` 查定义、映射、关系、约束与证据，再按需 `test_read`。源码材料不能充当实测。

### 确认与执行

验收项可附加 `vac`，与描述一起保存、确认和冻结。示例中的名称均为夹具。`dismiss_region` 必须对应本入口实际接收点击的区域。可视遮罩、弹层与可点击区域要分别取证。核对触发前的目标可见性，准备阶段仅允许依次点击已确认的入口。触发后只允许读取。无触发的状态检查用 null。控件与包名受 SA 和所选 Skill 限定。

```json
{"step_id":"app:android","screen":"chapters","target":"panel","prepare":["entry"],
 "trigger":{"action":"tap","target":"dismiss_region","exclude":"panel"},"property":"visible","expected":false}
```

```json
{"checks":[{"criterion_id":"AC-2","request":{"steps":[
 {"action":"tap","target":"entry"},{"action":"wait_until","target":"panel"},
 {"action":"tap","target":"dismiss_region","point":{"safe_point":{"subtract":[{"bounds":"dismiss_region"},{"bounds":"panel"}]}}}],
 "expect":[{"target":"panel","property":"visible","expected":false}]}}]}
```

设备节点沿用 Metro 和 MuMu 的会话准备流程。测试程序在设备会话就绪后生成，整批检查通过之前不会发出测试手势。有限顺序 DSL 最多 32 个步骤，无任意代码执行。编译后与确认规格比较并复核驱动绑定。触发时使用同一份新界面树计算差集和安全点。预期仅用于判定。缺失前提、歧义和不稳定界面为待定，观测明确不符为失败。请求保存规格和版本，复核时逐项核对步骤、目标、手势坐标、设备回执和独立断言。下面的交接示例描述未启用本体的模式。

## Test 与 VaC 如何交接

**Writer 编写程序，Reviewer 审查并发起执行，SA 控制设备和报告的最终判定。**

| JSON | 交接方向 | 交接内容 |
| --- | --- | --- |
| ① | Test → Reviewer | 按验收原文独立列出检查点，阶段内禁用工具。 |
| ② | Writer → SA → Reviewer | 提交 `checks`，每项含验收项 ID、页面、目标、操作与断言。预检后审查，按摘要批准执行。 |
| ③ | VaC → SA 存储 | VaC 校验整份请求，按序执行，采集所需属性，逐项判定并保存报告。 |
| ④ | VaC → SA | 返回报告编号、程序判定与实测摘要。 |
| ⑤ | SA → Test | 程序、执行授权及原始证据一致后提交机器结果。只对失败与待定报告附加 Reviewer 诊断。 |

默认模式的 `source_files`、`source_search`、`source_lines` 和 `test_read` 在隔离 Docker 中访问受测提交的普通源码。截图和分页 UI 树用于确认定位，不能凭模型描述认定通过。index 与 parent_index 表示当前快照中的序号和最近可展示祖先的序号。定位允许 id、description、text 或 description_prefix。container 限定祖先，has 要求包含指定后代，引用不含 container 或 has 的基础选择器。selected 读取唯一目标的选中态。lower_half 使用目标中心相对应用窗口中线的位置。same_label 比较独立标签与 compare_to 容器内唯一匹配的完整文本。标题截断或不能独立关联时待定。

模型观察时，`device_ui_tree(offset=0)` 开始一次新快照，其后的分页复用同一份 XML 和记录编号，避免动态列表导致序号错位。切换角色、阶段或发送手势后不能沿用旧快照。Runtime 每次操作与断言仍从设备取证。

当需要导航时，Writer 写入导航步骤，SA 获批后从已授权的普通入口到达场景。普通动态程序以 `tap_element` 起步时，驱动最多等待 30 秒确认页面和唯一目标，等待只读，无需改写程序或多发手势。只有进入场景后的 `read_visibility` 才能作为 `appeared` 的基准。对同一目标使用最近一次读取，其后必须恰有一次触发动作，其余步骤只读。Reviewer 核对准备操作是否必要、是否绕过被测行为。首次触发前就已在目标页时无需导航。

已核验的 Android 设备明确返回 `could not get idle state` 时，SA 用本机 JDK、Android SDK 与 D8 临时构建随包的只读 UIAutomator 测试类，读取当前窗口后清理本次临时文件。缺少工具链或采集失败时不得猜测坐标。此兼容路径依赖设备支持 `uiautomator runtest`。

设备占用由仓库方案决定。整批规则预检通过后才能执行首个动作。

<details>
<summary>JSON 字段定义与示例 · 五组交接数据与行为清单</summary>

**JSON 字段定义与示例**

示例为 JSONC。AI 只返回第 ② 组 JSON，禁止附带结果或权限。

**① Test → AI · 节点输入节选**

```jsonc
{
  "task_id": "task-4729",          // SA 绑定的当前任务
  "role": "real_test",             // 保留原节点标识
  "acceptance_criteria": [         // 固定清单，id 是编号，description 是用户确认的要求
    {"id": "AC-1", "description": "弹层内不显示操作按钮"},  // 前序节点已测
    {"id": "AC-2", "description": "点击空白处关闭弹层"},  // 本次 VaC 测试选择这一项
    {"id": "AC-3", "description": "向下滑动关闭弹层"}  // 前序节点已测
  ]
}
```

**② AI → SA · 一次提交完整规则**

```jsonc
{
  "checks": [{
    "criterion_id": "AC-2",
    "screen": "chapters",
    "targets": {
      "chapters": {"id": "chapters"},
      "chapter_entry": {"id": "chapter_entry"},
      "chapter_dialog": {"description": "章节详情", "outside": "mask"},
      "mask": {"id": "backdrop"}
    },
    "request": {
      "steps": [
        {"action": "tap_element", "target": "chapter_entry"},
        {"action": "wait_until_visible", "target": "chapter_dialog"},
        {"action": "tap_outside", "target": "chapter_dialog"}
      ],
      "expect": [{"target": "chapter_dialog", "property": "visible", "expected": false}]
    }
  }]
}
```

**规则参数取值速查**

| 字段 | 示例 | 含义 |
| --- | --- | --- |
| `criterion_id` | `AC-2` | 选择一项已确认的验收条件。SA 负责核对编号和本次尝试。 |
| `steps[].action` | `tap_outside` | 行为注册表中的名称。`tap` 表示轻点一次，`outside` 指目标边界之外。 |
| `steps[].target` | `chapter_dialog` | 请求操作的目标。示例由驱动定位弹窗并计算外部空白点。 |
| `expect[].target` | `chapter_dialog` | 断言检查的目标。 |
| `expect[].property` | `visible` | 检查目标最终是否可见。属性决定调用哪个读取函数。 |
| `expect[].expected` | `false` | 本例要求目标不可见。只有声明的断言参与判定。 |

打开弹层和等待它出现是为了建立测试前提。AC-2 只验收点击空白处能否关闭弹层。AC-3「向下滑动关闭弹层」要另行提交并独立取证。

**③ VaC 写入 SA 存储 · 单次核验报告（模拟数据）**

每个 `steps[].ref` 指向一次已完成的步骤记录。`references` 按执行顺序列出原请求、界面树、手势回执和步骤记录，版本与尝试由 SA 绑定。下面以 11 条模拟依据为例，实际数量随采集次数变化。Trace 后续可直接关联这些记录。

```jsonc
{
  "report_id": "vac-report-02",       // SA 保存的单次报告 ID
  "criterion_id": "AC-2",             // 与请求绑定的验收项一致
  "result": "fail",                   // 模拟反例，点击成功但弹层仍可见
  "steps": [                          // 按实际顺序关联动作和原始证据
    {"action": "tap_element", "target": "chapter_entry", "ref": "step-open"},
    {"action": "wait_until_visible", "target": "chapter_dialog", "ref": "step-wait"},
    {"action": "tap_outside", "target": "chapter_dialog", "ref": "step-outside"}
  ],
  "assertions": [                     // 每条声明的断言对应一条结果
    {
      "target": "chapter_dialog",     // 本次检查的弹层
      "property": "visible",          // 可见性
      "expected": false,              // 要求关闭
      "observed": true,               // 界面稳定后仍然可见，无法确认时为 null
      "result": "fail"                // 预期与实测不符
    }
  ],
  "references": [                     // 本次调用留存的原始依据
    "request", "entry-tree", "open-receipt", "step-open",
    "dialog-open", "step-wait", "before-tap", "tap-receipt", "step-outside",
    "dialog-settling", "dialog-after"
  ]
}
```

**④ VaC → SA · 每个检查的判定**

```jsonc
{
  "criterion_id": "AC-2",          // 本次核验的验收项
  "result": "fail",                // 业务判定，工具正常返回也可能失败
  "report_id": "vac-report-02",    // 指向已保存的判定报告
  "summary": "已点击弹层外的空白处，界面稳定后章节详情弹层仍可见"  // 供 SA 汇总
}
```

**⑤ SA → Test · 汇总节点输出**

同一节点可发起多次核验，引用多份报告。本例只有一次调用，节点输出引用第 ③ 组的报告 ID。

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

`scope` 由 SA 绑定任务、运行、节点尝试、受测版本、设备和权限。内置模式下 AI 提供验收项编号、页面、目标、行为和预期。节点证据的 `expected`、`observed` 为文字，`references` 指向报告。报告的 `assertions` 保存逐条实测，报告的 `references` 指向原始记录。

**行为清单 · Android 首版**

内置模式支持按目标定位的动作。原始 `tap`、`swipe` 和无目标 `back` 不在内置授权中。显式选用 Skill 时，AI 省略 `screen` 和 `targets`，只引用已登记的目标与动作。

**基础行为 · 一次定位、读取或操作**

| `action` | 参数 | 作用 |
| --- | --- | --- |
| `find_element` | `target` | 在当前界面定位唯一目标，返回控件与边界。 |
| `read_position` | `target` | 仅在请求明确选择该行为时读取目标坐标，供需要前后比较的检查使用。 |
| `read_visibility` | `target` | 读取当前可见性。无法可靠确认时返回未知。 |
| `tap` | `coordinates` | 在获准的坐标 [x, y] 轻点一次。 |
| `swipe` | `coordinates` | 在允许区域从 [x1, y1] 滑到 [x2, y2]，按此顺序传入四个整数。 |
| `back` | 无 | 发送一次系统返回键。实际页面变化还需观察。 |

**高级行为 · 复用基础操作**

| `action` | `target` 示例 | 动作与前提 |
| --- | --- | --- |
| `tap_element` | `chapter_entry` | 定位唯一且可点击的控件，取安全点击点并调用 tap。 |
| `wait_until_visible` | `chapter_dialog` | 在时限内反复读取可见性。普通动态目标使用 30 秒等待窗口，仍受单项 90 秒总时限限制。确认可见后继续，等待期间不点击。 |
| `tap_outside` | `chapter_dialog` | 重新确认弹窗可见，找安全的外部空白点，轻点一次。 |
| `swipe_down` | `chapter_dialog` | 确认可拖动区域，避开内部列表，向下滑动一次。 |
| `press_back` | `chapter_dialog` | 确认弹窗位于前台且没有软键盘拦截，再执行一次系统返回。 |
| `check_visibility` | `chapter_actions` | 在已确认的容器内读取操作按钮组是否可见，保存当步观察。 |
| `open_dialog` | `chapter_dialog` | 定位项目绑定的入口，点击并等待弹窗出现。可复用前两种高级行为。 |
| `open_item_and_return` | `comment-item-7` | 点击列表项，确认进入详情，再返回原列表。 |

**行为与断言分开**　行为清单列出可用能力，具体执行哪些由 `steps` 决定。`expect` 独立声明要核对的结果。仅当验收条件明确需要前后对比时，才在请求中安排相应采集步骤，并由已授权的读取函数使用本次记录。

**权限**。除前文的只读源码检索和设备观察，角色还可以用 `artifact_read` 按编号读取本次执行证据，用 `vac_capability_read` 配合 `id="index"` 获取当前可用能力，再按标识读取 `sa/vac/actions/` 或 `sa/vac/assertions/` 的单项说明。草稿阶段的 `prepare_criteria` 返回同一份 `sa/vac/capabilities.md` 的平台索引。设备指令由驱动执行。`vac_device` 仅作为历史兼容的证据来源标记。

**运行环境**。Writer 和 Reviewer 的每个 Codex 回合限时 900 秒。只读源码快照仅在本次独占 Docker 容器的临时盘内复用。已核验的设备在 `uiautomator dump` 明确返回 `could not get idle state` 时，SA 使用本机 JDK、Android SDK 和 D8 构建自带的 `Hierarchy.java`，在设备临时目录读取动态窗口并清理临时文件。此过程只重试读取，不重复操作。缺少采集条件不能判定通过。

</details>

## AI 和 SA 分别提供什么

- **AI 提交请求**。`criterion_id` 选择一条固定验收项。`request.steps` 指定行为和参数，`request.expect` 指定要检查的目标、属性和预期值。
- **SA 绑定执行范围**。`bind_rules` 从仓库节点取得应用及授权，拒绝模型传入包名、权限、任意命令、实测或结论。每项检查最多 32 个步骤。

内置模式每项允许 1–64 个控件，必须按 `id` 或 `description` 定位。`screen` 引用页面标记。整批最多 32 项。缺少可靠标识时可返回 `{"checks":[],"reason":"缺少页面标记"}`，记录待定，未测项进入 `uncovered`。

## 一次调用怎样串起 VaC 各模块

- **请求 → 计划**　**01 VaCCompiler** 校验整份请求，通过后固定为 `plan`。**02 VaCIR** 仅预留，首版直接传递 `plan`。
- **计划 → 实测**　**03 VaCRuntime** 按 `plan.steps` 执行行为，通过 **04 VaCDriver** 采集断言需要的实测值 `observed`。
- **实测 → 报告**　**05 VaCOracle** 比较 `plan.expect` 与 `observed`。**06 VaCEvidenceManager** 汇总判定和逐步保存的证据。

`scope` 限定可用能力。`ctx` 是本次调用独享的 `VaCContext`，保存临时状态和执行历史。请求结束后临时状态释放，证据和报告独立留存。

```python
def run_check(request, scope):
    plan = validate_and_bind(request, scope)  # VaCCompiler 校验并固定请求，VaCIR 仅预留
    with VaCEvidenceManager.record(scope, plan) as evidence:
        ctx = VaCContext(scope, evidence)     # 本次核验独享的上下文
        try:
            run_steps(ctx, plan["steps"])    # 按请求顺序执行已授权的行为
            rules = plan["expect"]           # 目标、属性和预期值
            observed = collect_observations(ctx, rules)  # 仅采集所需属性的实测值
            verdict, assertions = VaCOracle.compare(rules, observed)
            report = evidence.finish(ctx.history, assertions, verdict)
        except PreconditionNotMet as error:
            report = evidence.inconclusive(ctx.history, error)
    return tool_reply(report)                # 报告保存后返回
```

### `collect_observations` 负责什么

运行时从每条断言中提取 `(target, property)`，相同组合只读一次。驱动采集原始依据并交给证据管理器，已注册的读取函数提取实际值。函数只返回 `observed`，以目标和属性为键。无法可靠读取的值保留为 `None`（JSON 中为 `null`）。

读取函数拿不到 `expected`。下一步 `VaCOracle.compare` 才把预期与实测逐项比较。检查项目改变时，调整 `steps` 与 `expect`。已有能力不足时，按项目补充受控行为或属性读取函数，主流程保持不变。

## 示例 · AC-2 如何得到判定

以下为模拟失败分支。设备已停在章节列表，AI 一次提交第 ② 组请求。`chapter_entry` 和 `chapter_dialog` 都是项目绑定的示例标识，驱动须在当前设备上确认目标。

| 行为 | 设备上的操作 | 本次记录 | 证据 ID |
| --- | --- | --- | --- |
| `tap_element` | 点击章节入口 | 打开操作的回执 | `open-receipt` |
| `wait_until_visible` | 等待章节详情弹层出现 | 已确认弹层可见 | `dialog-open` |
| `tap_outside` | 确认安全区域，点击外部空白处一次 | 点击回执 | `tap-receipt` |

动作结束后，驱动等待界面稳定，核对仍在原页面，保存最终依据 `dialog-after`。`collect_observations` 只读取 `chapter_dialog` 的 `visible`。本例中弹层仍可见。

| 检查项 | 预期 `expected` | 实测 `observed` | 判定 |
| --- | --- | --- | --- |
| 章节详情弹层是否可见 `visible` | `false` | `true` | 失败 |

**AC-2 判为 `fail`。** 若确认弹层已关闭，实测为 `false`，判为 `pass`。若无法确认弹层曾经打开、页面已切换或最终状态不明，判为 `inconclusive`。点击回执本身不能证明关闭成功。

## 同一份报告如何回到 Test

1. **③ 保存报告。** `finish` 把三个动作的记录、最终界面和一条断言关联到 `vac-report-02`。报告的 `references` 指向原始记录。
2. **④ 返回给 SA。** 驱动返回 AC-2、`fail`、实测摘要与报告 ID。
3. **⑤ 汇总节点结果。** SA 关联报告与验收项，失败优先，缺证待定，未测项列入 `uncovered`。

SA 从存储复核本次全部报告，AC-2 失败时停止推进。未接受任何模型判定。

通过单个节点后，测试执行器仍须在链尾核对全部固定验收项。VaC 不决定全链是否完成。

## 附录 · 按模块查阅伪代码

以下伪代码说明设计，省略通用校验、部分行为函数和系统异常处理。真实工具入口见 [TestTools](../../../../sa/verification/tools.py)。

<details>
<summary>Test · 规则生成与独立执行</summary>

```python
reviewer.analyze(criteria)
feedback = ""
for revision in range(3):
    program = writer.write(criteria, feedback)
    digest = sha256(encode(program))
    checks = tools.prepare_rules(program)
    decision = reviewer.review(program, digest)
    if decision.approves(digest) and checks:
        reports = [execute() for execute in checks]
        return audit(reviewer, reports)
    feedback = decision.reason
return record_gap(feedback)
```

</details>

<details>
<summary>01 VaCCompiler · 检查行为、权限与断言依赖</summary>

SA 按当前授权提供 `scope.actions` 和 `scope.readers`。前者按行为名查找执行函数，后者按属性名查找读取函数。每个属性声明支持的目标、预期类型和所需前置步骤。首版示例属性的预期值为布尔值。

```python
def validate_and_bind(request, scope):
    scope.require_current_attempt_and_version()
    scope.require_confirmed_criterion()
    require_exact_keys(request, {"steps", "expect"})
    steps, rules = request["steps"], request["expect"]
    require(isinstance(steps, list) and 0 < len(steps) <= scope.step_limit)
    require(isinstance(rules, list) and len(rules) > 0)

    # 整份请求通过校验前，不执行任何动作
    for step in steps:
        require(isinstance(step, dict) and "action" in step)
        name = step["action"]
        require(type(name) is str and name in scope.actions)
        scope.require_authorized_step(step)  # 参数、目标、底层权限和步骤依赖

    for rule in rules:
        require_exact_keys(rule, {"target", "property", "expected"})
        target, prop = rule["target"], rule["property"]
        require(type(prop) is str and prop in scope.readers)
        scope.require_observable(target, prop)
        scope.require_expected_type(prop, rule["expected"])
        scope.require_dependencies(rule, steps)  # 按属性声明检查所需前置步骤
    return freeze(request)  # 首版直接传递原有 steps 和 expect
```

`require_authorized_step` 核对参数、目标和底层权限，拒绝未知字段。即使只有最后一步越权，前面的动作也不会执行。依赖检查仅针对本次声明的行为和断言。校验无法证明 AI 已覆盖全部自然语言要求。

`freeze` 只固定原有请求。首版不生成独立指令，也不引入显式变量、循环或条件分支语法。

</details>

<details>
<summary>03 VaCRuntime · 按序执行，隔离每次调用的状态</summary>

运行时只负责分派。`args` 是当前步骤除 `action` 外的参数。基础行为与高级行为使用相同的调用方式。需要复用中间结果的行为按自身约定写入 `ctx.state`，重新验证时创建全新的上下文。

```python
class VaCContext:
    def __init__(self, scope, evidence):
        self.scope = scope
        self.driver = VaCDriver(scope, evidence)
        self.evidence = evidence
        self.state = {}    # 仅本次调用中的行为和读取函数可以复用
        self.history = []  # 已执行的步骤和证据 ID

def run_steps(ctx, steps):
    for step in steps:
        ctx.scope.check_active()
        handler = ctx.scope.actions[step["action"]]
        args = {k: v for k, v in step.items() if k != "action"}
        result = handler(ctx, **args)
        ref = ctx.evidence.save_step(step, result)
        ctx.history.append({**step, "ref": ref})
```

`ctx.history` 逐步关联证据 ID。高级行为可组合基础能力，但每个实际操作仍须经授权驱动执行。

</details>

<details>
<summary>04 VaCDriver · 执行操作与采集原始依据</summary>

SA 为当前资源绑定适配器 `scope.adapter`。适配器负责把操作落实到目标环境，按照该环境的稳定条件采集依据。驱动在每次操作、等待和读取时检查权限、中止信号与时限。

```python
class VaCDriver:
    def __init__(self, scope, evidence):
        self.scope = scope
        self.evidence = evidence

    def perform(self, operation, **args):
        self.scope.check_active()
        self.scope.require_operation(operation, args)
        receipt = self.scope.adapter.perform(operation, **args)
        self.evidence.save_receipt(receipt)
        return receipt

    def capture(self, fields):
        self.scope.check_active()
        self.scope.require_readable(fields)
        source = self.scope.adapter.capture(fields)
        self.evidence.save_source(source)  # 原始依据交给证据管理器
        return source
```

前提不成立时停止剩余动作并记录待定。设备失联、采集故障和请求总超时按执行异常处理，中止沿用节点协议。禁止自动重放已产生副作用的动作。

</details>

<details>
<summary>04 VaCDriver 与 05 VaCOracle · 先读取，再比较</summary>

`fields` 只包含去重后的目标与属性。读取函数从同一次采集的依据和本次临时状态中取值，无权改写预期。原始依据已经由驱动保存，判定器只使用声明的规则和实测值。

```python
def collect_observations(ctx, rules):
    # 对同一目标、同一属性只读取一次，不传递预期值
    fields = list(dict.fromkeys((r["target"], r["property"]) for r in rules))
    source = ctx.driver.capture(fields)
    observed = {}
    for target, prop in fields:
        reader = ctx.scope.readers[prop]
        observed[(target, prop)] = reader(source, target, ctx.state)
    return observed

class VaCOracle:
    @staticmethod
    def compare(rules, observed):
        rows = []
        for rule in rules:
            key = (rule["target"], rule["property"])
            actual = observed.get(key)
            if actual is None:
                result = "inconclusive"
            elif actual == rule["expected"]:
                result = "pass"
            else:
                result = "fail"
            rows.append({**rule, "observed": actual, "result": result})

        results = {row["result"] for row in rows}
        if "fail" in results:
            return "fail", rows
        if "inconclusive" in results or not rows:
            return "inconclusive", rows
        return "pass", rows
```

任何一项明确不符即失败。没有明确不符但存在未知项则待定。所有项均有依据且符合预期才通过。`None` 代表未知，`False` 是有效实测值。

</details>

<details>
<summary>06 VaCEvidenceManager 与 Test · 留证、回查和复核</summary>

`record` 关联 `scope` 和 `plan`。`save_receipt` 与 `save_source` 保存原始依据，`save_step` 返回每步的引用。`finish` 汇总 `ctx.history`、`assertions` 和 `verdict`，把报告与已有依据关联。中止或异常退出时保留已完成的步骤、最后一次操作和终止原因。报告保存失败时不能返回通过。

`parse_step_output` 把会话返回的节点输出解析成 `output`。所有结果先核对节点协议、验收项和引用归属。SA 对 VaC 测试的每种结论都查回已有 VaC 记录。声明通过时，额外检查本次全部核验是否通过，且每个已测验收项都有对应报告。

```python
def verify_output(run, step, output):
    validate_node_contract_and_references(run, step, output)
    if step.role == "real_test":
        review_reports(load_vac_records(run, step), output, run.fixed_ac_ids)

def review_reports(records, output, criteria):
    reports = check_originals_and_collect_reports(records, criteria)
    if any(r.result == "fail" for r in reports) and output.result != "fail":
        raise RejectOutput("不能忽略已记录的核验失败")
    if output.result == "pass" and (not reports or any(r.result != "pass" for r in reports)):
        raise RejectOutput("本次核验没有全部通过")
    for ev in output.evidence:
        matches = [r for r in reports if r.report_id in ev.references]
        if any(r.criterion_id != ev.criterion_id for r in matches):
            raise RejectOutput("报告与验收项不符")
        if output.result == "pass" and not matches:
            raise RejectOutput("验收项缺少对应的本次报告")
    if output.result == "fail":
        supported = criteria_with_failed_reports_or_observations(output, records)
        if not supported or not failed_criteria(reports).issubset(supported):
            raise RejectOutput("业务失败缺少本次依据")
```

`check_originals_and_collect_reports` 逐项核对原始记录是否齐全、可读并属于同一任务、运行、节点尝试、受测版本及验收项。待定时等待澄清，执行异常结束本轮。重新验证从编码测试开始，VaC 在新一轮重新操作并取证。

SA 统一生成结论并关联本次报告，不能只选择成功记录。历史节点保留原有现场依据。设备异常结束本轮。

</details>

### 现有代码与接入位置

| 现有接入位置 | 接入职责 |
| --- | --- |
| [规则入口](../../../../sa/verification/vac_rules.py) | 绑定平台能力与控件，汇总判定 |
| [角色与结果协议](../../../../sa/verification/protocol.py) | `validate` 校验举证类型，VaC 测试通过须引用本次 VaC 报告 |
| [节点执行](../../../../sa/verification/vac_review.py) | `VaCReview.run` 编排两名独立 Worker，SA 只执行审查通过的程序 |
| [独立复跑](../../../../sa/verification/vac_replay.py) | `ReplayRequest` 指定任务、尝试和审批摘要。复跑和普通执行使用同一套预检、驱动和机器判定，复跑证据只存入新目录 |
| [证据存储](../../../../sa/db/verification_dao.py) | 复用 `artifact` 留存依据，`accept` 在保存节点结果和推进前完成核对，区分工具调用成功与业务断言通过 |

## 实施后应验证

- 同一请求分别覆盖符合、不符合和无法确认三种结果。AC-2 的正例为弹层关闭，反例为界面稳定后弹层仍可见。
- 未授权请求不得操作设备。前提缺失时不执行依赖它的动作，证据不足时不得通过，设备断开时记录异常。中止后不再执行动作。
- 跨版本、跨尝试或跨验收项借用记录必须被拒绝。关闭 Trace 后仍可核对原始依据。回看证据不触发设备操作。
- 本次含失败报告时，漏报失败项或只引用通过报告也不得放行。设备操作前拒绝未知字段、空预期、非布尔预期、清单外编号及越权请求。
- 验证基础与高级行为的混合执行顺序。末步非法时前面的动作也不能执行。只检查请求声明的属性，不自动采集无关数据。两次调用的临时状态互相隔离。
- 覆盖多个目标的同名属性、实测未知、失败与未知并存、前提缺失、授权撤销和中止路径。核对不同关闭方式各自的报告，不能互相替代。
- 使用不同的授权行为和属性运行同一主流程，确认无需修改调度或判定代码。具体开放项、目标绑定、工具注册方式、序列长度上限与等待窗口待联调。

[产品需求](product.ai.md) · [架构设计](architecture.ai.md)
