# 多智能体行动协议与交付修复验收（2026-11-15）

本报告区分控制性测试、真实 Docker 与真实 HKGAI。源码没有提交、推送或合并；原有未提交修改保留。密钥、数据库、原始请求与证据均留在本地忽略目录。分支为 `codex/persistent-four-role-teams`，基准 HEAD 为 `87ed6895355ba8c5b1c5ea285b3b0f90eba4d933`。

## 经原轨迹确认的根因

1. 软件原失败根任务 `7b6c917d-46a8-41fe-ad9b-665b246afa00`：第一次给 QA 的委派有结构化 artifact_ids，第二次仅在文字引用两个 UUID。QA import_artifact 被正确拒绝。基础行动说明说 delegate 仅有 action/to/goal，与团队扩展矛盾；纠正提示没有团队协议，模型缺乏明确可见的产物元信息。修复包括协议统一、授权产物元信息、委派前缺失显式授权检查、纠正 schema 保留 artifact_ids。自然语言只触发纠正，绝不授予权限。
2. 新闻原失败根任务 `7192f273-6e9e-4952-bbf0-016253536acf`：第一次响应是 tool/run/path=search/content=null 外加 note，第二次只删 note 仍用 run/search。原请求 response_format 为 json_object、不是行动 schema；纠正只报多余字段，未提供检索扩展。修复统一说明、严格 schema、实际校验与纠正；run/test 只接受合法 Python 文件路径，search/fetch 独立行动。非法行动不执行，不猜测 shell 命令。
3. 本轮软件第二题首次尝试完成实现后，最终输出同时带合法 text 和 report:null，被严格互斥规则拒绝；纠正时模型改用非法中文 metric name，预算耗尽。新增完整 NumericReport schema 可见性及明确的完成协议。只有完整验证过的唯一非空 payload 能决定下一次请求的严格 schema；必须由模型重新生成响应，原响应不被静默删字段或直接交付。真实双 payload、未知证据仍拒绝。

原始对照见 `original_failure_audit.json`；原失败行保留检查见 `original_failed_rows_preserved.json`。

## 实现文件

- `multiagent/orchestrator.py`：委派与行动校验、完整纠正上下文、严格重问 schema、有限失败原因。
- `multiagent/graph_runtime.py`：已授权产物元信息及委派事件 artifact_ids。
- `multiagent/team.py`、`multiagent/webtools.py`：与执行边界一致的模型说明。
- `tests/test_protocol_handoff.py`：9 个有意义的交付/隔离/协议/纠正回归。
- `scripts/verify_teams.py`：真实跨角色文件读取与显式授权、完成格式纠正。
- `scripts/run_team_attempt.py`：独立新尝试和明确人类答复驱动；保留关系、源码快照、数据库备份与原始请求，不删除首轮标记、不重放失败 checkpoint。
- `README.md`、`docs/PERSISTENT_TEAMS_ACCEPTANCE.md`：使用与验收说明。

## 验证

| 层级 | 最终结果 | 本目录证据 |
|---|---|---|
| 全套离线 | 373 通过，61.554 秒 | offline_finish_final.log |
| 自动重连专项 | 7 通过 | retry_finish_final.log |
| 新协议专项（优化解释器） | 9 通过 | finish_optimized.log |
| 真实 Docker 四角色连续任务 | 通过，三个进程阶段；跨角色真实读取、持久性、暂停预算及不重放 | docker_finish/report.json |
| 真实 Docker 原两角色入口 | 通过；批准、拒绝、重复恢复、丢卷保护 | legacy_docker_final/report.json |

本轮没有改动自动重连逻辑；瞬时故障重连与协议纠正保持分离。投资两题仅做只读保留检查，均仍成功，deck 哈希匹配交付产物，见 investment_preserved.json；未额外重跑投资模型。

## 真实 HKGAI

所有运行使用项目 Python 3.14.7、本机 HKGAI 配置及原有 Docker 私有角色卷。新任务与旧失败关联，而非伪装成暂停恢复。

| 任务 | 根任务 | 结果 | 耗时秒（含等待） | 请求数 | 委派数 |
|---|---|---|---:|---:|---:|
| 软件 Task 1 | 7fabffb7-3afc-4ebd-9a4a-56d88fa55a43 | 成功交付 | 527.005 | 38 | 2 |
| 新闻 Task 2 | 7c8a7c82-0f81-48a2-8b47-f9415de203f7 | 成功交付 | 1316.090 | 80 | 2 |
| 软件 Task 2 首次 | c4eff2bb-55ab-4b40-a3be-f12bef394ba9 | 最终完成协议失败；未交付 | 1205.018 | 44 | 2 |

软件 Task 2 首次活跃时间 848.890 秒，包含一次真实人类澄清等待。用户随后明确授权“你直接代答就可以”，答复原文和授权记录位于 software_task2_answer/manifest.json 与 delegated_answer_authority.json。选定软取消、保留原数据、历史取消不可追溯、最近30天含端点、实际占用半小时段、沿用房名、不追加CSV/打印。此前软件 Task1 的默认答复没有被扩大成所有部署/权限选择的授权。

### 软件连续性与产物

Task1 交付 `software_task1/export/app.py`、`index.html`、`README.md` 和哈希清单。开发者13项与QA11项真实测试通过；浏览器另验创建、409冲突、取消与重新预订，见 browser_check.json、browser_verified.jpg。原开发卷留下3条测试预订，并非真实人类会议；Task2必须保留这3条记录。

Task1各角色只读卷快照位于 software_task1/workspace_snapshot/。Task2首次实现后仍保留原3条全部字段，见 software_task2_answer/workspace_snapshot/receipt.json。首次Task2开发52项及QA67项通过，但最终协议失败，因此不能把私有实现当作已交付产物。

### 新闻连续性与质量限制

Task2延续原成功Task1团队与公开上下文，见 continuity_check.json。文章为 `news_task2/export/ai_detector_factcheck.md`，哈希与根交付一致。正文来自实际抓取的论文与来源，未在宿主代写。运行检索效率偏低，有403/404；2023研究不能直接证明2026所有产品表现，未复现实验。根任务总结混入Task1无关日期，导出文章没有该内容。详见 news_task2/quality_check.json；流程交付成功不等于研究质量全面合格。

## 证据定位与边界

各尝试目录有 manifest.json、requests/（原始模型请求与响应）、events.json、result.json、report.json、before.sqlite3 和 source/。团队数据库继续位于原 scenario1/team/runs.sqlite3 与 scenario2/team/runs.sqlite3，轨迹在相应 team/traces/<root>.md。原任务标记、原失败证据和原角色卷未清理。

协议校验、显式授权、私聊/团队隔离、预算和审批未放宽。主机只运行可信驱动、证据分析及只读导出；模型交付代码运行于 Docker。验证副本不会代替原数据库，也不会回写团队交付物。

## 最后一次软件Task2尝试

根任务 `73105585-a236-4731-b8e2-47ec696cd609`，目录 software_task2_retry/。同一团队、原始Task2文本，明确关联失败尝试并要求Task1已成功。**成功交付**，耗时1332.924秒（活跃1332.855秒），61次实际模型请求、2次委派、39次工具执行。没有新的人工等待。导出文件为 export/app.py、index.html、dashboard.html、README.md 及 artifact-manifest.json。


最终尝试开发13项原预订回归及59项统计测试通过；QA对新版本独立97项通过。QA先读到旧同名文件，严格导入拒绝覆盖，之后通过授权重新导入新版本。旧版本失败及测试自身漏计额外取消的失败均保留，未把失败计为通过。

独立浏览器验收使用正式根交付的4个运行文件，在无网络临时Docker容器运行，并复制原3条预订数据库。自动迁移保留原字段、补充active状态；2026-11-16至17日真实统计为3次/180分钟，房间1为2次/120分钟，房间2为1次/60分钟，热力分布一致。仅在验证副本取消id2后为2次/120分钟/1次取消/33.3%，仍有3条数据库记录。见 software_task2_retry/browser_check.json 与 dashboard_verified.jpg。原开发数据库仍保留原格式和3条记录；下一次正常启动新app时自动迁移，未由宿主改写原库。

本次真实触发一次HKGAI连接失败，等待1秒重新发送同一请求成功。两次messages/options完全相同；事件顺序是 request→connection_error→retry→request→model→tool，无工具重放。61份原始请求、61个request事件、steps=61一致，见 software_task2_retry/live_reconnect_check.json。最终尝试未再触发完成格式纠正；该修复由离线及真实Docker受控回归覆盖。

剩余限制：根任务选择交付4个必要运行文件，README还提到三个开发测试/种子脚本，但这些脚本没有被根任务选入公开交付，故未擅自导出私有脚本；可从原始轨迹核验实际测试，导出包内对应自测命令不能直接使用。软件为本地/内网原型，未做生产部署、认证权限评估或本轮并发压测。新闻研究适用范围与摘要污染问题如上。未为这些内容/打包问题继续无限重跑。
