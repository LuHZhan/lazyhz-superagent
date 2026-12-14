# 测试环节 · 技术实现 · Human

2026-12-15 更新。对应 [AI 文档](implementation.ai.md)。[打开独立 Mock](../../../../public/mock/verification.html) 可体验已确认的交互，页面使用模拟数据。

## 如何检查前端交互

以 #4729 为例，按[产品需求](product.human.md#为当前任务调整节点)核对以下行为（VERIFY-09）。

1. 真机测试执行时，连线光点向右移动，当前卡片有脉冲和连续推进的进度条。日志刷新时，验收项的旋转图标应当能转满一圈。切换倍速或暂停再继续，进度不跳回起点。
2. 单击「组件回归」查阅已完成的结果，再双击打开配置。侧面板从右滑入并渐显，点击遮罩时滑出并渐隐。修改名称后点遮罩，再打开仍是原名。
3. 在组件回归与真机测试之间插入性能测试，确认演示保留前两项通过记录。切到另一任务再回来，两个任务的节点互不影响。用拖拽或位置选择器调整顺序，再确认删除。编码测试始终在首位。
4. 在人工节点检查材料，空白依据不能提交。填写后通过才会继续，未通过则停止。刷新会还原样例，不能用这个现象验收真实任务的恢复能力。

## 输入结构 · SA → 测试节点

以下用 JSONC 展示结构和中文注释；实际传输使用 JSON。示例值不代表真实测试记录。

```jsonc
{
  "task_id": "task-4729",           // 当前任务
  "role": "coding_test",           // coding_test / real_test / custom / human
  "requirement": "修复章节详情弹层", // 原始需求
  "supplements": [                 // 用户补充及其消息来源
    {"message_id": "message-18", "text": "其他入口行为不变"}
  ],
  "attachments": ["material-01"],   // 已保存的附件引用
  "acceptance_criteria": [          // SA 提供的固定验收条件，节点不能改写
    {"id": "AC-3", "description": "其他入口行为不变"}
  ],
  "repositories": [                // 本次涉及的代码仓库，可有多个
    {
      "id": "castloop-app",
      "commit_id": "<完整 commit SHA>", // 开发交接的受测版本
      "workspace": "/workspace/app",   // 当前节点可访问的工作目录
      "permissions": {
        "read": true,               // 允许读取此仓库
        "write_paths": ["tests/**"], // 示例：只允许修改测试文件
        "execute": true             // 允许在受控环境执行命令
      }
    }
  ],
  "previous": {                     // 上一步交接，字段与输出结构一致
    "result": null,                 // 首步为 null；编码结束不代表测试通过
    "description": "已完成候选修改",
    "evidence": [],
    "artifacts": ["patch-01"],       // 完整改动等产物引用
    "summary": "增加入口判断，请独立验证",
    "uncovered": ["AC-3"],          // 尚未验证的验收项
    "uncertainty": null
  }
}
```

首步的 `previous` 来自编码 Worker；后续来自 SA 已接受的前序节点输出。

## 输出结构 · 测试节点 → SA

各角色使用相同结构，依据需要关联验收项和实际执行记录。

```jsonc
{
  "result": "pass",       // pass 成功 / fail 失败 / inconclusive 待定
  "description": "其他入口的组件回归测试通过；未进行真机验证",
  "evidence": [           // 支撑本阶段结论的依据
    {
      "criterion_id": "AC-3", // 对应输入中的验收项
      "expected": "其他入口仍显示原有按钮",
      "observed": "对应组件测试的按钮显示断言通过",
      "references": ["tool-call-01", "report-01"] // 真实执行记录与报告引用
    }
  ],
  "artifacts": ["report-01"], // 完整产物引用，不用摘要替代原文
  "summary": "组件测试通过，下一角色继续验证真机交互",
  "uncovered": [],        // 本阶段未覆盖的验收项 ID
  "uncertainty": null     // 成功或失败时为 null；待定时填写下方对象
}
```

当 `result` 为 `inconclusive` 时，`uncertainty` 的结构为：

```jsonc
{
  "reason": "两份设计稿对按钮显示要求不一致", // 待定原因
  "references": ["design-01", "design-02"], // 支持判断的材料引用
  "resume_condition": "用户确认采用哪份设计稿" // 满足什么条件后继续
}
```

长产物完整保存，调用 LLM 生成摘要后通过引用交接。完整约束见 [AI 文档的数据契约](implementation.ai.md#输入与输出契约)。

## 代码版本与操作权限

提交改动是开发过程的最后一步。测试接收开发交接的代码和 `commit_id`，不负责执行或复查开发提交步骤。本地 commit 也不代表已经 push 或创建 MR。

`permissions` 说明节点能读取哪些代码、能修改哪些测试文件，以及能否执行命令。这些权限由 SA 和执行环境落实，不能靠 Agent 自己声明或扩大。

## 如何执行与保存进度

编码测试、真实测试和自定义角色复用 Agent 节点执行逻辑，通过 Prompt、Skill 和权限配置区分。人工节点通过工作台收集结果，但使用相同的输出结构。

SA 使用现有 SQLite 保存节点顺序、执行状态、输入输出和受测 commit：

- 本阶段结果与下一阶段就绪状态一起保存，保存成功后才启动下游。
- 等待模型返回或执行命令时，不占用数据库事务。
- 重启后读取已有进度；对中断时仍在运行的节点，先核对实际执行情况，再继续处理。

**尚未确定**：具体测试文件范围、Skill 配置格式、接口路由和真实运行中切换计划的时机。独立 Mock 已完成界面交互验证，真实存储、调度和权限校验尚未接入。
