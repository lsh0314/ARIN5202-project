# ARIN5202 多智能体协作平台

## 2026-11-15 可配置持久团队（本地开发）

新增可配置角色与持久团队入口，支持同组连续任务、原卷恢复、明确文件交付和选择性导出。
完整命令、生命周期差异、隔离边界和分层验证见 [持久团队验收](docs/PERSISTENT_TEAMS_ACCEPTANCE.md)。
11月15日补齐文件交接与检索行动纠错：遗漏显式产物授权在委派前反馈，搜索与文件执行说明一致；
373项离线及真实Docker团队/旧入口回归通过。原团队的新尝试证据见本地
`Mid_Test_results/_archive/protocol_repair_20261115_01/REPORT.md`。真实HKGAI中软件两题与新闻第二题已完成交付；
软件第二题另经浏览器及原预订数据副本核验。打包与内容质量限制在报告中单列。
Mid_Test 共享日志、交付物及原始运行记录保存在本地 `Mid_Test_results/_archive/`。
无团队参数的旧入口仍使用 analyst/reviewer 和单次任务清理行为；以下历史章节保持原验收时语义。

```sh
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_team init --roles "Mid_Test/scenario_1_software_engineering 2/01_role_initialization.md" --max-steps 128 --search bing
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_team task --file "Mid_Test/scenario_1_software_engineering 2/02_task_1.md"
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_team pending
```

### macOS Terminal + zsh 课堂操作单

先启动 Docker Desktop，使用已经配置好课程模型凭据的项目环境。以下各段依次在同一个终端运行。角色 Markdown 沿用课程的 `## Role name (role_id)` 和紧随其后的 `text` 围栏，任务 Markdown 各含一个 `text` 围栏。文件名可以自定。

**1. 选择角色文件，建一个持久团队。** 在仓库根目录执行。每次演示有独立目录，两个任务共用其中的团队。

```zsh
mkdir -p "$PWD/Mid_Test_results/classroom"
CLASSROOM="$(mktemp -d "$PWD/Mid_Test_results/classroom/session-XXXXXX")"
team() { .venv/bin/python -m multiagent.team --directory "$CLASSROOM/team" "$@"; }
ROLE_MD="$(osascript -e 'POSIX path of (choose file with prompt "选择老师的角色 Markdown")')"
team init --roles "$ROLE_MD" --max-steps 128 --search bing
```

**2. 单独选择并发送 Task 1。**

```zsh
TASK1_MD="$(osascript -e 'POSIX path of (choose file with prompt "选择 Task 1 Markdown")')"
team task --file "$TASK1_MD" --export-result "$CLASSROOM/Task-1"
```

`HUMAN WAIT` 下的恢复命令适用于 **macOS/zsh**。复制整条命令，按回车后输入答复，命令会保留本题的导出目录。遇到 `APPROVAL` 时，在**未投影的终端**进入同一仓库目录，运行屏幕打印的 `pending` 命令，读完完整审批详情后再执行批准或拒绝命令。

**3. 看到 EXPORTED 后打开第一题的结果。**

```zsh
open "$CLASSROOM/Task-1/answer.md"
open "$CLASSROOM/Task-1"
```

`answer.md` 是根角色正式交给用户的完整正文。选中的文件和哈希清单位于 `artifacts/`，纯文本任务只有 `answer.md`。保留这个 Finder 窗口，第二题运行时仍可直接双击第一题的答案和文件。

**4. 单独选择 Task 2，发给原团队。**

```zsh
TASK2_MD="$(osascript -e 'POSIX path of (choose file with prompt "选择 Task 2 Markdown")')"
team task --file "$TASK2_MD" --export-result "$CLASSROOM/Task-2"
```

第二题显示 `EXPORTED` 后可运行 `open "$CLASSROOM/Task-2"`。`task --text` 同样支持 `--export-result`。每次导出都需要一个新目录。若看到 `DELIVERED` 后跟 `EXPORT FAILED`，任务已经成功，复制屏幕上的 `export-result` 命令即可从该根任务已保存的交付记录重新导出。若同一相对路径有多个交付版本，现有 `artifacts` 和 `export --artifact ID --output 新目录` 可将各版本分别取出。

本机有 Mid_Test 归档时，可运行以下命令，按本地时间回放两组已记录的真实事件。

```sh
.venv/bin/python -m multiagent.team_replay Mid_Test_results/_archive/midtest_shared/software_task1
.venv/bin/python -m multiagent.team_replay Mid_Test_results/_archive/midtest_shared/news_task2
```

团队结束使用 close。真实模型首轮不自动回答人类问题，也不将流程 succeeded 视为质量通过。


当前已有第一轮文本对话、角色沙箱、第二轮文件工具/自主委派/独立经验，以及第三轮 A 的人工澄清、批准和跨进程恢复。课程要求允许 CLI。全组宿主环境统一为 **uv 管理的 CPython 3.14.7**，以后只按这一版本运行和验收，不再例行测试系统 Python 3.9。跨平台文件锁使用 `filelock`，精确版本与下载哈希由 `uv.lock` 固定。

课程文档集中在 [docs/](docs/)，包括[系统架构](docs/SYSTEM_ARCHITECTURE.md)、[英文要求](docs/PROJECT_REQUIREMENTS_EN.md)、
[开发计划](docs/PROJECT_PLAN_SEQUENTIAL_CN.md)、[第二轮 A 验收及 C 交接](docs/PHASE2_A_ACCEPTANCE.md)
和[第二轮 C 实现、验收及下一轮交接](docs/PHASE2_C_ACCEPTANCE.md)。

历史记录：2026-11-10 第二轮整合复验：普通与优化模式各145项离线测试、真实Docker受控联合验收通过。
原课程API与模型的完整在线验收退出码0：三段经验、数据题、文本题及最终检查通过，人工复核完成。
摘要相邻分句误判与文本结尾过度归纳已修复。任务编号和保留的失败证据见 [A 最新验收记录](docs/PHASE2_A_ACCEPTANCE.md#2026-11-10-摘要分句与文本依据修复完整复验通过)。

当前编排已迁移到 LangGraph，原来的角色隔离、私有经验、批准权限和步数预算继续保留。
第三轮 B 的搜索/真实推送已验收；C 的批量评估入口已实现，限制及复跑方式见[第三轮 C 验收](docs/PHASE3_C_ACCEPTANCE.md)。
请先读[当前交接安排](docs/PROJECT_PLAN_SEQUENTIAL_CN.md#2026-11-13-第三轮完成与第四轮接手)
和[第三轮 A 验收及接口](docs/PHASE3_A_ACCEPTANCE.md)。切换时新建任务数据库，旧引擎待处理请求不能直接恢复为图检查点。

## 当前交接版本（2026-11-13）

第三轮 A/B/C 已整合，数值展示及委派原始输入修复提交为 `2930ca9`，
保留 B、C 的原始作者和提交历史。组员从最新 `main` 接手，执行 `uv sync --locked`。
本轮 **307 项离线测试、30 项优化模式回归**通过；真实 Docker 回归、原课程 API 的
数据题/文本题、CLI 澄清与重启恢复、拒绝/批准发布及防重复执行均通过。
在线批量退出0，根任务2/2、角色任务4/4；这是团队验收案例成绩，不代表正式题集成绩。
任务编号、测试发布提交和证据路径见[第三轮 C 最新验收与交接](docs/PHASE3_C_ACCEPTANCE.md)。

下一步按第四轮推进：A 做⑩端到端回归与编排/展示说明，B 做⑪隔离与超时回归，
C 做⑫性能及记忆对照报告。各自从 main 开工作分支；本次维护分支为 `lin`，
不要直接在队友的 `dev` 上开发。当前改动的远端 CI 需查看对应提交的 Actions 结果；
本地及 Mac 上的真实在线验收不等于 Windows 的在线验收。
旧引擎等待请求不能直接迁移为图检查点；下文注明日期的早期测试数字保留为历史记录。

⑨复跑入口（真实 Docker、受控模型；已知样例应输出根目标 50%、角色子任务 75%）：

```sh
uv run --locked python scripts/verify_evaluation.py --output Mid_Test_results/phase3_c_new_docker
```

使用此前不存在的输出目录，失败样本不得覆盖。加 `--live` 才调用真实 HKGAI，使用课程额度及本机密钥；
本轮真实模型成绩来自 Mac；Windows 的真实模型运行未在本轮复验。自定义题集使用
`python -m multiagent --evaluate cases.json --evaluation-report report.json`。
人工等待保持 pending，按原 CLI 明确回答/批准/拒绝后，使用
`python -m multiagent --rescore report.json --evaluation-report rescored.json` 从持久检查点重新评分，
不执行模型或工具。角色流程状态与独立答对率分开统计；详细输入约定、局限及课程最终提交待办见
[第三轮 C 验收及提交核对](docs/PHASE3_C_ACCEPTANCE.md)。
第三轮 B 的新发布验收还要求独立人工填写来源复核记录；`audit` 可只读核对批准、回执及真实远端文件。
步骤及语义核验边界见[来源复核与只读发布核验](docs/PHASE3_C_ACCEPTANCE.md#来源复核与只读发布核验的新流程)。

## 第四轮 A 团队交接（复审通过）

⑩新增真实 CLI 进程回归：私聊/群聊隔离、委派、澄清、退出恢复、批准/拒绝和防重复执行。
运行 `uv run --locked python scripts/verify_phase4_a.py --output Mid_Test_results/phase4_a_fresh`；
加 `--docker` 使用真实 Docker 并复跑已有恢复专项。输出目录必须是新的。
回归使用受控模型和测试文件适配器，不调用 HKGAI，不推送 GitHub；真实在线复演单独列出。
独立审计及复审发现的接单/交付、聊天路由、终态轨迹、澄清内容和失败留证漏检已在本地补强；新增负向回归，
修复后323项全量测试及普通/优化专项各16项通过，真实Docker已重新复验。
修复提交 `4d13273` 已通过独立复审，随本版本合入 main；组员拉取最新 main 后按下述命令复跑。
本轮仅macOS实测；Windows/Linux实机及远端CI结果需另行核验。
路由/编排说明、第13周展示步骤、需求对应和测试结果统一见
[第四轮 A 验收及交接](docs/PHASE4_A_ACCEPTANCE.md)。生产运行代码和依赖保持原验收基线。

## 组员首次配置（macOS / Windows / Linux）

先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)；本次验证的 uv 版本为0.13.7。
Windows可在PowerShell使用官方安装命令，macOS/Linux在终端使用对应命令：

```powershell
# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```sh
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

安装后重新打开终端，进入下载或克隆的项目根目录（含`pyproject.toml`的目录）。下面命令三种系统通用：

```sh
uv --version
uv sync --locked
uv run --locked python --version
uv run --locked python -c "import sys; print(sys.executable)"
```

版本应为`Python 3.14.7`，解释器路径应在本项目`.venv`内。`uv sync --locked`自动下载所需Python、
创建虚拟环境并安装锁定依赖；无需先安装Python、手动激活`.venv`或调整系统Python。
`.python-version`固定版本，`pyproject.toml`限定精确版本并只选uv管理的解释器，`uv.lock`锁定依赖。
这三个文件随仓库共享；`.venv`由每个人重建，不能复制或提交。后续拉取代码后再运行`uv sync --locked`。
命令找不到uv时，先重新打开终端，并按安装器提示将uv目录加入PATH；不要改回系统`python3`继续运行。
若电脑已有Conda/其他项目虚拟环境，先退出该环境；旧项目`.venv`来自其他解释器时，可用
`uv venv --clear --managed-python --python 3.14.7 .venv`重建后再同步（这只清空可重建的`.venv`）。

只有第一次同步/下载需要联网；依赖已安装后离线回归不调用模型。不要手工修改`uv.lock`或自行升级依赖。

### Docker 与课程密钥

自主任务和真实工具验收还需要运行中的Docker。Windows使用Docker Desktop的 **Linux containers**
模式（通常由WSL2后端提供），不能使用Windows containers；不要求把宿主CLI搬到WSL运行。
Mac同样可使用Docker Desktop。Docker Engine需支持`volume-subpath`，不支持时工具会安全失败。

```sh
docker info --format '{{.OSType}}'
docker pull python:3.12-slim
```

第一条应输出`linux`。Docker内部`python:3.12-slim`负责执行智能体脚本，宿主3.14.7负责运行平台，
两者用途不同，不需要改成相同版本，也不意味着要重复跑两套宿主测试。

若还没有`.env`，macOS/Linux运行 `cp -n .env.example .env`；Windows PowerShell运行：

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

用编辑器填入个人课程密钥，保留地址`https://api1.hkgai.net`及模型`t2_hkgai-v3_fp8_1m_e7`。
不要覆盖已有`.env`，不要提交密钥。离线测试与受控Docker验收不需要密钥；真实模型调用才需要。

## 启动

以下命令均在项目根目录执行，Windows PowerShell和macOS终端使用相同的uv入口：

```sh
uv run --locked python -m multiagent
```

本机 `.env` 已存在时直接使用；其他成员可参考 `.env.example` 新建自己的 `.env`，填入课程密钥。不要覆盖已有配置或提交真实密钥。系统环境变量优先于 `.env`。

交互示例：

```text
/dm analyst 帮我分析这两段文字的区别。
/dm reviewer 检查这段论证有没有遗漏。
/group 请分别说明你们能承担什么工作。
/quit
```

普通文本默认发送到群聊。单次运行也可使用：

```sh
uv run --locked python -m multiagent --to analyst --message '请简述你的职责。'
uv run --locked python -m multiagent --message '请分别说明你们的职责。'
```

每条人类消息产生一个根任务，每个接收角色产生一个子任务。屏幕显示任务编号、频道、角色、状态和实际回答。单次模式出现模型失败时返回退出码 1；交互模式保留会话，可继续输入。每次 HTTP 请求默认超时为 45 秒，可用 `HKGAI_TIMEOUT_SECONDS` 设置为 1–300 的整数秒，不自动重试；两个角色按顺序请求，因此一次群聊可能等待两次请求。

第一轮联合验收需要 HKGAI 配置和已启动的 Docker。将脚本保存为本地 Python 文件，例如写入以下内容：

```python
import os
from pathlib import Path

Path("same.txt").write_text(os.environ["ROLE_ID"])
print(Path("same.txt").read_text())
```

```sh
uv run --locked python -B -m multiagent --message '请两个角色确认收到沙箱验收任务。' --script ./probe.py
uv run --locked python -B -m multiagent.runlog 任务编号
```

群聊成功后，两个角色在各自沙箱执行用户选定的同一脚本，分别输出自己的角色编号。群聊和执行共享根任务编号；查询该编号可找到两条沙箱子任务及耗时。对话回复和脚本输出只显示在终端。

## 角色与信息边界

- `analyst`：分析员；`reviewer`：审阅员。稳定编号供 B、C 接入，名称与职责集中在 `multiagent/chat.py` 的 `ROLES` 中。
- 每个角色的私聊是独立频道，群聊另有共享频道。私聊历史不会加入群聊请求，群聊历史也不会自动加入私聊。
- 两个角色收到相同的本轮群消息及此前群聊记录。本轮两人回答完成后，署名回复进入下一轮群聊上下文。
- 普通聊天上下文仅保存在当前进程内，退出即清空；不会读写⑥的角色经验。长会话目前没有自动截断策略，接口拒绝过长输入时显示失败。
- 普通聊天不执行工具；`--script` 执行用户显式选定的脚本，`/task` 或 `--task` 允许模型自主分工并调用临时沙箱工具。人工批准和恢复已由第三轮A提供；正式评估仍按后续计划接入。

## HKGAI 接口依据

课程配置继续使用 `https://api1.hkgai.net` 和 `t2_hkgai-v3_fp8_1m_e7`。
[HKGAI Studio 公共模型文档](https://hkgai-studio.prod.hkchat.app/en/docs/modelhub) 展示了 Bearer 认证及 chat-completions 消息格式，但其服务地址不同，不能据此断言课程端点完全相同。

2026-11-04 已在课程地址实测确认：`POST /v1/chat/completions`、Bearer 认证、`model/messages/stream` 请求字段，以及 `choices[0].message.content` 返回字段可以完成本项目最小文本调用。未对其他接口或 SDK 兼容性作出保证。

适配器只向老师指定主机发送请求，并拒绝重定向；不调用 OpenAI 或 Anthropic 服务，也不安装其 SDK。错误信息不输出密钥或服务端原始错误正文；只显示有限白名单内的错误码。连接重置或响应截断会作为当前角色失败返回，不中断另一个群聊角色，也不自动重试。本机配置支持 UTF-8 BOM，编码或读取错误会明确报告。

## 验证

私聊/群聊和沙箱验收使用显式检查，不会被 `uv run --locked python -O` 跳过；沙箱空结果、失败结果或路由/任务编号不匹配不能通过。

无需网络或密钥的回归测试：

```sh
uv run --locked python -m unittest discover -s tests -v
```

真实验收（调用 HKGAI 三次，会使用课程额度）：

```sh
uv run --locked python scripts/verify_live.py
```

该脚本先与分析员私聊，再向两个角色群发，检查真实发送给适配器的消息中没有私聊标记。失败时返回非零退出码。模型回答文字可变化；以成功状态、接收范围和隔离断言为准。离线测试另验证审阅员私聊、跨轮上下文、部分失败、参数和异常处理。

第一轮验收证据见 [PHASE1_A_ACCEPTANCE.md](docs/PHASE1_A_ACCEPTANCE.md)；第二轮 A 的验收及给 C 的交接内容统一见 [PHASE2_A_ACCEPTANCE.md](docs/PHASE2_A_ACCEPTANCE.md)；课程范围对照见 [PHASE1_A_SCOPE.md](docs/PHASE1_A_SCOPE.md)。

## B 第一轮：执行隔离

需要已启动的 Docker Engine（Mac 可用 Docker Desktop）以及 `python:3.12-slim`
镜像；首次运行可联网拉取。宿主先执行`uv sync --locked`安装锁定依赖，此验收不需要HKGAI配置。

```sh
uv run --locked python -B scripts/verify_sandbox.py
uv run --locked python -B -m unittest discover -s tests -v
uv run --locked python -B -m multiagent.sandbox --script ./example.py
# 只发给一个角色：追加 --to analyst 或 --to reviewer
```

这是无需 HKGAI 的独立脚本入口。也可通过上文的群聊入口显式运行本地脚本。
编排侧使用 `with ExecutionSession() as session: session.send(source, target=None)`；
返回与聊天相同的 Turn/TaskResult，包含父子任务编号、接收范围、角色、状态及实际输出。
运行记录通过 `ExecutionSession(run_log=SQLiteRunLog())` 接入；`uv run --locked python -m multiagent.sandbox`
入口默认启用。每个根任务和角色子任务均在宿主 SQLite 记录编号、父编号、负责人、
UTC 起止时间、成功／失败状态及异常摘要。默认数据库为用户目录下的
`.arin5202/runs.sqlite3`，可用 `ARIN5202_RUN_DB` 指定其他路径。运行脚本源码及
stdout/stderr 不写入记录。

入口输出任务编号后，可查询根任务及其子任务：

```sh
uv run --locked python -m multiagent.runlog 任务编号
```

查询展开指定任务的全部后代，包括角色转派及工具记录；传入子任务编号时只查询该子树。损坏记录出现循环关系时明确报错。报告按实际起止时间计算秒数。运行记录覆盖显式脚本任务，包括独立沙箱入口和群聊的 `--script` 模式。
C 的离线验收记录见 [PHASE1_C_ACCEPTANCE.md](docs/PHASE1_C_ACCEPTANCE.md)。

每个会话为两个角色分别创建私有 Docker volume；每次调用创建独立执行容器，
同角色在会话内保留文件。退出会话删除私有卷，不提供跨会话持久文件或记忆。
执行容器非 root、无网络、只读根文件系统、丢弃 capabilities，
限制 CPU、内存、进程数及单个文件大小。只挂载自己的卷，不挂载宿主项目、其他角色卷或 Docker socket。
初始化卷使用固定 chown 命令，不执行用户代码。超时后强制移除该执行容器。

范围限制：Docker 引擎和宿主编排器是可信边界；不宣称抵御容器运行时漏洞。
宿主和容器间输入输出固定使用 UTF-8。独立脚本入口处理 Ctrl+C，清理资源并记录失败，退出码130；数据库初始化失败时明确报告任务未启动。

尚无私有卷总容量配额和宿主输出流总量上限，不应开放给任意不可信公众输入。
镜像目前使用可变标签；正式复跑应记录或固定镜像摘要。
异常退出或主机断电可能留下 `arin-b-` 资源，应人工核对归属后清理，不批量清理其他项目。
自然语言委派和文件工具已在第二轮④⑤接入；⑥经验保存于宿主数据库，不在临时卷内。工具批准按第三轮实现。

## 第二轮④：在角色卷内编辑和运行脚本

可信编排器在同一个 `with ExecutionSession(run_log=log) as session` 内多次调用
`session.call_tool(role, operation, path, content=None)`。每次必须指定一个已知角色。
路径使用卷内相对路径。create/update 支持空字符串或纯空白内容，仍限制为文本且最多24000字符。文件工具处理 UTF-8 文本；文档产物使用 .md/.txt，Python 脚本使用 .py。

| operation | 行为 |
| --- | --- |
| create | 使用 content 新建文件，可创建父目录；目标已存在则失败 |
| read | 读取已有文件，文本见结果的 stdout |
| update | 使用 content 整体替换已有文件 |
| delete | 删除已有文件 |
| test / run | 运行指定的 .py 文件，以进程退出状态判定成败；test 应指定可直接运行的测试脚本（assert 或 unittest.main） |

例如，在角色卷里创建并运行脚本：

```python
from multiagent.sandbox import ExecutionSession
from multiagent.runlog import SQLiteRunLog

with ExecutionSession(run_log=SQLiteRunLog()) as session:
    created = session.call_tool('analyst', 'create', 'sum.py', 'print(2 + 3)')
    if created.status == 'succeeded':
        answer = session.call_tool('analyst', 'run', 'sum.py').results[0]
        if answer.status == 'succeeded':
            print(answer.stdout.strip())  # 5
```

返回 Turn，含该角色的一个 TaskResult。stdout 是可交付的输出，content 保留原先的退出码及诊断文本。
参数无效会在调度前抛 ValueError；容器内文件不存在或测试失败则返回 failed。
每次调用默认产生根任务及执行子任务。若属于同一上层任务，
编排器先在 SQLiteRunLog 建立根记录，再以 root_task_id 和 run_log 构造会话，并负责结束该根记录。
跨角色投递前由 A 验证委派关系、选择接收方和需要的输出。工具不共享角色卷。
测试脚本必须实际执行断言；单纯定义测试函数的文件可能以 0 退出。

真实验收：`uv run --locked python -B scripts/verify_filetools.py`。脚本使用临时日志库，不需要 HKGAI。

## 第二轮⑤：模型自主分工与转派

启动 Docker 后，在原 CLI 输入 `/task 完整目标`，或单次运行：

```sh
uv run --locked python -B -m multiagent --task '核对以下数据并写摘要：三个班分别有12、18、15人，有人声称合计48人。请核对总数和平均人数。'
```

`/dm`、`/group` 和普通文本继续用于对话；`/task` 启动独立任务，不自动读取私聊或之前群聊历史。任务所需材料应完整写在目标中。单次 `--task` 不与 `--message/--to/--script` 混用。

执行过程：

1. 两个角色分别给出分工提议，再阅读双方提议并选择负责人。若选择不一致，再进行一次“综合方案＋另一角色明确同意”的协商；仍不同意则失败。负责人由模型提议产生，不用固定角色或任务关键词替代协商。
2. 负责人确认接单，逐步输出 JSON 行动：调用工具、向另一角色转派完整子任务、或交付结果。子角色也须确认接单，可进一步转派。
3. 程序验证行动字段、目标角色、相对路径和结果所属任务。角色身份由执行栈绑定，模型不能在工具请求中指定其他角色。
4. 同一任务内共用 B 的 ExecutionSession，各角色仍只有自己的私有卷。子角色收到明确委派的目标，以及程序保留的 `shared_task_input`（双方协商时已收到的原始用户任务，含根任务编号）。原始材料不再依赖负责人重新抄写；子角色仍只执行分配给自己的范围。父角色历史、私有经验、私有人工答复和文件不自动共享；运行中新产生的材料仍须明确授权交付。共享输入不是工具证据。工具输出先返回执行角色；该角色通过 evidence_ids 明确选中结果，编排器核对父子关系后传给委派者。
5. 最终展示模型摘要及其引用的原始工具输出。模型声称完成并不代表一般性的答案正确率；正式评估仍由 C 后续实现。

默认每个根任务最多 32 次模型请求（包含协商、接单和格式纠正），转派深度最多 3，禁止回派委派链中的角色。当前只有两个角色，因此子角色应直接完成接单内容。JSON 解析错误及角色、字段、权限等协议错误均在执行前最多纠正一次，计入总请求预算；持续无效或预算耗尽则结束任务，非法响应不会创建子任务或调用工具。分工提议、协商和接单请求使用精确 JSON Schema；包含源码的行动请求使用 json_object，并用 stop 截断 system/DSML 尾随内容。收到的 JSON 仍由程序独立严格校验；接口失败不静默降级，程序只承认真实执行结果。工具失败及最近真实结果反馈给模型，可在剩余预算内修改脚本后重试。同角色同任务、文件状态未改变时的重复 create/read 会被拦截并允许有限纠正；写入或运行代码后允许重新读取，修正后允许重测。run 用于普通运行输出，只有成功 test 才会保存 tested 经验。输入缺失可拒绝接单；执行中发现无法完成可用 fail 结束，不能以请求材料当作成功交付。自主任务的瞬时连接错误以及 HTTP 502/503/504 会针对同一模型请求自动重试最多 2 次，间隔 1 秒、2 秒；每次尝试计入原总请求预算，重试前检查任务时限。需求提取也使用同一预算。认证、证书、HTTP 429（可能是额度不足）和空／无效响应不会通过此机制重试。model_connection_error 与 model_retry 事件记录失败及等待；耗尽后仍保留失败任务。该机制不会重放工具、委派或批准操作，也不会自动重启已失败的历史任务。普通私聊／群聊的单次请求行为不变。最终分歧或根角色拒绝会结束任务。子角色明确拒单时，负责人只收到状态和自己发出的目标，可在原总预算内修订并重新委派；子角色私有理由及经验不转发，失败记录保留，未获得成功交付前不可 finish。非法协议、API、存储及工具基础设施异常仍按失败处理，不由此机制吞掉。第三轮⑦再加入可暂停、批准和恢复的人工确认。

本阶段仅操作新建的临时角色卷，关闭后清理；没有已有用户产物导入、远端推送或网络搜索。文件操作路径只接受 .py/.md/.txt；任意 Python 执行仍依赖 Docker 隔离，文件后缀约定不是独立安全边界。B 已注明的输出流总量及卷容量限制仍需后续完善。

根目标、接单子任务与工具执行的父子关系写入现有 SQLite 日志；根计时包含协商、沙箱初始化和清理。每个 `/task` 的可读轨迹保存于数据库所在目录的 `traces/<根任务编号>.md`，包含提议、接单、转派和工具输出。它是本地运行证据，不会自动作为角色长期记忆输入，也不会自动上传。

复验两道计划指定类型的任务（会调用 HKGAI 和 Docker，多次请求消耗课程额度）：

```sh
uv run --locked python -B scripts/verify_delegation.py --output Mid_Test_results/phase2_a_new_run
uv run --locked python -B -m unittest discover -s tests -v
```

验收脚本检查双方提议与接单、数据题至少两个任务节点与一次主动转派、另一角色真实脚本输出，以及两题提议不同。针对固定数据样例，按标签核对被引用脚本输出和摘要中的“合计45、平均15”，并要求摘要明确判定声称48错误；相反判断、矛盾数值、缺失或无法识别的表述不会自动通过，需人工审阅。这是保守的固定样例检查，不是通用自然语言正确性评估器。查看输出目录的 data.md/text.md 对比工具选择和分析质量；对应 *_runs.md 可核查父子关系和耗时。只检查既有轨迹可使用 `--check-traces DATA_MD TEXT_MD`，无需网络。

CLI 保存轨迹失败时会在错误输出中报告目标路径和原因，继续显示任务结果，并允许后续交互；不会把证据保存故障改写为任务执行失败，也不会打印保存成功的提示。

运行轨迹和验收输出默认写入本地 `Mid_Test_results/`，由 Git 忽略。离线测试使用测试代码内的固定样例。本地有真实轨迹时，可用 `--check-traces` 额外复核。

## 第二轮⑥：角色私有的持久经验

`/task` 和 `--task` 自动使用与运行日志相同的 SQLite 数据库，无需增加配置。
已有数据库会增建 `role_experiences` 表，不改写旧任务记录；指定
`ARIN5202_RUN_DB` 也会切换经验库。关闭进程或删除临时角色卷不会删除经验。

- 接单拒绝的原因、已结束工具的失败诊断会提炼成“先检查当前输入与私有文件”的教训。
  成功做法仅从 `test` 的实际成功记录提取，记录测试路径和重测步骤。
  普通运行成功、模型声称完成或生成文件都不会自动成为正确答案经验。
  测试以退出状态为证据，仍须实际执行断言；不证明测试覆盖充分或最终答案正确。
- 每个角色接单前，只检索该角色的经验，写入其 `private_experiences` 上下文。
  按目标的英文词及中文双字片段匹配，至少两个共同项（词项完全相同的单词目标也可匹配）
  且 Jaccard 相似度不低于 0.15。最多返回三条不同经验，相同目标词项、类型和教训
  去重并保留最新来源；相关度相同时优先新记录。目标保存前 2000 字符，失败诊断保留最后
  1200 字符以保留异常原因。词面匹配不保证识别同义表达。
- 提示要求在接单 `reason` 中引用 `memory_id`，先核对本次输入，不复用旧数值或旧文件。
  编排器不把经验注入双方分工协商，也不自动加入跨角色 Delivery/evidence。
  角色工具没有经验库或宿主数据库访问权限；角色身份仍由可信编排器绑定。
  此边界不限制宿主管理员读取数据库，也不保证模型永远遵守“不转述私有经验”的提示。
- 轨迹新增 `memory_retrieved`、`memory_saved` 和存储错误时的 `memory_error`，
  经验包含来源任务编号，可与现有运行日志核对。每次工具返回后、下次模型请求前立即落盘，
  不等待整项任务完成。工具来源必须属于同角色接单任务；非法接单布尔值不生成拒绝教训，
  同一来源被重复提交为不同经验会报错。存储失败会明确报告并终止本次任务，
  不会无声丢弃经验后报告成功。历史 Markdown 轨迹不会被自动导入为记忆。

离线回归包含真实 Python 工具执行、输入缺失失败、补齐后断言通过，以及启动新进程后
引用经验并首先检查输入。测试用受控响应验证编排器接线，不代表真实模型自主行为验收。
真实 Docker 的三进程复验（使用受控响应，不调用 HKGAI）：

```sh
uv run --locked python -B scripts/verify_memory.py
uv run --locked python -B -m unittest discover -s tests -v
```

第三阶段改用新输入 `1 2 3`，必须输出6而非历史的45；验收检查不依赖 Python `assert`，
启用 `-O` 也不会跳过结果核对。
第一条命令使用临时数据库和真实角色卷；第二条无需 Docker。当前离线回归共 79 项通过。
Docker／真实 HKGAI 联调状态及下一轮交接见 [PHASE2_C_ACCEPTANCE.md](docs/PHASE2_C_ACCEPTANCE.md)。

任务日志或经验库初始化遇到权限／SQLite 错误时，CLI 明确报告存储失败，单次模式返回1，
交互模式仍可继续。任务启动后的存储异常也返回1，并提示不能确认完整运行记录，
不虚构数据库记录或保存成功提示。

## 第二轮联合验收

群内自主协作使用 `/task` 或 `--task`，两个角色协商同一目标；普通 `/group` 仍是纯聊天，
不会自动执行文件工具或检索经验。

```sh
# 真实 Docker、受控角色响应：串联④文件操作、⑤委派、⑥经验与重启
uv run --locked python -B scripts/verify_phase2.py
# 真实模型选择分工与工具；需 HKGAI 配置和 Docker，会消耗课程额度
uv run --locked python -B scripts/verify_phase2.py --live --output Mid_Test_results/phase2_joint_run1
```

受控模式在单个群内任务中验证：委派角色新建并读回脚本，缺输入测试失败，修改后原脚本
测试通过，删除后读取失败；计算结果沿父子编号交付，负责人读取源角色文件失败但能使用
交付的合计45、平均15写摘要；经验关联各自角色及真实来源。它不代表模型自主选择。

真实模式先复跑④，再用三个独立进程验证缺输入失败、补齐成功与重启检索；
要求原失败角色引用经验并首先读取当前输入，重启的新数据必须输出合计6、平均2。
在线⑥固定输入文件名为 `input.txt`。第三阶段首个工具必须读取该文件并出现
FileNotFoundError，且失败日志属于本次同角色子任务；读取无关文件不能代替检查输入。
`live_memory_state.json` 保存第一阶段缺输入教训和第二阶段成功测试的经验编号。
重启检索须命中这些实际历史编号，返回内容与数据库逐项一致；当前任务新产生的经验
或其他任务的同类记录不能代替。后续成功测试也须属于检索经验的同一个接单任务。
然后由真实模型运行数据题和文本题，核对不同分工提议、实际输出、合法交付、摘要数字、
源文件无法直读及经验编号。在线阶段采用48步验收预算，生产 CLI 默认仍为32步。
数字输出要求明确的 `total = ...`、`average = ...` 数值赋值，支持独立行或仅包含这些赋值的同一行；不支持的表达需人工审阅。经验引用优先使用 `memory_id=<编号>`，仍校验实际历史来源。

在线数据题只发送原数据目标，不要求模型执行隔离探测或指定分工。
模型交付后、角色卷清理前，可信验收程序先确认源角色仍能读取被引用的脚本，
再将该内容复制到源角色独有的随机探测路径、读回并核对哈希，用接收角色读取该探测路径必须以 FileNotFoundError 失败。
这样两个角色独立创建同名脚本不会误判为泄露。探测独立记录为 `isolation_source`、`isolation_copy`、
`isolation_copy_read`、`isolation_probe`，按 source_id、原路径、哈希、任务关系及时序配对，
不进入模型上下文或角色经验。受控验收保留原有直接读取失败的证据路径。
联合验证绑定本次父子任务、失败读取记录与交付时序，并要求被引用的计算子任务
保存其成功测试做法；负责人的无关经验不能替代。已删除源文件不能作为隔离证据。
另核对根任务成功状态，以及负责人接单、主动转派、子角色接单、实际工具执行、
子角色完成、投递、最终交付的完整顺序。缺失接单／转派或顺序错误的轨迹不能通过。

在线数据库、轨迹及任务树保留在 `--output`，失败证据也保留；已有数据库的目录不会复用。
运行证据包含私有数据，应只在可信宿主审阅，不要提交或共享全部轨迹。
检查不足、未引用经验、角色变化导致原失败角色没有参与、缺少实际输入检查等都返回非零，
不把正常退出当作验收通过。文本语义质量、输入检查是否真正合理和测试覆盖仍须人工复核。
2026-11-08 已在本机启动 Docker Engine 29.8.0，真实文件工具验收和受控响应的联合验收
均输出 PASS，包括三进程重启、实际脚本输出和角色文件隔离。HKGAI_API_KEY 尚未配置，
真实模型自主分工及引用经验仍未验收，不能宣布第二轮完整联合验收通过。

2026-11-10 更新：原课程 API 与真实 Docker 的完整在线联合验收及人工复核已通过；最新结果、任务编号和所有旧失败记录见上方 A 验收文档。正式长任务复验使用 `HKGAI_TIMEOUT_SECONDS=120`，CLI 默认45秒不变。


## 第三轮 A：人工澄清、批准与重启恢复

`--task` / `/task` 现在使用可持久恢复的协作流程。输入不足时暂停并显示请求编号，
回答后继续原任务和原角色文件；普通私聊、群聊的对话上下文仍只保留在当前进程。
第二轮验收脚本保留原有缺输入失败的历史验收语义，第三轮新增行为单独验收。

```sh
uv run --locked python -B -m multiagent --task '计算三个班人数的合计和平均数，人数待补充'
uv run --locked python -B -m multiagent --pending
uv run --locked python -B -m multiagent --answer 请求编号 --response 'A班12，B班18，C班15；平均保留两位'
uv run --locked python -B -m multiagent --approve 请求编号
uv run --locked python -B -m multiagent --reject 请求编号
```

交互模式对应 `/pending`、`/answer 编号 答复`、`/approve 编号`、`/reject 编号`。
重启时使用同一 `ARIN5202_RUN_DB`（默认 `~/.arin5202/runs.sqlite3`）与同一 Docker 环境。
`--human-timeout 300` 设置每次新人工请求期限，默认5分钟，允许1至86400秒。
单次命令退出码：成功0、等待人工答复2、失败/拒绝/超时1。等待时会释放CLI进程，
保留私有Docker卷；截止后不能继续执行旧请求，下一次查询或答复时记录超时并清理。
没有后台守护进程，因此程序关闭期间不会立即清理卷。

关键操作必须通过可信工具注册表：批准绑定根任务、角色任务、角色、操作、目标、完整内容
及前置状态。批准前或拒绝后执行零次；前置状态改变会产生新请求；重复恢复不重复执行。
A 提供接入接口，B 尚需接入真实搜索、检索和 GitHub 推送。CLI 当前未注册外部关键工具，
不能靠模型返回一个工具名就获得宿主文件或远端权限。临时角色文件的正常修改仍可直接进行。

```sh
uv run --locked python -B -m unittest discover -s tests -q
uv run --locked python -B scripts/verify_human.py --output Mid_Test_results/phase3_a_new_run
```

后者用真实 Docker 和独立进程验证恢复，以及受控宿主产物的批准、拒绝、重复恢复，
不是在线模型自主性证据。在线澄清结果、B/C 接入约定与可靠性边界见
[第三轮 A 验收](docs/PHASE3_A_ACCEPTANCE.md)。


## 环境统一与跨平台验收

日常回归只使用Python3.14.7：

```sh
uv sync --locked
uv run --locked python -B -m unittest discover -s tests -v
uv run --locked python -B -O -m unittest discover -s tests -p test_human.py -v
uv run --locked python -B -O -m unittest discover -s tests -p test_reaudit.py -v
uv run --locked python -B scripts/verify_human.py --output Mid_Test_results/human_uv_run1
uv run --locked python -B scripts/verify_phase2.py --output Mid_Test_results/phase2_uv_run1
```

后两条需要真实Docker；每次使用新的输出目录，保留失败证据。第三方锁仅用于宿主轨迹及可信验收
产物；Docker内的智能体代码仍使用标准库。跨进程互斥、进程退出释放锁、旧等待快照不得覆盖完成
轨迹，都有回归检查；CLI与验收日志显式使用UTF-8，适用于中文输出与重定向。

需要隔离数据库时，可在各自终端设置同一变量，并在重启后保留该设置：

```sh
# macOS / Linux
export ARIN5202_RUN_DB="$PWD/Mid_Test_results/my_run/runs.sqlite3"
```

```powershell
# Windows PowerShell
$env:ARIN5202_RUN_DB = Join-Path $PWD 'Mid_Test_results/my_run/runs.sqlite3'
```

默认数据库仍位于当前用户目录`.arin5202/runs.sqlite3`，不会因改用uv而清空。

`.github/workflows/tests.yml`准备了macOS、Windows、Linux三种系统的离线回归，**均使用同一个
Python3.14.7**，不是再次测试多个Python版本。流程不调用课程API、不读取密钥，也不执行远端推送。
本次尚未提交或推送，因此该流程尚未运行；本机macOS测试不能替代Windows原生测试。
Windows组员可先按上面的通用命令执行，Docker验收需本人启动Linux containers。


2026-11-10 uv迁移的本机验收：uv管理的CPython3.14.7下180项离线测试、26项人工恢复优化模式、
2项轨迹优化模式全部通过；真实Docker跨进程/批准/丢卷防护与第二轮受控回归通过；原课程API
三次真实私聊/群聊调用通过。该迁移批次未运行第二轮完整在线题集，也未执行Windows原生验收。
证据位于`Mid_Test_results/_archive/phase_2_and_3/uv_python3147_2026-11-10_01/`，详情见[第三轮A验收记录](docs/PHASE3_A_ACCEPTANCE.md)。


后续完整在线复验更新：已在同一uv3.14.7环境跑第二轮`--live`。首轮因课程API HTTP500退出1；
同配置新数据库重试完成三段经验、数据题和文本题，但因数据摘要的引用数字/措辞识别仍退出1。
实际计算45/15与重启新数据6/2正确，当前不能宣布完整自动验收通过。详情与原始证据见
[A验收记录的uv完整复验](docs/PHASE2_A_ACCEPTANCE.md#2026-11-10-uv环境完整在线复验未完整通过)。

## LangGraph 编排（已合入 main）

重构从原版 `865dd07` 开始，已通过 `6d1df96` 合入并推送 `main`，保留原仓库和全部作者历史。
Windows兼容修复已发布至 `3262924`，团队直接从 `main` 接手，不需要切换重构分支。
当前版本使用 `LangGraph StateGraph` 统一普通任务与人工介入任务的调度：协商、工作区初始化、
接单、行动选择、工具执行、委派、交付、拒单、准备等待、原生 interrupt 和答复处理是独立节点。
原来的递归 `work()` 和人工 `_drive()` 循环已删除；模型依旧决定负责人、子任务和工具顺序。

`SqliteSaver` 在任务数据库中保存图状态及待执行节点。`HumanStore` 继续承担一次性批准与请求
账本责任：先持久化图的 interrupt，再发布待答请求，恢复时校验请求绑定的确切检查点。
重入的 interrupt 节点没有模型调用、工具或写入副作用；真正批准执行仍经原 `CriticalGateway`。
框架不会替代角色权限、Docker 卷身份、证据来源和关键操作前置状态校验。

依赖已锁定为 LangGraph 1.2.20、langgraph-checkpoint-sqlite 3.1.3；运行仍使用 uv 管理的
Python 3.14.7，课程 API 和模型不变。没有接入 LangSmith 云服务或其他模型供应商。
完整依赖清单由 `uv.lock` 管理；与原版相比，框架引入了更多间接依赖。

**从旧引擎切换必须选择新数据库**，不要让两个分支同时修改同一个数据库。旧版本已暂停的请求
不会自动迁移：当前版本在认领或加载工作卷前明确拒绝旧格式，应在原版 `865dd07` 完成或拒绝这些请求。
原版数据库与原有证据留在原目录，不复制、不改写。

```sh
# macOS / Linux，先进入项目目录
export ARIN5202_RUN_DB="$PWD/Mid_Test_results/langgraph-local/runs.sqlite3"
uv sync --locked
uv run --locked python -m multiagent --task "你的目标"
```

```powershell
# Windows PowerShell
$env:ARIN5202_RUN_DB = Join-Path $PWD 'Mid_Test_results/langgraph-local/runs.sqlite3'
uv sync --locked
uv run --locked python -m multiagent --task "你的目标"
```

恢复仍使用相同数据库及原 CLI 的 `--pending`、`--answer`、`--approve`、`--reject` 参数。
目前只开放显式人工等待的恢复，不提供任意历史检查点重放或故障后自动重试外部副作用。
框架不会消除模型语义错误或 API 故障。数值验收现使用下述结构化证据交付；旧轨迹仍保留原判定路径。
迁移测试、局限和在线结果见 [第三轮 A 验收](docs/PHASE3_A_ACCEPTANCE.md)。

#### 结构化交付验收基线（2026-11-10，提交786f59b）

该基线的完整第二轮在线验收退出0：新数据库下三段经验链路、数据题、文本题和最终联合检查均通过，
文本结论及输入检查语义已人工复核。使用原课程 `api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7`、真实Docker。
216项离线测试、人工恢复与第二轮受控Docker验收通过。此前失败轨迹保留，不替换为本轮结果。

数值交付采用 `numeric-v1` 结构：模型选择指标对应的真实运行证据和字段，程序读取数值、计算声称
与实际的差额并生成摘要；独立验收器计算题目答案。输出约定只指定指标和单位，不把正确答案提供给模型。
这是通用数值报告接口，当前正式数据验收显式启用；普通CLI与文本任务仍支持自由文本交付。
旧轨迹的保守中文判定器没有扩充句式，也不用于本轮结构化交付。

`report.presentation` 可选择 `language`（`zh` / `en`）、`layout`（`lines` / `compact`）及
`show_units`（布尔值），默认仍为中文多行并显示单位。模型按用户目标选择展示方式；紧凑格式使用
分号分隔的 `name=value`，英文比较由程序依据证据生成 `the claim name=claimed is correct/wrong`。
这些选项不允许填写自由文本、实际数值或判断，不改变证据权限和独立验收条件。
它们是有限的展示格式，不承诺满足任意自然语言模板；不支持的格式不能冒充已满足。

Python文件写入前检查语法；失败纠错或重复content的写入纠错使用逐行 `lines` 数组，避免转义换行
造成源码坍缩。Docker内再次编译后才写入文件。语法通过不表示逻辑正确，仍需实际test/run和证据校验。
模型尝试次数、总步数、角色权限及人工批准边界未放宽。

证据：`Mid_Test_results/structured_delivery_phase2_live_2026-11-10_01/`；修改说明、任务编号与限制见
[第三轮A验收文档](docs/PHASE3_A_ACCEPTANCE.md)。该功能现已随重构合入并推送 main。

#### 独立验收闭环（已集成）

`finish` 现在先进入独立 `verify` 节点，通过配置的检查后才交付；不通过则将失败检查编号和原因
返回当前角色，让其在原模型调用预算内修复、重跑或重新选择证据。失败的子任务提案不提前交付。
检查器自身异常按基础设施失败结束，不当作通过，也不自动重放工具或批准操作。

通过 `--verification-policy policy.json` 为新 `--task` 提供可信本地JSON条件。例如：

```json
{"rules":[{"id":"cost_check","kind":"numeric_equals","field":"cost","expected":7.25}]}
```

```sh
uv run --locked python -m multiagent --task "计算3.5与3.75的合计费用，实际运行Python并打印cost=<数值>，交付运行证据" --verification-policy policy.json
```

三类检查为 `numeric_equals`（真实run的指定数值字段）、`tool_evidence`（指定操作的成功证据）和
`text_contains`（交付文本包含指定片段）。工具类检查可限定 `path` 和 `owner`：`any`、`self`、
`delegated`。`tool_evidence` 可用 `same_task_as: "run"` 要求测试与选中的运行证据属于同一子任务。默认只检查根交付；显式 `scope: "all"` 才将同一组条件用于所有子交付，通常应保持默认，
避免把根任务的要求强加给不同职责的子任务。所有规则均须通过。

这些条件应由用户或独立测试程序根据目标提供，不能由候选模型自己写验收答案。模型只收到检查类型、
字段及失败原因，不收到验收端的期望值。条件随任务检查点保存，重启恢复不需要重新提供文件，不能
通过恢复命令更换条件。它们不规定负责人、分工、子任务名称或工具执行顺序。

验收只检查本次选取的、已有权限访问的真实工具结果快照，不运行额外代码，也不读取其他角色私有文件。
数值相等不等于任意程序正确；片段存在不等于论证可信。未配置条件时保留原流程行为，但明确显示
“未独立验证”，轨迹记录 `verification_status: unverified`。数据库 `succeeded` 仍是流程状态，不能单独
作为答案正确率；正式评估须结合独立检查结果及必要的人工语义复核。

闭环开发阶段复验记录：228项离线测试通过，优化模式和真实Docker回归通过。
完整在线第二次运行退出0，三段经验链路、数据题、文本题及最终检查通过；输入检查和文本语义已人工复核。
证据为 `Mid_Test_results/verification_loop_phase2_live_2026-11-10_02/`。首次运行因未交付测试证据退出1，
已将原联合验收的该条件接入闭环，并保留失败目录 `_01/`。闭环代码现已合入并推送 main；此处保留开发阶段的验收记录。

数据题和文本题是项目自行拟定的组内开发验收样例，不是老师发布的统一测试集。本文“完整在线验收”指完整运行这套组内验收流程，不代表课程正式测试或成绩。


#### 写入响应中的空占位兼容

接收模型响应时，严格JSON解析之后，仅对顶层恰好为action、operation、path、lines、content，
且action=tool、operation为create/update、content严格为null、lines类型及长度合法的情况，
移除无内容的content占位。随后仍经过完整路径、源码、权限、重复行动检查，再执行一次。
轨迹的response_normalized事件保存原始响应及规范化结果；不增加重试或总步数预算。
生成提示和严格Schema仍优先要求只使用lines或content其中一种，不鼓励混合格式。
重复键、其他未知字段、非null的content（包括空字符串、false、0）均不通过该兼容路径。
原8道新题的7/8结果保持不变，不能用修复后结果回写旧成绩。

## 第三轮⑧ B：搜索、检索和获准推送

CLI 的 `/task`、`--task` 以及人工恢复入口现在注册宿主侧 search/fetch 工具。
search 使用 Wikipedia 英文公开全文搜索，无需额外 API Key；此搜索范围在模型提示中明确说明。
fetch 支持公共 HTTPS 的 HTML、纯文本或 JSON，可检索其他网站。结果保留来源 URL、获取时间，
正文摘要及原始响应 SHA-256。最多读取 1 MiB，正文最多交付 16000 字符并标注截断。
每次重定向重新验证公共地址，并连接验证过的 IP；禁止私网、回环地址和 URL 内嵌凭据。
网页内容是待分析的数据，工具不会执行网页指令。搜索范围有限，来源本身的可靠性仍需核对。

模型行动仍为 `{"action":"tool","operation":"search","path":"查询词","content":null}`，
或 `operation="fetch"`、path 为 HTTPS URL。实际结果以角色工具子任务写入日志和证据，
只有被角色选中交付的证据会传给其他角色。网络检索不会被保存为“测试通过”经验。

GitHub 推送在可信宿主侧执行，需要配置获准使用的仓库和专用分支。例如 macOS 终端：

```sh
export ARIN5202_GITHUB_REPO="lsh0314/ARIN5202-project"
export ARIN5202_GITHUB_BRANCH="mybranch/phase3-b-acceptance"
export ARIN5202_RUN_DB="$PWD/Mid_Test_results/langgraph-local/runs.sqlite3"
uv run --locked python -m multiagent --task '搜索 Git 版本控制，读取 https://git-scm.com/about，写一份简短 Markdown 摘要并引用实际读取的来源。请求批准后推送 phase3-summary.md 到已配置的测试分支，报告真实提交链接。'
```

新终端恢复时必须设置同一数据库与 GitHub 配置。SSH 使用宿主 agent，需提前加载已授权的身份。
程序采用 BatchMode，无法认证会明确失败。凭据、宿主仓库和 SSH agent 均不挂载进角色容器。
默认基准分支是 main，可通过 ARIN5202_GITHUB_BASE 指定。目标禁止 main/master 及基准分支。

模型只可请求 `action="critical", operation="github_push"`，target 是相对的 .md/.txt 路径，
content 是完整文本。prepare 只读取远端分支，展示仓库、分支、父提交、期望旧提交和完整文本。
批准后的 execute 在临时裸仓库构造一个直接继承批准父提交的新提交，不检出或运行仓库代码。
使用显式旧 SHA 的 force-with-lease 和 atomic 推送，仅更新配置的单一分支。
新建分支要求远端仍不存在；已有分支要求远端仍是批准时的 SHA。竞态导致推送失败，不自动覆盖或重试。
Git 的成功响应确认推送完成，返回实际提交号与链接；通信中断可能结果未知，需要人工核对。
提交作者显示为 ARIN5202 approved agent，区分系统生成产物与成员的开发提交。

原有 /pending、/approve、/reject 可以审阅并决定这项操作。
搜索检索没有远端写入，推送必须经 CriticalGateway 消费有效批准；重复恢复拒绝执行。
准备后内容、仓库配置或前置状态变化需要新批准。直接修改宿主配置只应由可信操作者进行。

### 可复验命令

离线回归和受控真实 Docker 回归：

```sh
uv run --locked python -m unittest discover -s tests
uv run --locked python scripts/verify_phase2.py
```

第三轮验收脚本分阶段运行，start 会真实搜索和检索，打印批准预览并等待，
approve 会产生实际 GitHub 提交。默认使用团队专用分支，其他目标用 --repository/--branch 指定。
--live 使启动及批准后续由真实 HKGAI 驱动，使用课程额度；省略时为受控决策。
拒绝和批准用不同、未使用过的输出目录：

```sh
uv run --locked python scripts/verify_phase3.py start --live --output Mid_Test_results/my_phase3_reject
uv run --locked python scripts/verify_phase3.py reject --output Mid_Test_results/my_phase3_reject

uv run --locked python scripts/verify_phase3.py start --live --output Mid_Test_results/my_phase3_approve
# 审阅 start 打印的确切目标和完整内容后再执行
uv run --locked python scripts/verify_phase3.py approve --output Mid_Test_results/my_phase3_approve
uv run --locked python scripts/verify_phase3.py repeat --output Mid_Test_results/my_phase3_approve
```

验收核对拒绝后的远端分支状态、批准后的实际提交及远端文件内容，以及重复批准的拒绝。
验收请求有效期为一小时，过期后须重新启动新任务。完整轨迹、数据库及批准预览保留在
各自 evidence 目录，供本地核查，已由 Git 忽略。摘要质量和来源支持程度仍需人工复核。

本轮实现、真实提交、失败记录及给 C 的接口说明见 [第三轮 B 验收及交接](docs/PHASE3_B_ACCEPTANCE.md)。

## 第四轮 B：隔离与超时专项

实现范围、用户复验结果、未解决的在线问题及接手步骤见
[第四轮 B 验收及交接](docs/PHASE4_B_ACCEPTANCE.md)。

隔离实现、文件工具与容器边界、宿主工具权限及限制见
[隔离机制与工具权限](docs/SANDBOX_AND_TOOL_PERMISSIONS.md)。
真实 Docker 专项不调用模型、不执行 GitHub 写入；请使用新输出目录：

```sh
uv run --locked python scripts/verify_phase4_b.py --output Mid_Test_results/phase4_b_local_01
uv run --locked python -m unittest discover -s tests -p test_phase4_b.py -v
```

预期 `report.json` 为 passed，覆盖上级目录拒绝、文件/目录符号链接拒绝、角色/宿主边界、
超时后另一角色继续执行、原角色恢复、任务记录及资源清理。具体失败记录保留，不覆盖重跑。
