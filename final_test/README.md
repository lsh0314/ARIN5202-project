# Task Package 1: Equipment Lending System

## How to Use

Send this package by itself to a new team. Assign each agent its role text block from `01_role_initialization.md`, then post only the text block from `02_task.md` to the group as the requester’s message. Do not send the package title, task number, another task, or another team’s dialogue or outputs.

## Collaboration Format

Four agents work with the instructor as the human requester. The team chooses its division of work, workflow, methods, and validation approach in consultation with the requester. The instructor answers questions based on the actual conversation rather than a script. The task is sized for about 10 minutes of running.

## Files

- `01_role_initialization.md`: Four role prompts.
- `02_task.md`: Task prompt.

## Local DeepSeek Web Experiment

From the repository root, run `uv run --locked python -B scripts/run_final_test.py --output test_evidence_final_deepseek_02`. This experiment appends the requester's browser-based web application requirement to the original task prompt; it is not an unchanged task-package run. It requires Docker and a local `DEEPSEEK_API_KEY` and incurs API charges.

After a successful run, the selected QA-verified application files are exported to `test_evidence_final_deepseek_02/application`. Read the exported README for startup instructions. The experiment records its results, trace, request metrics and artifact hashes in the output directory. If export fails, it reports an error and preserves the Docker workspace rather than claiming delivery.

To retry a failed export without calling the API, use `uv run --locked python -B scripts/run_final_test.py --output test_evidence_final_deepseek_02 --recover-export`. Recovery retains the saved Docker volumes.
