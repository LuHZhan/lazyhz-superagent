# 仓库测试方案与资源管理 · 技术实现 · AI

2026-12-18 · [Human 技术实现](overview.human.html#implementation) · [架构设计](architecture.ai.md) · [交互 Mock](../../../../public/mock/verification-plans.html)

以下为**拟接入的配置与交接格式**。示例取自 `castloop-app`，只列相关字段，不能直接覆盖本机配置。镜像名称、设备编号和端口均为示例。

## 接入位置

| 位置 | 已有能力 | 本次增量 |
| --- | --- | --- |
| `sa/repositories/catalog.py`、`sa/execution/environments.py` | 注册仓库、默认环境、测试路径和离线 Docker 环境 | 加载仓库方案，按 ID 解析节点与资源，支持预览、保存和反查引用 |
| `sa/verification/protocol.py`、`tools.py` | 加载 Skill、校验节点、提供受控设备工具 | 在节点协议外解析资源，按选定实例提供工具，替代仅靠固定设备序列号的绑定 |
| `sa/execution/docker.py`、Windows 侧设备管理 | 已有离线命令容器及指定设备的 ADB 操作 | 增加独立的 Metro 服务和 MuMu 启动、占用、连接与释放 |
| `sa/web.py`、工作台、SQLite | 已有任务计划与验证运行记录 | 接入资源管理、仓库方案和任务选择，保存本次解析结果供运行和历史读取 |

## 配置文件与引用

### 1. 仓库负责授权

`.sa/repositories.toml` 保留现有仓库注册，只展示与测试相关的字段。环境省略时沿用 `default`。

```toml
[projects.xnarrator-online.repositories.castloop-app]
base_branch = "dev/1.12_branches"
environment = "default"
test_paths = ["__tests__/**", "tests/**"]
```

### 2. 方案按顺序引用共用节点

`.sa/verification-plans/castloop-app.toml` 由 SA 管理。`project` 和 `repository` 对应上面的仓库条目。`default_plan` 引用本文件中的方案 ID，`steps` 是有序的节点 ID 列表。

```toml
project = "xnarrator-online"
repository = "castloop-app"
default_plan = "app"

[plans.app]
name = "App 完整测试"
steps = ["code", "android"]

[plans.basic]
name = "基础测试"
steps = ["code"]

[plans.release]
name = "发布前验收"
steps = ["code", "android", "review"]

[steps.code]
name = "编码测试"
role = "coding_test"
environment = "castloop-node"
execute = true
write = true
prompt = "使用 Jest 运行相关回归测试，必要时补充测试用例。"

[steps.android]
name = "真实测试"
role = "real_test"
service = "castloop-metro"
device = "mumu-0"
skill = "mumu-app"
package = "com.xverse.castloop"
scheme = "exp+castloopapp"
execute = false
prompt = "重点检查 Android 上的界面与手势，保留关键步骤截图。"

[steps.review]
name = "人工验收"
role = "human"
prompt = "请结合操作记录与证据核对验收条件，并填写结论。"
```

方案 ID 在本仓库内唯一。停用方案可用 `enabled = false` 表达，并取消对应的默认引用。复制方案时允许沿用节点 ID。只改当前方案的共用节点时，分配新节点 ID，只替换当前方案里的引用。明确选择同步时才修改原节点定义。

### 3. 服务与编码测试复用镜像

`.sa/environments.toml` 中的 `environments` 已有支持，`services` 与 `devices` 是本次扩展。现有 `default` 环境继续保留。

```toml
[environments.castloop-node]
image = "lazyhz/castloop-node:v1"
python = "python3"
cpus = 2
memory_mb = 4096
network = "none"

[services.castloop-metro]
environment = "castloop-node"
driver = "expo_metro"
container_port = 8081
publish_host = "127.0.0.1"
allow_outbound = false

[devices.mumu-0]
type = "android_mumu"
root = 'E:\MuMu\MuMuPlayer'
vm_index = 0
adb_server_port = 5038
```

| 读取字段 | 解析结果 |
| --- | --- |
| `steps.code.environment` | 查 `environments.castloop-node` 获取镜像和配额。仅在节点未指定时继承仓库环境，不改变开发 Worker 的配置 |
| `steps.code.write` | 仅在已有读取权限、未被明确禁写、且开启测试写入时使用该仓库的 `test_paths`。不得扩展到业务代码 |
| `steps.android.service` | 查 `services.castloop-metro`，再由其 `environment` 找到同一环境。独立启动服务容器，单独限制网络 |
| `steps.android.device` | 查 `devices.mumu-0`，由 Windows 上的 SA 按实例查询实际设备序列号 |
| `steps.android.skill` | 查 `.sa/verification-skills/mumu-app/SKILL.md`。核对角色、设备类型及工具范围 |

### 4. Skill 描述测试方法和工具

沿用现有 Skill 文件格式，目录名与 `id` 一致。设备工具由 SA 按白名单提供。`execute = false` 关闭 Agent 的 `test_exec`，不阻止 SA 准备环境或提供已获准的设备工具。

```markdown
---
id: mumu-app
name: MuMu Android 应用测试
roles: [real_test]
requires_device: true
device_type: android_mumu
tools: [device_status, device_screenshot, device_ui_tree, device_action, device_logs]
---
打开指定应用，按任务验收条件进入相应页面。采集操作前后的截图，记录实际观察。
```

## Task 选择与交接

示例只描述本次新增的选择数据。`react-web` 的 `web` 方案由该仓库自己的文件定义。顺序按数组保留，未选择的仓库不加入数组。

```json
{
  "project": "xnarrator-online",
  "selections": [
    {
      "repository_id": "castloop-app",
      "plan_id": "app",
      "supplement": "重点检查英文长文案。"
    },
    {
      "repository_id": "react-web",
      "plan_id": "web",
      "supplement": ""
    }
  ]
}
```

1. SA 根据当前 Task 核对仓库归属、读取授权、方案状态、节点引用和资源兼容性。空选择不创建验证运行。缺少引用时定位到仓库、方案、节点和字段，禁止静默换用其他资源。
2. 解开方案引用，按仓库保留节点顺序。不同仓库可有相同的节点 ID，定位时携带仓库 ID。Task 补充说明仅附加到该仓库的节点。保留角色协议，把服务、设备等调度参数交给 SA。
3. 确认时将方案内容、实际选用的资源配置、镜像 ID、Skill 内容和补充说明与任务交接的版本及清单关联，随本次运行保存在 SQLite。运行时分配的设备序列号、宿主机端口和容器标识随对应执行记录保存。历史不重新解析当前 TOML。

## 真实测试的资源生命周期

1. 轮到真实测试时，按设备实例排队，取得使用权后启动或复用本地 MuMu。用本次实际受测 commit 启动独立 Metro。镜像需预备兼容的 Linux 依赖，不能沿用其他 Task 正在运行的 Metro。
2. SA 只在回环地址发布动态端口，并单独限制服务容器出站。普通命令容器保留 `network = "none"`。假设本次分配 `18081`，SA 执行的转发示意为 `adb -P 5038 -s <serial> reverse tcp:8081 tcp:18081`。`5038` 是 ADB 服务端口，设备序列号按实例获取。
3. 使用方案指定的包名和 Scheme 打开兼容的 Dev Client。确认设备加载了本次 Bundle 后再交给 Agent。原生依赖变更时需要匹配的 APK，无法核对版本时阻止继续。
4. 结束、中止、异常退出或重启恢复时，依据执行记录核对资源归属，移除本次转发、停止本次服务并释放设备。不得全局清理 ADB 连接。

## 待确定事项

- **多仓库执行接口**。现有 `protocol.plan` 要求「编码测试必须且只能在首位」。多个仓库各自以编码测试开头，直接拼接会违反约束。接入前需确定分组如何传给执行器，以及后续仓库补测提交对先前结果的影响。原[测试环节协议](../task-verification/implementation.ai.md)本次不改。
- **设备联调**。如何证明当前设备加载了指定版本、由谁提供或安装匹配的 APK，仍需在实际 Docker 与 MuMu 环境中确定。
