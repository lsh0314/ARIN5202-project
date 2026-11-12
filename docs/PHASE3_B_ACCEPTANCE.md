# 第三轮 B：搜索、资料检索与获准 GitHub 推送

## 当前团队交接（2026-11-12）

第三轮⑧功能及本机验收已完成，C 接⑨自动评估，A 配合接口联调。第三轮整体仍需⑨接入后联合验收。
实现基于 `a7f6a66b9369d08391a0839c19f98f0293b5f55b`，沿用 LangGraph、HumanOrchestrator 和 CriticalGateway，未引入第二套编排循环。
本文件与本轮功能代码同次提交；验收摘要的远端提交不是开发代码提交。

## 实现与边界

- `multiagent/webtools.py`：宿主侧 search/fetch。search 为 Wikipedia 英文公开搜索，无额外搜索密钥；不是通用全网搜索。fetch 支持公共 HTTPS HTML、纯文本及 JSON。
- 返回可核对的 URL、获取时间和响应 SHA-256；抓取最大 1 MiB，正文最大 16000 字符，标注截断。DNS 解析及每次重定向校验公共地址，连接已校验 IP，禁止内嵌凭据、回环和私网访问。
- `orchestrator.py`、`graph_runtime.py`、`human_orchestrator.py`、`__main__.py`：注册工具、协议校验、实际工具子任务记录及证据交付。角色不能通过这条接口读取其他角色的私有历史。
- `multiagent/github_tools.py`：复用 prepare/execute。prepare 展示完整文本、目标、内容哈希及期望远端提交；execute 在临时裸仓库构造提交，不检出或执行仓库代码。
- GitHub 目标由可信宿主配置，禁止推送 main/master 或基准分支；模型只提交一个相对路径的 .md/.txt 文档。SSH 使用宿主 agent，凭据与 agent 不挂载到可执行模型代码的角色容器。
- 真实推送用 `--atomic` 与显式旧 SHA 的 `--force-with-lease`。新分支必须仍不存在，已有分支必须仍处于获批 SHA；新提交继承获批父提交。拒绝、过期、重复批准或绑定内容改变不能取得有效执行许可。
- 网络失败、认证失败及远端竞态不自动重试写入。通信中断时副作用可能未知，必须核查远端，不能仅凭异常判定没有提交。

## 验收结果

环境：Apple Silicon macOS、uv 管理的宿主 Python 3.14.7、Docker Linux containers；真实模型使用课程 HKGAI。未更换模型供应商。

| 检查 | 结果与证据 |
| --- | --- |
| 全量离线回归 | 248 项通过；本轮新增 11 项外部工具测试 |
| 公网边界与来源 | 离线验证私网/混合 DNS/非法 URL/重定向限制及来源字段；在线 search/fetch 实际成功 |
| Git 批准与竞态 | 本地裸仓库测试拒绝不写、批准提交、重复拒绝、内容绑定、新建及已有分支竞态 |
| 真实 HKGAI 拒绝路径 | `evidence/mybranch_reject_2026-11-12_01`，搜索/抓取/预览通过，拒绝后远端不变 |
| 真实 HKGAI 批准路径 | `evidence/mybranch_approve_recheck_2026-11-12_02`，实际搜索、抓取、跨角色复核、批准及最终交付通过 |
| 实际远端内容 | 提交后取回文件，与获批全文完全一致 |
| 重复批准 | 同一请求再次批准被拒绝，远端 SHA 不变 |

获批分支：`mybranch/phase3-b-acceptance`；文件：`phase3-summary.md`。
真实提交：[fd96f831f24a88acb3728c14b6995085bf36ed0d](https://github.com/lsh0314/ARIN5202-project/commit/fd96f831f24a88acb3728c14b6995085bf36ed0d)。
获批父提交：`a7f6a66b9369d08391a0839c19f98f0293b5f55b`。
内容 SHA-256：`1eb223c0d0e2a7dbfc0d0c5ce71a466af231028856573633b720a259c2f8f40f`。
批准请求：`a00bf987-efe2-40af-ab4e-1c7d8a52890b`。
上述目录含 `start.md`、`approve.md`、`preview.md`、`receipt.json`、运行日志和 SQLite 数据库，仅保留本地，不提交私有上下文。
旧 `codex/phase3-b-acceptance` 验收分支已删除；当前交接引用新分支结果。

## 失败记录与质量限制

不能将最终成功回放改写为所有尝试都成功，也不能以 248 项离线测试代替模型自主性评分。

1. `evidence/mybranch_approve_2026-11-12_01`：模型纠正协议时把委派材料替换为省略号，reviewer 请求澄清；脚本预期推送批准，因此失败，没有完成该次推送验收。
2. `evidence/mybranch_approve_recheck_2026-11-12_01`：模型直接抓取网页，未调用 search；脚本因缺搜索证据判失败，随后明确拒绝该任务，远端不变。
3. 验收脚本现明确要求 search/fetch 两步和完整委派输入；意外人工请求保存到 `unexpected_pending.json` 并明确报失败，不自动回答、批准或放宽检查。最终复验通过不保证所有新题都遵循协议。
4. 早期 `phase3_b_live_reject_01` 等失败证据继续保留。已有成功拒绝、批准记录不替代失败样本分母。
5. 最终摘要来源、许可证及 Linux 内核背景可核查；包含一条明确标为推断、但未由抓取页支撑的作者归属补充。工具链通过不等于所有文本语义自动正确，C 应独立检查来源支持度、相关性和是否混入外部知识。
6. 本轮真实外部链路仅在此 macOS 环境验证；此前 A 的多平台 CI 结果不能冒充本轮代码的多平台验证。尚未完成课程正式题集或第三轮整体性能评估。

## 接手配置和复验

使用自己的 `.venv`、本地 `.env` 与获准 HKGAI 密钥，不复制他人的环境、数据库或密钥。
Docker 需启动；真实推送要求宿主 Git/SSH 认证可用。开发代码正常提交 main 与模型工具仅推送测试分支是两条不同路径。

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests
uv run --locked python scripts/verify_phase2.py
```

真实⑧验收（使用未用过的输出目录；默认仓库为本团队仓库，其他目标显式指定）：

```sh
uv run --locked python scripts/verify_phase3.py start --live --branch mybranch/phase3-b-acceptance --output evidence/c_phase3_reject_01
uv run --locked python scripts/verify_phase3.py reject --output evidence/c_phase3_reject_01
uv run --locked python scripts/verify_phase3.py start --live --branch mybranch/phase3-b-acceptance --output evidence/c_phase3_approve_01
# 独立人工复核 sources.json 与摘要，填写 source-review.json（流程见下方）后才执行：
uv run --locked python scripts/verify_phase3.py approve --output evidence/c_phase3_approve_01
uv run --locked python scripts/verify_phase3.py repeat --output evidence/c_phase3_approve_01
uv run --locked python scripts/verify_phase3.py audit --output evidence/c_phase3_approve_01
```

2026-11-12 C 补充：新的 start 保存来源可见正文与事件，并创建未完成的 `source-review.json`。
approve 现在要求独立人工逐项复核、填写原文引句并绑定稿件/来源摘要后才进入原批准机制；
工具不会自动认定语义正确。详细字段与不通过时的处理见
[C 的来源及发布核验流程](PHASE3_C_ACCEPTANCE.md#来源复核与只读发布核验的新流程)。
audit 不读取 API 配置、不恢复任务，也不触发推送；检查原批准账本、执行事件、回执与真实 Git 对象。
老证据缺少新增文件时不会自动补造或默认通过。
repeat 只接受原账本中已经完成且决定为 approve 的请求；等待中的请求不能借此执行首次批准。
start 即使在运行/预览阶段异常，也保留已获取的来源、事件及轨迹；既有输出目录仍不覆盖。
Windows 接手补充：普通 Git 的 HTTPS 认证不等于工具的隔离 SSH 认证。当前本机已明确确认并配置
GitHub 官方 ED25519 主机公钥，严格只读探测已通过主机校验，但用户公钥认证仍失败，配置暂缓。
工具不会关闭校验或回显原始凭据诊断。start/approve/audit 共同核对指定搜索成功后再抓取指定页面，
不能仅因保存了来源或含 URL 就跳过该验收步骤。
批准后的验收还会检查最后一条向 human 的 finished 正文是否含真实回执 commit URL；
受控客户端直接使用执行回执中的 URL，不拼造提交号。只读 audit 的 scope 仍只覆盖发布与来源复核，
不能代替最终交付完整性检查或整个任务的成功判断。

已有测试分支会产生继承现有头部的新提交，不必删除重建。多人并行时使用分别获准的测试分支。
请求有效期一小时；恢复必须使用原输出目录。start 失败不能继续盲目 approve，先查轨迹与待处理请求。
省略 `--live` 仅是受控模型决策，不能记为真实 HKGAI 自主验收。

普通 CLI 的 `/task` 和恢复入口需设置：

```sh
export ARIN5202_GITHUB_REPO="lsh0314/ARIN5202-project"
export ARIN5202_GITHUB_BRANCH="mybranch/phase3-b-acceptance"
export ARIN5202_RUN_DB="$PWD/evidence/my_langgraph_runs/runs.sqlite3"
uv run --locked python -m multiagent
```

首次切换用新的数据库路径，后续恢复沿用同一个路径、仓库和分支配置；不要重置待恢复任务的数据库。

## 给 C 与 A 的接入说明

- C 复用既有入口与 task_id/parent_task_id；search/fetch 是工具子任务，不能当作角色子任务混入完成率分母。critical_executed 记录真实外部执行结果，不以模型文字中的提交链接代替回执。
- C 分别记录根目标、角色子任务的成功与耗时，包含人工等待；被拒绝或终止而未达成目标不能算成功。保留模型遗漏、澄清、超时、竞态及失败尝试。
- 独立检验来源与摘要内容、实际远端文件和提交号；`succeeded` 或文本 `unverified` 不等于语义正确。测试规则由可信评估输入设定。
- A 继续维护协议纠错、完整转派与人工恢复；本轮没有修改其批准账本。后续应回归模型省略输入和跳过要求步骤的样例。
- 功能代码以 main 的本轮提交为接手入口。测试分支只保存系统生成摘要，无需合并该分支来获得功能。
