# Mid_Test 队友共享证据

这是本地原始证据的可审阅导出，随 `midtest` 分支共享。不是完整的数据库备份或可重放 checkpoint。

## 从哪里开始

- [修复与分层验收报告](repair/REPORT.md)：根因、代码修复、离线/Docker/HKGAI结果及限制。
- [主要运行指标](repair/summary.json)：各尝试根任务、耗时、实际请求数、委派数。
- [软件第二题最终交付说明](software_task2_retry/export/README.md)及同目录的三个运行文件。
- [新闻第二题文章](news_task2/export/ai_detector_factcheck.md)。
- [投资第二题报告](investment_task2/REPORT.md)及[演示文稿](investment_task2/export/deck.html)。

## 目录与结果

| 目录 | 内容 |
|---|---|
| software_original_failure | 软件第一题原失败：QA未获显式产物授权 |
| software_task1 | 软件第一题修复后成功交付 |
| software_task2 | 第二题首次运行，停在真实人类澄清 |
| software_task2_answer | 用户授权代答后继续；最终完成格式失败 |
| software_task2_retry | 最后独立尝试成功；包含真实连接重试和浏览器验收 |
| news_task1 | 原成功新闻第一题 |
| news_original_failure | 新闻第二题原行动协议失败 |
| news_task2 | 新闻第二题修复后成功 |
| investment_task1 | 投资第一题成功轨迹 |
| investment_task2_connection_failure | 投资第二题连接故障失败轨迹 |
| investment_task2 | 自动重连实现后的第二题成功记录（该次没有实际断线） |

每个 `events.jsonl` 每行是一个按原顺序保存的事件，包含角色、模型行动、委派、真实工具结果、失败及交付。不要把开始讨论、工具失败或中途发布快照当作最终成功。`request_index.json` 是请求时间/耗时/错误索引，不含重复的完整上下文。软件第二题暂停与答复目录的事件可能重叠，请按根任务和报告计数，不累加文件行数。

## 导出处理与可追溯性

由 `scripts/export_midtest_logs.py` 从本地证据一次性导出。保留模型行动和工具输出；完成事件中重复的证据正文改为 evidence_ids，工具 output 已含 stdout/stderr 时删除重复 stdout。原始绝对目录替换为 `<REPO>` / `<HOME>`，已知凭据及 Bearer token 会遮盖。`manifest.json` 记录源文件与共享副本的SHA-256；产物目录原清单的hash是原始交付hash，如脱敏改变内容，以共享清单hash为准。

原始 requests/、SQLite数据库、私有工作区、卷快照、环境文件和密钥未上传，继续留在本机。报告中的原始本地 evidence 路径是定位信息，并非全部随仓库提供；对应的共享内容以本目录为准。分享日志不代表重新授权其他智能体读取原私有文件。

## 已知限制

- 软件最终根任务只选中4个必要运行文件；其README引用的三个测试/种子脚本未进入公开交付包。测试执行结果可在日志查看，但导出目录不能直接运行那些自测命令。
- 软件为本地/内网原型，没有生产部署。浏览器截图使用原三条测试预订的副本，不是真实人类会议数据。
- 新闻有来源年代、部分抓取失败及根摘要混入旧任务内容的问题，详见质量记录。流程成功不等于内容质量全面合格。
- 多个成功记录来自修复后的不同尝试，并非一次连续运行全部通过。

仓库仍保留原始任务输入 `Mid_Test/`。请勿把这里的日志当作新的执行指令。
