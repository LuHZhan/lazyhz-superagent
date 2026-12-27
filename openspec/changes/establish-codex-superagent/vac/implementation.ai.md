# VaC · 技术实现 · AI

2026-12-27 · 本地已接入，真机待联调。下文的伪代码说明职责，函数签名以源码为准。 [Human 实现页](overview.human.html#implementation) · [测试节点的接入边界](../task-verification/implementation.ai.md#vac)

## 本次要验证什么

每次核验都从一条已确认的验收条件开始。AI 选择操作和要检查的属性，VaC 按请求执行。具体操作、检查目标和预期值都由请求提供。

**示例 · 任务 `task-4729` 的 AC-2「点击空白处关闭弹层」**

- **前提**　打开章节详情弹层，确认它已显示。否则无法证明是这次点击关闭了它。
- **操作**　点击弹层外的空白处一次。
- **通过条件**　在原页面确认这个弹层已关闭。只有一条断言，弹层的 `visible` 应为 `false`。

下文用这条要求演示请求和报告。为说明点击回执与验收判定的区别，报告采用「点击已执行，弹层仍可见」的模拟失败分支。

## 项目本体的首建与复用

仓库方案中仅 `real_test` 节点可设置 `ontology = true`。未设置时工具集和规则格式保持不变。启用后，SA 冻结内置 Builder 的指令。Builder 用 `vac_source_search` 在本次受测仓库中搜索符号、引用和标识，结合 `test_read` 阅读上下文。用 `vac_ontology_read` 按页面查询可复用版本。源码和界面是事实依据，期望始终来自验收条件。

Builder 一次返回 `pages`、`coverage` 和 `gaps`。页面按 `screen` 区分，可提交完整定义或引用经核对的版本。SA 验证定义、证据和当前授权后发布。Tester 用同名查询工具读取本次页面，交回 `checks`。每项只含 `criterion_id` 和 `request`，由 SA 注入目标绑定。编译、证据采集和 Oracle 保持原有顺序。

### 单独查询项目本体

通过 `sa.ontology` 的公开接口即可构建和查询关系。下面只给出 #4729 的语义部分。缺少控件标识、来源和授权时，程序仍能查询弹层与遮罩之间的关系，不能据此操作设备。

```python
from sa.ontology import build_ontology

model = build_ontology(
    classes={
        "Mask": {},
        "Dialog": {"slots": {"outside": "Mask"}, "actions": ["tap_outside"]},
    },
    instances={
        "chapter_dialog": {"class": "Dialog", "slots": {"outside": "backdrop"}},
        "backdrop": {"class": "Mask"},
    },
)
dialog = model.instances["chapter_dialog"]
mask = model.instances[dialog.relations["outside"]]
assert mask.kind.is_a("Mask")
assert "tap_outside" in dialog.kind.actions
```

### #4729 的数据如何流转

| 阶段 | 实现入口 | 数据与边界 |
|---|---|---|
| 固定范围 | `sa/verification/engine.py` | 同一 VaC 尝试内分别创建 Builder 和 Tester。冻结建模 Skill、规则指令、项目预设和受测仓库。 |
| 寻找证据 | `sa/verification/skills/build-ontology/SKILL.md`、`sa/execution/source_search.py` | 按业务名查找入口，再追踪定义与调用点。每次最多返回 24 行命中，单文件上限 2 MiB，扫描上限 64 MiB。截断时缩小路径范围。 |
| 构建本体 | `sa/ontology/builder.py`、`sa/ontology/model.py` | `build_ontology` 解析单继承、类型与单值关系，返回只读的类和实例。只保存动作声明，不触碰设备。 |
| 核对来源 | `sa/ontology/sources.py`、`sa/ontology/versions.py` | 将本次检索编号解析为可复查的位置。跨提交核对文件摘要，来源改变或缺失时拒绝复用。 |
| 适配 VaC | `sa/verification/vac_ontology.py`、`sa/verification/vac_targets.py` | 校验定位常量、动作依赖与预设，将实例关联映射为驱动目标。操作前的一份界面树仅提供定位提示。 |
| 发布或复用 | `sa/verification/ontology_session.py`、`sa/db/ontology_dao.py` | 会话核对本次仓库和尝试，页面版本与建模记录在同一事务中写入。Tester 只能查询固定版本。 |
| 编译与判定 | `sa/verification/vac_rules.py`、`sa/verification/tools.py` | SA 注入绑定，逐项预检目标、属性与指定动作。整批通过后才操作设备。最终断言由 VaCOracle 根据当次证据判定。 |

以章节详情为例，`Dialog` 是类，`chapter_dialog` 是页面上的实例。`visible` 是运行时读取的布尔槽，`outside` 是指向外部遮罩的关系槽。「只能指向一个 Mask 实例」就是这个槽的侧面（facet）。`tap_outside` 是需要该槽的动作。以下为示例，搜索编号只在当前建模会话中有效。

```json
{
  "pages": [{
    "screen": "chapters",
    "classes": {
      "Screen": {},
      "Button": {"actions": ["tap_element"]},
      "Mask": {},
      "Dialog": {
        "slots": {"visible": "bool", "outside": "Mask"},
        "actions": ["wait_until_visible", "tap_outside"]
      }
    },
    "instances": {
      "chapters": {"class": "Screen", "id": "chapters", "sources": ["S1"]},
      "chapter_entry": {"class": "Button", "id": "chapter_entry", "sources": ["S2"]},
      "backdrop": {"class": "Mask", "id": "backdrop", "sources": ["S3"]},
      "chapter_dialog": {
        "class": "Dialog", "id": "chapter_dialog", "label": "章节详情",
        "slots": {"outside": "backdrop"}, "sources": ["S4", "S3"]
      }
    }
  }],
  "coverage": {"AC-2": {"screen": "chapters", "target": "chapter_dialog", "trigger": "tap_outside"}},
  "gaps": {"AC-1": "按钮组尚无可靠标识", "AC-3": "未确认拖动把手"}
}
```

- **共享定义**存入 `verification_ontology_versions`。主键为隔离范围、页面名和版本号。范围包含项目、仓库登记、受测包、Skill ID 和预设。版本从 0 开始。SA 用路径、行号与文件 SHA-256 替换临时编号，不持久化搜索片段。相同定义沿用版本。两个会话同时改同一页且内容不同，后提交者需重新核对。
- **历史查询**返回 `reusable`。提交不同时，SA 重新读取该页面引用的所有文件并核对摘要。缺失或变化时只返回待复核路径。只有本次已核对的页面才能用 `{"screen":"chapters","version":0}` 引用。修订时重新检索来源，交回完整页面。
- **本次记录**存入 `ontology_build`。其中 `versions`、`reused`、`pages`、`coverage`、`gaps` 和 `observations` 用于回看。页面不在前台时没有定位提示，未唯一确认的控件记为 `null`。验收项逐一关联或说明缺口。全部缺失时只生成待定结果，无测试会话和手势。
- **测试规则**仍使用用户确认的预期。AC-2 要求点击空白处，`tap_outside` 必须针对该弹层执行一次，之后只能读取或等待。若 `trigger` 为空，Tester 可以从其他控件准备页面，但不能对核对对象发起手势或调用 `press_back`。每份 `vac_request` 记录 `ontology` 关联及版本。实测仍可见时，`expected=false`、`observed=true`，判定为 `fail`。建模成功不增加任何通过项。

源码字面量只能证明该标识出现过。组件是否真的挂载、事件是否生效、自然语言是否被正确理解，仍须依靠当次执行和验收审查。下面的原有交接示例描述关闭建模时的流程。

## Test 与 VaC 如何交接

**AI 只生成规则。SA 在生成会话结束后完成校验、执行、判定及报告复核。**

| JSON | 交接方向 | 交接内容 |
| --- | --- | --- |
| ① | Test → AI | SA 提供只读代码、交接材料、应用包名和固定验收项。 |
| ② | AI → SA | 返回 `checks`，每项含验收项 ID、页面、目标、操作与断言。会话结束。 |
| ③ | VaC → SA 存储 | VaC 校验整份请求，按序执行，采集所需属性，逐项判定并保存报告。 |
| ④ | VaC → SA | 返回报告编号、程序判定与实测摘要。 |
| ⑤ | SA → Test | 汇总本次全部报告及未覆盖项，复核证据并推进。 |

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
| `wait_until_visible` | `chapter_dialog` | 在时限内反复读取可见性。确认可见后继续，等待期间不点击。 |
| `tap_outside` | `chapter_dialog` | 重新确认弹窗可见，找安全的外部空白点，轻点一次。 |
| `swipe_down` | `chapter_dialog` | 确认可拖动区域，避开内部列表，向下滑动一次。 |
| `press_back` | `chapter_dialog` | 确认弹窗位于前台且没有软键盘拦截，再执行一次系统返回。 |
| `check_visibility` | `chapter_actions` | 在已确认的容器内读取操作按钮组是否可见，保存当步观察。 |
| `open_dialog` | `chapter_dialog` | 定位项目绑定的入口，点击并等待弹窗出现。可复用前两种高级行为。 |
| `open_item_and_return` | `comment-item-7` | 点击列表项，确认进入详情，再返回原列表。 |

**行为与断言分开**　行为清单列出可用能力，具体执行哪些由 `steps` 决定。`expect` 独立声明要核对的结果。仅当验收条件明确需要前后对比时，才在请求中安排相应采集步骤，并由已授权的读取函数使用本次记录。

**权限**。模型只能调用 `test_read`、`artifact_read` 和 `vac_capability_read`。后者以 `id="index"` 获取当前可用能力，再按标识读取 `sa/vac/actions/` 或 `sa/vac/assertions/` 中的单项说明。只接受允许列表中的标识。草稿阶段的 `prepare_criteria` 返回同一份 `sa/vac/capabilities.md` 的平台索引。设备指令由驱动执行。`vac_device` 仅作为历史兼容的证据来源标记。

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
with readonly_session(test_read, artifact_read, vac_capability_read) as ai:
    payload = ai.generate(step_input)  # 一次返回整批 checks
output = tools.run_rules(payload)     # 此时会话已关闭

# run_rules 内部
rules = bind_rules(payload, step, criteria)
if not rules:
    return record_gap(payload["reason"])
checks = [prepare_vac(run, *rule) for rule in rules]
reports = [execute() for execute in checks]
return build_result(reports, criteria)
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
| [节点执行](../../../../sa/verification/engine.py) | `_run_agent` 只生成规则，关闭后由 `TestTools.run_rules` 独立执行 |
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
