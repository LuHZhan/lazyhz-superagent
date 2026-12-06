# Python Worker 开发镜像

为 SA 的 Linux 工作容器提供 Python、ripgrep（`rg`）、Git 和 Ruff。此镜像用于 Python 项目的测试与静态检查；Node、JDK、Android SDK 等实际 App 工具链需要另行准备。

在项目根目录使用 PowerShell 构建：

```powershell
docker build --pull=false -t lazyhz/worker-python:3.13-ruff0.17.6-v1 docker/worker-python
```

构建上下文限定为本目录，`.dockerignore` 只放行 Dockerfile。镜像不包含 SA 源码、`.env.local`、用户登录或仓库凭据。基础镜像固定为 digest，Ruff 固定为 0.17.6；Debian 软件包从基础镜像配置的软件源安装，实际解析版本写入 `/opt/sa-toolchain.txt`，不宣称每次重建的内容完全相同。SA 在创建任务容器时将标签解析为本机 image ID 并记录。

构建需要联网下载包；任务容器继续使用 `--network none`，不会临时安装缺失依赖。可先在与 SA 相同的主要运行限制下检查版本：

```powershell
docker run --rm --read-only --network none --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,noexec,size=128m,mode=1777 lazyhz/worker-python:3.13-ruff0.17.6-v1 cat /opt/sa-toolchain.txt
```

将 `examples/environments.toml` 复制到本机 `.sa/environments.toml`，或将已有环境的 `image` 改成上述标签。不要覆盖已有仓库配置；镜像更新后应在新任务中验收。

`RUFF_CACHE_DIR=/tmp/ruff-cache` 让 Ruff 可以检查只读挂载的仓库。Windows 挂载文件的所有者可能与容器 UID 不同，因此镜像的 Git 系统配置仅信任 `/workspace/*` 下的任务 clone，未使用 `safe.directory=*`；此配置不会改变 SA 的仓库授权或 Docker 挂载权限。依据：[Git safe.directory](https://git-scm.com/docs/git-config#Documentation/git-config.txt-safedirectory)、[Ruff 文档](https://docs.astral.sh/ruff/)。

镜像设置 `core.untrackedCache=false`，避免读取 Windows 索引时出现 `untracked cache is disabled on this system or location`。该缓存只用于加快未跟踪文件扫描，关闭后不改变 diff 或权限行为；镜像预检同时检查只读 Windows bind mount 上的 Git 和 Ruff。

此版本用于当前 Windows 宿主检出、Linux 容器执行的路径，Git 默认 `core.autocrlf=true`，与宿主 checkout 策略一致，避免将未修改的 CRLF 文件显示为 diff。项目 `.gitattributes` 或仓库本地 Git 配置仍优先；换用其他检出策略时需相应调整镜像并预检。Worker 不应为了清除换行噪声改写测试或说明文件。

工具存在不代表业务验收通过：实际任务仍须保存 `workspace_exec` 返回的测试、`git diff` 和 Ruff 结果；宿主检查不能代替容器内检查。容器中的 Git 用于本地检查，推送与 MR 仍由 SA 的交付权限管理。
