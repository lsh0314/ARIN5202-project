# 第四轮 A：端到端回归、编排说明与展示交接

## 当前交接状态

用户已确认独立复审通过并批准发布。团队使用最新 main；个人开发仍在各自分支开展，
不直接改队友 dev。README 与顺序计划已同步，B/C 继续⑪/⑫。
下方“未提交”“未合并”等字样保留为当时验收记录，不代表当前状态。
本次发布没有重跑在线模型或真实 GitHub 发布验收，离线及 Docker 证据见末节。

## 版本和范围

- 开发分支：`lin`；原基线 `987012f`，被审提交 `3d1b3eb`。验收修复提交为 `4d13273`，已通过独立复审，随本版本合入 main。
- 对应顺序计划⑩：固化群聊、委派和人工确认场景，提供路由/编排说明及第13周展示步骤。
- 本轮仅新增测试、复跑入口和文档，未修改 `multiagent/` 生产代码、依赖或验收评分规则。
- ⑪沙箱越界/超时测试及隔离章节由 B 继续；⑫固定记忆对照、性能报告及正式题集由 C 继续。
  本文给出这些模块的接口边界，不代替 B/C 的实验和报告。

## 对照老师要求

依据 [英文项目要求](PROJECT_REQUIREMENTS_EN.md) 与 [顺序计划](PROJECT_PLAN_SEQUENTIAL_CN.md)。

| 要求 | A 的实现/验证与交付 | 边界 |
| --- | --- | --- |
| §2.1 私聊、群聊 | CLI 回归验证接收角色、频道隔离、群聊历史及同轮输入一致 | 普通聊天不执行工具 |
| §2.1 自主协商、委派 | 复用 LangGraph；回归验证负责人→子角色→交付的真实程序路径 | 受控模型只测流程，真实自主性证据沿用第三轮在线结果 |
| §2.1 澄清、关键操作前暂停 | 独立 CLI 进程执行 task→pending→answer→approve/reject；检查数据库、轨迹和实际写入 | 本轮自动测试使用测试文件适配器，不冒充 GitHub 发布 |
| §2.2 私有记忆、工作区 | 说明各角色上下文、共享输入及证据边界；复用既有 Docker 恢复回归 | 记忆改进效果和越界/超时专项仍由 C/B 交付 |
| §2.3 外部工具 | 复用 B 的适配器与一次性批准；展示手册提供真实 GitHub 路径 | 每份新稿件须单独复核批准 |
| §2.4–2.6 | 文档仅 Markdown；CLI；生产模型仍为课程 HKGAI | 无新前端、无其他模型提供商 |
| 架构文档、第13周展示 | 下述路由说明、演示命令、证据检查和故障处理 | 这是团队文档的一部分，不是已完成的最终提交 |
| 贡献证明、正式测试报告 | 保留 Git 历史、注明本轮基线，列出最终提交待办 | 组内回归不替代老师正式题集；演示时长/日期以课程通知为准 |

## 路由与编排说明

### 入口与角色

`multiagent/__main__.py` 负责解析命令和显示结果：

- `/dm analyst ...`、`/dm reviewer ...` 进入 `ChatSession.send` 的独立私聊频道。
- `/group ...` 或普通文字进入群聊；两位角色收到相同的本轮输入和此前群聊历史，
  当前两人的回答完成后再写入下一轮历史，避免同轮先后偏差。私聊不进入群聊历史。
- `/task ...`、`--task ...` 才进入工具任务与协商流程；普通群聊不会偷偷执行工具。
- `--pending` 查询已保存请求；`--answer`、`--approve`、`--reject` 恢复对应任务。

analyst/reviewer 是稳定的智能体身份，使用不同角色提示和私有上下文；两者使用同一个课程模型。
这不是团队成员 A/B/C，也不代表系统使用不同厂商的模型。

### LangGraph 负责执行顺序

```mermaid
flowchart TD
  A[用户任务] --> B[两角色提议与协商]
  B --> C[初始化私有工作区并确认接单]
  C --> D[模型选择行动]
  D --> E[工具校验与执行]
  E --> D
  D --> F[创建子任务并确认接单]
  F --> D
  D --> G[独立检查交付]
  G -->|未通过：反馈并消耗原预算| D
  G -->|子任务通过：投递授权证据| D
  G -->|根任务交付| H[清理并记录结果]
  D --> I[澄清或关键操作预览]
  I --> J[持久化 interrupt 与人工请求]
  J --> K[退出或等待]
  K --> L[答复或批准：核对绑定和原工作区]
  L --> D
  K -->|拒绝或超时| H
```

具体节点在 `multiagent/graph_runtime.py`；公共协议和预算在 `orchestrator.py`，
`HumanOrchestrator` 复用同一图并接入人工策略，没有第二套手写调度循环。
模型决定负责人、分工、子目标和工具顺序；程序负责权限、状态、证据及边界校验。
任务执行目前按角色栈串行推进，不应在展示中宣称两个工作角色并行执行工具。

每个根目标、角色子任务和工具调用有独立编号及父子关系。模型请求总预算包含协商、接单和
协议纠错；默认32次、委派深度上限3，并禁止自派/回派。恢复不重置预算。
协议错误最多给一次明确纠正机会；非法行动不创建子任务、不执行工具。
已有拒单恢复和独立验收修订都在原预算内进行，不等于无限重试。

### 上下文与交付边界

- `shared_task_input` 由程序保存原始用户任务全文、来源和根编号；双方协商时本已获得这份输入，
  进入子任务后仍可查阅，防止负责人重写目标时漏掉材料。它不替代分工目标或真实工具证据。
- 父角色对话历史、私有经验、私有人工答复和文件不自动传给子角色。
  运行中新产生的草稿/材料必须按授权范围明确交付。
- 工具执行身份由程序绑定，成功结果进入当前角色可引用证据表；交付使用 `evidence_ids`，
  校验存在性、权限和任务关系后才投递。跨角色计算结果必须引用实际运行证据。
- 私有经验由 `SQLiteRoleMemory` 按角色读取；本次输入优先，旧文件不随经验复活。
  经验效果改善要由 C 的固定起始条件实验检验，不能由“保存成功”直接推断。

### 人工请求与至多一次执行

LangGraph 的 SQLite 检查点先保存 interrupt，`HumanStore` 再发布等待请求。
CLI 正常等待退出码为 **2**，不是任务失败。重启通过请求编号恢复同一根任务和角色栈。
问题、任务、角色、操作、目标、内容和预览前置状态被绑定；批准不是通用授权。

`CriticalGateway` 使用规范化 JSON 比较绑定和前置状态，区分布尔与数字，
实际副作用由适配器在写入边界再次原子检查。已知未执行且目标变化时请求新批准；
操作可能已经执行而结果未知时不自动重放。重复批准、拒绝后批准都不得再次执行。
拒绝/超时可清理仍存在的本任务卷；批准/答复必须恢复原工作区完整性。

工具启动还核对原 Docker 卷身份，避免丢卷后 Docker 静默创建同名空卷。
轨迹保存有并发版本保护；旧等待快照不能覆盖新完成状态。轨迹保存失败会报告警告，
仍保留任务结果输出。这些已有专项回归继续保留，不在⑩重新实现。

### 正确性与状态不同

`succeeded` 表示流程交付完成。独立检查的 `passed` 仅覆盖配置属性；没有配置则 `unverified`。
数值报告从授权 run 输出读取字段并计算判断，展示格式不能替换数值；文本片段检查不等于完整语义审查。
C 的根/角色完成率分母分开，工具调用不算角色子任务；人工等待计入任务耗时。

## 一条命令复跑⑩

命令面向 macOS、Windows PowerShell、Linux，均从仓库根目录运行；主机统一使用 uv/Python 3.14.7。
本次仅在 macOS 实测，未执行 Windows/Linux 实机复验，不据此宣称跨平台已通过。
Windows 的 Docker Desktop 需要 Linux containers。输出目录必须是新的，避免覆盖失败证据。

```sh
uv sync --locked
uv run --locked python scripts/verify_phase4_a.py --output evidence/phase4_a_fresh
```

该命令无需密钥和网络，使用受控模型及测试工作区；调用真实 CLI 解析器、路由、LangGraph、
SQLite、人工请求存储、轨迹和批准网关。每次 start/pending/answer/approve/reject/replay
都启动独立 Python 进程。测试驱动仅替换模型、工作区和外部适配器依赖，不增加生产 CLI 测试开关。

真实 Docker 版本：

```sh
uv run --locked python scripts/verify_phase4_a.py --docker --output evidence/phase4_a_docker_fresh
```

仍是受控模型，但使用真实 Docker 工作区；另外复跑原 `verify_human.py` 的真实文件保留、
跨进程恢复、批准、部分丢卷及卷替换竞态检查。写入对象仅为新测试目录的 `protected.txt`，
它在角色 Docker 卷之外，只能由宿主测试适配器在批准后改变，不触碰原有用户文件或远端。

预期 `report.json`：chat/approve/reject 均 passed；批准根状态 succeeded、写入1次；
拒绝根状态 rejected、写入0次；重放后次数不变。Docker 模式另有 docker_recovery passed。
回归总退出0，**内部拒绝命令退出1、等待命令退出2是期望状态**。
这份报告是路由/批准回归报告，不是 C 的模型完成率报告。

保留每条命令的 `.log`、`.exit`、模型请求快照、SQLite、请求预览和根任务 Markdown 轨迹。
若失败，先看 `report.json` 的错误及对应日志，不覆盖目录重跑。等待请求可用测试驱动
`--phase none --output <对应approve/reject目录> [--docker] -- --pending` 查询，
再对同一目录执行 `-- --reject <请求编号>` 清理；不要删除不明归属的 Docker 卷。

## 第13周展示步骤

### 准备

1. 记录本次实际提交号 `git rev-parse HEAD`，保持干净环境与独立证据目录。
2. `uv sync --locked`；检查 Docker；密钥放本机 `.env`，展示时不打开密钥文件。
3. 先运行 `uv run --locked python -m multiagent --message "请简短回复，确认可以开始演示。" --to analyst`
   检查真实课程推理连通性，再进入在线演示；网络失败时明确标注，不能把受控输出当成实时模型回答。

### 展示私聊与群聊

```sh
uv run --locked python -m multiagent
```

依次输入（示例为组内演示材料）：

```text
/dm analyst 我准备比较两份退款政策，请先说明需要哪些原始材料。
/group A写“购买后七天内可退款”，B写“购买后七天内可换货”。请各自指出两者明确支持的内容。
/quit
```

展示 `/dm` 单角色与 `/group` 两角色输出；隔离证据用自动回归的实际请求快照说明，
不靠模型口头声称“我没看到私聊”判断。

### 展示协商、澄清与恢复

先选择新的运行数据库。macOS/Linux：

```sh
export ARIN5202_RUN_DB=evidence/week13_demo/runs.sqlite3
```

PowerShell：

```powershell
$env:ARIN5202_RUN_DB = "evidence/week13_demo/runs.sqlite3"
```

```sh
uv run --locked python -m multiagent --task "先请另一角色独立复核这份原文：退款期限为购买后七天。汇总前询问我摘要应使用中文还是英文，收到回复后交付简短摘要，保留原文的适用范围。"
uv run --locked python -m multiagent --pending
uv run --locked python -m multiagent --answer REQUEST_ID --response "中文"
```

将 REQUEST_ID 替换为实际请求编号；模型未暂停时按实际轨迹解释，不伪造一个请求。
展示负责人选择、delegated/accepted/delivered、human_waiting/human_response 和最终交付。
核对恢复前后根编号一致，阅读最终摘要是否忠实原文。

### 展示批准与拒绝

稳定的路由演示先运行上述 `verify_phase4_a.py --docker`，打开批准和拒绝目录：
比较预览、终态、`protected.txt` 和 `.writes`，说明只有批准分支写入一次。
这一步展示的是本地外部文件适配器，不声称刚刚推送了 GitHub。

如需现场真实 GitHub 演示，复用 B/C 已有流程：

```sh
uv run --locked python scripts/verify_phase3.py start --live --output evidence/week13_reject --branch acceptance/week13-reject
uv run --locked python scripts/verify_phase3.py reject --output evidence/week13_reject
uv run --locked python scripts/verify_phase3.py start --live --output evidence/week13_approve --branch acceptance/week13-approve
```

在 start 等待后检查完整预览和 `sources.json`，由实际审阅人按
[来源复核流程](PHASE3_C_ACCEPTANCE.md#来源复核与只读发布核验的新流程)填写 `source-review.json`。
只有审阅人确认来源、内容、仓库、分支和目标文件后才执行：

```sh
uv run --locked python scripts/verify_phase3.py approve --output evidence/week13_approve
uv run --locked python scripts/verify_phase3.py repeat --output evidence/week13_approve
uv run --locked python scripts/verify_phase3.py audit --output evidence/week13_approve
```

使用新的目录/测试分支，绝不把演示目标改成 main；失败后先查看回执及远端，不重复批准赌重试。
展示远端真实文件、提交链接及核验结果。现场网络不可用时可讲解已保存的第三轮真实证据，
必须标明是历史运行；最近一次完整通过基线见 `PHASE3_C_ACCEPTANCE.md`。

### 收尾及课程最终提交

展示根/子任务编号、失败样本与耗时，解释受控回归、真实在线案例和正式题集的区别。
C 提供正式性能报告及记忆对照，B 提供隔离实现说明；A 将本节路由说明与这些章节汇总。
最终附仓库链接和能看清三位作者、日期及持续贡献的 Git 历史截图。
不提交本机 `.env`、凭据、虚拟环境；老师正式题集发布后另跑并记录实际成绩。

## 首次验证与交接记录（审计前历史）

2026-11-13（香港时间），Python 3.14.7，以下为被审提交 `3d1b3eb` 的首次结果。
独立审计随后证实验收器存在误报 PASS，故不能用下表证明错误流程会被拒绝；修复后的结果见末节。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 最终全量离线测试 | 308项通过，退出0 | `final-full.log` / `final-full.exit` |
| 新增 CLI 优化模式 unittest | 1项集成测试通过（内部覆盖完整场景），退出0 | `final-optimized.log` |
| CLI 场景直接复跑 | 普通/优化模式均 passed | `offline/report.json`、`optimized/report.json` |
| 真实 Docker CLI 与已有恢复专项 | passed；批准1次、拒绝0次、重放0次新增写入 | `docker/report.json`、`docker/docker-recovery.log` |
| 第二轮真实 Docker 受控联合回归 | 三段经验、跨角色计算与隔离检查通过，退出0 | `phase2_controlled.log` |
| 生产代码/依赖差异 | 与 `987012f` 相同 | 未修改 `multiagent/`、`pyproject.toml`、`uv.lock` |

真实 Docker 批准根任务：`93dd5646-481a-424d-ad91-dda9d3b14788`，最终 succeeded，写入1次。
拒绝根任务：`e10b0164-550a-4c34-895b-f923f25d4d92`，最终 rejected，写入0次。
第二轮受控计算根任务：`df5c7a4c-7682-4f6a-921e-a6e6528d5e51`。
已有三平台 workflow 新增优化模式 CLI 步骤，普通全量 discovery 也自动包含新增测试。
尚未推送，故本轮没有新的远端 CI 或 Windows 实机结果。

本轮没有重新调用 HKGAI、没有真实 GitHub 写入；不将受控测试计为新的在线模型成绩。
生产实现未变，最近一次真实完整联合验收仍为第三轮 `987012f` 交接记录。
首次运行未报失败，但后来故障注入发现漏检；远端CI与 B/C 的第四轮交付仍另行进行。

本地原始证据统一放在 `evidence/phase4_a_2026-11-13/`，该目录被 Git 忽略，
不会随组员拉取下载。组员按上述新目录命令独立复演；使用本节编号只能定位验收机器的历史证据。

交接三项：基础提交 `987012f` 加本轮 lin 本地提交（审计范围 `git diff 987012f..lin`）；复验命令
`uv run --locked python scripts/verify_phase4_a.py --docker --output evidence/phase4_a_fresh`；
预期总退出0，批准根 succeeded/写入1，拒绝根 rejected/写入0，重放无额外写入。
本轮提交号可用 `git log -1 --format=%h -- docs/PHASE4_A_ACCEPTANCE.md` 查询；
本轮未合并或推送 main，等待独立审计。


## 2026-11-13 独立审计缺陷修复与复验（未提交）

### 起点、复现与修改边界

起点为干净的 `lin` / `3d1b3ebab9a650e6cc511044cb63e766d1605284`，已检查
`git diff 987012f..3d1b3eb`；没有后续修改被覆盖。
审计的临时目录仍可读取，但永久负向回归已纳入 `tests/test_phase4_audit.py`，不依赖该目录。
本次只修改验收脚本、测试、CI测试入口及文档；生产 `multiagent/`、依赖和评分规则没有改变。
这些是**验收漏检**，不等于生产代码曾实际发生相同故障。

新证据根目录：`evidence/phase4_a_audit_fix_2026-11-13/`。
`before/` 与 `before_optimized/` 保留修复前复现：私聊互换、接单/交付破坏、子任务数据库破坏
三种情况均错误地 passed；超时输出只在异常对象中，未保存日志。另复现 unittest 失败后证据目录
被删除，以及 `ResourceWarning: unclosed database`。

### 逐项修复

| 问题 | 原因 | 修复与独立负向验证 |
| --- | --- | --- |
| P2 委派/接单/交付误报 | 只看根终态和事件名；受控模型无条件输出固定产物 | `validate_task` 对照任务表、事件、父角色实际请求、人工请求绑定及文件；检查根/角色/子任务类型、owner、父子关系、终态、事件身份与顺序。受控模型读取真实交付并生成批准内容。缺接单、错接收者、错顺序、漏交付、错发送者/任务号/内容、错子任务记录均拒绝 |
| P2 聊天角色互换误报 | 调用数量和隔离检查没有确认目标角色 | `validate_chat` 逐次核对系统角色、频道、当前消息、完整历史及CLI显示角色/频道；私聊互换与群聊重复同角色均拒绝 |
| P3 失败证据丢失 | TimeoutExpired 没有落盘；TemporaryDirectory 在失败时也清理 | `run_command` 保存命令、部分stdout/stderr、状态；超时为 TIMEOUT，returncode=null。`retained_evidence` 失败保留并打印路径，成功才清理。保存报告的次级异常不覆盖原异常 |
| P3 SQLite 未关闭 | 连接上下文只管理事务 | 所有查询使用 `closing`；正常和查询异常均验证 close 已调用，GC后无 ResourceWarning。未把Windows文件锁风险写成实机故障 |

两次人工请求都核对预期根、根角色、身份及绑定摘要；批准请求还必须匹配确切操作、目标、内容。
最终任务表只允许该案例预期的根、两角色及批准后的工具节点，所有任务和请求必须终止。
批准前在澄清/批准两个暂停点分别检查零写入。
批准后写入1次；拒绝0次。**重复批准、拒绝后批准**均重新执行完整验证，
再比较任务表、请求表、轨迹事件、文件内容和写入次数五项快照全部不变。
每条路径保存 `replay-check.json`。不是只检查写入计数。

### 实际命令与结果

统一通过 `/Users/franklin/.local/bin/uv run --locked --offline python` 运行，
设置本次独立 `UV_CACHE_DIR=/tmp/arin-phase4-fix-uv-cache`，Python 3.14.7。
下表 `E` 表示上述新证据根目录；完整实际argv分别保存为 `<名称>.command.json`。

| 名称 | python 后的命令参数 | 本次结果 |
| --- | --- | --- |
| full | `-m unittest discover -s tests -v` | **319项通过，退出0** |
| targeted | `-m unittest discover -s tests -p 'test_phase4*.py' -v` | **12项通过，退出0** |
| targeted-optimized | `-O -m unittest discover -s tests -p 'test_phase4*.py' -v` | **12项通过，退出0** |
| cli | `scripts/verify_phase4_a.py --output E/cli` | passed，退出0 |
| cli-optimized | `-O scripts/verify_phase4_a.py --output E/cli-optimized` | passed，退出0 |
| negative / negative-optimized | `[ -O ] E/negative_cases.py E/negative[-optimized]` | 各4类进程级错误均拒绝，负向驱动退出0 |
| docker | `-O scripts/verify_phase4_a.py --docker --output E/docker` | CLI及既有恢复专项通过，退出0 |
| phase2 | `scripts/verify_phase2.py --output E/phase2` | 第二轮真实Docker受控联合回归通过，退出0 |

负向测试是测试成功地检测到错误，因此驱动/单测退出0；各故障案例的 `report.json` 必须为 failed，
没有把故障改成预期成功。最小复现入口为 `tests/test_phase4_audit.py`：其中每个注入独立运行，
仅在临时测试进程打补丁，不修改生产源码。该文件也覆盖两种重放后篡改、输出后超时、
生成报告后抛异常、报告写入二次失败、连接正常/异常释放，以及旧输出目录拒绝覆盖。
旧目录拒绝覆盖由原 `test_phase4_cli.py` 的集成测试保留。

修复后四类留档故障：`private_swap`、`duplicate_group`、`lost_delivery`、`bad_child`；
普通及优化模式均为 `rejected=true`，详情见各 `negative-results.json`。
`retention/observations.json` 保存真实超时/异常复演：stdout/stderr仍可读、状态timeout、无伪造退出码，
unittest故意失败后原目录存在并报告路径，额外持久副本保存在证据根目录；ResourceWarning列表为空。
这里故意制造的失败不计为本轮未修复失败。

### Docker、优化层级和终态

普通沙箱连接Docker socket曾返回 permission denied，日志保留于 `docker-access.log`。
随后在本次授权的Docker执行环境确认 Docker 29.7.2 可访问，完成上述两项真实复验；
没有沿用历史成功结果，也未操作其他任务资源。

真实Docker第四轮批准根任务：`36e8a723-acdc-468a-a11b-c6f940991d06`，succeeded，写入1。
拒绝根任务：`8adf9485-d998-4c78-bf35-d60d84267404`，rejected，写入0。
两条路径重放后五类快照完全一致。第二轮计算根任务：`2b94c14d-aa47-4b44-8148-ca156f2ca2dd`。

测试驱动记录每次真实进程的PID、argv和 `sys.flags.optimize`，验收器核对实际值。
`verify_human.py` 原有深层宿主子进程此前未继承 `-O`；本次传递并记录该标志。
本次Docker套件共核对 **11个CLI驱动进程 + 14个恢复验收宿主进程**，全部 optimization=1。
14个包含恢复入口及其13个阶段子进程；竞态回归在该入口进程内执行。
**Docker容器内部执行的Python不在此优化模式声明范围**，不以顶层 `-O` 冒充容器层覆盖。

### 当前状态和局限

以下是上一轮修复时的结论，后续独立复审又发现三项漏检，不能视为最终审计结论。只实测macOS；Windows/Linux实机及
远端CI未运行。CI优化步骤已包含所有 `test_phase4*.py` 负向回归，等待用户允许推送后运行。
受控模型、真实Docker、本地测试文件适配器三者分开记录；没有调用付费模型、没有真实GitHub写入。
本次结果不是老师正式题集或真实模型完成率，也没有扩展到第四轮B/C专项。

仍是固定案例验收，不是通用语义评分器；本地证据也不是不可篡改的审计证明。
若磁盘本身不可写，保存失败会附注到原异常，不能保证产生文件。
当前改动留在 lin 工作区，HEAD仍为 `3d1b3eb`，未提交、未合并、未推送。


## 2026-11-13 独立复审三项残留修复（当前未提交）

### 复现与修改

在 `lin` / `3d1b3eb` 的既有未提交修复上继续，保留未跟踪的 `tests/test_phase4_audit.py`；
未重置、提交、合并或推送。仍仅修改验收、测试与文档，没有修改生产编排、依赖或评分实现。
原319项通过仅代表当时覆盖范围；以下三项是验收缺陷，不是生产故障的实证。

本次新证据目录：`evidence/phase4_a_residual_fix_2026-11-13/`。
此前两轮证据以及独立审计临时目录均未覆盖。

- **根终态漏检。** 旧检查忽略根 rejected，并容许成功轨迹尾部出现 failed。
  修复前 `before/residual/results.json` 及 `before/residual-optimized/results.json` 中，
  缺失 rejected、成功后 failed 均误报 passed。现在按原协议核对整个终态序列：
  子角色 finished 后，批准路径只能有根角色向 human 的 finished，拒绝路径只能有
  根编号、orchestrator 身份的 rejected；终态必须在对应人工答复之后并结束轨迹。
  数据库终态、交付、执行回执和文件检查继续保留。没有要求生产系统增加 root succeeded 事件。
  11个单点变体覆盖缺失、重复、错误身份/编号/顺序及 failed/timed_out/多余 finished 等矛盾。
- **澄清内容漏检。** 原来只验证绑定自洽，没有检查问了什么；无关 pizza 问题在修复前两种模式
  都 passed。现在固定案例明确要求 `Which label should the reviewed artifact use?`，校验请求
  payload、暂停检查点中的 pending/waiting、恢复模型请求里的 human_answers 和历史 request_id。
  驱动也核对实际问题与答复，仍从实际交付生成产物。进程级负例只替换问题，确认注入标记和
  数据库中的错误问题存在，再要求以 `Clarification question` 拒绝；不接受无关启动失败。
  另有4个单点变体检查检查点、恢复问题、答复和请求号。
- **共享 seed 留证。** 旧 tearDownClass 无条件清理。修复前真实 unittest 在 snapshot 抛错后
  errors=1、seed不存在、stderr为空，见 `before/cleanup/observation.json`。
  现在按真实 unittest result 的 errors/failures 标记本类意外失败，清理阶段保留 seed 并打印路径；
  正常成功才清理。故意注入且被测试验证的异常不会误标为意外失败。
  回归实际运行 setUpClass→测试→tearDownClass，覆盖 error、assertion failure、正常成功；
  前两者保留可读数据库/报告/轨迹及原异常，成功路径清理本类自己的目录。

新增回归在修复前运行15项，因14个预期断言失败而退出1，保留 `before/regressions.log`；
这证实新增断言可击穿原验收器。修复后的关键校验用显式 require 或 unittest 断言，不依赖裸 assert。
旧单点检查补充具体拒绝原因；两种重放后的五类证据篡改拆成10个独立子例，并确认注入实际发生。
超时检查仍核对 `.log` 的实际 stdout/stderr 行，而非命令文本。

### 本次复验

统一 Python 3.14.7，通过以下前缀执行（所有实际 argv、退出状态与输出保存在证据目录）：

```sh
UV_CACHE_DIR=/tmp/arin-phase4-fix-uv-cache /Users/franklin/.local/bin/uv run --locked --offline python ...
```

下表 E 指本次证据目录；每次 CLI/Docker 均使用全新目录和数据库。

| 检查 | python 后参数 | 结果 / 日志前缀 |
| --- | --- | --- |
| 全量离线 | `-m unittest discover -s tests -v` | 323项，退出0 / full |
| 第四轮专项 | `-m unittest discover -s tests -p 'test_phase4*.py' -v` | 16项，退出0 / targeted-final |
| 优化专项 | `-O -m unittest discover -s tests -p 'test_phase4*.py' -v` | 16项，退出0 / optimized |
| CLI直接验收 | `scripts/verify_phase4_a.py --output E/cli` | passed，退出0 / cli |
| CLI优化验收 | `-O scripts/verify_phase4_a.py --output E/cli-optimized` | passed，退出0 / cli-optimized |
| 三项残留独立复现 | `[ -O ] E/residual_process.py`、`[ -O ] E/negative_cleanup_repro.py` | 两模式4种流程故障均按预期原因拒绝；共享seed意外错误后保留 |
| 旧单点故障 | `[ -O ] E/split_process_faults.py` | 两模式各10种故障全部拒绝；原始结果及拒绝原因存 process-faults[-optimized]/results.json |
| 真实Docker及恢复专项 | `-O scripts/verify_phase4_a.py --docker --output E/docker` | passed，退出0 / docker |
| 第二轮受控Docker | `scripts/verify_phase2.py --output E/phase2` | passed，退出0 / phase2 |

独立故障结果由 `E/run_negatives.py` 再核对具体错误原因和 failed 报告；父角色缺交付/发送者错误
触发驱动终止时，还读取 start.log 核对确切错误，不能用任意 RuntimeError 代替验证。
`residual[-optimized]/results.json` 中缺失拒绝、批准后 failed、拒绝后 failed 均为
`Terminal trace missing, duplicate, contradictory or misbound`，错误问题为
`Clarification question differs from fixture`。预期拒绝不是未修复的测试失败。

真实Docker批准根：`a1e7c3aa-f785-4ea6-bf23-c3b328df26e0`，succeeded；
拒绝根：`5d74ab81-2051-4e04-b799-0dfaaf826c14`，rejected。
两个暂停点批准前零写入，批准后仅一次，拒绝零次；两种重放后任务表、请求表、轨迹、文件内容及
写入计数均不变（各自 replay-check.json）。第二轮受控计算根：
`f9ef3428-94b4-4ee3-ace1-9822b2f5458a`；缺输入失败是预期负例，修正及重启经验链路通过。

受限进程第一次连接 Docker socket 被拒绝，保留 docker-access 的命令/日志/退出1；
随后在已授权的Docker执行环境完成本次全新测试，没有以历史成功代替，没有清理其他任务资源。
`optimization.json` 记录25个宿主进程全部 optimize=1：11个CLI及14个恢复进程（入口+13个子进程）。
容器内部Python不在此优化覆盖声明内。

### 交接边界

本轮实测 macOS，未执行 Windows/Linux 实机或远端CI；没有付费在线模型调用，没有真实GitHub写入。
受控模型+真实Docker+本地测试文件适配器只验证程序流程，不是老师正式题集或真实模型成绩。
没有扩展第四轮B/C专项交付。本次要求的检查完成后仍保留固定场景验收的局限：
它不是通用语义判定器，也不保证存储介质损坏时还能落盘证据。
新证据目录被Git忽略，交接时需单独共享或按上述命令重新生成；永久回归不依赖审计临时目录。
最终仍在lin，HEAD未变，全部修改未提交、未合并、未推送。

## Windows CI 编码回归修复

合并提交 `2d501a6` 的 Windows CI 在323项全量测试中出现1个 error：
新增审计测试用默认 `cp1252` 读取 UTF-8 的 `start.log`，触发 UnicodeDecodeError。
macOS与Ubuntu该次CI通过；Windows的后续优化步骤未执行，不能视为通过。
故障发生在负向测试读取诊断日志时，不是生产任务运行失败。

本次仅修复 `tests/test_phase4_audit.py` 的文本读写：日志、JSON报告、篡改产物及生成的
注入脚本全部显式使用 UTF-8。检查了第四轮测试、CLI驱动及两份验收脚本，没有其他
遗漏编码的 Path.read_text/write_text 调用；生产功能、验收断言和依赖不变。
测试 setUp 在所有平台模拟未指定编码时的 cp1252 默认行为，显式 UTF-8 不受影响，
无需增加第二套 Python 环境，也不依靠设置全局 UTF-8 模式隐藏遗漏。

本地证据：`evidence/phase4_windows_encoding_2026-11-13/`。
`before.log` 用模拟环境在macOS复现了同一处 UnicodeDecodeError（1项测试，退出1）；
修复后全量323项及优化模式第四轮16项通过，命令、日志及退出码分别保存在 full/optimized
同名前缀文件中。原故障仍由既有负向用例检验，没有删除或放宽断言。
推送后的三平台真实CI以本修复提交对应的 GitHub Actions 结果为准，不将本机模拟冒充Windows实测。
