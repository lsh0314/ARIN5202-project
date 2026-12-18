# System Architecture

ARIN5202 Final Project · Evolutionary Multi-Agent Collaboration System

## 1. System overview

The platform turns a human request into a coordinated task for a configurable team of language-model agents. A team can negotiate responsibilities, delegate work, request clarification, execute Python and file operations in role-specific workspaces, and deliver selected outputs. The host orchestrator controls task state, permissions, and tool execution. Agents propose actions through structured JSON.

| Component | Responsibility |
| --- | --- |
| CLI and team lifecycle | Loads Markdown or JSON role definitions, accepts private and group messages, starts and resumes tasks, and exports selected deliverables. [Team CLI](../multiagent/team.py) · [Chat](../multiagent/chat.py) |
| LangGraph runtime | Schedules negotiation, task acceptance, tool execution, delegation, verification, and human interruptions. The root task ID is the graph thread ID. [Graph runtime](../multiagent/graph_runtime.py) · [Orchestrator](../multiagent/orchestrator.py) |
| Model and tools | The host sends role-specific prompts to HKGAI, validates responses, and dispatches permitted actions to Docker, public web retrieval, or an approved host adapter. [Model client](../multiagent/hkgai.py) · [Sandbox](../multiagent/sandbox.py) · [Web tools](../multiagent/webtools.py) |
| Persistent storage | SQLite holds task records, graph checkpoints, human requests, team state, and role experiences. Docker volumes hold each role's working files. [Run log](../multiagent/runlog.py) · [Role memory](../multiagent/memory.py) · [Human requests](../multiagent/human.py) |

Role definitions supply a stable ID, a display name, and instructions. Private chat and group chat use different histories. A private message goes to the selected role, while group replies are shared with the team and attributed to their authors. Group chat uses the public team record. Autonomous tasks enter the graph through the team CLI or the evaluation harness. The same routing logic serves the software, investment, news, and in-class cases.

## 2. Multi-agent routing and delivery

```mermaid
flowchart TD
    intake["User task"] --> negotiate["Propose roles and agree on a lead"]
    negotiate --> choose["Active role accepts and chooses an action"]
    choose -->|Tool| tool["Validate and execute tool"]
    tool --> choose
    choose -->|Delegate| child["Push a child role task"]
    child --> choose
    choose -->|Clarify or request approval| human["Checkpoint and await human input"]
    human -->|Resume| choose
    choose -->|Finish| verify["Check selected evidence and output"]
    verify -->|Revise or return to parent| choose
    verify -->|Root delivery| deliver["Export answer and selected files"]
```

1. **Intake and negotiation.** Where supported, the model client extracts explicitly stated delegation, literal-output, and numeric-presentation requirements from the original task. The host validates that the supporting quotes occur in the request. Each role proposes a lead and a division of work, then casts a vote with access to the proposals. A unanimous vote selects the lead. With disagreement, one role reconciles the plans and the other roles confirm the revised assignment. An unresolved disagreement stops the task.
2. **Serial execution and delegation.** The graph gives the lead a role task and runs the active role at the top of a stack. A delegation creates a child task with a new ID and a parent reference. The child receives its own goal, the original user task, any explicitly selected artifacts, and its own role memory. Its response returns to the parent before the parent continues. Role checks block self-delegation and cycles through ancestor roles. Depth, model requests, and active time bound execution.
3. **Action validation and retry.** The orchestrator checks the JSON shape, role identity, tool arguments, and evidence IDs before dispatch. Invalid responses receive correction feedback within the remaining request budget. A transient model transport error can trigger up to two retries of that model request. Each attempt counts toward the budget. Completed tool actions and accepted approvals retain their recorded state.
4. **Evidence and delivery.** Tools create host-issued result IDs. A role's `finish` action selects IDs from its authorized evidence, and the runtime checks the proposed delivery against the applicable requirements. Rejected checks return the role to the action loop. A child's selected delivery goes to its parent. A root delivery becomes part of the public team record and can be exported as `answer.md` plus selected artifacts and their hash manifest.

Artifact transfer is explicit. `publish` captures a text file as an identified snapshot with its owner, path, and SHA-256 digest. A parent can pass authorized artifact IDs to a child. The recipient uses `import_artifact` to materialize an authorized snapshot inside its own workspace. The terminal export includes files selected by the root delivery, so an artifact that reaches QA still needs to reach and be selected by the root role. [Artifact handling](../multiagent/team.py) · [Delivery checks](../multiagent/verification.py)

## 3. Human interaction and recovery

An agent can pause for clarification or request approval for a configured external action. The graph first persists its checkpoint, then publishes the pending request. The host saves the root and role task IDs, role identity, request kind, payload, expiry, and checkpoint binding in the authorization ledger.

The requester answers, approves, or rejects through the CLI. On resume, the host checks the team and role configuration, graph checkpoint, and pending request. A clarification becomes input for the waiting role. An approved external action is checked again against the preview, then its authorization is consumed before execution. A changed preview requires renewed approval. Rejection and expiry produce terminal outcomes.

The same root ID, role stack, remaining request budget, and saved workspace identities carry over after a valid pause. Timing distinguishes wall-clock duration, which includes human waiting, from active execution time. Recovery is scoped to a recorded interruption. For a process interruption outside that path, the team can explicitly abandon the active task using `recover`. [Checkpoint and resume](../multiagent/graph_runtime.py) · [Approval ledger](../multiagent/human.py)

## 4. Memory and evolution

| State | Scope | Use |
| --- | --- | --- |
| Private chat history | One role's private channel within a team | Provides continuity for that role's private conversation. |
| Public team record | One team | Carries group messages, task negotiations, and root-selected outputs into later tasks. |
| Role experience | Role and SQLite database | Provides lessons from recorded execution when the same role begins a relevant assignment. |
| Workspace and checkpoint | Role volume and task graph thread | Preserve files and in-progress state for team continuity and resumption. |

The role memory stores lessons from completed failed workspace operations, recorded task rejections, and successful `test` operations. Before saving an experience, the host checks the source task's owner, recorded status, and completion record. Each lesson keeps its source task ID. Successful ordinary `run` operations can still produce task evidence, while the persistent `tested` lesson is reserved for the `test` operation.

When a role begins an assignment, the system retrieves up to three experiences owned by that role. It tokenizes English words and adjacent Chinese character pairs, uses Jaccard similarity with a minimum score of 0.15, and gives newer records priority at equal scores. A match generally needs two shared terms, with exact token matches also eligible. Retrieved experiences are injected into that role's context and labeled as historical data. Current claims remain grounded in current inputs and tool results. The mechanism changes a role's working context while the model weights and role configuration stay fixed. [Memory implementation](../multiagent/memory.py)

An archived software Task 2 retry shows this loop in use. The developer retrieved memory IDs 10 and 11 and QA retrieved IDs 12 and 13, each including a previously recorded failure and a passing test from the same role. The retry then saved new experiences from its own tool results. These records establish that memory was saved and reused in context. A separate controlled comparison would be needed to estimate its effect on completion or latency. [Recorded memory events](../Mid_Test_results/_archive/midtest_shared/software_task2_retry/events.jsonl)

## 5. Sandbox and trust boundaries

Each team has its own database and a separate Docker volume per role. The host runs Python 3.14.7 and the default tool image is `python:3.12-slim`. The host mounts only the active role's designated volume subdirectory at `/workspace`. It starts a fresh execution container for each workspace tool call and preserves the volume across calls and team tasks. On resume, the host validates the saved volume identities and checks that the required volumes exist. The team's `close` command cleans up those volumes after the active task is resolved.

| Boundary | Implementation |
| --- | --- |
| Container process | Workspace actions run under a non-root UID with networking disabled, a read-only root filesystem, dropped capabilities, and no-new-privileges. The writable role volume and bounded temporary storage are the working areas. |
| Resources and cleanup | Each action defaults to a 15-second tool timeout. The container is limited to 64 processes, 128 MiB of memory, one CPU and a 1 MiB file size limit, with a 16 MiB temporary filesystem. The host removes the tool's container and records its outcome. Role volume cleanup is tied to the team lifecycle. |
| File and code operations | The host accepts supported relative text paths and checks generated Python before a write. The container worker checks path components for symlinks, creates files exclusively, and replaces updated files via a temporary file. `run` and `test` execute existing Python scripts under the role's container identity. |
| Model and public web access | HKGAI credentials stay with the host client. The host web adapter handles search and fetch separately from Docker. It validates public HTTPS destinations and redirects, and bounds the response size. |
| External repository writes | The optional GitHub adapter writes one Markdown or text document to a configured test branch through the host. It requires an action-specific approval and checks the remote branch precondition at the write boundary. |

The host, database, Docker daemon, and configured adapters are trusted components. Role prompts, generated code, tool results, and retrieved web content cross that boundary as data. The execution container receives its private workspace and explicitly selected environment variables. Cross-role sharing passes through the host's artifact checks. [Docker boundary](../multiagent/sandbox.py) · [File worker](../multiagent/filetools.py) · [Permissions](SANDBOX_AND_TOOL_PERMISSIONS.md)

## 6. Observability and evaluation

The run log links root, role, and tool records by parent IDs and records their start time, end time, and status. The event trace records model requests and retries, delegation, human pauses, memory retrieval and storage, verification, and selected deliveries. The Mid Test runner also stores source fingerprints and per-request timing locally. The evaluation harness can check configured output properties, record root and role completion separately, and report execution time while counting tool activity separately from task completion. [Evaluation harness](../multiagent/evaluation.py) · [Mid Test runner](../scripts/run_mid_test.py)

A `succeeded` status records completion of the workflow under its configured checks. Deliverable assessment also inspects the exported files, traceable evidence, and task-specific quality criteria. For a runnable web application, that includes checking that the final export contains the application files and that tests cover the same version. Serial delegation also means independent subtasks currently share the same execution path in sequence, which can increase wall-clock time.

Selected Mid Test deliverables and timing summaries are in [Mid_Test_results](../Mid_Test_results/). Historical traces and the memory example are indexed in the [archive](../Mid_Test_results/_archive/README.md). Test outcomes and benchmark analysis belong in the separate performance report.
