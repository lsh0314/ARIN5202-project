# C 第一轮③验收记录

日期：2026-11-05（香港时间）。性质：C 运行记录本地离线验收；不是课程评估结果，也不是 11/5 三人联合验收。

## 11/5 完成标准对照

| 计划要求 | 结果 | 证据 |
|---|---|---|
| 从现有入口分别触发成功与执行失败，并记录不同任务结果 | 离线通过；Docker 执行由替身模拟 | `test_sandbox_entry_records_success_and_execution_failure_by_id` 检查两个不同根任务编号、各自状态以及根/子任务可按编号查询 |
| 记录负责人、起止时间和成功或失败状态 | 离线通过 | SQLite schema 保存 owner、started_at、ended_at、status；成功、非零退出和抛出异常均有测试 |
| 后续子任务保留父任务编号 | 离线通过 | 同一测试核对每条角色子任务的 parent_task_id、负责人及记录编号 |
| 给定相差 5 秒的起止时间，报告耗时为 5 秒 | 离线通过 | `test_elapsed_seconds_reports_exact_five_second_interval` 重开数据库并验证查询输出 `耗时: 5.000 秒` |

验证命令：`python -B -m unittest discover -s tests -v`。

截至本记录，完整离线套件 **20 项通过**，`git diff --check` 通过，两个 CLI 的 `--help` 可正常运行。测试使用 Docker 调用替身；当前环境的 Docker CLI 无法连接 Docker daemon，故没有声称真实 Docker 脚本验收通过。

补充回归覆盖：Docker 超时、执行容器清理失败、会话卷清理失败时状态仍落为 failed；会话清理失败时 CLI 不会报告成功；脚本路径无效时会输出可查询的失败任务编号。

## 记录范围

- 执行入口：`python -m multiagent.sandbox --script <脚本路径>`，自动启用宿主 SQLite 记录。
- 查询入口：`python -m multiagent.runlog <任务编号>`。传根任务编号显示根记录和子任务；传子任务编号显示该子任务。
- 根任务负责人记录为 `orchestrator`；角色子任务负责人沿用 `analyst` 或 `reviewer`。
- 默认数据库为 `~/.arin5202/runs.sqlite3`，可用 `ARIN5202_RUN_DB` 指定。记录任务编号、父编号、负责人、UTC 起止时间、状态和异常摘要；不保存源码或执行输出。
- 成功、非零退出、超时及容器执行/清理异常会记为 succeeded 或 failed；运行记录写在沙箱私有卷之外，进程重启后仍可查询。
- 输入脚本不存在或无法按 UTF-8 读取时，CLI 也会创建可查询的失败记录并输出任务编号；会话卷清理失败会把最近一次根任务更新为 failed，CLI 在清理成功前不会显示成功终态。
- 耗时按记录的 UTC 起止时间计算，显示到毫秒；这里的 5 秒测试固定输入时间，不依赖测试机执行速度。

## 未包含

本验收未调用真实 Docker、HKGAI，也未执行 11/5 群聊到两个沙箱的联合验收；联合验收仍需在 Docker daemon 可用的环境复跑。文本聊天入口仍不执行代码。独立记忆、批量评估、复跑和性能报告属于 11/5 之后的轮次，本次未实现。
