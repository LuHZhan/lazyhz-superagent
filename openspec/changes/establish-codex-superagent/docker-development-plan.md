# Web 与 App 的 Docker 开发环境方案

2026-12-07 · 讨论稿，待实施。关联 [人类概览](overview.md) 和 [技术设计](design.md)。

建议两个仓库共用 Node.js 22 基础镜像，各自按 lockfile 构建依赖镜像。首轮目标是让 Worker 在离线容器中复现缺陷、修改获准的代码，并用真实项目的类型检查和定向测试验证修复。

## 仓库与工具链

以下是本次检查的本地分支快照。依赖版本取自 `package-lock.json`，实施时按 Task 实际检出的版本重新核对。

| 项目 | Web | App |
|---|---|---|
| 仓库 | XNarrtorReactClient | CastloopApp |
| SA 仓库 ID | `react-web` | `castloop-app` |
| 检查基线 | `master` · `267b3e81d` | `dev/1.12_branches` · `3fe015aa` |
| 框架 | Next.js 15.5.14 | Expo 57.0.28、React Native 0.86.3 |
| React | 18.3.1 | 19.2.3 |
| TypeScript | 5.9.3 | 6.0.3 |
| 测试 | Node Test、tsx 4.21.0 | Jest 29.7.0、jest-expo 57.0.6 |
| ESLint | 9.39.4 | 9.39.5 |
| 包管理 | npm，lockfile v3 | npm，lockfile v3 |

Web 的 Logto 依赖要求 Node.js `^22.14.0`，Expo SDK 57 最低要求 22.13.x。建议选取满足两者的 22.x 补丁版本，固定 Node.js、npm 版本和基础镜像 digest。[Expo 兼容矩阵](https://docs.expo.dev/versions/v57.0.0/)

## 图一 · 镜像与执行架构

实线表示运行时调用或挂载，虚线表示构建与镜像来源。图中两个容器展示同一 Task 同时获准访问两个仓库的情况。实际按需创建。

```mermaid
flowchart TB
    SA["SA 任务调度"] --> W["Codex Worker · 宿主机 App Server"]
    W --> T["WorkspaceTools · 核对 Task 与仓库权限"]
    T --> D["DockerExecutor · 按 Task 和 Environment 选择容器"]
    D --> WC["Web 开发容器"]
    D --> AC["App 开发容器"]
    WC --> WR["/workspace/react-web<br/>当前 Task 的 Web 工作区"]
    AC --> AR["/workspace/castloop-app<br/>当前 Task 的 App 工作区"]
    subgraph Images["镜像构建"]
        B["公共基础镜像<br/>Python 3、Node.js 22、Git、rg"]
        B -.-> WI["Web 镜像 · Web lockfile"]
        B -.-> AI["App 镜像 · App lockfile"]
    end
    WI -.-> WC
    AI -.-> AC
    classDef base fill:#eee5ff,stroke:#9974cc,color:#302452
    classDef runtime fill:#e0efff,stroke:#6699cc,color:#153752
    class B base
    class WC,AC runtime
```

- **基础镜像** `lazyhz/worker-node22` 采用 Debian / glibc。保留 SA 文件工具需要的 Python 3，提供 Node.js、npm、Git、ripgrep、Bash、jq、curl。原生依赖编译所需的 make、g++ 放在构建阶段。
- **项目镜像** `lazyhz/worker-react-web` 和 `lazyhz/worker-castloop-app` 分别包含自己的 Linux 依赖及开发依赖。TypeScript、ESLint、Jest 和 Expo 使用项目版本。Web 现有 Dockerfile 的最终阶段用于部署，开发镜像需额外保留测试工具。
- **配置归属** SA 维护通用模板和构建逻辑。本地仓库配置提供项目映射和依赖清单。已有 Python 镜像可继续服务 Python 项目。

## 图二 · 离线依赖与验证流程

现有 DockerExecutor 限制容器联网，根文件系统只读，仓库按授权读写。`/tmp` 默认 128 MB 且带 `noexec`。仓库挂载会遮住镜像同路径下预装的文件。Web 类型检查还可能生成增量缓存。因此建议将依赖放在挂载点之外，并为每个 Task、每个仓库准备可写的验证目录。[Docker 挂载语义](https://docs.docker.com/engine/storage/bind-mounts/) · [现有执行器](../../../sa/execution/docker.py)

```mermaid
flowchart TD
    A["读取当前工作区的 package.json 和 package-lock.json"] --> B["计算依赖指纹"]
    B --> C{"本机有匹配的镜像？"}
    C -->|有| D["复用镜像并固定 image ID"]
    C -->|缺失或不匹配| E["首版提示在宿主重新构建"]
    E --> F["构建阶段联网执行 npm ci"]
    F --> D
    D --> G["按 Task 和 Environment 启动离线容器"]
    G --> H["挂载获准的工作区"]
    G --> I["提供镜像内的 Linux 依赖"]
    H --> J["同步当前代码到独立验证目录"]
    I --> J
    J --> K["运行类型检查或定向测试"]
    K --> L["记录命令、退出码及结果"]
    L -->|获准修改后重新验证| A
```

依赖指纹至少包含两份清单、基础镜像、目标平台、npm 版本和安装参数。构建时仅提供必要清单与构建文件，排除业务凭据。两仓 lockfile 都引用了 npm 官方源和镜像源，构建前需核对可达性。使用 `npm ci` 安装开发依赖并校验清单一致性。[npm ci](https://docs.npmjs.com/cli/v11/commands/npm-ci/)

建议的容器目录以 Web 为例。

```text
/opt/sa/dependencies/node_modules/   镜像预装的 Linux 依赖
/workspace/react-web/               获准的 Task 工作区，修改和交付以这里为准
/validation/react-web/              独立可写的验证目录
  node_modules/                     与依赖指纹匹配
  src/、tests/、项目配置             当前代码快照
  .next/、测试缓存                   可清理的生成物
/tmp/                               小型临时文件
```

**待实现的执行器能力**包括准备验证目录、检查挂载与权限、提供依赖、同步快照和回收临时数据。建议使用 Task 独立的 Docker volume，并在验收时核对容量、权限和生命周期。依赖可通过复制或只读挂载提供，具体方式需验证 Next.js、Metro、Jest 的路径解析。

每次验证应纳入未提交修改、新增和删除，清除上次快照的残留。排除宿主 `node_modules`、Git 管理目录和无关生成物。两仓均跟踪部分环境文件，测试所需配置应单独筛选。只读任务的测试产物留在验证目录。权限撤销时同步停止相关执行并隔离旧快照。Trace 应能关联工作区版本、镜像 ID、命令与结果。

## 验证范围

| 仓库 | 首轮验收 | 后续扩展 |
|---|---|---|
| Web | `npm run typecheck`、相关单测或组件测试。存档问题可用 `npm run test:restore-progress` | `npm run lint`、`test:unit`、`test:component`、`test:integration`、`build`，按需准备 i18n、Mock、MySQL、Redis、Playwright 和 Chromium |
| App | `npm run typecheck`、`npm test -- --runInBand <测试路径>` | `npm run lint`、`npm run test:ui`、`npm run test:push`、原生构建和设备验证 |

App 包含自定义原生模块，设备联调使用 Expo development build。按仓库的 `docs/android-local-apk-build.md`，Android 候选环境包括 JDK 17、SDK Platform 36、Build-Tools 36.0.0、NDK 27.1.12297006、Gradle 依赖和 ADB。实施时核对实际原生工程。iOS 构建另接 macOS 和 Xcode。

## 本地配置草案

`.sa/environments.toml` 的资源值为初始建议，需结合并发与真实构建峰值调整。标签为示例，执行时需核对依赖指纹和实际 image ID。

```toml
[environments.react-web]
image = "lazyhz/worker-react-web:node22-v1"
python = "python3"
user = "1000:1000"
cpus = 2.0
memory_mb = 4096
pids_limit = 512
tmpfs_mb = 512
timeout_seconds = 300
network = "none"

[environments.castloop-app]
image = "lazyhz/worker-castloop-app:node22-v1"
python = "python3"
user = "1000:1000"
cpus = 2.0
memory_mb = 4096
pids_limit = 512
tmpfs_mb = 512
timeout_seconds = 300
network = "none"
```

在 `.sa/repositories.toml` 对应的已有仓库表内添加 `environment` 字段。下例只展示映射，合并时保留路径、基线分支及权限配置。

```toml
[projects.xnarrator-online.repositories.react-web]
environment = "react-web"

[projects.xnarrator-online.repositories.castloop-app]
environment = "castloop-app"
```

## 实施顺序与验收

| 阶段 | 优先级 | 完成条件 |
|---|---|---|
| 1 | P0 | 公共镜像可用非 root 身份运行 Python、Node.js、npm、Git 和 rg |
| 2 | P0 | 两个项目分别构建，离线加载依赖。指纹不匹配时提示手动重建 |
| 3 | P0 | 只读仓库可测试，写入受限。验证快照反映最新修改，生成物与不同 Task 相互隔离 |
| 4 | P0 | 两个真实仓库分别记录基线、类型检查和定向测试结果，区分原有失败与新增回归 |
| 5 | P1 | 依赖变化时自动更新镜像，普通源码修改复用已有镜像 |
| 6 | P1 | Playwright 验证 Web 页面交互 |
| 7 | P2 | Android 构建、模拟器或真机验证 |
| 8 | P2 | iOS 独立构建节点 |

建议首轮完成阶段 1–4。当前证据来自仓库清单和 SA 执行器检查，两个 Node.js 项目镜像及真实测试结果均待验收。
