"""Shared LangGraph execution engine.

The graph owns scheduling/checkpoints; frames hold only role-private task data.
HumanStore is a one-shot authorization ledger, not an alternative scheduler.
Only an explicit, published human interrupt can be resumed by the public API.
"""
import copy
import hashlib
import json
from pathlib import PurePosixPath
import sqlite3
import zlib
from contextlib import contextmanager, closing
from typing import TypedDict
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .chat import TaskResult, Turn
from .graph_prompts import ACCEPT, HUMAN_ACTIONS, PLAIN_ACCEPT
from .human import ApprovalPreviewChanged, HumanStateError, canonical, digest
from .results import NumericReport, validate_report, render_report
from .sandbox import ExecutionSession
from .source_validation import tool_content
from .verification import check_delivery, public_requirements


class GraphState(TypedDict):
    snapshot: dict


class _CheckpointSerializer(JsonPlusSerializer):
    def dumps_typed(self, obj):
        kind, payload = super().dumps_typed(obj)
        if len(payload) >= 4096:
            compressed = zlib.compress(payload, level=1)
            if len(compressed) < len(payload):
                return 'zlib:' + kind, compressed
        return kind, payload

    def loads_typed(self, data):
        kind, payload = data
        if kind.startswith('zlib:'):
            data = kind[5:], zlib.decompress(payload)
        return super().loads_typed(data)


class GraphRuntimeMixin:
    human_enabled = False
    graph_version = 1

    @contextmanager
    def _graph(self):
        # Separate tables in the same per-user database; no cloud service/provider.
        with closing(sqlite3.connect(str(self.log.path), check_same_thread=False)) as connection:
            saver = SqliteSaver(connection, serde=_CheckpointSerializer())
            builder = StateGraph(GraphState)
            nodes = ('negotiate', 'open_workspace', 'accept', 'choose', 'tool',
                     'delegate', 'request_artifacts', 'verify', 'finish', 'fail', 'reject', 'prepare_wait',
                     'wait', 'human_response')
            for name in nodes:
                builder.add_node(name, self._node(getattr(self, '_graph_' + name)))
            builder.add_edge(START, 'negotiate')
            builder.add_edge('negotiate', 'open_workspace')
            builder.add_edge('open_workspace', 'accept')
            builder.add_conditional_edges('accept', lambda s: s['snapshot']['route'],
                                          ['choose', 'prepare_wait', 'reject'])
            builder.add_conditional_edges('choose', lambda s: s['snapshot']['action']['action'],
                                          {n: n for n in ('tool', 'delegate', 'request_artifacts', 'fail')} | {'finish': 'verify'} |
                                          {'clarify': 'prepare_wait', 'critical': 'prepare_wait'})
            builder.add_conditional_edges('verify', lambda s: s['snapshot']['verification_route'],
                                          ['finish', 'choose'])
            builder.add_edge('tool', 'choose')
            builder.add_edge('delegate', 'accept')
            builder.add_edge('request_artifacts', 'choose')
            builder.add_conditional_edges('finish', lambda s: 'choose' if s['snapshot']['frames'] else END,
                                          ['choose', END])
            builder.add_edge('reject', 'choose')
            builder.add_edge('fail', END)
            builder.add_edge('prepare_wait', 'wait')
            builder.add_edge('wait', 'human_response')
            builder.add_conditional_edges('human_response', lambda s: s['snapshot']['route'],
                                          ['accept', 'choose', 'prepare_wait', END])
            yield builder.compile(checkpointer=saver)

    def _node(self, function):
        def execute(state):
            # Every model/tool node sees only the selected role's projection,
            # never the graph-wide snapshot containing other roles' private data.
            self.state = copy.deepcopy(state['snapshot'])
            self.events = self.state['events']
            self.steps = self.state['steps']
            self.max_steps, self.max_depth = self.state['max_steps'], self.state['max_depth']
            function()
            self.state['events'], self.state['steps'] = self.events, self.steps
            return {'snapshot': self.state}
        return execute

    def _config(self, root: str) -> RunnableConfig:
        # Graph steps include non-model nodes; the existing model-call budget is
        # authoritative. This bound accommodates all nodes without resetting it.
        return {'configurable': {'thread_id': root},
                'recursion_limit': self.max_steps * 12 + 40,
                'callbacks': []}

    def _invoke(self, graph, value, config):
        result = graph.invoke(value, config, durability='sync')
        self.state = result['snapshot']
        self.events, self.steps = self.state['events'], self.state['steps']
        if result.get('__interrupt__'):
            # Publish only AFTER durable graph persistence succeeds. No graph
            # writes/readbacks follow the successful authorization-ledger commit.
            saved = graph.get_state(self._config(self.state['root_id']))
            checkpoint = copy.deepcopy(self.state)
            checkpoint['graph_config'] = saved.config
            frame = checkpoint['frames'][-1]
            waiting = checkpoint['waiting']
            request = self.store.pause(checkpoint, frame, waiting['kind'],
                                       waiting['payload'], waiting['request_id'])
            return self._waiting_turn(frame, request)
        result = self.state['result']
        if result['status'] == 'succeeded':
            self.log.finish(result['root'], 'succeeded')
        return Turn(result['root'], tuple(self.roles), 'task', result['status'], (
            TaskResult(result['task'], result['parent'], result['role'], ('human',),
                       'task', result['status'], result['text']),))

    def run(self, goal, team_context=None):
        self.text(goal)
        if team_context is not None:
            self.text(team_context)
            if len(team_context) > 20000:
                raise ValueError('Team context exceeds 20000 characters')
        self.events, self.steps, self.execution = [], 0, None
        self._execution_context, self._workspace_closed = None, False
        root = str(uuid4())
        self.state = {'version': self.graph_version, 'root_id': root, 'goal': goal,
                      'team_context': team_context,
                      'frames': [], 'events': self.events, 'steps': 0,
                      'max_steps': self.max_steps, 'max_depth': self.max_depth,
                      'human_enabled': self.human_enabled}
        self.state['result_contract'] = self.result_contract
        self.state['verification_policy'] = self.verification_policy
        self.state['software_delivery'] = self.software_delivery
        self.log.start(root, None, 'orchestrator', kind='root')
        self.event('started', root, 'orchestrator', goal=goal)
        try:
            extractor = getattr(self.client, 'extract_task_requirements', None)
            self.state['task_requirements'] = None
            if callable(extractor):
                from .task_requirements import normalize
                from .orchestrator import ProtocolError
                if self.steps >= self.max_steps:
                    raise ProtocolError('No budget for task requirement extraction')
                self.steps += 1
                self.state['steps'] = self.steps
                self.state['task_requirements'] = normalize(extractor(goal), goal)
                self.event('task_requirements', root, 'orchestrator', requirements=self.state['task_requirements'])
            with self._graph() as graph:
                return self._invoke(graph, {'snapshot': self.state}, self._config(root))
        except BaseException as exc:
            return self._failed(exc)

    def resume(self, request_id, decision, answer=None):
        if not self.human_enabled:
            raise HumanStateError('Human recovery is not enabled')
        # Validate checkpoint compatibility BEFORE claiming; legacy requests remain
        # available to the original version, with no volumes or approvals touched.
        old = self.store.get(request_id)
        checkpoint = json.loads(old['checkpoint'])
        if checkpoint.get('version') != self.graph_version or 'graph_config' not in checkpoint:
            raise HumanStateError('Legacy checkpoint: resume with the original pre-LangGraph version')
        with self._graph() as graph:
            config = checkpoint['graph_config']
            saved = graph.get_state(config)
            expected = {k: v for k, v in checkpoint.items() if k != 'graph_config'}
            if (digest(saved.values.get('snapshot')) != digest(expected)
                    or saved.next != ('wait',)
                    or config['configurable']['thread_id'] != old['root_id']):
                raise HumanStateError('Graph checkpoint changed; nothing executed')
            # The ledger checks hashes and claims one time before graph execution.
            row, checkpoint, decision = self.store.claim(request_id, decision, answer)
            self.state = expected
            self.execution = None
            self._execution_context, self._workspace_closed = None, False
            self.events, self.steps = expected['events'], expected['steps']
            self.max_steps, self.max_depth = expected['max_steps'], expected['max_depth']
            config = dict(config, recursion_limit=self.max_steps * 12 + 40, callbacks=[])
            try:
                return self._invoke(graph, Command(resume={'request_id': request_id,
                    'decision': decision, 'answer': answer, 'row': row}), config)
            except BaseException as exc:
                self.store.complete(request_id, 'failed')
                return self._failed(exc)

    def _graph_negotiate(self):
        lead, proposals = self.negotiate(
            self.state['goal'], self.state['root_id'], self.state.get('team_context'))
        self.state['lead'], self.state['proposals'] = lead, proposals

    def _graph_open_workspace(self):
        options = {'run_log': self.log, 'root_task_id': self.state['root_id']}
        if self.execution_factory is ExecutionSession:
            options['roles'] = self.role_definitions
        self._execution_context = self.execution_factory(**options)
        self.execution = self._execution_context.__enter__()
        self.state['frames'].append(self._frame(self.state['lead'], self.state['goal'],
            self.state['root_id'], 'human', [], self.state['proposals']))

    def _frame(self, role, goal, parent, recipient, ancestors, proposals=None):
        task_id = str(uuid4())
        self.log.start(task_id, parent, role, kind='role')
        try:
            memories = [item.context() for item in self.memory.retrieve(role, goal)]
        except Exception as exc:
            self.log.finish(task_id, 'failed', str(exc))
            raise
        self.event('memory_retrieved', task_id, role, memories=memories)
        context = {'goal': goal, 'task_id': task_id, 'deliver_to': recipient,
                    # Preserve the current user's input independently of model-authored subgoals.
                    'shared_task_input': {'source': 'user_task',
                        'root_task_id': self.state['root_id'], 'text': self.state['goal']},
                    'proposals': proposals or {}, 'history': [], 'human_answers': [],
                    'private_experiences': memories,
                    'workspace_scope': {
                        'owner': role,
                        'role_task_id': task_id,
                        'shared_with_other_roles': False,
                        'retained_between_team_tasks': bool(getattr(
                            self.execution_factory, 'preserve_workspace', False)),
                    },
                    'delegation_targets': [r for r in self.roles if r != role and r not in ancestors]}
        if self.state.get('team_context') is not None:
            context['team_context'] = self.state['team_context']
        return {'task_id': task_id, 'parent_id': parent, 'role': role, 'goal': goal,
                'recipient': recipient, 'ancestors': ancestors,
                'context': context,
                'evidence': {}, 'revision': 0, 'observed': {}, 'pending': None,
                'unresolved_rejections': []}

    def _graph_accept(self):
        from .orchestrator import ACCEPTANCE_SCHEMA
        frame = self.state['frames'][-1]
        value = self.ask(frame['role'], frame['task_id'], ACCEPT if self.human_enabled else PLAIN_ACCEPT,
                         frame['context'], self.validate_acceptance, ACCEPTANCE_SCHEMA)
        if not value['accept']:
            self.state['action'] = {'action': 'clarify', 'question': value['reason']}
            self.state['wait_return'] = 'accept'
            self.state['route'] = 'prepare_wait' if self.human_enabled else 'reject'
            return
        self.event('accepted', frame['task_id'], frame['role'],
                   parent_task_id=frame['parent_id'], recipient=frame['recipient'])
        self.state['route'] = 'choose'

    def _graph_choose(self):
        from .orchestrator import ACTION_PROTOCOL
        frame = self.state['frames'][-1]
        if self.state.get('software_delivery'):
            frame['context']['software_delivery_requirements'] = (
                '最终交付须选择 QA 对当前 dev 实际源码快照交付的成功 test/run 证据。'
                '交接须包含本任务 dev 成功写入的全部 .py/.html/.css/.js 文件及运行依赖，'
                'dev 委派 QA 前必须在顶层 artifacts 显式列齐当前源码及测试，'
                '遗漏会在创建子任务或读取文件之前进入原有有界纠错，不会自动复制或补齐。'
                '包括新增测试文件；文档不作为源码变更。QA 后源码写入或删除须重新交接复验，'
                '即使改回原文也须复验。程序还会读取当前实际源码逐字节核对，'
                '自测不替代 QA。QA 交付后由 release 整理来源明确的发布说明；'
                'release 不继承测试证据，可用 evidence_ids:[]。源码或 QA 快照变更后须重新发布。'
                '已交接清单中的文档也会核对字节，更新后须重新 QA；不要把待修订发布文稿混入运行依赖。'
                'release 子任务若被当前 QA 门槛阻塞，程序会退回直接委派者，'
                '由其安排源角色修复并重新 QA，再重新委派 release；不会自动派工或增加预算。'
                '普通 fail 仍终止整个任务，不是退回请求。'
                '负责人仍可动态选择；release 本身负责最终交付时无需再委派给自己。'
                '这些检查只证明流程与源码身份，不证明所有业务语义正确。')
        frame['context']['available_evidence_ids'] = list(frame['evidence'])
        frame['context']['available_evidence'] = [
            dict(result_id=result_id, **{
                key: evidence[key] for key in ('owner', 'operation', 'path')})
            for result_id, evidence in frame['evidence'].items()]
        frame['context']['evidence_selection_protocol'] = (
            'available_evidence 是当前角色已获授权、可选择的成功工具结果索引，'
            '仅含编号、角色、操作和路径，不代表已经满足最终 QA 或发布门槛。'
            'finish 必须显式包含 evidence_ids，只选择 available_evidence_ids 中支持结论的编号。'
            'history 保留失败、超时和旧尝试供诊断，不是可引用列表；'
            '重测通过只引用成功那次，失败经过可在 text 中说明，不引用失败编号。'
            '没有可引用证据的文字整理使用 evidence_ids:[]，不得声称自己执行测试。')
        if frame.get('artifact_requests'):
            frame['context']['pending_artifact_requests'] = copy.deepcopy(frame['artifact_requests'])
        else:
            frame['context'].pop('pending_artifact_requests', None)
        contract = self.state.get('result_contract')
        if contract is not None:
            frame['context']['numeric_evidence_format'] = 'A JSON object, or unique name=number lines, from a real run. Not prose.'
            if frame['recipient'] == 'human':
                frame['context']['result_contract'] = contract
                frame['context']['report_schema'] = NumericReport.model_json_schema()
        if frame['recipient'] == 'human':
            frame['context']['user_task_requirements'] = self.state.get('task_requirements')
        policy = self._verification_policy(frame)
        if policy is not None:
            frame['context']['completion_checks'] = public_requirements(policy)
            frame['context']['completion_protocol'] = ('finish submits a proposal for independent checks. '
                'A rejection returns feedback; repair with tools or revise the proposal within the same budget. '
                'same_task_as requires selected evidence from the same role subtask. '
                'Request the required evidence in delegated deliveries. '
                'Checks do not authorize tools or expose expected answers.')
        if self.human_enabled:
            frame['context']['critical_tools'] = list(self.gateway.adapters)
        self.state['action'] = self.ask(frame['role'], frame['task_id'],
            ACTION_PROTOCOL + (HUMAN_ACTIONS if self.human_enabled else ''), frame['context'],
            validator=lambda value: self._validate(value, frame))
        self.state['wait_return'] = 'choose'

    def _validate(self, value, frame):
        from .orchestrator import ProtocolError, SOURCE_FILE_SUFFIXES
        kind = value.get('action')
        if kind == 'clarify' and self.human_enabled:
            self.fields(value, ('action', 'question'))
            self.text(value['question'])
            return
        if kind == 'critical' and self.human_enabled:
            self.fields(value, ('action', 'operation', 'target', 'content'))
            if value['operation'] not in self.gateway.adapters:
                raise ProtocolError('Critical tool is not connected; cannot execute or promise it')
            self.text(value['target'])
            if value['content'] is not None:
                self.file_content(value['content'])
            return
        self.validate_action(value, frame['role'], len(frame['ancestors']), tuple(frame['ancestors']), frame['evidence'])
        if (self.state.get('software_delivery') and kind == 'delegate'
                and frame['role'] == 'dev' and value['to'] == 'qa'):
            artifacts = set(value.get('artifacts', []))
            if not any(PurePosixPath(path).suffix in SOURCE_FILE_SUFFIXES for path in artifacts):
                raise ProtocolError('软件验收委派 QA 必须在顶层 artifacts 中显式列出 dev 实际源码及测试；'
                                    '目标文字声称已交接、文档或空清单不能替代源码。'
                                    '尚未创建 QA 子任务或读取文件，请在原预算内重新提交完整 delegate JSON。')
            required = {path for path, (_, operation) in self._software_source_changes().items()
                        if operation != 'delete'}
            missing = required - artifacts
            if missing:
                raise ProtocolError('artifacts 遗漏本任务 dev 成功写入且尚未删除的源码或测试：'
                                    + json.dumps(sorted(missing), ensure_ascii=False)
                                    + '。尚未创建 QA 子任务或读取文件；请显式补齐清单，程序不会自动添加文件。')
        if kind == 'tool' and value['operation'] in ('create', 'read', 'update', 'delete', 'run', 'test'):
            if PurePosixPath(value['path']).parts[0] == 'artifacts':
                manifest = frame['context'].get('authorized_artifacts')
                if not manifest or not value['path'].startswith(manifest['workspace_path'] + '/'):
                    raise ProtocolError('旧快照或其他子任务的 artifacts/ 文件不属于本次授权产物；'
                                        '请用 request_artifacts 向直接委派者请求本次源文件，不读取旧路径。')
        imported_paths = {item['local_path'] for item in
                          frame['context'].get('authorized_artifacts', {}).get('files', [])}
        if (kind == 'tool' and value['operation'] in ('update', 'delete')
                and value['path'] in imported_paths):
            raise ProtocolError('授权产物副本是验证基线，不能修改或删除；请另写测试脚本，或请求源角色修正后重新交接。')
        if kind == 'delegate' and imported_paths.intersection(value.get('artifacts', [])):
            raise ProtocolError('授权产物只交付给当前接收角色，不能再转交给第三方角色。')
        if kind == 'finish':
            contract = self.state.get('result_contract') if frame['recipient'] == 'human' else None
            if contract is not None and 'report' not in value:
                raise ProtocolError('result_contract requires finish.report instead of free-form text; use report_schema in context')
            if 'report' in value:
                validate_report(value['report'], frame['evidence'], value['evidence_ids'], self._report_input(frame), contract, frame['role'])
        if kind == 'finish' and frame['unresolved_rejections']:
            raise ProtocolError('仍有未恢复的拒单或发布阻塞。修订后重新委派取得对应成功交付，或用 fail 结束。')
        if kind == 'finish' and frame['recipient'] == 'human':
            runs = {key for key, e in frame['evidence'].items() if e['owner'] != frame['role'] and e['operation'] == 'run'}
            if runs and not runs.intersection(value['evidence_ids']):
                raise ProtocolError('最终 evidence_ids 必须引用子角色交付的真实 run 结果。')
        if kind == 'tool' and value['operation'] in ('create', 'read'):
            key = canonical([value['operation'], value['path'], tool_content(value), frame['revision']])
            if key in frame['observed']:
                raise ProtocolError('文件状态未改变，不重复执行；请使用已有结果或修改后继续。')

    def _graph_tool(self):
        frame, action = self.state['frames'][-1], self.state['action']
        executing = action['operation'] in ('run', 'test')
        if executing:
            self._check_artifacts(frame)
        self._tool(frame, action)
        if executing:
            self._check_artifacts(frame)
            manifest = frame['context'].get('authorized_artifacts')
            result_id = frame['context']['history'][-1]['result_id']
            if manifest and result_id in frame['evidence']:
                frame['evidence'][result_id]['artifact_manifest'] = copy.deepcopy(manifest)
                self.event('artifact_execution_bound', frame['task_id'], frame['role'],
                           result_id=result_id, bundle_sha256=manifest['bundle_sha256'])

    def _graph_delegate(self):
        frame, action = self.state['frames'][-1], self.state['action']
        snapshots = []
        total_bytes = 0
        for path in action.get('artifacts', []):
            result = self._artifact_read(frame, path)
            content = result.stdout
            if len(content) > 24000:
                raise ValueError('Authorized artifact exceeds 24000 characters: ' + path)
            total_bytes += len(content.encode('utf-8'))
            if total_bytes > 256 * 1024:
                raise ValueError('Authorized artifact bundle exceeds 256 KiB')
            snapshots.append({'path': path, 'content': content,
                              'source_result_id': result.task_id,
                              'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest()})
        child = self._frame(action['to'], action['goal'], frame['task_id'], frame['role'],
                            frame['ancestors'] + [frame['role']])
        self.state['frames'].append(child)
        if snapshots:
            self._import_artifacts(frame, child, snapshots)
        self.event('delegated', frame['task_id'], frame['role'], child_task_id=child['task_id'],
                   recipient=child['role'], goal=child['goal'],
                   shared_input_digest=digest(child['context']['shared_task_input']))

    def _artifact_read(self, frame, path, *, allow_failed=False):
        from .orchestrator import ProtocolError
        result = self._workspace_result(frame['role'], frame['task_id'],
                                       {'operation': 'read', 'path': path, 'content': None})
        self.event('artifact_read', frame['task_id'], frame['role'], path=path,
                   result_id=result.task_id, status=result.status)
        if result.role_id != frame['role'] or result.parent_task_id != frame['task_id']:
            raise ProtocolError('Artifact read identity mismatch')
        if allow_failed and result.status != 'succeeded':
            return result
        if result.status != 'succeeded' or not isinstance(result.stdout, str):
            raise ProtocolError('Artifact read failed for %s: %s' % (path, result.content))
        return result

    def _import_artifacts(self, parent, child, snapshots):
        from .orchestrator import ProtocolError
        workspace_path = 'artifacts/' + child['task_id']
        manifest = {'source_owner': parent['role'], 'source_task_id': parent['task_id'],
                    'source_root_task_id': self.state['root_id'],
                    'recipient': child['role'], 'recipient_task_id': child['task_id'],
                    'workspace_path': workspace_path, 'files': []}
        self.event('artifacts_authorized', parent['task_id'], parent['role'],
                   child_task_id=child['task_id'], recipient=child['role'],
                   files=[{key: item[key] for key in ('path', 'sha256', 'source_result_id')}
                          for item in snapshots])
        for item in snapshots:
            path = workspace_path + '/' + item['path']
            result = self._workspace_result(child['role'], child['task_id'],
                {'operation': 'create', 'path': path, 'content': item['content']})
            if (result.role_id != child['role'] or result.parent_task_id != child['task_id']
                    or result.status != 'succeeded'):
                raise ProtocolError('Artifact import failed for %s: %s' % (path, result.content))
            copied = self._artifact_read(child, path)
            if copied.stdout != item['content']:
                raise ProtocolError('Artifact import content mismatch: ' + path)
            entry = {key: item[key] for key in ('path', 'sha256', 'source_result_id')}
            entry.update(local_path=path, import_result_id=result.task_id)
            manifest['files'].append(entry)
            self.event('artifact_imported', child['task_id'], child['role'],
                       source_owner=parent['role'], **entry)
        manifest['bundle_sha256'] = digest(manifest)
        child['artifact_snapshots'] = snapshots
        child['context']['authorized_artifacts'] = manifest

    def _check_artifacts(self, frame):
        from .orchestrator import ProtocolError
        manifest = frame['context'].get('authorized_artifacts')
        if manifest is None:
            return
        binding = {key: value for key, value in manifest.items() if key != 'bundle_sha256'}
        if (digest(binding) != manifest['bundle_sha256']
                or manifest['recipient'] != frame['role']
                or manifest['recipient_task_id'] != frame['task_id']):
            raise ProtocolError('Authorized artifact manifest identity or digest mismatch')
        for item in manifest['files']:
            result = self._artifact_read(frame, item['local_path'])
            if hashlib.sha256(result.stdout.encode('utf-8')).hexdigest() != item['sha256']:
                raise ProtocolError('Authorized artifact changed; refusing baseline verification: ' +
                                    item['local_path'])
        self.event('artifacts_checked', frame['task_id'], frame['role'],
                   bundle_sha256=manifest['bundle_sha256'])

    def _graph_reject(self):
        from .orchestrator import TaskRejected
        frame = self.state['frames'][-1]
        reason = self.state['action']['question']
        self.log.finish(frame['task_id'], 'failed', reason)
        self.remember(frame['role'], frame['goal'], frame['task_id'], rejection=reason)
        if len(self.state['frames']) == 1:
            raise TaskRejected('角色拒绝接单：' + reason)
        self.state['frames'].pop()
        parent = self.state['frames'][-1]
        parent['unresolved_rejections'].append(frame['task_id'])
        parent['context']['history'].append({'rejected_task': frame['task_id'], 'recipient': frame['role'],
            'goal': frame['goal'], 'status': 'rejected',
            'notice': '子角色未接单。检查已发送目标与授权输入，在剩余预算内修订后重新委派；不提供私有诊断。'})
        self.event('delegation_rejected', parent['task_id'], parent['role'],
                   child_task_id=frame['task_id'], recipient=frame['role'])

    def _graph_request_artifacts(self):
        frame = self.state['frames'][-1]
        paths = list(self.state['action']['paths'])
        task_id, recipient = frame['task_id'], frame['role']
        self.event('artifacts_requested', task_id, recipient, paths=paths,
                   recipient=frame['recipient'])
        self.state['action'] = {'question': 'Current authorized source files are required: ' + ', '.join(paths)}
        self._graph_reject()
        parent = self.state['frames'][-1]
        parent.setdefault('artifact_requests', []).append(
            {'task_id': task_id, 'recipient': recipient, 'paths': paths})
        notice = parent['context']['history'][-1]
        notice['requested_artifacts'] = paths
        notice['notice'] = ('子角色尚未验收本次实现。请完成实现与集成，显式重新委派给该角色并交接所请求的全部源文件；'
                            '不会自动传文件，也不提供子角色私有诊断。')

    def _graph_fail(self):
        from .orchestrator import ProtocolError
        frame, reason = self.state['frames'][-1], self.state['action']['reason']
        self.log.finish(frame['task_id'], 'failed', reason)
        self.remember(frame['role'], frame['goal'], frame['task_id'], rejection=reason)
        raise ProtocolError('角色报告无法完成：' + reason)

    def _verification_policy(self, frame):
        policy = self.state.get('verification_policy')
        return policy if policy is not None and (policy['scope'] == 'all' or frame['recipient'] == 'human') else None

    @staticmethod
    def _report_input(frame):
        # Legacy checkpoints without shared inputs retain their original scope.
        shared = frame['context'].get('shared_task_input', {}).get('text', '')
        return frame['goal'] if shared == frame['goal'] or not shared else frame['goal'] + '\n' + shared

    def _proposal(self, frame, action):
        selected = {key: frame['evidence'][key] for key in action['evidence_ids']}
        # Presentation is bound to the original request; never insert computed answers.
        requirements = self.state.get('task_requirements') if frame['recipient'] == 'human' else None
        if 'report' in action and requirements and requirements['numeric_presentation']:
            action = copy.deepcopy(action)
            display = requirements['numeric_presentation']
            action['report']['presentation'] = dict(language=display['language'], layout=display['layout'], show_units=action['report'].get('presentation', {}).get('show_units', True))
        answer = (render_report(validate_report(action['report'], frame['evidence'], action['evidence_ids'],
                  self._report_input(frame), self.state.get('result_contract') if frame['recipient'] == 'human' else None, frame['role']))
                  if 'report' in action else action['text'])
        return {'role': frame['role'], 'text': answer, 'evidence': selected,
                'source_tasks': {key: self.log.get(key).parent_task_id for key in selected}}

    def _software_source_changes(self):
        from .orchestrator import SOURCE_FILE_SUFFIXES
        changes = {}
        for index, event in enumerate(self.events):
            if (event['kind'] == 'tool' and event['role'] == 'dev'
                    and event['status'] == 'succeeded'
                    and event['operation'] in ('create', 'update', 'delete')
                    and PurePosixPath(event['path']).suffix in SOURCE_FILE_SUFFIXES
                    and PurePosixPath(event['path']).parts[0] != 'artifacts'):
                changes[event['path']] = (index, event['operation'])
        return changes

    def _software_delivery_checks(self, frame, action):
        if not self.state.get('software_delivery') or (
                frame['recipient'] != 'human' and frame['role'] != 'release'):
            return [], None
        changes = self._software_source_changes()
        last_change = max((index for index, _ in changes.values()), default=-1)
        candidates = []
        for index, event in enumerate(self.events):
            if event['kind'] == 'finished' and event['role'] == 'qa':
                for result_id, evidence in event['evidence'].items():
                    manifest = evidence.get('artifact_manifest')
                    if (evidence['owner'] == 'qa' and evidence['operation'] in ('test', 'run')
                            and manifest and manifest['source_owner'] == 'dev'
                            and manifest['source_root_task_id'] == self.state['root_id']
                            and manifest['recipient'] == 'qa'
                            and manifest['recipient_task_id'] == event['task_id']):
                        candidates.append((index, result_id, manifest))
        required = {path for path, (_, operation) in changes.items() if operation != 'delete'}
        selected = set(action['evidence_ids'])
        # A release writer needs no inherited tool authority. The final owner
        # must actually select the matching QA evidence in its own delivery.
        eligible = [(index, result_id, manifest) for index, result_id, manifest in candidates
                    if index > last_change
                    and required <= {item['path'] for item in manifest['files']}
                    and (frame['recipient'] != 'human' or result_id in selected)]
        fresh = None
        file_issues = []
        for index, result_id, manifest in reversed(eligible):
            source_frame = {'role': 'dev', 'task_id': manifest['source_task_id']}
            issues = []
            for item in manifest['files']:
                actual = self._artifact_read(source_frame, item['path'], allow_failed=True)
                if actual.status != 'succeeded' or not isinstance(actual.stdout, str):
                    issues.append({'path': item['path'], 'issue': 'read_failed'})
                elif hashlib.sha256(actual.stdout.encode('utf-8')).hexdigest() != item['sha256']:
                    issues.append({'path': item['path'], 'issue': 'content_changed'})
            if not issues:
                fresh = (index, result_id, manifest)
                break
            if not file_issues:
                file_issues = issues
        if not eligible:
            applicable = [item for item in candidates
                          if frame['recipient'] != 'human' or item[1] in selected]
            if applicable:
                index, _, manifest = applicable[-1]
                changed = {path for path, (written_at, _) in changes.items() if written_at > index}
                missing = required - {item['path'] for item in manifest['files']}
                file_issues = [{'path': path, 'issue': 'written_after_qa'} for path in sorted(changed)]
                file_issues += [{'path': path, 'issue': 'not_in_snapshot'} for path in sorted(missing - changed)]
        recipient = self.state['frames'][-2] if (
            frame['role'] == 'release' and frame['recipient'] != 'human') else frame
        if recipient['role'] != 'dev':
            visible_manifests = [e.get('artifact_manifest') for e in recipient['evidence'].values()]
            visible_manifests.append(recipient['context'].get('authorized_artifacts'))
            visible_paths = {item['path'] for manifest in visible_manifests
                             if manifest and manifest['source_owner'] == 'dev'
                             and manifest['source_root_task_id'] == self.state['root_id']
                             for item in manifest['files']}
            file_issues = [item for item in file_issues if item['path'] in visible_paths]
        qa_check = {
            'id': 'current_source_qa', 'kind': 'software_delivery', 'passed': fresh is not None,
            'source_owner': 'dev', 'file_issues': [] if fresh else file_issues,
            'reason': ('current_source_matches_selected_qa_snapshot' if fresh else
                       '必须重新将完整当前源码及测试显式交接给 QA，取得成功 test/run 交付；'
                       '最终 evidence_ids 须选择该 QA 证据。清单中的文档也须保持一致；'
                       '请由源角色 dev 修正并重新交接复验，release 不应读取 dev 私有工作区或回派祖先。'
                       '源码变更后旧 QA 不适用，自测不替代 QA。')}
        if fresh is None:
            return [qa_check], None
        qa_index, _, manifest = fresh
        bundle = manifest['bundle_sha256']
        published = frame['role'] == 'release' or any(
            event['kind'] == 'finished' and event['role'] == 'release'
            and index > qa_index and event.get('software_qa_bundle_sha256') == bundle
            for index, event in enumerate(self.events))
        return [qa_check, {
            'id': 'release_after_current_qa', 'kind': 'software_delivery', 'passed': published,
            'reason': ('release_completed_after_current_qa' if published else
                       '当前 QA 已完成，但尚无针对该快照的 release 发布交付。'
                       '请委派 release 基于 QA 报告整理说明，再选择原 QA 证据完成最终交付；'
                       '文字中的证据编号不授予 release 工具权限。')}], bundle

    def _graph_verify(self):
        frame, action = self.state['frames'][-1], self.state['action']
        self._check_artifacts(frame)
        proposal = self._proposal(frame, action)
        policy = self._verification_policy(frame)
        outcome = check_delivery(policy, proposal)
        if frame['recipient'] == 'human':
            from .task_requirements import checks
            extra = checks(self.state.get('task_requirements'), proposal, frame, self.log, self.events)
            outcome['checks'].extend(extra)
        software_checks, software_bundle = self._software_delivery_checks(frame, action)
        outcome['checks'].extend(software_checks)
        if outcome['checks']:
            outcome['status'] = 'passed' if all(c['passed'] for c in outcome['checks']) else 'rejected'
        self.event('verification', frame['task_id'], frame['role'], **outcome,
                   proposal_digest=digest(proposal), policy_digest=digest(policy))
        if outcome['status'] == 'rejected':
            self.state.pop('verified_proposal', None)
            if (software_checks and not software_checks[0]['passed']
                    and frame['role'] == 'release' and frame['recipient'] != 'human'):
                task_id = frame['task_id']
                self.state['action'] = {'question': '发布被当前 QA 快照门槛阻塞；退回直接委派者，未完成发布。'}
                self._graph_reject()
                parent = self.state['frames'][-1]
                parent.setdefault('blocked_release_tasks', []).append(task_id)
                notice = parent['context']['history'][-1]
                notice.pop('rejected_task')
                notice.update(blocked_release_task=task_id, status='blocked',
                              software_delivery_checks=copy.deepcopy(software_checks),
                              notice='发布子任务已接单但未通过当前 QA 门槛，现已退回。'
                                     '请安排源角色修正并重新交接 QA，取得当前快照的实际成功执行证据后，'
                                     '重新委派 release。仅完成 QA 不会解除发布阻塞；'
                                     '未交付任何发布或测试证据，权限与剩余预算不变。')
                self.event('software_release_blocked', parent['task_id'], parent['role'],
                           child_task_id=task_id, checks=software_checks)
            else:
                frame['context']['history'].append({'verification_feedback': outcome,
                    'instruction': 'Proposal not accepted. Inspect real evidence and repair the failed properties; '
                                   'select only the applicable results. Permission and remaining budget are unchanged.'})
            self.state['verification_route'] = 'choose'
        else:
            self.state['verified_proposal'] = {'digest': digest(proposal), 'policy_digest': digest(policy),
                                               'status': outcome['status'],
                                               'software_qa_bundle_sha256': software_bundle,
                                               'requirements_digest': digest(self.state.get('task_requirements'))}
            self.state['verification_route'] = 'finish'

    def _graph_finish(self):
        from .orchestrator import ProtocolError
        frame, action = self.state['frames'][-1], self.state['action']
        proposal = self._proposal(frame, action)
        verified = self.state.pop('verified_proposal')
        if (verified['digest'] != digest(proposal) or
                verified['policy_digest'] != digest(self._verification_policy(frame)) or
                verified.get('requirements_digest', digest(None)) != digest(self.state.get('task_requirements'))):
            raise ProtocolError('Completion proposal or trusted policy changed after verification')
        selected, answer = proposal['evidence'], proposal['text']
        metadata = {'report': action['report']} if 'report' in action else {}
        if verified.get('software_qa_bundle_sha256') is not None:
            metadata['software_qa_bundle_sha256'] = verified['software_qa_bundle_sha256']
        requirements = self.state.get('task_requirements') if frame['recipient'] == 'human' else None
        if 'report' in action and requirements and requirements['numeric_presentation']:
            metadata['effective_presentation'] = requirements['numeric_presentation']
        self.log.finish(frame['task_id'], 'succeeded')
        self.event('finished', frame['task_id'], frame['role'], recipient=frame['recipient'],
                   text=answer, evidence=selected, verification_status=verified['status'], **metadata)
        self.state['frames'].pop()
        if not self.state['frames']:
            self._close_workspace()
            text = answer
            text += ('\n\n独立验收：已通过配置的检查；不代表未检查的语义均正确。' if verified['status'] == 'passed'
                     else '\n\n独立验收：未独立验证（未配置任务验收条件）；任务状态仅表示执行流程结束。')
            if selected:
                text += '\n\n实际工具输出（原样）：\n' + json.dumps(selected, ensure_ascii=False, indent=2)
            self.state['result'] = dict(root=self.state['root_id'], task=frame['task_id'],
                parent=frame['parent_id'], role=frame['role'], status='succeeded', text=text)
            return
        parent = self.state['frames'][-1]
        if frame['parent_id'] != parent['task_id'] or frame['recipient'] != parent['role']:
            raise ProtocolError('Restored parent/child delivery mismatch')
        parent['evidence'].update(selected)
        parent['context']['history'].append({'delegated_task': frame['task_id'], 'sender': frame['role'],
                                            'text': answer, 'evidence': selected})
        self.event('delivered', frame['task_id'], frame['role'], recipient=parent['role'],
                   text=answer, evidence=selected)
        if parent['unresolved_rejections']:
            requests = parent.get('artifact_requests', [])
            granted = {item['path'] for item in
                       frame['context'].get('authorized_artifacts', {}).get('files', [])}
            remaining = [item for item in requests
                         if item['recipient'] != frame['role'] or not set(item['paths']) <= granted]
            pending_ids = {item['task_id'] for item in remaining}
            blocked_release = parent.get('blocked_release_tasks', [])
            recovered = [task for task in parent['unresolved_rejections']
                         if task not in pending_ids and (task not in blocked_release or frame['role'] == 'release')]
            parent['artifact_requests'] = remaining
            parent['unresolved_rejections'] = [task for task in parent['unresolved_rejections']
                                              if task not in recovered]
            if blocked_release:
                parent['blocked_release_tasks'] = [task for task in blocked_release if task not in recovered]
            if recovered:
                self.event('delegation_recovered', parent['task_id'], parent['role'],
                           rejected_task_ids=recovered, replacement_task_id=frame['task_id'])

    def _graph_prepare_wait(self):
        frame, action = self.state['frames'][-1], self.state['action']
        if action['action'] == 'clarify':
            kind, payload = 'clarify', {'question': action['question']}
            frame['pending'] = payload
        else:
            kind = 'approve'
            payload = self.state.pop('renewed_payload', None)
            if payload is None:
                payload = self.gateway.prepare(frame['role'], action, self.execution)
            frame['pending'] = {'payload': payload}
        request_id = str(uuid4())
        self.event('human_waiting', frame['task_id'], frame['role'],
                   request_id=request_id, kind_requested=kind)
        self.state['workspace'] = self.execution.checkpoint()
        self.state['waiting'] = dict(kind=kind, payload=payload, request_id=request_id)

    def _graph_wait(self):
        # This node is re-entered on resume. NO model/tool/database side effects
        # precede interrupt, so LangGraph replay cannot duplicate any operation.
        self.state['response'] = interrupt(self.state['waiting'])

    def _graph_human_response(self):
        response = self.state.pop('response')
        request_id, decision, answer, row = (response[k] for k in ('request_id', 'decision', 'answer', 'row'))
        frame = self.state['frames'][-1]
        if (frame['task_id'] != row['task_id'] or frame['role'] != row['role']
                or request_id != self.state['waiting']['request_id']):
            raise HumanStateError('Request does not match paused role')
        self.event('human_response', frame['task_id'], frame['role'], request_id=request_id, decision=decision)
        if decision in ('reject', 'timeout'):
            status = 'rejected' if decision == 'reject' else 'timed_out'
            cleanup_error = self._discard_checkpoint()
            text = '人类拒绝请求。' if decision == 'reject' else '等待人工答复已超时。'
            if cleanup_error:
                text += '\n工作区清理未完成：' + cleanup_error
            turn = self._terminate(status, text)
            self.store.complete(request_id, status)
            self.state['result'] = dict(root=turn.task_id, task=turn.task_id, parent=None,
                role='orchestrator', status=status, text=turn.results[0].content)
            self.state['route'] = END
            return
        try:
            self.execution = self.execution_factory.restore(self.state['workspace'], self.log, self.state['root_id'])
        except Exception:
            self._discard_checkpoint()
            raise
        pending = frame['pending']
        if row['kind'] == 'clarify':
            frame['context']['human_answers'].append({'question': pending['question'], 'answer': answer})
            frame['context']['history'].append({'human_clarification': answer, 'request_id': request_id})
        else:
            payload = json.loads(row['payload'])
            if canonical(pending['payload']) != canonical(payload):
                raise HumanStateError('Pending operation changed; no execution')
            refreshed = self.gateway.prepare(frame['role'], payload['action'], self.execution)
            if canonical(refreshed) != canonical(payload):
                self._renew_approval(request_id, frame, refreshed)
                return
            tool_id = str(uuid4())
            self.log.start(tool_id, frame['task_id'], frame['role'], kind='tool')
            try:
                value = self.gateway.execute(request_id, self.state['root_id'], frame['task_id'],
                                             frame['role'], payload, self.execution)
                canonical(value)
            except ApprovalPreviewChanged as exc:
                self.log.finish(tool_id, 'failed', str(exc))
                if self.store.get(request_id)['status'] != 'claimed':
                    raise
                self._renew_approval(request_id, frame, exc.payload)
                return
            except BaseException as exc:
                self.log.finish(tool_id, 'failed', str(exc))
                raise
            self.log.finish(tool_id, 'succeeded')
            frame['evidence'][tool_id] = {'owner': frame['role'], 'operation': payload['action']['operation'],
                                         'path': payload['action']['target'], 'stdout': canonical(value)}
            frame['context']['history'].append({'critical_result': value, 'result_id': tool_id})
            self.event('critical_executed', frame['task_id'], frame['role'], request_id=request_id,
                       result_id=tool_id, payload=payload, result=value)
        frame['pending'] = None
        self.store.complete(request_id)
        self.state['route'] = self.state['wait_return']

    def _renew_approval(self, request_id, frame, payload):
        self.store.complete(request_id, 'superseded')
        self.event('approval_invalidated', frame['task_id'], frame['role'], request_id=request_id)
        self.state['renewed_payload'] = payload
        self.state['route'] = 'prepare_wait'

    def _waiting_turn(self, frame, request):
        text = ('等待人工%s。请求编号：%s\n截止：%s\n%s' %
                ('澄清' if request['kind'] == 'clarify' else '批准', request['request_id'], request['expires_at'],
                 json.dumps(json.loads(request['payload']), ensure_ascii=False, indent=2)))
        return Turn(self.state['root_id'], tuple(self.roles), 'task', 'waiting', (
            TaskResult(frame['task_id'], frame['parent_id'], frame['role'], ('human',), 'task', 'waiting', text),))

    def _discard_checkpoint(self):
        try:
            self.execution_factory.discard(self.state['workspace'], self.log, self.state['root_id'])
        except Exception as exc:
            self.event('cleanup_error', self.state['root_id'], 'orchestrator', error=str(exc))
            return str(exc)

    def _close_workspace(self):
        if self.execution is not None and not self._workspace_closed:
            self._workspace_closed = True
            if getattr(self.execution_factory, 'preserve_workspace', False):
                return
            context = self._execution_context or self.execution
            context.__exit__(None, None, None)
    def _tool(self, frame, action):
        from .orchestrator import ProtocolError
        role, task = frame['role'], frame['task_id']
        if action['operation'] in ('search', 'fetch') and self.web_tools is not None:
            result = self._web_result(frame, action)
        else:
            result = self._workspace_result(role, task, action)
        self._record_tool(frame, action, result)

    def _workspace_result(self, role, task, action):
        previous = self.execution.root_task_id
        self.execution.root_task_id = task
        try:
            turn = self.execution.call_tool(role, action['operation'], action['path'], tool_content(action))
        finally:
            self.execution.root_task_id = previous
        result, = turn.results
        return result

    def _web_result(self, frame, action):
        from .webtools import RetrievalError
        task_id = str(uuid4())
        self.log.start(task_id, frame['task_id'], frame['role'], kind='tool')
        try:
            output = canonical(self.web_tools.call(action['operation'], action['path']))
        except (RetrievalError, ValueError) as exc:
            self.log.finish(task_id, 'failed', str(exc))
            return TaskResult(task_id, frame['task_id'], frame['role'], (frame['role'],),
                              'task', 'failed', str(exc), stdout=None)
        except BaseException as exc:
            self.log.finish(task_id, 'failed', type(exc).__name__)
            raise
        self.log.finish(task_id, 'succeeded')
        return TaskResult(task_id, frame['task_id'], frame['role'], (frame['role'],),
                          'task', 'succeeded', output, stdout=output)

    def _record_tool(self, frame, action, result):
        from .orchestrator import ProtocolError
        role, task = frame['role'], frame['task_id']
        if result.role_id != role or result.parent_task_id != task:
            raise ProtocolError('Tool identity mismatch')
        self.event('tool', task, role, operation=action['operation'], path=action['path'],
                   result_id=result.task_id, status=result.status, output=result.content, stdout=result.stdout)
        if action['operation'] not in ('search', 'fetch'):
            self.remember(role, frame['goal'], task, result, action['operation'], action['path'])
        if result.status == 'succeeded' and result.stdout is not None:
            frame['evidence'][result.task_id] = {'owner': role, 'operation': action['operation'],
                                               'path': action['path'], 'stdout': result.stdout}
        if ((action['operation'] in ('create', 'update', 'delete') and result.status == 'succeeded') or
                action['operation'] in ('run', 'test')):
            frame['revision'] += 1
        recent = {'action': action, 'result_id': result.task_id, 'status': result.status,
                  'output': result.content, 'source': 'current_task_tool',
                  'owner': role, 'task_id': task}
        if result.status == 'succeeded' and action['operation'] in ('create', 'update', 'delete'):
            recent['file_effect'] = {
                'create': 'created', 'update': 'updated', 'delete': 'deleted',
            }[action['operation']]
        key = canonical([action['operation'], action['path'], tool_content(action), frame['revision']])
        frame['observed'][key] = recent
        frame['context']['history'].append(recent)
        frame['context']['latest_tool_result'] = recent


    def _terminate(self, status, text):
        cleanup_error = None
        if self.execution is not None:
            try:
                self._close_workspace()
            except Exception as exc:
                cleanup_error = str(exc)
        if cleanup_error:
            status, text = 'failed', text + '\n清理失败：' + cleanup_error
        for frame in reversed(self.state['frames']):
            record = self.log.get(frame['task_id'])
            if record and record.status in ('running', 'waiting'):
                self.log.finish(frame['task_id'], status, text)
        root = self.state['root_id']
        record = self.log.get(root)
        if record and record.status in ('running', 'waiting'):
            self.log.finish(root, status, text)
        self.event(status, root, 'orchestrator', error=text)
        return Turn(root, tuple(self.roles), 'task', status, (
            TaskResult(root, None, 'orchestrator', ('human',), 'task', status, text),))


    def _failed(self, exc):
        detail = '%s: %s' % (type(exc).__name__, exc)
        root = self.state['root_id']
        record = self.log.get(root)
        if record is not None and record.status in ('rejected', 'timed_out'):
            # The human decision and cleanup have already taken effect. A later
            # graph persistence failure cannot turn rejection into another outcome.
            # The terminal authorization ledger still prevents any checkpoint replay.
            self.event('checkpoint_error', root, 'orchestrator', error=detail)
            text = (record.error or record.status) + '\n图检查点保存失败，已生效的人工决定保持不变：' + detail
            turn = Turn(root, tuple(self.roles), 'task', record.status, (
                TaskResult(root, None, 'orchestrator', ('human',), 'task', record.status, text),))
        else:
            turn = self._terminate('failed', detail)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise exc
        return turn
