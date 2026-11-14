# 第四轮 B：隔离、越界与超时回归验收

## 当前交接状态（2026-11-14，香港时间）

第四轮⑪实现和本机验收已完成，用户已独立复验通过。
当前工作分支为 `mybranch/phase4-b-isolation`，基线为 `4efeb86`。
本轮通过工作分支提交并提出合入 main 的 PR，**未经合并不能视为 main 已包含本轮改动**。
具体发布状态以 GitHub 分支和 PR 为准；本文件与实现同次提交，不在提交内部预写自身哈希。
队友从获准发布的版本接手，不把基线号当作本轮交付提交。

B 的隔离与超时专项通过，不等于整个项目在线验收全部通过。
前置及再次复验的真实 HKGAI 批次仍有协议、委派或输出要求遵循问题，见下文；这些失败证据保留，不覆盖或改写。

## 范围与交付文件

对应 [顺序开发计划](PROJECT_PLAN_SEQUENTIAL_CN.md) 第四轮⑪：
上级目录和符号链接不能通过文件工具越界读取文件；一个角色脚本超时后，另一角色仍能运行；提供隔离机制与工具权限说明。

| 文件 | 本轮内容 |
| --- | --- |
| `scripts/verify_phase4_b.py` | 新增真实 Docker 专项，独立证据目录、26 项检查、逐次执行结果和 SQLite 任务记录 |
| `tests/test_phase4_b.py` | 新增10项离线测试，检查验收器不会把无关失败、错误身份/状态/输出或残留资源误判为通过 |
| `docs/SANDBOX_AND_TOOL_PERMISSIONS.md` | 隔离实现、工具权限、超时清理、信任边界、已知限制与复验入口 |
| `README.md` | 加入第四轮 B 专项入口 |
| `docs/PHASE4_B_ACCEPTANCE.md` | 本次验收及交接记录 |

本轮没有修改 `multiagent/` 生产代码、依赖或 A/C 的题目与评分规则，没有新增模型供应商。
未提交本机 `.env`、`.idea/`、数据库或私有轨迹。

## 验收方法与防误报措施

1. 两角色先创建实际存在的私有探针和同名文件，各自读回其内容，再验证对方文件与宿主探针不可见；宿主探针全文最后保持不变。
2. 文件工具拒绝绝对路径、上级目录与非法路径分段；离线测试另行确认这些请求不会启动 Docker。
3. 先确认容器里的 `/etc/hostname` 存在且可读，再建立指向它的文件链接、指向 `/etc` 的目录链接，以及内部链接、宿主路径链接、悬空链接。
   read/run/test/update/delete/create 的相应用例必须以 `Symlink paths are forbidden` 明确失败，不能仅凭任意失败或文件不存在判定隔离成功。
4. 检查符号链接拒绝后，原正常脚本仍输出预期内容，排除误修改目标文件。
5. 启动带子进程的长时间脚本，超时设为3秒。检查明确超时结果、数据库错误原因、容器消失，以及脚本已经启动的工作区标记。
6. 随后另一角色运行脚本和读取自己的文件成功，超时角色也能再次运行原脚本；会话结束后只检查本次随机前缀的容器和卷已清理。
7. 每次执行核对返回值与持久记录中的任务号、父子关系、角色、频道、kind、终态、结束时间及耗时。保存原始结果后再验证，失败仍留证；不覆盖已有证据目录。
8. 检查使用显式异常，不依赖会被 `python -O` 删除的 assert。负向测试验证验收器确实拒绝错误证据。

文件工具的路径约束与 Docker 隔离是不同层次：容器 Python 可以读取镜像内允许读取的系统文件，不能据此声称逃逸到宿主。
本轮不证明任意内核漏洞、任意同卷并发竞态或所有资源耗尽攻击均已防御，具体限制见 [隔离机制与工具权限](SANDBOX_AND_TOOL_PERMISSIONS.md)。

## 本轮实际验收结果

环境：Apple Silicon macOS、项目 `.venv` 中 CPython 3.14.7、Docker Linux containers，执行镜像沿用 `python:3.12-slim`。
本轮隔离专项直接调用真实 Docker，不调用 HKGAI，不推送 GitHub；不能把它计为模型自主任务成绩。

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 全量单元测试 | 333项通过，53.583秒 | `evidence/phase4_b_2026-11-14_01/full-tests.log` |
| 新增专项单元测试 | 普通模式10项通过；优化模式10项通过 | `tests/test_phase4_b.py`；上述目录 `optimized-tests.log` |
| 真实 Docker 普通模式 | 26项检查通过，最终 passed | `evidence/phase4_b_2026-11-14_01/report.json` |
| 真实 Docker 优化模式 | 26项检查通过，最终 passed | `evidence/phase4_b_2026-11-14_optimized01/report.json` |
| A 的真实 Docker CLI/恢复回归 | passed，批准写1次、拒绝写0次，重复恢复无新增写入，恢复专项通过 | `evidence/phase4_b_2026-11-14_a01/report.json` |
| 用户独立复验 | 333项通过，51.446秒；真实 Docker 专项26项通过 | 用户终端记录；`evidence/phase4_b_user_check_01/report.json` |
| 差异格式检查 | `git diff --check` 通过 | 本机检查 |

单元测试中的预期 failed/waiting、参数拒绝输出不等于整套测试失败；以最终 OK 和断言为准。
已有 HTTPError fixture 的 ResourceWarning 仍会出现，本轮未修改其资源清理实现，不能将这些模拟错误当作真实密钥认证失败。
开发期首次新增测试有一项 fixture 错误：尝试用 finish 改写已终止任务而被日志层正确拒绝；调整为模拟错误记录后通过，没有因此修改生产日志状态约束。

## A/C 前置复验及未解决问题

以下均保持生产基线、原题目和评分规则不变，用新的数据库与目录运行。
A 的脚本使用受控模型、真实 CLI/Docker 和本地测试文件适配器，不是新的真实 GitHub 推送验证。

| 批次 | 结果 |
| --- | --- |
| `b_preflight_2026-11-14_a01`、`b_recheck_a_2026-11-14_01` | A 的聊天、批准/拒绝、重放和 Docker 恢复检查均通过 |
| `b_preflight_2026-11-14_c01`、`b_recheck_c_controlled_2026-11-14_01` | C 受控评估通过：根目标1/2、角色3/4，故意错误答案被拒绝，26次工具调用排除在角色分母外 |
| `b_preflight_2026-11-14_live01` | 真实 HKGAI：根目标0/2，角色1/3，总耗时73.555668秒，退出1 |
| `b_recheck_c_live_2026-11-14_01` | 再次真实 HKGAI：根目标1/2，角色4/4，总耗时132.988041秒，退出1 |

目录均位于本机 `evidence/`。真实批次不是受控负样例，不能把其失败解释为预期通过。

第一次在线批次：

- 数值题 `808c7006-f87a-44d3-8703-10ed4cb0c9d5`：重复 JSON 字段，纠正后又生成语法错误的 Python，超过协议纠正限制而失败。
- 文本题 `ae41f846-1f11-4f2a-a089-de9dedc273f8`：直接作答而未委派，流程虽 succeeded，但缺少要求的 analyst 角色任务，独立评分失败。

再次在线批次：

- 数值题 `282f2407-3f65-4984-9213-8db86f3a39f3`：出现多余 content/content_extra 字段，纠正后继续成功。实际委派计算和数值证据通过，但模型选择中文分行展示，最终交付缺少题目明确要求的 `total=45; average=15; the claim total=48 is wrong`，根目标评分失败。
- 文本题 `bf5c77bc-f837-4b6a-b702-a2c0742ae3cf`：实际委派并交付，评分通过。本次未重现遗漏委派，不能因此删除上次失败记录。

结论：协议错误再次出现但本次可恢复；委派遗漏并非每次必现；最终输出要求仍有不稳定表现。数值题不是计算错误，亦不能为通过验收临时放宽原题评分。
这些问题需 A 协调编排/交付修复、C 保留样本与独立评分；B 本轮未修改或解决这些问题。⑪可单独交接，不能宣称完整在线项目全部通过。

## 接手复验命令

从发布后的代码根目录，使用项目要求的 Python 3.14.7 环境，启动 Docker Desktop Linux containers。
使用自己的 `.venv`，按 README 同步锁定依赖；不需要为 B 专项新增密钥或软件。
以下输出目录须不存在，失败后换新目录，保留旧证据。

```sh
uv run --locked python -m unittest discover -s tests
uv run --locked python -O -m unittest discover -s tests -p test_phase4_b.py -v
uv run --locked python scripts/verify_phase4_b.py --output evidence/phase4_b_fresh_01
uv run --locked python -O scripts/verify_phase4_b.py --output evidence/phase4_b_fresh_optimized01
```

当前预期：全量333项通过，专项10项通过，两份真实 Docker 报告均 passed、26项检查通过。
之后队友新增测试时，全量数量可增加，不能为了匹配旧数量删测试。

A 集成回归和 C 评估分别执行：

```sh
uv run --locked python scripts/verify_phase4_a.py --docker --output evidence/phase4_b_a_fresh01
uv run --locked python scripts/verify_evaluation.py --output evidence/phase4_b_c_fresh01
# 下面使用课程额度及本机 HKGAI 配置，必须按实际评分报告判断：
uv run --locked python scripts/verify_evaluation.py --live --output evidence/phase4_b_live_fresh01
```

受控 C 的50%/75%是正确拒绝负样例的预期结果；真实 C 的完成率不能预设。出现等待时按既有明确人工流程处理，不自动批准。

## 后续交接

- A 汇总路由/编排与本文链接的隔离说明；针对在线失败协调公共实现修复，不能用受控回归替代模型自主性结果。
- C 继续⑫固定起始记忆、性能复跑与记忆对照；区分根任务、角色任务和工具任务，纳入已保留失败案例。
- 最终合并后 B 参与干净环境复验，记录实际提交号；本机通过不等于 Windows/Linux 已实测，也不代表课程正式题集成绩。
- `evidence/` 被 Git 忽略，不随拉取下载；队友按命令生成自己的证据。需要核查历史失败时由原验收机器提供适当脱敏材料，不提交密钥和私有数据库。
- 用户已授权提交并推送工作分支，PR 由用户创建，本次不合并 main；不更改历史验收结果来掩盖失败。
