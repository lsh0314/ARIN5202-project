# ARIN5202 多智能体协作平台

当前已有第一轮文本对话、角色沙箱和持久运行记录，以及第二轮④文件工具、⑤自主分工入口与⑥角色私有经验检索。课程要求允许 CLI，不需要为本阶段开发网页前端。实现仅使用 Python 标准库，第一轮已在 Python 3.9.6 验证；⑥离线回归在 Windows Python 3.13 验证。

课程文档集中在 [docs/](docs/)，包括[英文要求](docs/PROJECT_REQUIREMENTS_EN.md)、
[开发计划](docs/PROJECT_PLAN_SEQUENTIAL_CN.md)、[第二轮 A 验收及 C 交接](docs/PHASE2_A_ACCEPTANCE.md)
和[第二轮 C 实现、验收及下一轮交接](docs/PHASE2_C_ACCEPTANCE.md)。

本轮状态：79项离线回归、33项优化模式回归及真实 Docker 受控联合验收通过。
HKGAI 自主分工与引用经验尚未复验，第二轮完整联合验收仍未完成。

## 启动

在项目根目录执行：

```sh
python3 -m multiagent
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
python3 -m multiagent --to analyst --message '请简述你的职责。'
python3 -m multiagent --message '请分别说明你们的职责。'
```

每条人类消息产生一个根任务，每个接收角色产生一个子任务。屏幕显示任务编号、频道、角色、状态和实际回答。单次模式出现模型失败时返回退出码 1；交互模式保留会话，可继续输入。每次 HTTP 请求超时为 45 秒，不自动重试；两个角色按顺序请求，因此一次群聊可能等待两次请求。

第一轮联合验收需要 HKGAI 配置和已启动的 Docker。将脚本保存为本地 Python 文件，例如写入以下内容：

```python
import os
from pathlib import Path

Path("same.txt").write_text(os.environ["ROLE_ID"])
print(Path("same.txt").read_text())
```

```sh
python3 -B -m multiagent --message '请两个角色确认收到沙箱验收任务。' --script /absolute/path/to/probe.py
python3 -B -m multiagent.runlog <TASK_ID>
```

群聊成功后，两个角色在各自沙箱执行用户选定的同一脚本，分别输出自己的角色编号。群聊和执行共享根任务编号；查询该编号可找到两条沙箱子任务及耗时。对话回复和脚本输出只显示在终端。

## 角色与信息边界

- `analyst`：分析员；`reviewer`：审阅员。稳定编号供 B、C 接入，名称与职责集中在 `multiagent/chat.py` 的 `ROLES` 中。
- 每个角色的私聊是独立频道，群聊另有共享频道。私聊历史不会加入群聊请求，群聊历史也不会自动加入私聊。
- 两个角色收到相同的本轮群消息及此前群聊记录。本轮两人回答完成后，署名回复进入下一轮群聊上下文。
- 普通聊天上下文仅保存在当前进程内，退出即清空；不会读写⑥的角色经验。长会话目前没有自动截断策略，接口拒绝过长输入时显示失败。
- 普通聊天不执行工具；`--script` 执行用户显式选定的脚本，`/task` 或 `--task` 允许模型自主分工并调用临时沙箱工具。人工批准和正式评估安排在后续轮次。

## HKGAI 接口依据

课程配置继续使用 `https://api1.hkgai.net` 和 `t2_hkgai-v3_fp8_1m_e7`。
[HKGAI Studio 公共模型文档](https://hkgai-studio.prod.hkchat.app/en/docs/modelhub) 展示了 Bearer 认证及 chat-completions 消息格式，但其服务地址不同，不能据此断言课程端点完全相同。

2026-11-04 已在课程地址实测确认：`POST /v1/chat/completions`、Bearer 认证、`model/messages/stream` 请求字段，以及 `choices[0].message.content` 返回字段可以完成本项目最小文本调用。未对其他接口或 SDK 兼容性作出保证。

适配器只向老师指定主机发送请求，并拒绝重定向；不调用 OpenAI 或 Anthropic 服务，也不安装其 SDK。错误信息不输出密钥或服务端原始错误正文。

## 验证

无需网络或密钥的回归测试：

```sh
python3 -m unittest discover -s tests -v
```

真实验收（调用 HKGAI 三次，会使用课程额度）：

```sh
python3 scripts/verify_live.py
```

该脚本先与分析员私聊，再向两个角色群发，检查真实发送给适配器的消息中没有私聊标记。失败时返回非零退出码。模型回答文字可变化；以成功状态、接收范围和隔离断言为准。离线测试另验证审阅员私聊、跨轮上下文、部分失败、参数和异常处理。

第一轮验收证据见 [PHASE1_A_ACCEPTANCE.md](docs/PHASE1_A_ACCEPTANCE.md)；第二轮 A 的验收及给 C 的交接内容统一见 [PHASE2_A_ACCEPTANCE.md](docs/PHASE2_A_ACCEPTANCE.md)；课程范围对照见 [PHASE1_A_SCOPE.md](docs/PHASE1_A_SCOPE.md)。

## B 第一轮：执行隔离

需要已启动的 Docker Engine（Mac 可用 Docker Desktop）以及 `python:3.12-slim`
镜像；首次运行可联网拉取。宿主 Python 不需要第三方依赖，不需要 HKGAI 配置。

```sh
python -B scripts/verify_sandbox.py
python -B -m unittest discover -s tests -v
python -B -m multiagent.sandbox --script /absolute/path/to/example.py
# 只发给一个角色：追加 --to analyst 或 --to reviewer
```

这是无需 HKGAI 的独立脚本入口。也可通过上文的群聊入口显式运行本地脚本。
编排侧使用 `with ExecutionSession() as session: session.send(source, target=None)`；
返回与聊天相同的 Turn/TaskResult，包含父子任务编号、接收范围、角色、状态及实际输出。
运行记录通过 `ExecutionSession(run_log=SQLiteRunLog())` 接入；`python -m multiagent.sandbox`
入口默认启用。每个根任务和角色子任务均在宿主 SQLite 记录编号、父编号、负责人、
UTC 起止时间、成功／失败状态及异常摘要。默认数据库为用户目录下的
`.arin5202/runs.sqlite3`，可用 `ARIN5202_RUN_DB` 指定其他路径。运行脚本源码及
stdout/stderr 不写入记录。

入口输出任务编号后，可查询根任务及其子任务：

```sh
python -m multiagent.runlog <TASK_ID>
```

传入子任务编号时查询该子任务；报告按实际起止时间计算秒数。运行记录覆盖显式脚本任务，包括独立沙箱入口和群聊的 `--script` 模式。
C 的离线验收记录见 [PHASE1_C_ACCEPTANCE.md](docs/PHASE1_C_ACCEPTANCE.md)。

每个会话为两个角色分别创建私有 Docker volume；每次调用创建独立执行容器，
同角色在会话内保留文件。退出会话删除私有卷，不提供跨会话持久文件或记忆。
执行容器非 root、无网络、只读根文件系统、丢弃 capabilities，
限制 CPU、内存、进程数及单个文件大小。只挂载自己的卷，不挂载宿主项目、其他角色卷或 Docker socket。
初始化卷使用固定 chown 命令，不执行用户代码。超时后强制移除该执行容器。

范围限制：Docker 引擎和宿主编排器是可信边界；不宣称抵御容器运行时漏洞。
尚无私有卷总容量配额和宿主输出流总量上限，不应开放给任意不可信公众输入。
镜像目前使用可变标签；正式复跑应记录或固定镜像摘要。
异常退出或主机断电可能留下 `arin-b-` 资源，应人工核对归属后清理，不批量清理其他项目。
自然语言委派和文件工具已在第二轮④⑤接入；⑥经验保存于宿主数据库，不在临时卷内。工具批准按第三轮实现。

## 第二轮④：在角色卷内编辑和运行脚本

可信编排器在同一个 `with ExecutionSession(run_log=log) as session` 内多次调用
`session.call_tool(role, operation, path, content=None)`。每次必须指定一个已知角色。
路径使用卷内相对路径。文件工具处理 UTF-8 文本；文档产物使用 .md/.txt，Python 脚本使用 .py。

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

真实验收：`python -B scripts/verify_filetools.py`。脚本使用临时日志库，不需要 HKGAI。

## 第二轮⑤：模型自主分工与转派

启动 Docker 后，在原 CLI 输入 `/task 完整目标`，或单次运行：

```sh
python3 -B -m multiagent --task '核对以下数据并写摘要：三个班分别有12、18、15人，有人声称合计48人。请核对总数和平均人数。'
```

`/dm`、`/group` 和普通文本继续用于对话；`/task` 启动独立任务，不自动读取私聊或之前群聊历史。任务所需材料应完整写在目标中。单次 `--task` 不与 `--message/--to/--script` 混用。

执行过程：

1. 两个角色分别给出分工提议，再阅读双方提议并选择负责人。若选择不一致，再进行一次“综合方案＋另一角色明确同意”的协商；仍不同意则失败。负责人由模型提议产生，不用固定角色或任务关键词替代协商。
2. 负责人确认接单，逐步输出 JSON 行动：调用工具、向另一角色转派完整子任务、或交付结果。子角色也须确认接单，可进一步转派。
3. 程序验证行动字段、目标角色、相对路径和结果所属任务。角色身份由执行栈绑定，模型不能在工具请求中指定其他角色。
4. 同一任务内共用 B 的 ExecutionSession，各角色仍只有自己的私有卷。子角色只收到被明确委派的目标，不自动收到父角色历史。工具输出先返回执行角色；该角色通过 evidence_ids 明确选中结果，编排器核对父子关系后传给委派者。
5. 最终展示模型摘要及其引用的原始工具输出。模型声称完成并不代表一般性的答案正确率；正式评估仍由 C 后续实现。

默认每个根任务最多 32 次模型请求（包含协商、接单和格式纠正），转派深度最多 3，禁止回派委派链中的角色。当前只有两个角色，因此子角色应直接完成接单内容。非法 JSON 最多纠正一次；结构化请求使用 stop 字段阻止生成模拟 system/tool 轮次，收到的 JSON 仍严格校验，程序只承认真实执行结果。非法行动、未知角色、伪造证据或超过预算会终止任务。工具失败反馈给模型，可在剩余预算内修改脚本后重试。API 网络／空响应失败不自动重试。最终分歧或拒绝会结束任务，第三轮⑦再加入可暂停、拒绝和恢复的人工确认。

本阶段仅操作新建的临时角色卷，关闭后清理；没有已有用户产物导入、远端推送或网络搜索。文件操作路径只接受 .py/.md/.txt；任意 Python 执行仍依赖 Docker 隔离，文件后缀约定不是独立安全边界。B 已注明的输出流总量及卷容量限制仍需后续完善。

根目标、接单子任务与工具执行的父子关系写入现有 SQLite 日志；根计时包含协商、沙箱初始化和清理。每个 `/task` 的可读轨迹保存于数据库所在目录的 `traces/<根任务编号>.md`，包含提议、接单、转派和工具输出。它是本地运行证据，不会自动作为角色长期记忆输入，也不会自动上传。

复验两道计划指定类型的任务（会调用 HKGAI 和 Docker，多次请求消耗课程额度）：

```sh
python3 -B scripts/verify_delegation.py --output /tmp/arin5202-phase2-a-check
python3 -B -m unittest discover -s tests -v
```

验收脚本检查双方提议与接单、数据题至少两个任务节点与一次主动转派、另一角色真实脚本输出，以及两题提议不同。针对固定数据样例，按标签核对被引用脚本输出和摘要中的“合计45、平均15”，并要求摘要明确判定声称48错误；相反判断、矛盾数值、缺失或无法识别的表述不会自动通过，需人工审阅。这是保守的固定样例检查，不是通用自然语言正确性评估器。查看输出目录的 data.md/text.md 对比工具选择和分析质量；对应 *_runs.md 可核查父子关系和耗时。只检查既有轨迹可使用 `--check-traces DATA_MD TEXT_MD`，无需网络。

CLI 保存轨迹失败时会在错误输出中报告目标路径和原因，继续显示任务结果，并允许后续交互；不会把证据保存故障改写为任务执行失败，也不会打印保存成功的提示。

运行轨迹和验收输出默认写入本地 `evidence/`，由 Git 忽略。离线测试使用测试代码内的固定样例。本地有真实轨迹时，可用 `--check-traces` 额外复核。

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
python -B scripts/verify_memory.py
python -B -m unittest discover -s tests -v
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
python -B scripts/verify_phase2.py
# 真实模型选择分工与工具；需 HKGAI 配置和 Docker，会消耗课程额度
python -B scripts/verify_phase2.py --live --output evidence/phase2_joint_run1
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
数字输出要求明确的 `total = ...`、`average = ...` 行，不支持的表达需人工审阅。

在线数据题只发送原数据目标，不要求模型执行隔离探测或指定分工。
模型交付后、角色卷清理前，可信验收程序先确认源角色仍能读取被引用的脚本，
再用接收角色尝试直接读取同一路径；前者须成功、后者须以 FileNotFoundError 失败。
探测独立记录为 `isolation_source`／`isolation_probe`，不进入模型上下文或角色经验。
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
