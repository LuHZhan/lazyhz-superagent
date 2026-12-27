# 仓库测试方案与资源管理 · 技术实现 · AI

2026-12-27 · [Human 技术实现](overview.human.html#implementation) · [架构设计](architecture.ai.md) · [交互 Mock](../../../../public/mock/verification-workbench.html)

以下为**配置与交接格式**，设备资源的调度仍待联调。示例取自 `castloop-app`，只列相关字段，不能直接覆盖本机配置。镜像名称、设备编号和端口均为示例。

## 接入位置

| 位置 | 已有能力 | 本次增量 |
| --- | --- | --- |
| `sa/repositories/catalog.py`、`sa/execution/environments.py` | 注册仓库、默认环境、测试路径和离线 Docker 环境 | 加载仓库方案，按 ID 解析节点与资源，支持预览、保存和反查引用 |
| `sa/verification/protocol.py`、`tools.py` | 加载 Skill、校验节点、提供受控设备工具 | 在节点协议外解析资源，按选定实例提供工具，替代仅靠固定设备序列号的绑定 |
| `sa/execution/docker.py`、`sa/verification/metro.py`、`mumu.py` | 离线容器与受控 ADB | 独立 Metro、设备排队、版本回执与释放 |
| `sa/web.py`、工作台、SQLite | 已有任务计划与验证运行记录 | 接入资源管理、仓库方案和任务选择，保存本次解析结果供运行和历史读取 |

## 配置文件与引用

### 1. 仓库负责授权

工作台从 `GET /api/verification/plans` 返回的仓库条目读取 `branch`、`environment` 和 `test_paths`，只读预览这三项生效值。未指定环境时沿用 `default`，未指定路径时禁止写入。保存方案只写方案文件，不回写 `.sa/repositories.toml`。

```toml
[projects.xnarrator-online.repositories.castloop-app]
base_branch = "dev/1.12_branches"
environment = "default"
test_paths = ["__tests__/**", "tests/**"]
```

### 2. 方案按顺序引用共用节点

`.sa/verification-plans/castloop-app.toml` 由 SA 管理。`project` 和 `repository` 对应上面的仓库条目。`default_plan` 引用本文件中的方案 ID，`steps` 是有序的节点 ID 列表。

`GET /api/verification/plans` 返回的 `toml` 仅供预览。`rolePrompts` 与执行器共用同一份角色模板，工作台按节点角色展示固定指令、关联 Skill 正文和补充 Prompt。

同一路径的 POST 接收 `project`、`repository`、`revision` 和结构化 `config`，拒绝直接提交 `toml`。默认只改当前方案，修改共用节点时生成新节点 ID。明确勾选同步才提交 `syncStep`，SA 核对该 ID、配置内容和文件版本后写入方案文件。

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
name = "VaC 测试"
role = "real_test"
ontology = false  # 可选。改为 true 时先建模，再生成规则
service = "castloop-metro"
device = "mumu-0"
skill = ""  # 省略或留空使用内置能力，选填 mumu-app 可限定控件和动作
package = "com.xverse.castloop"
scheme = "exp+castloopapp"
execute = false
prompt = "重点检查弹层的点击和滑动关闭行为。"

[steps.review]
name = "人工验收"
role = "human"
prompt = "请结合操作记录与证据核对验收条件，并填写结论。"
```

方案 ID 在本仓库内唯一。停用方案可用 `enabled = false` 表达，并取消对应的默认引用。复制方案时允许沿用节点 ID。只改当前方案的共用节点时，分配新节点 ID，只替换当前方案里的引用。明确选择同步时才修改原节点定义。

### 3. 服务与编码测试复用镜像

`.sa/environments.toml` 中的 `environments` 已有支持，`services` 与 `devices` 是本次扩展。现有 `default` 环境继续保留。

`GET /api/verification/plans` 返回 `installations` 和 `resourceRevision`。SA 在 Windows 两种注册表视图中读取 MuMuPlayer 的安装目录，合并已登记设备的 `root`，只提供存在 `nx_main/MuMuManager.exe` 的本地安装。目录去重，前端只收到 ID 和展示名称。

资源页读取同一响应中的 `lockedResources` 和 `busyDevices`。前者按资源类型和 ID 列出锁定配置的 Task，后者只列出当前持有实例锁的设备 ID。保存时从运行快照重新核对配置锁，包括 Metro 间接引用的 Docker 环境。`resourceToml` 只用允许展示的环境、服务与设备字段生成，不含安装路径和安装选项 ID。

`POST /api/verification/resources` 接收 `kind`、`id`、`create`、`revision` 和 `fields`。`devices` 提交 `installation`、`vm_index`、`adb_server_port`、`enabled`，`services` 提交 `environment`、`container_port`、`enabled`。保存时重新解析选项，拒绝路径和任意网络参数。安装失效仍可单独提交 `enabled = false` 停用。服务只监听本机，容器禁止出站。

Docker 环境也使用该接口。新建时可选填 `copy_from`，由 SA 从同一修订的源配置继承运行用户、进程数、临时空间和超时等限制。编辑时不允许更换来源。示例仅复制配置，不拉取镜像。

```jsonc
{
  "kind": "environments",
  "id": "castloop-test",
  "create": true,
  "copy_from": "castloop-node",
  "revision": "<resourceRevision>",
  "fields": {
    "image": "lazyhz/castloop-node:24",
    "cpus": 2,
    "memory_mb": 4096,
    "enabled": true
  }
}
```

保存前核对文件摘要、仓库默认环境及运行引用。用 tomlkit 更新目标表，核对其他内容未变后原子替换文件。环境变更先经 `EnvironmentCatalog.load` 校验，再仅发布目标 ID。未设置 `enabled` 视为启用。停用保留引用，`EnvironmentCatalog.get` 在每轮启动时拒绝已停用环境，`mumu.freeze` 另行核对设备与服务。

```toml
[environments.castloop-node]
image = "lazyhz/castloop-node:v1"
python = "python3"
cpus = 2
memory_mb = 4096
tmpfs_mb = 1024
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
| `steps.android.skill` | 可省略或留空，启动时使用 SA 内置能力。指定 ID 时按 `.sa/verification-skills/<id>/SKILL.md` 校验角色、启用状态、包名、控件及动作。失效时不自动切换。 |

### 4. Skill 描述测试方法和工具

VaC 的规则生成会话可调用 `test_read`、`artifact_read` 和 `vac_capability_read`。开启 `ontology` 后增加 `vac_ontology_read`，此前的独立建模会话还可调用 `vac_source_search`。工作台通过 `ontologyPrompts.builder` 和 `ontologyPrompts.tester` 预览指令。SA 按[本体交接约定](../vac/implementation.ai.md#项目本体的首建与复用)绑定目标。下方 Skill 仍可限定目标和动作。

工作台的 `public/skill-editor.js` 提交结构化字段，`sa/verification/skill_files.py` 生成文件。两次请求使用同一份数据。

- `POST /api/verification/skills/preview` 返回 `skill` 和 `markdown`，只预览，不写入。
- `POST /api/verification/resources` 再次校验，确认没有活动运行占用后，原子替换 `.sa/verification-skills/<id>/SKILL.md`。请求含 `kind="skills"`、`id`、`create`、`revision` 和 `fields`。新建时版本为空字符串，编辑时用该文件原始内容的 SHA-256，冲突时要求刷新。保存会重新生成 YAML 文件头。
- `fields` 含 `name`、`roles`、`enabled` 和 `body`。VaC 测试另传 `observations` 和 `vac`。SA 根据所选观察权限与动作生成 `tools`，拒绝客户端直接指定工具。
- `vac.screen` 引用页面标记控件。每个控件用 `id` 或 `description` 定位。需要关联的动作必须绑定两个不同的控件，例如 `tap_outside` 通过弹层的 `outside` 找到遮罩。`tap` 和 `swipe` 必须提供 `region`，依次为左、上、右、下的像素坐标。

```markdown
---
id: mumu-app
name: MuMu Android 应用测试
roles: [real_test]
requires_device: true
device_type: android_mumu
tools: [device_status, device_screenshot, device_ui_tree, device_action, device_logs]
vac:
  package: com.xverse.castloop
  screen: chapters
  actions: [find_element, read_visibility, tap_element, wait_until_visible, tap_outside]
  targets:
    chapters: {description: "章节列表"}
    chapter_entry: {description: "章节详情入口"}
    chapter_dialog: {description: "章节详情", outside: backdrop}
    backdrop: {description: "弹层外空白区"}
---
核对已确认的验收项。规则只引用本预设的目标，核验由 SA 完成。
```

目标的 description 只作示例，安装前须换成设备上可唯一定位的真实标识。完整示例见 [Android 弹层 Skill](../../../../examples/verification-skills/android-dialog/SKILL.md)。

## Task 选择与交接

未保存计划时，`get_plan` 返回空列表和版本 0。工作台依据 `choices` 区分仓库未就绪、没有可用方案和待选择。保存空 `selections` 后版本大于 0，表示本次不测试。两种空计划都不能启动验证。旧版 `steps` 仅允许更新已保存且未分组的非空计划。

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

1. 仓库方案草稿保留格式有效但已失效的 Skill ID，工作台按节点标出缺项。启动时 SA 重新核对仓库归属、读取授权、方案状态、节点引用和资源兼容性。缺少引用时定位到仓库、方案、节点和字段，禁止静默换用其他资源。空选择不创建验证运行。
2. 解开方案引用，按仓库保留节点顺序。不同仓库可有相同的节点 ID，定位时携带仓库 ID。Task 补充说明仅附加到该仓库的节点。保留角色协议，把服务、设备等调度参数交给 SA。
3. 确认时将方案内容、实际选用的资源配置、镜像 ID、Skill 内容和补充说明与任务交接的版本及清单关联，随本次运行保存在 SQLite。运行时分配的设备序列号、宿主机端口和容器标识随对应执行记录保存。历史不重新解析当前 TOML。

## 跨节点设备会话

自定义 Skill 的 `observations` 允许 `device_screenshot`、`device_ui_tree`、`device_status`、`device_logs`。SA 生成 `tools` 和设备声明。直接手势仅由 VaC 驱动执行。需要设备的自定义节点可沿用紧邻的设备节点绑定，也可在方案内指定 `service`、`device`、`package`、`scheme`。仅继承资源，权限按自己的 Skill 核对。

1. 轮到需要设备的节点时，按设备实例排队，取得使用权后启动或复用本地 MuMu。用本次实际受测 commit 启动独立 Metro。镜像需预备兼容的 Linux 依赖，不能沿用其他 Task 正在运行的 Metro。
2. SA 只在回环地址发布动态端口，并单独限制服务容器出站。普通命令容器保留 `network = "none"`。假设本次分配 `18081`，SA 执行的转发示意为 `adb -P 5038 -s <serial> reverse tcp:8081 tcp:18081`。`5038` 是 ADB 服务端口，设备序列号按实例获取。
3. 设备连接后按 ADB 服务端口和序列号查找残留会话。只移除两端端口都与记录匹配的旧转发。外部连接占用目标端口时停止。用 [Android Activity Manager](https://developer.android.com/tools/adb) 的 `am start -S -W --user current` 限定包名和 Scheme，先停止再打开目标 Dev Client。核对本轮 Bundle 标记后才开始生成规则。`device_session` 保存 `app_restarted`、`recovered_sessions` 及 `commit_id`，不清除应用数据。
4. 若当前节点通过且下一个节点能共用同一会话，在一个 SQLite 事务内保存结果并领取本次运行的下一步。由同一调度线程继续，新建隔离的 Worker 和工具集。每步单独核对授权、进程和版本，记录各自的 `device_session` 回执。复用时 `reused=true`，`app_restarted=false`，`session_id` 指向首个尝试。
5. 会话结束、中止、异常退出或重启恢复时，依据执行记录核对资源归属，移除本次转发、停止本次服务并释放设备。不得全局清理 ADB 连接。

## 多仓库执行接口

- `POST /api/tasks/{id}/verification/plan` 提交 `selections` 和 `revision`。SA 从任务解析项目，按仓库分别调用 `protocol.plan`。每个节点保留 `repository_id`、`plan_id` 和 `node_id`，以 `仓库 ID:节点 ID` 区分同名节点。
- `GET /api/tasks/{id}/verification` 在可编辑计划的 `choices[].plans[]` 返回有序节点名称 `steps`、VaC 节点下标 `vacSteps`、缺项原因 `problem`、对应节点 ID `problemNode` 和占用中的设备 `busyDevices`。检查配置时不启动设备或容器。
- `GET /api/tasks/{id}/verification/preview` 重新核对方案和资源，返回 `commits`、`planRevision`、未选仓库 `skipped` 和 `busyDevices`。工作台确认后将 `commits`、`planRevision`、`revision` 交给启动接口。启动时仍须重新核对方案、资源与受测版本。
- SQLite 沿用有序节点和尝试记录。每组仅接收本仓库的工作区、开发改动和组内上游材料。编码测试提交后只推进该仓库的 commit。证据按本仓库版本校验，最后按验收项 ID 汇总各组覆盖情况。
- 各节点的 `acceptance_criteria` 使用同一组 `{id, description}`。仓库信息属于节点，验收项不含仓库字段。选择部分仓库时也用完整清单计算未覆盖项。

## 首版设备接入 · 方案 A

- **镜像**。在 SA 根目录使用 `docker build -f docker/verification-expo/Dockerfile -t lazyhz/castloop-node:v1 <受测项目目录>` 预构建 Linux 依赖。专用忽略文件仅放行 `package.json` 和 `package-lock.json`。运行时核对镜像 ID 和这两份清单。SA 将只读导出复制到容器临时目录，在临时入口注入标记。当前适配 npm、项目内 JS/TS 入口和静态 `app.json`。
- **连接**。容器保持 `network=none`。SA 监听 `127.0.0.1`，用固定 `docker exec -i` 转发 HTTP 和 WebSocket 到容器内的 Metro。设备转发使用 `--no-rebind`。实例占用时排队，等待期间允许中止。回收只匹配本次端口对与容器归属。
- **客户端**。由用户手工安装 Android Dev Client。核对包名、版本号和前台 PID。若相对开发基线的 Android、插件、模块、Expo 配置或依赖清单有变化，手工安装匹配的单 APK，并在设备配置中同时登记 `native_commit`（构建来源的完整 Git 提交 ID）和 `apk_sha256`（安装包摘要）。SA 比对原生文件差异和设备实际 APK。配置更改后重新确认运行。
- **证明**。SA 通过 [Expo 开发客户端链接](https://docs.expo.dev/eas-update/expo-dev-client/)加载本轮服务，只采信前台 PID 的 `ReactNativeJS` 日志中匹配 commit 与本轮随机值的整行标记。仅保存 `device_session` 回执，不导出原始设备日志。该回执证明入口执行过，不能替代 VaC 业务证据。缺少标记、进程切换或转发失败会中断本轮。真实设备与镜像组合仍需联调。
