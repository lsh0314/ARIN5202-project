# 可配置持久团队：实现、验收与 Mid_Test 首轮

11 月 15 日的原始运行和共享导出保存在本地 `Mid_Test_results/_archive/`。下文的原始运行路径保留历史写法，查阅时将开头的 `evidence/` 换成 `Mid_Test_results/_archive/`。

日期：2026-11-15（香港）。基线 `87ed6895355ba8c5b1c5ea285b3b0f90eba4d933`；开发分支 `codex/persistent-four-role-teams`。本次不提交、推送或合并，不改原 Mid_Test 材料。

## 架构与生命周期

新增 `multiagent.team` 是团队生命周期与证据入口。每次任务仍使用原 `HumanOrchestrator` 和 LangGraph 节点、SQLite 日志、角色经验、独立验证及一次性批准账本；没有 Mid_Test 专用调度循环。

- 角色定义统一传入聊天、协商、记忆、执行卷及图检查点；编号为小写字母开头的字母/数字/下划线，最长32字符，不能重复或使用 human/orchestrator。最多16个角色。恢复核对完整角色定义及团队身份，不能用同名但不同职责替换角色。
- 每个团队使用不可变 UUID、独立 SQLite 数据库、独立随机 Docker 卷与挂载子目录。同名角色也不跨团队共享经验或文件。保留原卷身份/缺卷检测，不降级为空卷或宿主挂载。
- 全员提出方案、全员投票；分歧时由一个角色综合、其余所有角色逐一确认，仍有异议则失败。负责人、子目标、工具顺序由模型决定。串行角色栈、深度和请求预算不变。
- 普通无团队入口仍为 analyst/reviewer，单次任务完成清理工作区，默认32次模型请求。`--roles` 可用于自定义单次任务。批量评估 JSON 可提供 roles 列表，role_expectations 必须属于该配置。
- 团队任务完成、失败、人工拒绝与超时均不删除团队卷。`close` 才清理本团队卷；保留数据库、快照、导出和轨迹。关闭前须先处理等待任务或显式 recover 异常任务。关闭失败保留 closing 状态，可重试本团队清理。
- 团队初始化先记录资源名，再创建卷。初始化中断不静默重建；recover 标记异常任务后要求 close 清理。执行中崩溃只支持显式终止未知状态，禁止任意节点重放；可能已消费批准的外部结果须人工核对。人工等待仍可按原检查点准确恢复任务编号、预算和批准绑定。
- CLI 使用团队文件锁防止并发写同一团队。Python 调用方也应在 `team.lock()` 内操作，并在取得锁后重新加载 Team。

## 公开上下文与产物

团队公开记录包含用户群聊、根任务原文、群聊回复、根角色获得的人类澄清，以及根角色明确交付的最终文本和选定证据。任务中子角色的人类答复、私聊、角色历史、私有经验及未交付文件不会自动写入公开记录。角色可自行在交付中表达信息；提示约束不是防止模型主动转述的数学保证。

`publish` 只读取当前角色选定的文件，生成带内容、来源根任务、角色、路径、SHA-256 和先前版本编号的不可变快照。还须在 finish.evidence_ids 中选中才交给接收者。子角色交付仅授予父角色访问权；根交付才进入团队公开材料。`delegate.artifact_ids` 可显式授权子角色读取选定快照，`import_artifact` 将授权快照创建到自己的私有卷，不能覆盖已有文件。不同角色没有共享挂载。

文件工具统一支持 `.py/.md/.txt/.html/.css/.js/.json/.csv`；只有 .py 可 run/test。相对路径、符号链接、源代码编译及 Docker 限制继续保留。导出只从已交付快照选择，输出目录必须不存在，每条相对路径只能选一个版本；清单保留团队和版本来源。导出不把宿主文件挂载回沙箱，后续修改需继续在原角色卷完成并再次交付。

每文件24000字符的交付限制继续保留，未增加浏览器或 Node 工具到角色 Docker 镜像；模型可生成浏览器应用，但应通过可用的 Python 测试及人工浏览器验收检查功能。导出 HTML/JS 是待检查的模型产物，不自动启动服务器或执行宿主代码。

## 检索与预算

Wikipedia 是兼容默认；团队可显式选择 Bing RSS 公共网页搜索，无新增付费服务或 API 密钥。两者均返回实际来源 URL、时间；Bing 还保存请求 URL 和原响应摘要。fetch 继续使用公共 HTTPS、每次重定向重新校验地址、固定已验证 IP、大小与类型限制。搜索摘要不代替实际来源正文，检索失败保留在真实工具事件与任务日志中。

团队可配置模型请求上限（1–512）和活动时限（1–86400秒）；首轮选128次、3600秒。协议纠错仍只有一次机会并计入原预算，不因暂停恢复重置。活动时间按节点累计，等待人工时间不占活动预算，但计入根任务总耗时；单次在途请求最多额外占用一次客户端超时。首轮 HKGAI 超时120秒、人工请求期限86400秒。无后台清理服务；需要用 pending/status 检查并显式恢复、拒绝或关闭。

## 可复验命令

在仓库根目录，先 `uv sync --locked`。原入口无参行为不变。

```sh
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software init --roles "Mid_Test/scenario_1_software_engineering 2/01_role_initialization.md" --max-steps 128 --max-seconds 3600 --search bing
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software chat --to dev --text "私聊内容"
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software task --file "Mid_Test/scenario_1_software_engineering 2/02_task_1.md"
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software pending
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software resume REQUEST_ID answer --answer "实际人类答复"
# 只有审阅确切外部操作预览后才使用 resume REQUEST_ID approve；拒绝用 reject。
# 确认第一题实际完成后，向同一团队发第二题：
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software task --file "Mid_Test/scenario_1_software_engineering 2/03_task_2.md"
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software artifacts
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software export --artifact ARTIFACT_ID --artifact ANOTHER_ID --output Mid_Test_results/my_software_export_v1
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software report
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software status
# 仅用于进程异常退出且没有已发布人工等待时；不会重放工具：
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software recover
uv run --locked python -m multiagent.team --directory Mid_Test_results/my_software close
```

新闻、投资团队使用各自新的目录及对应角色原文。不要复用同一目录初始化第二个团队。程序不替人类填写回答。

首轮证据驱动一次只执行指定任务，并拒绝覆盖已经启动的首轮：

```sh
uv run --locked python scripts/run_mid_test.py --output Mid_Test_results/my_mid_first --scenario 1 --task 1
uv run --locked python scripts/run_mid_test.py --output Mid_Test_results/my_mid_first --scenario 1 --request REQUEST_ID --decision answer --answer "实际回答"
# 第一题确实完成并经交付检查后：
uv run --locked python scripts/run_mid_test.py --output Mid_Test_results/my_mid_first --scenario 1 --task 2
# 其他团队用 --scenario 2 / 3。等待时可推进独立团队，不推进依赖的第二题。
```

驱动复制原文并记录哈希；原文角色提示与任务 text 块直接加载，无评分答案注入。每次模型请求记录无凭据的实际消息、原始响应、耗时和失败信息。每次接续记录源码指纹和源码归档，若与首次版本不同则明确标注；保留所有既有调用，不把接续当成新一次首次运行。

## 本次验证

以下为开发期当前证据，保存在 Git 忽略的 `evidence/mid_teams_20261115_dev/`。

| 层次 | 结果 | 证据 |
| --- | --- | --- |
| 原有回归＋新增团队离线 | 353项通过，57.595秒 | offline_03.log |
| 新增团队优化模式 | 9项通过 | teams_optimized.log |
| 原有真实 Docker CLI、批准/拒绝、重复恢复及丢卷保护 | passed | legacy_docker_01/report.json |
| 新增四角色真实 Docker，三独立进程连续任务、暂停恢复、导出、隔离、关闭 | passed | teams_docker_01/report.json、first.json、waiting.json、metrics.json |
| 通用搜索实际连通 | 返回8条带真实 URL 的结果 | search_probe.json |

受控 Docker 生成的 HTML 和数据只是回归夹具，不是被测 HKGAI 完成的 Mid_Test 产物。原测试未删除或放宽，原始材料未修改。生产 HKGAI 首轮结果另记于后续章节，不能从上述回归推断六题通过。

浏览器补查：已在本机浏览器打开受控导出 app.html，点击按钮后可见文本由1变2，见 `browser_export_check.json`。该检查只证明导出及浏览器交互通路，不是预约系统或幻灯片质量检查。

## 2026-11-15 首轮实际 HKGAI 结果

固定课程主机/模型与 Python 3.14.7；真实 Docker。新的证据目录为 `evidence/mid_test_first_20261115/`，没有重跑任何失败根任务。软件首题的人类答复采用用户实际确认的默认规则；首轮等待快照保留，恢复沿用同一根编号与预算。

| 场景/题目 | 流程 | 总耗时秒（含等待） | 模型请求 | 委派 | 交付质量与失败原因 |
| --- | --- | ---: | ---: | ---: | --- |
| 软件 Task 1 | failed | 562.430 | 38 | 3 | dev 生成代码并真实测试；后续 QA 委派仅在文字中提到文件编号，未附 artifact_ids，权限层拒绝读取，QA 明确 fail。未向人类完成最终交付，不能算预约系统通过。 |
| 软件 Task 2 | not_started | — | 0 | 0 | 第一题未完成，不推进仪表盘；没有预约/冲突/取消/统计的独立浏览器验收结论。 |
| 新闻 Task 1 | succeeded | 315.000 | 33 | 1 | 主报道、简报、社交文案已明确交付并实际导出。逐项对照真实官方来源，核心事实有支持；只有一份官方新闻稿，重新获取不是独立佐证。社交渠道长度/发布链接仍需编辑，不称正式已发布。 |
| 新闻 Task 2 | failed | 94.654 | 12 | 0 | reporter 先返回 run/path=search 及多余 note；纠正后仍将 search 当脚本路径。两次非法响应后终止，零工具执行，无事实核查文章。 |
| 投资 Task 1 | failed | 1.656 | 1 | 0 | 首次 HKGAI 请求连接失败/超时/传输中断（客户端统一错误），未得到模型回答，未执行检索，无建议交付。不能从此错误进一步断言额度耗尽或具体网关原因。 |
| 投资 Task 2 | not_started | — | 0 | 0 | 第一题未完成；没有 HTML 幻灯片，不宣称打开/切换/内容验收通过。 |

因此：6项要求中实际启动4个根任务，1个流程完成、3个失败、2个依赖阻塞；不是课程成绩。新闻首题只在声明的质量范围内得到支持，不把 succeeded 或文件存在自动换成“答对”。本轮没有远端发布、推送、采访、交易或自动批准。

### 真实文件与完整证据

- 总报告：`evidence/mid_test_first_20261115/report_final.json`，独立质量记录为各场景 `quality_task1.json`，新闻另有 `quality_task2.json`。
- 新闻交付：`scenario2/export_task1/hkust_unitree_mou_article.md`、`faculty_staff_bulletin.md`、`social_posts.md` 及 `artifact-manifest.json`。三份均是模型产物，宿主没有代写或润色。
- 每组原文副本/哈希：`scenarioN/inputs/`、`manifest.json`。
- 每组数据库：`scenarioN/team/runs.sqlite3`；可读轨迹：`scenarioN/team/traces/<root>.md`；初始等待、恢复和失败快照：`scenarioN/team/invocations/`。
- 每次真实模型请求/响应/错误：`scenarioN/requests/*.json`，不含请求密钥；源代码版本：`source_versions/<hash>/multiagent/`。
- 软件根：`7b6c917d-46a8-41fe-ad9b-665b246afa00`；新闻两根：`e19550c3-4cb2-480c-b018-4e4a2c517bd3`、`7192f273-6e9e-4952-bbf0-016253536acf`；投资根：`981d7110-d0dc-4517-aac4-9c2629b56422`。
- 原始终端日志在 `evidence/mid_teams_20261115_dev/live_*.log`。

首批调用使用初始扩展实现。运行期间通用复查补齐：交互式自定义角色传递、持久公开协商、导入后的文件修订号，以及独立脚本角色选项。已归档初版源码，不重写原调用；新闻 Task 2 的调用前源码指纹另存 `scenario2/invocation-source-*.json`。新闻首题原图检查点中的公开协商结果通过明确迁移保存到团队公开记录，见 `public_context_migration.json`；没有提取私聊或角色私有历史。不要把不同版本结果当成冻结实现的统一成功率实验。

### 最终回归与当前限制

最终 **357 项离线测试通过（59.406秒）**，新增团队 **13 项优化模式通过**，日志为 `offline_final02.log`、`teams_optimized_final02.log`。新增受控真实 Docker 最后一次为 `teams_docker_02/report.json`，三个独立进程全部退出0。原批准/拒绝/防重复恢复和丢卷保护的 Docker 结果见前述 `legacy_docker_01/report.json`。浏览器导出检查为受控夹具，不能混记到真实软件题。

开发期新增时间预算测试曾因夹具未初始化 runner.state 而报错；修正测试初始化后通过，原失败日志 `offline_04.log` 和 `teams_optimized_final.log` 保留，没有删除旧测试或放宽断言。未执行本次远端 CI、Windows/Linux 实机或课程最终评测。

剩余功能/质量限制：

- 模型仍可能漏传授权文件编号、误用工具协议、选择不充分的来源；本轮不自动猜测授权或改写模型输出来掩盖失败。
- 浏览器产品与幻灯片必须另作实际功能/内容验收。本轮仅新闻首题有最终交付；其余没有可宣称合格的用户产物。
- 角色隔离依赖 Docker/可信宿主；没有卷总容量和 stdout 总量配额。HTML/JS 仅作为文本交付，角色镜像没有内置浏览器或 Node。
- 非人工等待位置的崩溃不自动重放；数据库、卷或批准副作用异常需要显式恢复及核查。等待到期不后台清理，需执行 timeout/reject，再显式 close。
- 文件快照导出后与团队卷通过源任务、角色、路径、摘要和版本编号关联；用户在宿主自行修改的导出文件不会自动回灌角色卷。
- 首轮所有任务现在无待答请求。软件和新闻团队卷有意保留供诊断/后续任务；投资没有创建卷。可先 status/report/artifacts 检查，再使用各自 `close` 清理；不会清理其他团队或删除证据数据库。

```sh
uv run --locked python scripts/report_mid_test.py --output Mid_Test_results/_archive/mid_test_first_20261115 --report Mid_Test_results/_archive/mid_test_first_20261115/report_next_snapshot.json
uv run --locked python -m multiagent.team --directory Mid_Test_results/_archive/mid_test_first_20261115/scenario1/team status
uv run --locked python -m multiagent.team --directory Mid_Test_results/_archive/mid_test_first_20261115/scenario1/team close
uv run --locked python -m multiagent.team --directory Mid_Test_results/_archive/mid_test_first_20261115/scenario2/team close
uv run --locked python -m multiagent.team --directory Mid_Test_results/_archive/mid_test_first_20261115/scenario3/team close
```

这批 Mid_Test 明确要求 HTML 等交付，优先于早期课程说明中的仅 Markdown/文本范围；没有据此放宽宿主访问或外部操作批准。
HEAD 仍为上述基线；实现、测试、脚本和说明全部留作未提交改动，原 Mid_Test 目录/压缩包保持未跟踪。密钥、数据库、原始运行与源码归档均留在 Git 忽略目录，不纳入源码提交。

## 用户授权的投资首题单独重试（2026-11-15）

用户在首轮报告后明确要求检查连接并单独重跑投资。新证据：`evidence/mid_investment_retry_20261115_01/`；首轮投资失败仍保持原记录，本次不覆盖它，也不重跑其他场景或推进投资 Task 2。

同一课程地址/模型的48次请求全部收到响应，零连接错误；新根任务 `6281cc68-3bea-45c2-9822-bb3334cf1bb0`，540.523秒，3次委派、27次工具执行，流程 succeeded。生产源码未为这次重试修改；本地诊断包装器只记录底层异常类型/errno，避免密钥、请求头或原始错误正文泄露。

原失败发生在约1.65秒，而配置超时为120秒；旧统一错误日志不能区分连接重置、DNS、TLS或传输中断，故确切根因仍未知。此次成功说明当前地址、模型和凭据可用，不证明服务从不发生临时故障。

最终为条件式模拟草案，非已确认适配性的最终建议；模型未通过 clarify 暂停，而在 finish 中列出9项实际问题，已交给用户。债券/现金产品、税务及对冲成本未核实，没有独立完整质量通过结论。未声明文件交付，宿主仅将原始已交付文本原样保存为 `delivered_text.md`，不把它冒充模型发布的文件。详见该目录 `REPORT.md`、`diagnostic_summary.json`、`scenario3/report.json` 及原始请求/轨迹。此次仍未提交、推送或合并。

## 用户继续投资第二题的首次运行（2026-11-15）

用户确认继续后，在投资重试的同一团队内发送原文 Task 2，没有新建团队或清空第一题上下文。实际模型请求包含第一题公开交付，检查见 `evidence/mid_investment_retry_20261115_01/task2_continuity_check.json`。

新根 `733f490e-351f-442b-a602-cb305cc24ec4` 在协商阶段失败：72.092秒、7次模型请求（6次响应、1次失败）、0次委派、0次工具执行。诊断包装器捕获 `ConnectionResetError`、errno 54；连接重置的具体触发方无法从异常确定，不能写成已证实的密钥或额度问题。没有自动重跑。

未生成HTML幻灯片，因此无浏览器打开/切换或内容验收结论。第一题已交付文本与原角色卷保留，团队无待答请求。完整记录见该目录 `TASK2_REPORT.md`、`task2_run.log`、`connection_diagnostics.jsonl`、`scenario3/report.json`、`scenario3/quality_task2.json` 及原始请求/轨迹。此前首轮及投资首题重试结果不变，源码未修改，未提交或推送。

## 2026-11-15：瞬时模型连接错误自动重试

自主任务（含需求提取、协商、委派内模型请求）现在在单次请求内有限重试：首次失败后等待 1 秒，再失败等待 2 秒，每次最多三次实际请求。连接中断、超时、响应传输截断及 HTTP 502/503/504 属于可重试错误；认证、证书、429、无效响应不通过此机制重试。HTTP 适配器本身仍为单次请求，因此旧私聊／群聊接口行为不变。

每次实际尝试消耗原有 max_steps；暂停检查点保存已消耗数量，重试不重置任务时限。model_connection_error/model_retry 记录失败和等待，团队 model_request 记录每次尝试。只调用模型请求，不重放工具、审批或整项任务。服务器是否已处理断线请求不可知，可能产生重复推理费用；不影响本地工具仅执行一次的约束。旧失败样本保留，不自动重放历史失败根任务。

验证证据：`evidence/model_retry_20261115/`（本地忽略）。新增定向测试覆盖连续两次断线后成功、已执行工具不重放、耗尽、需求提取预算、时限、永久错误、证书与网关分类；7 项通过。真实 Docker 三进程团队连续任务、恢复、隔离与清理回归通过，见 `docker/report.json`。本次未重跑 HKGAI 投资第二题，断线恢复测试使用故障注入；不能据此宣称真实第二题已完成。

全套离线回归 363 项通过（60.760 秒，`offline.log`）；随后新增证书失败不重试断言并关闭测试 HTTPError 对象，定向 7 项再次通过（`targeted_final.log`）。未提交、推送或合并。

## 2026-11-15：用户授权沿用投资团队重跑 Task 2

启用自动重连后，以原团队、第一题公开交付及原 Docker 工作区运行第二题原文。新根任务 `b7e210f9-a26e-41f5-87f5-73a62e2ffc4c` succeeded：698.961 秒、39 次模型请求、2 次委派、22 次工具执行。原失败 `733f490e-351f-442b-a602-cb305cc24ec4` 保留。本轮连接正常，0 次重连，不能视为真实重连成功的证据。

已导出模型明确交付的 15 页单文件 HTML，Chrome 实测点击、方向键、PageDown、返回及 Home 正常。内容仍有低基数因果归因不足、漏写月度三个月移动平均口径、远期 PE 解读过强及二手消息未核实等限制，不以流程 succeeded 代替质量全面通过。完整报告与证据：`evidence/mid_investment_task2_reconnect_20261115_01/REPORT.md`；产物：同目录 `export/deck.html`。宿主未修改模型产物。原团队与数据库仍保留，未提交或推送。

## 2026-11-15：行动协议与文件交接修复（未提交）

原始软件失败轨迹确认：dev 的第二次 QA 委派在 goal 中引用两个私有快照 UUID，
未提供 artifact_ids；此前第一次 QA 委派带 artifact_ids 且成功读取并测试。
后一次 import_artifact 被正确拒绝，QA 随后 fail，根任务终止。通用说明却仍写
“delegate 只含 action、to、goal”，与附加团队协议冲突；可用产物也缺少集中元数据清单。

原始新闻 Task 2 两次响应均为 operation=run、path=search；首次另含 note。
原请求使用 json_object（非行动级 JSON schema），首次错误只显示多余字段，
纠错重列基础文件协议而未重列宿主搜索扩展。第二次只删除 note，路径仍非法。
原样本没有执行搜索或脚本；不能把此问题归因于网络搜索服务。

修复为通用协议修复，不改变题目或角色分工：

- 团队委派说明明确支持 artifact_ids；模型行动上下文提供本角色已授权产物的 ID、路径、
  所有者、源根任务和摘要，不枚举其他角色私有文件。
- 委派文字引用当前已授权但未公开的快照 ID、且未显式传递该 ID 时，在创建子任务前拒绝，
  由模型在原预算内重新选择授权或移除引用。文字引用仅用于报错，绝不自动授予权限。
  未出现 ID 的自然语言意图无法由此规则穷尽；实际导入仍由原权限检查兜底。
- 普通提示与纠错提示均包含当前已注册工具的完整扩展；搜索/fetch 给出确切 JSON 示例，
  run/test 明确只运行已有 Python 文件。多余字段的诊断投影仅用于发现后续语义错误，永不执行。
- 委派纠错 schema 保留 artifact_ids；import_artifact 的 content schema 是目的路径字符串；
  run/test schema 约束 .py。没有新增非法行动规范化或增加协议重试次数。
- delegated 事件记录所选 artifact_ids；两次协议失败的最终错误保留最后的具体原因。
- 修正基础提示中“所有文件只存活本次任务”的过时描述，保持普通模式和团队生命周期区别。

新增 `tests/test_protocol_handoff.py` 六项回归；`scripts/verify_teams.py` 增强为三个接收角色
在真实独立卷中读取所选产物，并先验证遗漏授权得到纠正。真实产物仍由 HKGAI 产生，受控夹具
不用于 Mid_Test 交付。完整离线370项通过（61.533秒），专项优化6项、重连7项通过。
受控真实Docker团队连续任务及原两角色CLI/批准拒绝/重复恢复/丢卷回归通过。
本次开发中的首个专项失败为测试取到了接单schema而非委派schema，修正测试选择器后通过，
原失败日志保留。证据：`evidence/protocol_repair_20261115_01/`。

新增 `scripts/run_team_attempt.py` 只为已存在团队启动显式新尝试或处理实际人工答复。
输出目录必须不存在；保存原数据库只读备份、源代码快照、原题、关联任务编号、实际请求和结果。
它不删除首轮标记，不重放失败检查点，不自动回答问题，不复制私有文件给模型。
使用 `--requires-success` 可约束前一题必须流程成功；交付完整性仍须另外复核。
软件和新闻本次沿用原团队、数据库和Docker卷，未改变初始数据或静默重建。
真实HKGAI结果及最终产物另见该证据目录的运行报告，不从上述受控回归推定题目完成。

### 软件 Task 2 新暴露的最终交付协议问题

新根 c4eff2bb-55ab-4b40-a3be-f12bef394ba9 已完成开发和独立 QA，但最终交付失败，
不能算已交付：首次 finish 同时提供完整 text 与 report:null，被互斥字段校验拒绝；
仅剩一次纠错时模型改用 report，却使用中文 metrics.name 并引用 test 证据，最终被严格校验拒绝。
这不是两次相同的中文字段错误，也不是工具或测试结果失败。

新增通用纠错：仅当一个载荷是文本/对象且另一个为 null 或缺省时，先对非 null 载荷的
投影做完整校验；只有投影合法才为下一次模型响应选择严格 finish schema。
投影永不执行，原响应永不交付；必须由模型重新生成合法响应。真实 text/report 同时存在不猜选，
未授权 evidence_ids、数值合约和 run 证据要求不放宽。模型上下文始终提供 NumericReport schema，
提示明确 name/field/metric 的英文标识符约束、text/report 互斥且不能 null 占位；
无数值合约的软件/文件交付优先用 text，不为介绍测试通过数改用数值报告。

三项新增回归验证重新生成而非静默交付、未知证据不因投影获权、两个真实载荷不被猜测删除。
真实 Docker 也覆盖该 finish 纠错。新源版本及软件第二题最后一次独立尝试另存证据。
失败后的只读卷快照确认第一题3条持久测试预订逐字段保留；不清空或重建起始数据。
用户已明确授权代答软件第二题的需求澄清，完整代答及授权原句保存在本地证据中。

### 修复后最终实跑结果

最终源码全套离线373项通过，重连专项7项通过；真实Docker四角色连续任务及原两角色入口通过。
软件Task1新根 `7fabffb7-3afc-4ebd-9a4a-56d88fa55a43` 成功，527.005秒/38请求/2委派；
新闻Task2新根 `7c8a7c82-0f81-48a2-8b47-f9415de203f7` 成功，1316.090秒/80请求/2委派；
软件Task2最后独立尝试 `73105585-a236-4731-b8e2-47ec696cd609` 成功，1332.924秒/61请求/2委派。
三者均沿用原团队与角色卷。软件Task2首个失败尝试及其44次请求完整保留，不并入成功统计。

软件第二题真实触发一次连接失败后的1秒重连；两次请求内容一致，61份请求、事件及预算计数一致，
没有重放工具。新增finish纠错本身由受控回归覆盖，最终HKGAI尝试未再触发该格式错误。
开发13项原功能/59项统计测试、QA97项独立核验通过。最终4个运行文件经浏览器检查，
第一题3条原记录副本自动迁移后为3次/180分钟；副本软取消后记录仍保留，统计随之改变。
原库未被宿主改写；正常启动新app时执行迁移。只读快照与截图均保存在独立证据目录。

边界：README提到的测试/种子脚本未被根任务选入公开交付，导出包只含必要运行文件；
未擅自导出私有脚本。新闻文章的研究年代、抓取失败及摘要混入旧任务内容等质量限制另记。
投资原两题仍为成功，导出deck哈希匹配，只做保留检查，未额外重跑。
完整指标、原始请求、数据库/轨迹定位和产物见本地
`evidence/protocol_repair_20261115_01/REPORT.md` 与 `summary.json`。
