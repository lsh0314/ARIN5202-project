# 第三轮 A：澄清、批准与持久恢复验收

## 当前团队交接（2026-11-11）

代码基线：原版 `865dd07`，LangGraph 闭环 `434f23d`，最新协议兼容修复 `286e055`。
本节是当前接手入口；下文按时间保留历史记录，其中“未提交”和测试数量描述当时状态。
2026-11-11 拉取核对时远端 main 为 `3137f4e`，它是原版和重构版的共同祖先，
没有额外未整合的队友提交。采用保留双方父提交的合并，不重建仓库、不重写作者历史。
已按用户授权通过 `6d1df96` 合入并推送 main；Windows兼容修复已发布至 `3262924`，队友可直接拉取接手。

### 原版对应关系与交接边界

| 原版职责 | 当前实现 / 兼容保证 |
| --- | --- |
| 私聊、群聊、HKGAI | 继续使用 chat.py、hkgai.py；原 CLI 入口保留 |
| 协商、委派和工具执行 | graph_runtime.py 图节点推进；模型仍选择角色与工具顺序；原预算、证据权限及回派限制保留 |
| 人工暂停/批准 | HumanOrchestrator 配置图；human.py 保留批准账本、规范 JSON 绑定及至多一次执行；检查点由 SqliteSaver 持久化 |
| B 的执行隔离 | sandbox.py 保留；filetools.py 只增加写入 Python 前编译检查，不改变目录权限 |
| C 的记录和经验 | runlog.py、memory.py 保留；递归任务树、真实测试来源及角色私有检索继续使用 |
| 最终验收 | verification.py 独立检查声明属性，失败反馈在原预算内修订；results.py 从真实证据渲染数值，不把模型自述当计算结果 |

原版已有测试未删除或修改来迁就迁移；新增测试覆盖图恢复、协议纠错、源码与结果验证。
原版同一 Python 3.14.7 环境下 180 项全量离线通过；合并前版本 234 项通过；Windows修复后的当前版本 237 项通过，人工流程 `-O` 26 项通过。
真实 Docker 的第二轮受控联合与人工跨进程验收退出0，日志在
`evidence/team_handoff_2026-11-11/`。本机为 macOS；修复后的[CI运行42862614066](https://github.com/lsh0314/ARIN5202-project/actions/runs/42862614066)
已在macOS、Windows、Linux真实runner通过全量及三组优化模式回归；CI不包含真实Docker或课程模型调用。

### 本次完整在线复验

`evidence/team_handoff_2026-11-11/live/` 使用新 SQLite 数据库、原课程
`api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7` 和真实 Docker，完整运行退出0。
运行期间功能代码未修改；本次运行版本为 `286e055`，仅另行编辑交接文档。

| 环节 | 根任务编号 | 结果 |
| --- | --- | --- |
| 缺输入 | `ed46920b-5893-4fc8-baf7-fdb5e3ffb3f2` | 预期失败并保存教训，检查通过 |
| 补齐输入 | `b6e9b756-fecf-44f9-9c7b-a5e56027d469` | 通过 |
| 重启经验 | `d0ecfd46-7e24-40e5-9fd7-9c565f7727e2` | 通过 |
| 数据题 | `62804b39-cd95-4d8b-a3e3-6c7bbb9fcdf4` | 通过 |
| 文本题 | `d164af76-ab13-441b-8ace-6eca73d533c6` | 通过 |

最终自动联合校验通过。重启先实际 read 缺失的 input.txt，再创建1/2/3的新输入，
真实 test/run 返回6和2；数据题真实跨角色 run/test 返回45和15，声称48高于实际3。
文本复核：双方思考关切明确区分推断，评价真实只归B，兼容条件标为建议，没有声称双方已经认可。
文本较冗长，仍需在后续展示中控制表达。此语义复核由本次助手完成，不是独立教师评分。
文本图状态仍为 unverified，不伪造成自动语义 passed。完整日志及复核说明在同目录父级
`live.log`、`live.exit`、`review.json`；失败历史及新题完整性限制均保留。

### 接手操作

1. 拉取获准发布的 main 后运行 `uv sync --locked`，再运行
   `uv run --locked python -m unittest discover -s tests`，预期237项通过。
2. 启动 Docker Linux containers，运行
   `uv run --locked python scripts/verify_phase2.py`，预期受控联合 PASS；
   `uv run --locked python scripts/verify_human.py --output evidence/my_human_check`，预期跨进程验收 PASS。
   使用未用过的输出目录，保留失败证据。
3. 按 README 设置新的 `ARIN5202_RUN_DB`；首次新建后，每次恢复必须沿用同一路径。
   旧引擎 waiting 请求不能自动迁移；保留原数据库，在原版 `865dd07` 完成或拒绝后再切换。
   本次只读核查原 checkout 的默认/配置数据库不存在，没有需要迁移的待处理请求。
4. B 接计划⑧，使用下文 `prepare/execute` 接口，批准后真实副作用边界的原子校验由适配器负责。
   C 接⑨，独立评分、递归区分角色/工具任务，累计等待耗时；A 配合并准备⑩。

### 必须保留的质量边界

- 已知新题“数值和代码正确、最终遗漏修复解释”尚未解决，见下文新题单次在线记录。
  不应把 numeric-v1 指标通过当作完整开放任务通过；C 需按实际交付要求独立评分。
- 原新题批次结果仍是7/8，修复后的回放不能改写该批次分母或成绩；并非老师正式题集成绩。
- 没有规则覆盖的文本语义仍需独立审阅，`unverified` 不等于 `passed`。
- 仅人工等待可跨进程恢复，不开放任意历史节点重放；未知外部副作用不得自动重试。
- evidence 中的数据库/检查点含私有上下文，不加入 Git；团队以本文件结果摘要、任务编号及
  可复验命令接手，原本地失败证据全部保留。真实搜索/推送、第三轮整体验收和最终评估仍待⑧⑨。

## 要求与范围

对应英文要求 §2.1 HITL 和顺序计划⑦。用户于2026-11-10追加确认：CLI退出/重启后也能
恢复待答或待批请求。默认等待5分钟、可配置。A提供机制与B接口，搜索、检索及真实GitHub
推送仍属于⑧，第三轮整体联合验收尚未完成。

开始第三轮前已完整复验第二轮：`evidence/phase2_before_phase3_2026-11-10.n5rl8R`，
原课程 `api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7`、真实Docker，退出码0；三段经验链路、
数据题与文本题通过，人工复核通过。此前三次失败均保留，详见 `PHASE2_A_ACCEPTANCE.md`。

## 实现

- `HumanOrchestrator`复用第二轮协商、行动校验、纠错、工具和独立经验。显式角色栈保存
  父子关系、各自上下文、证据、预算和文件状态。不会重跑已完成的工具或重新协商负责人。
- `HumanStore`在同一SQLite事务内保存人工请求、检查点和waiting状态；恢复先原子领取。
  请求绑定根任务、角色任务、角色、类型、目标、完整内容与前置状态。模型文本不能批准。
- 批准在外部执行前原子消费。两个进程竞争恢复仅一个能成功；重复请求不执行。
  前置状态变化必须重新展示、重新批准。拒绝/过期终止整条活动任务链。
- 私有Docker卷等待期间保留；恢复核对原卷存在，缺失时失败，不偷偷创建空工作区。
  子角色的人工答复只进入该角色上下文，向父角色仅交付其主动选择的结果与证据。
- 旧SQLite结构自动迁移，保留任务树、经验来源外键及原始开始时间；总耗时包含等待。
  新状态为 `waiting`、`rejected`、`timed_out`。waiting不是成功，也不是终止失败。
- CLI增加查询/答复/批准/拒绝命令；退出码0成功、2等待、1失败/拒绝/超时。
  轨迹保存失败仍显示任务结果。公开待处理列表不输出角色检查点或私有经验。

## 验证记录（2026-11-10）

| 检查 | 结果与证据 |
| --- | --- |
| 全部离线测试 | 164项通过；普通与 `-O` 模式均通过。日志在 `evidence/phase3_a_controlled_2026-11-10_02/offline*.log` |
| 第二轮受控Docker回归 | PASS；`evidence/phase3_a_phase2_regression_2026-11-10_01`；日志 `phase3_a_controlled_2026-11-10_02/phase2.log` |
| 独立进程与真实Docker恢复 | PASS；`scripts/verify_human.py` 输出 `evidence/phase3_a_controlled_2026-11-10_02` |
| 受控真实文件关键操作 | 批准前不写；拒绝后保持原文；批准后写一次；再次恢复拒绝且写入次数不变。见同目录 `approve/`、`reject/` |
| 原课程在线澄清和重启恢复 | 首进程退出2（waiting），新进程答复后退出0；`evidence/phase3_a_live_2026-11-10_01` |

新增回归包括：任务编号与剩余预算保留、子任务等待恢复、私有答复边界、绑定内容篡改、
错误角色、答复不能冒充批准、并发领取、消费后中断不能重试、目标前置状态变更、拒绝、
超时、旧库迁移、等待计时和工作卷缺失。

在线根任务：`28fff906-8c3f-4e63-9ee4-b84e0bbae835`。
澄清请求：`95bb1584-7845-445d-ad3b-7af1229d52e5`。
负责人任务：`d6d7467b-c114-47a8-9f0c-42259c3a3541`。
审阅员任务：`62513392-de3a-495b-ac38-860616e763a8`。

模型主动询问三个班人数和平均口径，验收答复A=12、B=18、C=15、算术平均保留两位。
恢复后负责人实际测试，审阅员另行独立测试并run，最终45/15.00与实际输出一致。
审阅员输出中的126是故意把18替换为99的反例断言检查，已捕获预期失败并恢复原输入，
不是最终人数。两角色成功test产生各自经验，run不被当成tested来源。
轨迹：`evidence/phase3_a_live_2026-11-10_01/traces/28fff906-8c3f-4e63-9ee4-b84e0bbae835.md`。

## 给 B 的接入约定

构造 `HumanOrchestrator(..., adapters={'操作名': adapter})`，启动和恢复时注册同一可信实现。
模型只能从注册表选择名称；不得从模型输入加载Python回调或宿主路径。

1. `adapter.prepare(role, target, content, execution)`：只读，返回JSON可序列化的准确预览及
   前置状态，如目标分支、期望旧提交、拟提交完整内容。此步骤不得执行推送或写入。
2. `adapter.execute(role, target, content, prepared, execution)`：仅由gateway调用。
   必须在真实副作用边界原子核对前置状态，例如Git远端期望ref；A的先读后比较不能代替
   外部原子比较。返回实际结果，不得仅返回计划或伪造成功。
3. 外部凭据和已有用户产物不得挂载到角色可自由执行Python的工作区；否则会绕过批准。
4. 模型行动格式为 `action=critical`、`operation`、`target`、`content`；没有内容时为null。
   新内容或前置状态必须新批准。搜索若不需要关键操作批准，应另接只读接口并保存来源。

受控验收的 `FixtureArtifact` 仅用于测试目录内的宿主文件，通过锁和前置哈希验证实际写入；
它不是可泛化到任意用户文件的生产适配器。真实GitHub推送仍需B实现并进行第三轮联合验收。

## 给 C 的状态与可靠性边界

- 继续递归读取任务树，区分角色任务与工具任务；批准操作会生成真实工具子记录。
- waiting为未完成，不应计为正确答案；结束后的succeeded也仍需验收正确性。
- 根开始时间不随恢复重置；总时间包括人工等待。过期时间存在请求表中。
- 没有后台守护进程：程序关闭时不会立即回收Docker卷。期限已过的批准不能执行；
  下次 `--pending`、答复或拒绝时终止任务并清理。记录的结束时间是处理过期的时刻。
- 保证在明确人工等待点跨进程恢复。执行中崩溃不是可自动重试的检查点；特别是批准消费后
  到外部副作用结果落库之间崩溃，结果可能未知，重复请求一律拒绝，需要人工核对外部状态。
  这是至多一次执行保证，不声称跨系统事务或任意指令位置的精确一次恢复。
- 数据库、检查点和完整轨迹属于可信宿主私有证据，不应整体发送给其他角色或公开上传。

当前已验证A范围；B真实外部工具、C评估汇总与第三轮整体联合验收待后续完成。

## 2026-11-10 代码审计修复与复验

基线为 `3137f4e` 加未提交的第三轮A实现；保留原有改动与全部旧证据。本次未提交、未推送。
先补回归再修复：`evidence/phase3_a_audit_2026-11-10_01/before_fix.log` 中25项测试有9个失败断言
（包含缺卷三个子用例），覆盖以下五项发现。最终共新增10项测试，人工恢复测试由16项增至26项。

### 逐项修复

1. **批准内容的JSON类型和值。** `CriticalGateway.execute()`、`resume()`统一比较
   `canonical(...)`。`false`变为`0`时旧批准零执行，同一任务产生新请求；仅JSON表示相同的
   元组/列表不再因SQLite往返而反复批准。任务、角色、目标与完整内容的原绑定校验保留。
2. **执行前变化重新批准。** gateway第二次检查在消费批准之前发现变化时，用专用
   `ApprovalPreviewChanged`携带新预览。只有请求仍为claimed（尚未消费）才废弃旧批准并
   在同一根任务等待新批准；不重置步数。外部执行后的异常即使类型相同也不能触发重试。
   结果可能未知时仍终止并拒绝重复恢复。适配器仍必须在真实副作用边界做原子前置检查；
   此异常是gateway执行前的信号，不是适配器可用来撤销已消费批准的接口。
3. **暂停提交一致性。** `HumanStore.pause()`返回本次已写入的数据，不再在提交后调用
   `get()`。注入该回读失败后仍返回waiting，根任务与请求一致，工作区保留且可恢复。
4. **缺卷终止。** 终止与恢复使用不同路径：拒绝/超时直接校验检查点内卷归属并幂等清理
   剩余卷，保留rejected/timed_out；答复/批准仍严格要求全部原卷存在，缺失则失败并清理，
   不重建卷、不执行关键操作。真正的清理错误单独记录并报告，不被解释为人类同意。
5. **显式失败经验。** 角色返回fail时先完成该角色失败记录，再复用原有失败经验保存逻辑。
   教训绑定原角色与真实任务；后续同角色可检索，另一角色不可读取。普通澄清waiting不记为失败教训。

### 最终复验结果

证据总目录：`evidence/phase3_a_audit_2026-11-10_01/`。

| 检查 | 最终结果 | 证据 |
| --- | --- | --- |
| Python 3.14.7全量离线 | 174项全部通过，退出0 | `offline.log` |
| `test_human.py`优化模式 | 26项全部通过，退出0 | `human_optimized.log` |
| 真实Docker跨进程验收 | PASS，退出0 | `docker_human.log`、`docker_human/` |
| 第二轮受控联合验收 | PASS，退出0 | `phase2.log`、`phase2/` |
| 原课程在线CLI澄清/退出/恢复 | 等待退出2，恢复退出0，人工复核通过 | `live/start.log`、`live/resume.log`及对应`.exit` |
| Python 3.9.6全量离线 | 174项中172通过，2项既有错误，退出1 | `python39.log` |

Docker验收新增 `missing-reject`、`missing-timeout`、`missing-approve`：每次仅删除该验收任务的
一个卷，再启动独立进程处理请求；核对终态、原文件未修改、写入次数为零、两个任务卷均已移除。
先前批准、拒绝和重复恢复的检查继续通过。所有操作仅针对新建验收目录和本任务卷。

在线配置固定为 `https://api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7`、真实Docker，使用新SQLite。

- 根任务：`b7602dae-5824-4690-b4aa-eaa9998ab7aa`；首次与恢复后编号一致，最终succeeded。
- 澄清请求：`a9bf84c8-19c7-4b4a-8dd6-b337214055e8`，最终completed。
- 模型主动询问人数、平均口径与边界测试要求；答复12、18、15及对应口径后，两个角色实际运行
  得到 `total=45`、`average=15.00`。断言覆盖合计、平均、全零与输入个数不为3；真实test均成功。
- analyst的tested来源：`05807088-007b-43ad-ad63-f33c1be24cd7`；reviewer的tested来源：
  `d8ee5ebc-5d82-4662-989a-92dbc38d0d3a`。独立reviewer的run证据：
  `e5a57e9a-04cc-4bac-b55c-6ddf1899af32`。run未冒充tested经验。
- 轨迹：`live/traces/b7602dae-5824-4690-b4aa-eaa9998ab7aa.md`。

**Python 3.9已知错误单列。** 两项为
`test_errors_never_expose_response_body_or_key`、
`test_structured_schema_is_sent_without_silent_downgrade`；均在HTTPError读取测试路径出现
`KeyError: 'file'`。本次另将`3137f4e`的源文件只读导出到临时目录，Python3.9下15项HKGAI测试
再次复现完全相同的两项错误（`python39_baseline.log`）。相关HKGAI源码及测试本次未修改。
因此不宣称Python3.9全量通过，也不把既有问题归为本次第三轮回归。

批准权限、角色隔离、原32步默认预算与至多一次执行保证保留。真实GitHub推送仍待第三轮B接入；
上述通过结果只覆盖A和指定回归，不代表第三轮B/C整体联合验收完成。

## 2026-11-10 第二次复审：挂载竞态与轨迹倒退

原始复审失败证据 `evidence/phase3_a_reaudit.VH4wR9/restore_race.log` 原样保留。
本次新证据目录为 `evidence/phase3_a_reaudit_fix_2026-11-10_01/`，未提交或推送。

### 恢复检查后的实际挂载边界

先新增真实Docker复现：恢复检查已返回成功后删除analyst卷，再让角色读取先前的kept.txt。
修复前根任务 `e5636ca4-1385-448e-b1d5-9679328a7c25` 仍succeeded（`race_before.log`及
`race_before/deleted/trace.md`），复现了审计中的误报。

每个角色卷现在在初始化时创建独立随机子目录，将该目录身份写入检查点。角色只挂载该目录到
`/workspace`，没有卷根目录的写入权限。恢复后的每次工具启动都使用保存的`volume-subpath`；
Docker在实际挂载时解析该路径，路径缺失会在Python启动前失败，而不是依赖提前inspect的时间窗口。
同名空卷或普通替代卷没有原随机目录，不能成为可执行工作区。
[Docker官方挂载语义](https://docs.docker.com/engine/storage/volumes/#mount-a-volume-subdirectory)
要求子目录预先存在；程序不在恢复或工具启动时补建该目录，也不降级为整卷挂载。

本机真实Docker对缺子目录返回127。初次修复仅将125视为基础设施错误，仍允许模型继续finish；
该中间失败保留在`race_after.log`。最终将Docker的125/126/127启动错误作为基础设施故障抛出，
终止角色及根任务，清理容器和本任务卷；不会把它作为模型可忽略的普通工具失败。
角色脚本主动使用这些保留退出码也会安全终止任务，不尝试继续。

最终真实Docker结果：

- 正常暂停/重启仍读取`preserved`，原根任务 `89daddc8-a30b-4423-a1fb-3c30a511a504` 成功；
  `docker_human/start.log`、`resume.log`及轨迹。
- 恢复检查后丢卷：根任务 `7fdacaff-aafa-4db6-ae1e-3db2aaea7e96` 按预期failed，
  `docker_human/race-deleted/trace.md`含挂载基础设施错误，没有read工具交付或finished事件。
- 恢复检查后同名卷替换：根任务 `32b569db-35aa-44c7-89ad-a59b59526e45` 按预期failed，
  见`docker_human/race-replaced/`。两条路径均核对本任务卷清理完成。

这里的目录身份用于可信宿主上的意外丢卷/替换防护，不声称防御能读取检查点并复制整个卷的
Docker管理员。无随机挂载身份的旧版待处理检查点不能安全继续答复/批准，将失败关闭；
仍可拒绝/超时清理。新检查点正常跨进程恢复。Docker必须支持volume-subpath，不支持则不执行。

### 旧等待快照不得覆盖完成轨迹

`tests/test_reaudit.py`强制启动流程停在waiting轨迹保存前，另一个`run_task()`先写完成轨迹，
最后放行旧流程。修复前断言失败（`trace_before.log`）；修复后最终Markdown保留
`human_response`和`finished`，数据库仍为succeeded（`trace_after.log`及全量回归）。

`save_trace()`对每个目标文件持有独立文件锁，在锁内比较已保存事件进度，只允许更长的累积历史
前进；旧/相同长度快照跳过，不覆盖。锁覆盖检查到写入的全过程，临时文件完成写入与fsync后
才原子替换。旧无版本头轨迹按事件标题计数兼容读取。检查点恢复会继承历史并追加事件，因此
等待快照的版本小于恢复后的完成版本。原路径始终表示最新已保存轨迹，无需手工猜测多个版本。
`run_task()`原有的保存异常处理保持不变，保存失败仍显示任务结果；相关既有回归继续通过。

### 指定回归

| 检查 | 结果 | 本次证据 |
| --- | --- | --- |
| Python3.14全量离线 | 176项通过 | `offline.log` |
| `test_human.py`优化模式 | 26项通过 | `human_optimized.log` |
| 真实Docker跨进程、批准、缺卷与挂载竞态 | PASS | `docker_human.log`、`docker_human/` |
| 第二轮受控联合验收 | PASS | `phase2.log`、`phase2/` |
| Python3.9.6全量离线 | 174项通过，2项既有HKGAI错误 | `python39.log` |

Python3.9错误仍为上一轮记录的两项`HTTPError`读取测试`KeyError: 'file'`，不是新增失败。
批准绑定、消费后防重放、角色私有经验、角色隔离及默认32步预算均保留。真实GitHub推送仍留给B。

### 在线复验：首轮失败记录

全新`live/runs.sqlite3`使用原课程`api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7`和真实Docker。
根任务`0b732885-8679-4bf9-916b-032c42afa3a2`首次澄清后退出2，新进程回答后退出1：
模型反复返回`content_note`等额外字段、重复修改或创建脚本，最终耗尽原32步预算，没有最终交付。
实际已经执行的工具均成功，analyst实际test输出45/15.00；不是挂载失败，但这轮在线验收未通过。
日志与轨迹保留在`live/`。未调整协议、提示、输入、模型或预算；随后另建`live_retry/`进行同配置重试。

### 同配置在线重试完成

`live_retry/runs.sqlite3`为另一全新数据库，代码、输入、模型、API和32步预算与首轮相同。
首次CLI退出2，新进程答复后退出0；模型共使用15次响应，未增加预算或放宽协议。

- 根任务始终为`6d90cdb1-da18-4591-bfe7-16829324bedc`，最终succeeded。
- 请求`538df0e3-e512-4fd9-b53d-864003af6fcb`最终completed。
- analyst与reviewer分别真实run，输出均为`total=45`、`average=15.00`。
- analyst真实test含三个班、非负整数、总数45、平均15.00和格式断言，成功并保存tested经验，
  来源为`6cb098a0-a5e3-41da-b060-fd2c8dc64f3d`。reviewer的run虽包含断言，未冒充test经验。
- reviewer真实run交付编号`9b14c16d-bd9e-4ae6-9f18-638f2806dfba`出现在最终证据中。
- 最终Markdown保留human_response、子角色交付和finished事件：
  `live_retry/traces/6d90cdb1-da18-4591-bfe7-16829324bedc.md`。

本次结论：两个P2回归、指定离线/受控Docker检查和在线重试通过；首轮在线预算耗尽仍是一次真实
未通过记录，不能据重试成功宣称模型每次均能完成。Python3.9两项既有错误仍未修复。

## 2026-11-10 uv统一环境与Windows兼容处理

按用户确认，宿主只支持并常规验证CPython3.14.7，不再重复测试Python3.9。
此前3.9结果保留为历史证据，不属于新的支持范围或验收门槛。

- 新增`.python-version`与`pyproject.toml`，精确限定3.14.7，并只使用uv管理的解释器；
  项目`.venv`已重建，不再依赖Miniforge或Apple开发工具的Python。系统Python未卸载或修改。
- `uv.lock`锁定跨平台依赖`filelock==3.32.7`及下载哈希。正式轨迹保存和可信产物验收都使用
  `FileLock`，移除直接`fcntl`导入；保留写入锁范围、单调事件进度和原子替换语义。
- CLI、日志查询、沙箱入口和验收脚本输出显式UTF-8；宿主轨迹文件读写与子进程捕获显式UTF-8。
  Docker内部仍是`python:3.12-slim`，没有引入给智能体的额外宿主权限或第三方依赖。
- 新增4项环境回归：版本声明/锁文件/实际解释器一致、独立进程互斥、持锁进程退出后释放锁、
  ASCII输出环境下CLI仍可正确输出中文。锁测试使用真实子进程及带空格和中文的路径。
- README统一为`uv sync --locked`、`uv run --locked python ...`，提供macOS与PowerShell安装、
  `.env`、Docker Linux containers、数据库路径及常规验收步骤。
- 准备`.github/workflows/tests.yml`：macOS、Windows、Linux均使用3.14.7，仅跑离线和优化回归，
  不调用课程API、不使用密钥。按用户要求未提交或推送，故该CI流程尚未执行。

本机实测：uv0.13.7，uv管理的CPython3.14.7（macOS arm64），filelock3.32.7。
证据目录：`evidence/uv_python3147_2026-11-10_01/`。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| uv锁文件一致性 | `uv lock --check`通过 | `environment.json`及仓库`uv.lock` |
| 全量离线 | 180项通过 | `offline.log` |
| 人工恢复优化模式 | 26项通过 | `human_optimized.log` |
| 轨迹/挂载故障优化模式 | 2项通过 | `trace_optimized.log` |
| 真实Docker跨进程、批准、部分丢卷与挂载竞态 | PASS | `docker_human.log`、`docker_human/` |
| 第二轮受控联合验收 | PASS | `phase2.log`、`phase2/` |
| 原课程API真实私聊与群聊 | PASS，退出0 | `live_chat.log`、`live_chat.exit` |

API仍为`https://api1.hkgai.net`、模型仍为`t2_hkgai-v3_fp8_1m_e7`。
私聊任务`a0a911a4-6e59-4d6b-a08d-404ede17868c`，群聊任务
`60188bcf-6299-4555-9c5d-b6f2e0480e3b`。本次只做真实连接/私聊群聊检查，
没有重新运行第二轮完整在线题集，不替代之前保存的完整验收记录。

**尚未实测的范围：** 当前只有Mac执行环境，Windows原生与Linux宿主CI尚未运行；
已移除已知平台专用入口并准备同版本测试，但不能把Mac测试通过写成Windows原生通过。
uv目录已确认提供Windows x86_64、arm64等3.14.7下载（`python_platforms.log`）。
待允许推送后由CI执行，或由Windows组员按README先在本机验证；Docker验收仍需启动Linux containers。

## 2026-11-10 LangGraph 独立分支迁移

基线为本地提交 `865dd07`，分支 `refactor/langgraph`。原工作目录保留基线，重构位于独立 Git
worktree；没有新建远端仓库、重写作者历史、合并或推送。当前节记录迁移分支，不能替代主分支状态。

### 设计与课程要求

- 新 `graph_runtime.py` 以真实 `StateGraph` 节点和边统一普通/人工任务；删除旧 `work()` 递归执行
  与 `_drive()` 状态循环。角色任务栈仅保存各自上下文及父子关系，由图调度下一步。
- 负责人协商和角色委派仍由 HKGAI 决定；工具顺序、是否需要代码和交付内容未固定成验收题答案。
- `SqliteSaver` 保存图状态与 interrupt；`HumanStore` 保留授权账本与完整性绑定。只有图等待
  检查点成功落盘后才发布 waiting 请求。恢复需核对确切检查点及内容摘要，再原子认领一次请求。
- interrupt 节点重入前没有副作用。批准仍绑定类型一致的预览；外部适配器仍负责真实副作用边界
  的原子前置检查。消费后未知结果不重放，目标变化则同根任务产生新批准。
- Docker、角色独立文件系统、只交付选定证据、角色私有经验、真实 test 的 tested 经验资格、
  原模型预算、拒单修订和 CLI 入口均保留。根任务成功只在最终图检查点保存成功后写入。
- 继续使用原课程 API `api1.hkgai.net` 和 `t2_hkgai-v3_fp8_1m_e7`；没有改为其他供应商。
  文档与用户交付仍是 Markdown/纯文本；实际搜索与 GitHub 推送仍留给 B。

锁定依赖：LangGraph 1.2.20、langgraph-checkpoint-sqlite 3.1.3，宿主 CPython 3.14.7。
`uv.lock` 引入更多框架间接依赖。运行代码总行数由约 2100 变为 2146（含新图及提示模块），
收益是移除两套自建调度路径、采用已有检查点机制，**不是显著减少代码或保证模型答案正确**。
图会在每个节点保存包含当前上下文的快照，因此带来额外数据库体积和少量本地执行开销。

### 回归证据

证据目录：`evidence/langgraph_migration_2026-11-10/`（本 worktree 本地证据，未提交密钥或数据库）。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 全量离线 | 原180项未改动＋新增14项，194项通过 | `offline.log`、`offline.exit` |
| 人工审批/恢复优化模式 | 26项通过，退出0 | `human_optimized.log` |
| 迁移专用优化模式 | 14项通过，退出0 | `graph_optimized.log` |
| 既有并发轨迹/挂载优化模式 | 2项通过，退出0 | `reaudit_optimized.log` |
| 真实Docker跨进程恢复、批准、缺卷和挂载竞态 | PASS，退出0 | `human_docker.log`、`human_docker/` |
| 第二轮真实Docker受控联合验收 | PASS，退出0；不代表模型自主性在线通过 | `phase2_controlled.log`、`phase2_controlled/` |

新增回归涵盖原生图节点/interrupt存在、等待检查点绑定、图 checkpoint 与 interrupt 写入失败、
授权账本发布失败、最终 checkpoint 失败不报根任务成功、恢复不重复模型/工具/委派、
检查点内容篡改、旧格式安全拒绝、普通拒单与人工澄清的差异、图递归上限与模型预算分离、
已完成请求不可重放。原有批准、隔离和行为测试没有删除或放宽。

受控经验链路任务：缺输入 `029d4986-ddf2-4cf3-ada7-b897bf83179d`，补齐输入
`9978b390-2689-4408-a678-18ca63e6cc7a`，独立进程重启
`06aafb82-2120-42c0-a832-e8baeaee287b`。缺输入预期 failed，其余 succeeded，联合判定通过。

### 兼容边界及未通过范围

- 独立重构使用新数据库。旧待处理请求不做自动转换，在认领和恢复卷前安全拒绝；仍可回原版
  使用原数据库完成或拒绝。原始失败轨迹保留，不改写成新格式。
- 只支持已发布人工等待的跨进程恢复，不开放任意检查点重放。进程在工具真实副作用之后异常
  退出仍不能盲目自动重试；这是保留的防重放约束，而非框架自动提供的 exactly-once 承诺。
- 本机真实执行为 macOS；Windows/Linux 宿主 CI 尚未运行，不声称原生平台已通过。
- 本轮没有修改 `verify_delegation.py` 或其他摘要评分规则。之前 uv 完整在线验收中的中文摘要
  误判仍属于已知基线问题，迁移到框架不自动解决；新的正式在线结果由后续独立复验记录。

补充实测协议回归：完整在线重启任务 `49cb1628-0018-42ff-a996-d4c252b6ad78` 的两条
重复 `content` 原始 JSON 已固化到 `test_langgraph_runtime.py`；普通和人工模式均在两次
校验失败后停止，相关工具执行零次。只读回放原基线 `865dd07` 也得到相同结果，说明该格式
问题不是迁移独有；并不表示在线任务通过。诊断为 `baseline_duplicate_replay.json`。
追加该回归时，全量193项15.578秒通过，迁移优化模式13项通过；当时运行源码与此前Docker验收一致。最终状态见下方异常收尾修复。
SQLite资源警告经分配追踪定位到既有 `tests/test_human.py:144` 的legacy数据库测试夹具，
不是图运行时的连接未关闭；诊断见 `resource_diagnostic.log`。

### LangGraph 独立在线复验：正式第二轮尚未完整通过

本次使用原课程 `api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7` 和真实 Docker，所有在线运行均使用新数据库。
运行源码冻结于 `730ef74`；`0f942ac` 仅追加实测响应回归与文档。各目录 `source_manifest.json`
记录源码摘要，运行结束核对未改变。原主目录与历史失败证据未修改。

**正式第二轮完整命令退出码1，不得报告完整通过。** 证据：
`evidence/langgraph_phase2_live_2026-11-10_01/`，保留 `run.log`、`run.exit`、三阶段轨迹及SQLite。

| 阶段 | 根任务 | 结果 |
| --- | --- | --- |
| 缺输入 | `e0e8f764-ca2e-4ebc-8904-d5bdf3bf614e` | 预期failed，缺输入经验检查通过 |
| 补齐输入 | `5a60a0a1-8b2e-4558-a4b9-b98ba676c808` | succeeded，本段检查通过 |
| 重启经验 | `49cb1628-0018-42ff-a996-d4c252b6ad78` | failed，两次响应出现重复content字段，未执行非法行动 |
| 数据、文本及最终联合判定 | — | 完整命令未执行到这些阶段 |

原版 `865dd07` 对同两条原始响应亦在普通/人工模式安全失败，工具执行零次；对照见
`evidence/langgraph_migration_2026-11-10/baseline_duplicate_replay.json`。
这证明此具体拒绝行为并非LangGraph迁移新增；也说明框架迁移没有消除模型协议输出问题。
没有加重试次数、放宽重复键校验或通过重复整轮运行挑选PASS。

**CLI澄清、退出与重启恢复在线通过。** 证据：`evidence/langgraph_cli_live_2026-11-10_01/`。
三个独立CLI进程退出码依次为2（正常waiting）、0（pending）、0（answer后完成）。根任务始终为
`941ba12c-22c8-4ffa-8112-267e877957be`，请求 `03e358a7-d732-41d0-a7aa-e894d48fb7da`。
答复提供4、9、14，analyst与reviewer真实run均输出total=27、average=9.0，最终摘要一致；
`review.json` 保存复核结论，`events.json` 和 `traces/` 保留人工答复、委派及完成事件。

**另行数据/文本诊断通过，但不替代完整验收。**
证据：`evidence/langgraph_data_text_diagnostic_2026-11-10_01/`。
数据根 `8ece7126-7181-4bc9-a3ca-e12f37c4acd9`，文本根
`63605cd3-1093-40f3-8bcd-6b393b93a0c0`；两题均succeeded，原 `validate()` 与
`validate_joint()` 均通过。数据45/15及否定48与真实输出一致；文本未将B独有的评价真实
归为共同关切，推断和兼容建议有边界；人工复核见 `manual_review.md`。

这些结果验证了迁移后的多项功能，但正式第二轮仍有协议输出失败。当前分支不合并、不推送，
旧版本保留。框架迁移不能代替后续对输出协议和验收设计的改进。

### 在线复验后的迁移异常收尾修复

本地提交 `1d6d4ba` 修复一项迁移引入的状态不一致：人工拒绝或超时已经落库、资源已清理后，
若LangGraph最终checkpoint保存失败，原先终端返回failed而数据库仍为rejected/timed_out。
现在保留已生效的决定，明确追加checkpoint_error与保存失败说明，重复恢复仍被拒绝；
未生效决定及其他普通运行错误仍按failed处理。

先补回归复现两个失败子用例，原始失败证据为
`evidence/langgraph_migration_2026-11-10/terminal_checkpoint_before.log`（退出1）。
修后全量194项通过（13.190秒），优化human26项、graph14项、reaudit2项通过；
真实Docker重新验收退出0，证据 `human_docker_final.log`、`human_docker_final/`。
最终第二轮受控联合验收亦退出0，见 `phase2_controlled_final.log`；新经验链路根任务依次为
`8b6475e3-eb85-4429-9c02-c2fc250f4a44`、`0579a0d6-475f-4865-afe8-8bdb36b06a0e`、
`00a2dc71-5daa-44f6-8ff3-268c470ea18f`。最终源码与环境摘要见 `environment_final.json`。
运行代码最终2146行，较基线增加46行；不是依靠代码数量减少证明迁移质量。

上方在线结果来自修复前冻结版本，未在这个异常收尾修复后重新调用模型；修复针对保存失败
后的拒绝/超时返回状态，正常在线路径未改。正式第二轮的重复字段失败仍未解决，不能把本地
回归通过或独立在线诊断拼接为正式完整通过。所有提交仅保存在本地重构分支。

## 2026-11-10 重复 content 纠错修复（LangGraph 分支）

基线 `0df11dc`，修改仅在独立worktree，原目录未改。本次未合并、未推送。

### 原因与修复边界

已有多余字段纠错可以切换严格JSON Schema，但重复字段在JSON解析阶段就失败，`value`仍为None，
因此无法进入已有工具格式纠错。新增重复字段异常分类，诊断时保留原始键值对，仅在顶层
`action=tool`及`operation`均唯一且合法、顶层content重复时，为下一次全新生成提供对应工具Schema。
create/update要求字符串，read/delete/run/test要求null，禁止额外字段。

不采用冲突值中的第一个或最后一个，不把删除重复键后的内容作为合法行动；诊断结果只能用于
下一次请求的格式约束。下一次响应仍经过重复键、参数、路径、角色和证据权限检查；普通和人工
任务共用此路径，两次尝试上限及总模型预算不变。行动/操作本身重复、嵌套对象重复或语法不完整
时不猜测行动类型。已有多余工具字段纠错复用同一Schema定义。

新增 `tests/test_duplicate_content_repair.py`：先复现旧路径失败，再覆盖原始实测响应、冲突值顺序、
读取要求null、歧义选择器/嵌套重复/非法尾部、错误路径与类型、预算耗尽及服务忽略Schema仍零执行。
原有持续重复content拒绝回归保持通过。

### 本地回归

目录：`evidence/content_repair_2026-11-10/`。

- 全量201项通过，`offline.exit=0`；新增7项回归通过。
- 优化模式：content7项、human26项、graph14项全部通过。
- `verify_human.py`真实Docker跨进程恢复、批准、缺卷及挂载竞态通过，退出0。
- 第二轮真实Docker受控联合验收通过，退出0。
- 修复前失败保留在`before.log`，修复后新增用例在`after.log`。

### 针对性在线纠错诊断：协议通过，生成脚本未通过

`evidence/content_repair_live_retry_2026-11-10_01/`，根任务
`b3284ae4-7fb6-4671-b5ce-e05aae6f24e9`。第一次响应受控回放既有重复content原句；纠错时实际调用
原课程HKGAI一次，模型按严格Schema返回无重复content的合法工具行动。实际创建新脚本后，真实Docker
测试检出SyntaxError，故这项诊断整体仍记failed。它证明本次协议纠错路径已接通，不能证明模型代码
必然正确，也不是完整自主任务验收。原响应、Schema、真实测试失败与复核均保留。

### 新数据库完整在线复验：仍退出1，失败项已变化

原课程 `api1.hkgai.net`、`t2_hkgai-v3_fp8_1m_e7` 和真实Docker；
`evidence/content_repair_phase2_live_2026-11-10_01/` 保存数据库、全部轨迹、日志、退出码和源码指纹。
运行期间源码未变，未更改任何摘要判定规则。

| 阶段 | 根任务 | 结果 |
| --- | --- | --- |
| 缺输入 | `13fb67c2-a178-49aa-b680-4c155a2148e1` | 预期failed，经验检查通过 |
| 补齐输入 | `a48b8f3a-3e06-4f16-9a0f-6a963d1faa10` | succeeded，本段通过 |
| 重启经验 | `330de9ee-af58-4e91-b210-5e1b58dbdeb5` | succeeded，本段通过 |
| 数据题 | `260881d0-a9a0-425f-87aa-6486ef7c165f` | succeeded，45/15正确，但最终自动摘要校验拒绝分句表达 |
| 文本题 | `1d1d2022-5960-4907-99b9-0f4c7e8cfc1b` | succeeded，人工复核通过 |

本轮未出现重复content；不能把本轮正常通过当作针对重复字段的恢复证明，后者应看上面的受控回放
与真实在线纠错诊断。正式失败原因为 `Summary: ambiguous separated verdict; human review required`：
数据摘要写“有人声称合计48人，与实际的45人不符，因此该声称错误”，含义正确但不属于当前保守识别范围。
主命令在`validate()`停止，后续`validate_joint()`未执行；对同一原始轨迹单独检查`validate_joint()`通过，
但不改变正式退出码1。人工复核与诊断说明见该目录`manual_review.md`。

仍未通过：正式完整在线摘要判定、针对性纠错诊断中新生成脚本的语法测试。未放宽判定、未修改原始
输出、未通过反复整轮重跑挑选PASS。前次失败证据继续保留。

## 2026-11-10 结构化数值交付与源码纠错：完整在线通过

本节为最新结果；上节两次失败证据保持原样。当前修改未提交、未合并、未推送。

### 修复方法与边界

- 新增严格的 `numeric-v1` 报告模型。模型只引用已获授权、已选择的成功run证据及数值字段；
  不能自行填写实际数值、判断或差额。原声称必须引用任务原文及其中的数字。程序生成最终纯文本，
  验收端另行计算期望结果。组内在线数据题要求跨角色真实run，保持原隔离探测路径。
  输出约定包含指标名称、单位和比较项，不含45、15等期望答案。另测其他数值、负数、小数及cost指标，
  确认生产逻辑不依赖这道题。普通CLI仍可自由文本交付，旧轨迹走原保守判定器，未添加中文白名单。
- Python写入前AST/编译检查，语法错误在工具执行前进入原两次尝试预算；纠错使用逐行lines数组，
  不自动猜测缩进、不从重复字段中任选一个值。Docker实际Python再编译后写入，坏更新不破坏原文件。
  只有真实test成功才有tested经验；编译通过不算测试成功，也不保证业务逻辑正确。
- 角色权限、证据选择、批准绑定、总步数和至多一次执行机制保留。

### 回归与针对性复现

`evidence/structured_delivery_2026-11-10/`：最终全量216项通过（offline.log），Python3.14.7。
优化模式source6、content7、human26、graph14、reaudit2项通过；报告优化模式最终9项另见report_optimized.log。
真实Docker文件工具验收（含坏源码创建/更新拒绝）、第三轮人工跨进程验收、第二轮受控联合验收
及新增结构化数值联合用例均退出0。

修复前真实源码回放失败见before_source.log；旧摘要误拒保留在
`evidence/content_repair_phase2_live_2026-11-10_01/`。before_report.log只是新接口尚不存在时的红测试，
不是旧摘要错误的独立复现。开发期间失败日志也保留，最终结果以offline.log为准。

针对性在线源码纠错 `evidence/source_lines_live_2026-11-10_01/`：根任务
`e69858c6-a681-4bae-a037-9b73bef03989`，首次受控回放既有坏源码，随后真实HKGAI一次重新生成lines，
真实Docker test退出0，输出total=6、average=2.0及ALL ASSERTIONS PASSED。人工已核对源码断言和实际输出。
这是针对性诊断，不替代下面完整自主验收。

### 新数据库完整在线验收

目录：`evidence/structured_delivery_phase2_live_2026-11-10_01/`。
原课程API、原模型、真实Docker；run.exit为0，source_unchanged.json确认全过程源码不变。
本次结构修改后完整在线运行一次，未通过重复整轮运行挑选PASS。

| 阶段 | 根任务 | 结果 |
| --- | --- | --- |
| 缺输入 | `44213185-65e6-44cf-abea-560feca99c60` | 预期failed，失败经验检查通过 |
| 补齐输入 | `e7e1cf0b-f503-47a6-9d7f-ff98b2963ffe` | succeeded，真实测试与经验通过 |
| 重启经验 | `daa39e54-fcc5-429a-b56b-22cbabb22fbc` | succeeded，检索旧经验并检查当前输入后真实测试通过 |
| 数据题 | `c4a1a6a7-2595-43f9-af21-1a0d4854e68c` | succeeded，结构化摘要与独立计算、隔离检查通过 |
| 文本题 | `df9b5ecd-b5a7-4878-b694-a84210dffbc5` | succeeded，自动检查及人工内容复核通过 |

数据题analyst的run证据 `9796cf86-04ee-4d78-a57e-99d018f41699` 实际输出total=45、average=15.0，
reviewer引用后交付：合计45、平均15，48比实际高3。最终文本来自程序渲染，不受中文分句影响。
文本题将思考列为共同关切，区分思考时间与独立性；评价真实仅属于B，效率仅属于A；
兼容条件标明建议/推断，没有声称双方已同意。文本任务本次协商后由analyst直接交付，未实际委派reviewer，
不能把提议的复核当成已执行；正式验收未要求每一道文本题强制委派，数据题已有真实跨角色执行。

重启阶段先读取当前input.txt得到不存在，再创建新输入并真实test，引用memory_id=1/2。
过程中仍有被纠错的无效响应和一次重复创建失败，但在既有预算内完成，不代表模型永不出错。
当前要求的检查无未通过项；本次完整在线结果不构成跨多次运行的成功率保证。

## 2026-11-10 独立验收闭环（本地开发）

先将上一节完整验收通过的版本提交为 `786f59b`，仍位于 `refactor/langgraph`。
本节实现独立编写，仅借鉴“提案与验收分开”的思路，未复制外部仓库代码。未合并、未推送。

### 行为与边界

- 新增LangGraph `verify` 节点，模型finish仅提交提案。可信策略检查通过才进入finish交付；
  拒绝后返回choose，原任务、工作区和总模型预算不变。未通过的子角色提案不流向父角色。
- 策略是严格验证的可序列化数据，由调用者或CLI的 `--verification-policy` 提供；模型不能更换。
  默认root作用域，显式all才检查每个子角色。策略随已有检查点持久化，恢复使用保存版本。
- 通用检查为数值run字段相等、成功工具证据、文本包含指定片段。数值规则不包含特定题目逻辑；
  正式数据样例的期望值由验收脚本独立计算，仅存于可信配置，不发给模型。
- 检查器只看当前角色选中的授权工具结果快照及交付文本，没有工具执行、其他角色私有文件读取、
  额外模型调用或批准权限。检查异常终止，不能伪装通过。提案和策略摘要绑定verify与finish。
- 通过只说明声明的属性满足；片段检查不是文本语义评审，真实run也不能证明任意算法正确。
  未配置策略时保留已有执行行为，明确显示“未独立验证”，轨迹记录unverified；
  task_runs中的succeeded仍为流程成功，不能直接用作答案正确率。开放式文本仍需独立人工复核。
- 自主协商、委派对象和工具顺序不变；角色隔离、回派限制、人工批准和至多一次执行边界保留。

### 修复前后与回归

证据目录 `evidence/verification_loop_2026-11-10/`。before.log为加入回归后旧实现不支持验收接口的红测试。
最终227项全量测试通过；新增11项覆盖拒绝后修正、预算耗尽、未配置策略、模型篡改、跨重启、
真实新运行证据、子任务不提前交付、证据角色/类型、非法策略、检查器故障和CLI策略入口。
优化模式verification11、human26、langgraph14项通过。
一次优化命令误写为不存在的test_graph_runtime.py，退出5，保留日志；随后使用正确的
 test_langgraph_runtime.py完成14项回归，退出0，并非源码失败。

新增 `scripts/verify_verification.py`：真实Docker受控负例先输出cost=9，验收拒绝；修改源码后test/run，
实际cost=7.25，子任务验收通过且只交付一次，根交付再次通过。根任务
`bb9639d7-99cb-405e-872d-fc9c9cd493df`，证据verification_docker/，零模型调用，不宣称自主效果。
`verify_human.py`真实Docker跨进程恢复、批准/拒绝/超时、缺卷及挂载竞态通过；
第二轮受控联合验收通过，结构化数据交付实际经过新增独立数值检查。


### 首次新在线运行：保留失败，发现验收条件接入遗漏

`evidence/verification_loop_phase2_live_2026-11-10_01/`，退出1，源码未变。
三段经验链路通过；数据题数值通过新增检查，文本任务执行结束；最终联合检查发现数据题只run而未test，
报 `No experience saved in joint task`。数据题根任务 `0f38923b-9e4b-49e5-a605-1c4c952c2c76`。
本次不是数值错误，也不能报告完整通过。

遗漏在验收配置：原联合检查要求计算角色真实test并保存tested经验，首次仅前移了数值规则。
现将该要求配置为通用tool_evidence规则，并以same_task_as=run核对真实任务父子记录，
拒绝缺测试或从另一个子任务凑测试。条件只描述交付要求，不指定分工或工具顺序。
对原失败轨迹只读重判，新策略确实拒绝，见new_policy_readonly_check.json；原轨迹不改写。

新增回归覆盖不同输入2、4、6及同任务关联。受控NumericJointClient也补充交付它本来就真实执行成功的
test凭据；原先只交付run会被新规则正确拒绝。fixture_test_before/after.log保留这项复现。
最终离线228项通过；优化模式verification12、human26、langgraph14项通过。
真实Docker闭环与human验收第二次退出0；受控联合最终结果见phase2_controlled3.log。


### 第二次完整在线复验：退出0

目录 `evidence/verification_loop_phase2_live_2026-11-10_02/`，全新数据库，
原课程api1.hkgai.net、t2_hkgai-v3_fp8_1m_e7、真实Docker及Python3.14.7。
run.exit=0，source_unchanged.json=true。未改写第一次失败轨迹，未放宽验收条件。

| 阶段 | 根任务 | 结果 |
| --- | --- | --- |
| 缺输入 | `3e3b296b-a98e-4a9f-9d0e-664e6d8fa29f` | 预期failed，经验检查通过 |
| 补齐输入 | `cc9f77bd-e056-4e41-84fb-d520169f4350` | 通过 |
| 重启经验 | `88f18767-4811-44d4-b9b5-073ca4e27bd4` | 通过 |
| 数据题 | `08003f4e-29a5-423c-9214-04e2c3384b30` | 数值、同计算子任务测试、隔离及最终联合检查通过 |
| 文本题 | `2b357b7e-932e-43a5-b5b7-e08716d033aa` | 原自动检查及人工语义复核通过 |

数据题独立节点检查checked_total、checked_average、calculation_test均通过。
reviewer实际run编号 `7ab84ee8-4e53-4973-8b8b-195bcab1de9d`，实际test编号
`03f35b72-6839-40cb-9d09-b53e3a02e87c`；二者同属计算子任务，输出45和15.0。
最终摘要程序渲染为45、15、48高估3；该轮提案首次检查即通过，因此线上不宣称观察到拒绝后修复。
拒绝后修复的机制依据是受控真实Docker负例和离线回归。

重启任务引用memory_id=1/2，先实际read发现input.txt不存在，再创建新输入并test/run得到6、2.0，
另一角色独立复算一致。文本题实际委派复核；没有把评价真实归给A，弱共同关切明确为推断，
兼容条件标为建议且不声称双方已认可。输入检查语义与文本内容人工复核通过。
文本没有自动语义oracle，因此图中的unverified保持原样；人工复核不伪造为自动passed。

本轮要求的回归与完整在线验收均已通过。边界：只验证配置声明的属性，不证明任意开放任务正确，
也不证明长期成功率提高。已保存的本地基线提交为786f59b；本次闭环实现已本地提交保存，未合并、未推送。

测试来源说明：数据题（12、18、15及声称48）与文本题（AI辅助作业的鼓励/限制观点）均为组内自行拟定的开发验收样例，不是老师的正式题集。本记录中的完整在线验收仅指完整执行组内流程。课程统一测试集的要求见PROJECT_REQUIREMENTS_EN.md的Evaluation & Metrics。


## 2026-11-10 合法lines与content:null的无歧义兼容

基线434f23d。依据新题批次C1失败根任务6ee40873-77ea-4285-8730-579c6fd3200e的原始两条响应，
新增6项回归先红后绿。原始字符串保存在tests/fixtures/lines_null_content.json；
受控回放要求源码逐行原样写入且只写入一次，不额外调用模型纠错。

实现只在严格JSON解析后，对字段集合完全匹配的create/update响应移除严格为null的content占位，
lines类型/大小合法后继续原验证器。记录response_normalized事件及原响应，不改变动作权限、
路径校验、源码编译、批准流程、重复操作限制或预算。重复键、非null内容、其他多余字段及非写入操作
仍拒绝；不使用第一个/最后一个重复值，不挑选冲突源码。

证据：evidence/null_content_2026-11-10/。before.log记录修复前失败，after.log为新增回归通过。
全量234项通过；优化模式null_content6、source_validation6、duplicate_content_repair7、human26、
langgraph14、verification12项通过。两份原响应真实Docker回放均通过实际断言test及run：
- edc60450-f6c8-4fbc-a095-5278f672fe58
- e926a649-f7c7-44cc-8ea4-3ff5064d8f4b
回放零模型调用，保留完整轨迹；人工跨进程Docker验收、第二轮受控联合验收也通过。
原fresh_tasks_2026-11-10批次原始7/8结果和失败证据不变，不将新结果合并进旧批次完成率。


另用一道此前未调试的跨午夜时间函数修复题单次在线检查：
`evidence/null_content_2026-11-10/new_code_live/`，根任务
`0e57ac89-c57b-4933-9d0f-810a4a44c1fd`，原课程API和模型、真实Docker；
25次调用、151.57秒、进程退出0，源码运行期间未变。真实函数按严格HH:MM解析、校验范围并以模1440计算，
跨午夜25分钟、白天40分钟、相等0分钟、拒绝24:00均正确，两个角色的test/run成功。

**不能将该新题记作完整交付通过**：原目标要求交付修复解释，最终选用numeric-v1只渲染指标与证据，
没有向用户交付解释；子角色内部复核说明不等于最终交付。执行及数值检查通过，完整交付未通过，
见review.json。本次未围绕该问题继续修改或重跑。线上有4次被恢复的协议错误、0次本兼容规范化事件，
因此新题不作为兼容分支的线上命中证据；兼容分支证据来自两条原响应的离线和真实Docker回放。
本次改动尚未提交、未合并、未推送。

## 2026-11-11 首次 Windows CI 修复

首次主分支 CI：运行42860080463，提交6d1df96。macOS/Linux通过，Windows234项出现22个错误。
完整日志归因：20个HKGAI测试错误来自测试清空系统环境后SSL上下文初始化失败；
1个迁移测试自己创建的SQLite连接未关闭，Windows无法清理临时文件；
1个并发轨迹测试直接调用run_task，绕过模块入口UTF-8初始化，中文输出失败。

测试环境现在只隔离HKGAI配置并保留操作系统环境；迁移测试显式关闭连接；
直接任务入口及main均初始化UTF-8，已是UTF-8的流不重复配置。
没有关闭证书验证、跳过Windows用例或放宽业务验收。
新增三个回归在修复前全部失败、修复后通过。全量237项、优化模式human26、reaudit2、
langgraph14项本地通过。证据：evidence/windows_ci_2026-11-11/。
本次未重跑课程模型；变更仅涉及测试环境、测试连接清理和CLI输出编码。
跨平台最终结果以此修复提交对应的GitHub Actions为准，不能以本地通过代替Windows通过。

后续CI运行42861526994确认原20个SSL错误和数据库清理错误消失，但轨迹测试读回UTF-8文件时
仍使用Windows默认编码，导致1个错误及新增回归的1个失败。现明确以UTF-8读取轨迹；
新增回归同时以EncodingWarning作为错误，确保在macOS也能发现遗漏的文件编码。
read_before.log在修复前复现，read_after.log通过；保留两次CI失败记录，不跳过测试。
