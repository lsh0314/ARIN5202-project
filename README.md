# ARIN5202 Multi-Agent Collaboration System

**Group** `KeyError: 'GroupName'`

**Members** LIN, Shenghua · JIANG, Haoxuan· LI, Junxi

A command-line system for coordinating HKGAI agents. Agents negotiate roles, delegate work, ask users for clarification or approval, and share selected files across isolated Docker workspaces. LangGraph and SQLite preserve task state and role-private experience across runs.

## Submission documents

- [Presentation slides](ARIN5202-pre.pptx)
- [System Architecture](SYSTEM_ARCHITECTURE.md)
- [Test Results and Performance Report](performance_report/ARIN5202_Performance_Report.pdf), including the GitHub contributors screenshot and team member mapping in Appendix A
- [Git commit history](https://github.com/lsh0314/ARIN5202-project/commits/main/)

| GitHub username | Team member |
| --- | --- |
| `lsh0314` | LIN, Shenghua |
| `justlikethis1` | JIANG, Haoxuan |
| `pastosis` | LI, Junxi |

![GitHub contribution history for the three team members](performance_report/commit-history.png)

[GitHub repository](https://github.com/lsh0314/ARIN5202-project)

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and start Docker with Linux containers. The host uses Python 3.14.7, which uv installs from the project pin. The agent workspaces use `python:3.12-slim`.

```sh
uv sync --locked
docker pull python:3.12-slim
```

For a live run, copy `.env.example` to `.env`, set `HKGAI_API_KEY` to your course key, and use the settings from the [latest course API announcement](https://canvas.ust.hk/courses/73253/discussion_topics/663942):

```dotenv
HKGAI_BASE_URL=https://test-new-api.hkchat.app/v1
HKGAI_MODEL=t2_deepseek-v4-1-flash-1017_fp8_1m
HKGAI_CHAT_PATH=/v1/chat/completions
```

The example also lists the optional settings for approved GitHub publication.

## Run a team

From the repository root, use the supplied software scenario to run two tasks with the same team and its saved workspace and memory. Choose a fresh directory for the team and each output on subsequent runs.

```sh
uv run --locked python -m multiagent.team --directory Mid_Test_results/demo/team init --roles "Mid_Test/scenario_1_software_engineering 2/01_role_initialization.md" --max-steps 128 --max-seconds 3600 --search bing
uv run --locked python -m multiagent.team --directory Mid_Test_results/demo/team task --file "Mid_Test/scenario_1_software_engineering 2/02_task_1.md" --export-result Mid_Test_results/demo/Task-1
uv run --locked python -m multiagent.team --directory Mid_Test_results/demo/team task --file "Mid_Test/scenario_1_software_engineering 2/03_task_2.md" --export-result Mid_Test_results/demo/Task-2
```

If a task pauses, follow the printed resume command. Use `pending` with the same team directory to review a request before responding. Start Task 2 after Task 1 finishes. Each successful export contains `answer.md` and any selected artifacts. Use `close` with the same team directory when finished.

## Offline tests

```sh
uv run --locked python -B -m unittest discover -s tests -q
```

The offline suite uses controlled model responses and does not require a course key.
