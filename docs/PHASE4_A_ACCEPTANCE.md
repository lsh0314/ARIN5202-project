# 第四轮 A：端到端回归、编排说明与展示交接

## 版本和范围

- 开发分支：`lin`；基础版本：`987012f`。本轮改动仅在 lin 本地提交，未合并、未推送 main。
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

macOS、Windows PowerShell、Linux 都从仓库根目录运行；主机统一使用 uv/Python 3.14.7。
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

## 本轮验证与交接记录

2026-11-13（香港时间），Python 3.14.7，本轮本地验证：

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
当前本地验证无失败项；另一位成员独立复演、远端CI与 B/C 的第四轮交付尚待进行。

本地原始证据统一放在 `evidence/phase4_a_2026-11-13/`，该目录被 Git 忽略，
不会随组员拉取下载。组员按上述新目录命令独立复演；使用本节编号只能定位验收机器的历史证据。

交接三项：基础提交 `987012f` 加本轮 lin 本地提交（审计范围 `git diff 987012f..lin`）；复验命令
`uv run --locked python scripts/verify_phase4_a.py --docker --output evidence/phase4_a_fresh`；
预期总退出0，批准根 succeeded/写入1，拒绝根 rejected/写入0，重放无额外写入。
本轮提交号可用 `git log -1 --format=%h -- docs/PHASE4_A_ACCEPTANCE.md` 查询；
本轮未合并或推送 main，等待独立审计。
