# 隔离机制与工具权限

本文是第四轮 B 的实现说明和复验入口，不代替阶段验收记录或完整安全审计。
适用实现：`multiagent/sandbox.py`、`filetools.py`、`webtools.py`、`github_tools.py` 和现有人工批准机制。

## 信任边界

宿主编排程序、Docker Engine、人工批准账本及本机操作者属于可信部分。模型生成的 Python、网页正文和角色输出不应获得宿主权限。
analyst/reviewer 是智能体角色，与开发成员 A/B/C 无关。两个角色目前串行执行，不宣称并行沙箱调度。

每个会话给每个角色创建独立 Docker named volume，在卷内建立随机子目录，并仅将该子目录挂载为该角色的 `/workspace`。
模型脚本不能选择卷名、角色身份、宿主挂载或容器启动参数。角色容器没有宿主项目、用户目录、SSH agent 或 Docker socket 挂载。
同名工作文件属于不同卷；跨角色仅传递明确交付的文本和授权证据，不共享文件系统。

初始化容器以受限 CHOWN 能力创建由 UID/GID 65534 拥有的目录，随后退出。执行模型代码的容器使用：

| 设置 | 作用 |
| --- | --- |
| `--user=65534:65534` | 非 root 执行 |
| `--network=none` | 不提供外部网络连接 |
| `--read-only` | 镜像根文件系统只读 |
| `--cap-drop=ALL`、`no-new-privileges` | 不授予额外 Linux capability，不允许通过执行文件获得新权限 |
| `--pids-limit=64` | 限制容器进程数量 |
| `--memory=128m --memory-swap=128m --cpus=1` | 限制内存、交换总额度和 CPU |
| `--ulimit fsize=1048576:1048576` | 单文件大小限制，非整个卷的磁盘配额 |
| `/tmp` 的 16 MiB tmpfs | 提供临时写入空间，启用 noexec/nosuid |

这些参数不是对所有资源攻击的完整证明。例如 stdout 总量和整个卷的总容量没有在这里得到完整配额保障；Docker 与宿主内核的安全性仍是前提。
`noexec` 不表示禁止解释器读取脚本；不能把它当成完整代码执行防护。

## 路径检查与 Python 执行的区别

文件工具只接收工作区相对路径，拒绝绝对路径、空路径分段、`.` 和 `..`。执行容器中的文件工具检查目标及父路径，拒绝符号链接，包括指向工作区内部文件的链接及悬空链接。
create/update 的 Python 源码先编译检查，通过才写入；这不是运行测试成功。run/test 必须指向 `.py`，运行结果由实际退出码判定。

文件工具限制不等于 Python 语言级沙箱。角色代码可以读取容器镜像内允许读取的文件，例如 `/etc/hostname`，也可在自己的卷内创建符号链接；它仍不能因此获得未挂载的宿主文件或其他角色卷。
本轮用已存在且容器内可读的 `/etc/hostname` 验证符号链接拦截，避免仅因目标不存在而误报通过；宿主和另一个角色的探针文件则先实际创建，再验证不可见。

符号链接路径检查不是基于目录文件描述符的原子文件操作，不把它宣传为对任意并发路径替换的证明。目前单角色工具调用串行，容器调用结束后强制清理，不保留可与后续调用并发的后台进程。若未来开放同卷并发执行，需要重新审查检查与使用之间的竞态。

## 超时、状态与清理

默认每次执行超时15秒；专项验收将其设为3秒。超时后记录 failed 及 `Execution timed out`，并执行 `docker rm -f`，清除整个任务容器，包括其子进程。
卷在同一会话后续操作中保留，所以超时后另一角色仍应执行成功，原角色也应能读取已有文件并再次运行。
会话关闭时删除本会话卷；清理失败必须报告失败，不能吞掉异常。人工等待期间卷需保留供恢复，不应按普通会话随意删除。
恢复检查卷身份及随机子目录，缺失工作区不能静默重建。人工恢复/丢卷/替换竞态由 A 的已有真实 Docker 回归共同验证。

每次执行保存根任务与子任务编号、父子关系、owner、kind、起止时间、终态和失败原因。文件工具为 tool 记录，直接显式脚本执行为 role 记录；C 的评估不得把工具记录混入角色完成率。

## 宿主工具权限

| 能力 | 执行位置与授权 |
| --- | --- |
| 文件 CRUD、Python run/test | 角色 Docker 容器内，仅挂载自己的工作区 |
| search/fetch | 可信宿主的公共 HTTPS 工具；限制目标地址、重定向、响应大小及格式，不给容器开放外网 |
| github_push | 可信宿主适配器；只面向配置的专用测试分支与 Markdown/文本文件，经具体预览的 prepare/execute 批准 |
| HKGAI | 宿主客户端读取本机配置；API Key 不注入角色容器 |

GitHub 使用宿主 SSH 认证，不挂载进角色代码工作区。批准绑定任务、目标、内容与前置状态，推送时原子核对远端；重复批准不得再次执行。
本轮专项不调用模型、不连接 GitHub、不产生远端写入。在线模型遵循协议的稳定性与沙箱边界是不同检查维度。

## 复验

从项目根目录，使用已同步的 Python 3.14.7 环境，启动 Docker Desktop Linux containers。无需新增依赖。

```sh
uv run --locked python -m unittest discover -s tests -p test_phase4_b.py -v
uv run --locked python -O -m unittest discover -s tests -p test_phase4_b.py -v
uv run --locked python scripts/verify_phase4_b.py --output Mid_Test_results/phase4_b_local_01
```

输出目录必须不存在。预期最后打印 PASS，`report.json` 的 status 为 passed；每个实际执行保存独立结果 JSON，SQLite 保存任务记录。
预期的符号链接拒绝和超时应显示 failed，但只有具体原因、实际恢复与持久记录均匹配时，验收才通过。不能把任何非零退出都解释为隔离成功。

验收显式检查，不依赖会被 `python -O` 删除的 assert。负向测试验证错误身份、错误状态、错误 stdout、无关失败、残留容器/卷不能通过，以及失败报告留存和目录不覆盖。
检查与清理只针对本次随机资源前缀，不清理其他会话或团队成员的 Docker 资源。

需要核对既有 CLI 与恢复集成时：

```sh
uv run --locked python scripts/verify_phase4_a.py --docker --output Mid_Test_results/phase4_b_a_regression_01
```

正式跨平台结论需在各平台实测。本机 macOS 的通过结果不自动证明 Windows/Linux 已通过，也不替代最终合并版本的干净环境复验。
