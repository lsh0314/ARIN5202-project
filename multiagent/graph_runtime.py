"""Shared LangGraph execution engine.

The graph owns scheduling/checkpoints; frames hold only role-private task data.
HumanStore is a one-shot authorization ledger, not an alternative scheduler.
Only an explicit, published human interrupt can be resumed by the public API.
"""
import copy
import json
import sqlite3
import time
from contextlib import contextmanager, closing
from typing import TypedDict
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .chat import TaskResult, Turn, role_snapshot
from .graph_prompts import ACCEPT, HUMAN_ACTIONS, PLAIN_ACCEPT
from .human import ApprovalPreviewChanged, HumanStateError, canonical, digest
from .results import NumericReport, validate_report, render_report
from .source_validation import tool_content
from .verification import check_delivery, public_requirements


class GraphState(TypedDict):
    snapshot: dict


class GraphRuntimeMixin:
    human_enabled = False
    graph_version = 1

    def _check_time_budget(self):
        if getattr(self, '_active_started', None) is not None and self.max_seconds is not None:
            elapsed = self._prior_elapsed + time.monotonic() - self._active_started
            if elapsed >= self.max_seconds:
                from .orchestrator import ProtocolError
                raise ProtocolError('Task active time budget exhausted')

    @contextmanager
    def _graph(self):
        # Separate tables in the same per-user database; no cloud service/provider.
        with closing(sqlite3.connect(str(self.log.path), check_same_thread=False)) as connection:
            saver = SqliteSaver(connection)
            builder = StateGraph(GraphState)
            nodes = ('negotiate', 'open_workspace', 'accept', 'choose', 'tool',
                     'delegate', 'verify', 'finish', 'fail', 'reject', 'prepare_wait',
                     'wait', 'human_response')
            for name in nodes:
                builder.add_node(name, self._node(getattr(self, '_graph_' + name)))
            builder.add_edge(START, 'negotiate')
            builder.add_edge('negotiate', 'open_workspace')
            builder.add_edge('open_workspace', 'accept')
            builder.add_conditional_edges('accept', lambda s: s['snapshot']['route'],
                                          ['choose', 'prepare_wait', 'reject'])
            builder.add_conditional_edges('choose', lambda s: s['snapshot']['action']['action'],
                                          {n: n for n in ('tool', 'delegate', 'fail')} | {'finish': 'verify'} |
                                          {'clarify': 'prepare_wait', 'critical': 'prepare_wait'})
            builder.add_conditional_edges('verify', lambda s: s['snapshot']['verification_route'],
                                          ['finish', 'choose'])
            builder.add_edge('tool', 'choose')
            builder.add_edge('delegate', 'accept')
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
            self._check_time_budget()
            function()
            if self._active_started is not None:
                self.state['active_seconds'] = self._prior_elapsed + time.monotonic() - self._active_started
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

    def run(self, goal):
        self.text(goal)
        self._active_started, self._prior_elapsed = time.monotonic(), 0
        self.events, self.steps, self.execution = [], 0, None
        self._execution_context, self._workspace_closed = None, False
        root = str(uuid4())
        self.state = {'version': self.graph_version, 'root_id': root, 'goal': goal,
                      'frames': [], 'events': self.events, 'steps': 0,
                      'max_steps': self.max_steps, 'max_depth': self.max_depth,
                      'human_enabled': self.human_enabled}
        self.state['roles'] = role_snapshot(self.roles.values())
        self.state['team_id'] = self.team.id if self.team else None
        self.state['team_public'] = self.team.public() if self.team else []
        self.state['max_seconds'] = self.max_seconds
        self.state['active_seconds'] = 0
        self.state['result_contract'] = self.result_contract
        self.state['verification_policy'] = self.verification_policy
        self.log.start(root, None, 'orchestrator', kind='root')
        if self.team is not None:
            self.team.begin(root, goal)
        self.event('started', root, 'orchestrator', goal=goal)
        try:
            extractor = getattr(self.client, 'extract_task_requirements', None)
            self.state['task_requirements'] = None
            if callable(extractor):
                from .task_requirements import normalize
                self.state['task_requirements'] = normalize(
                    self._model_call(lambda: extractor(goal), root, 'orchestrator',
                                     phase='task_requirements'), goal)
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
        if checkpoint.get('roles', role_snapshot(self.roles.values())) != role_snapshot(self.roles.values()) or checkpoint.get('team_id') != (self.team.id if self.team else None):
            raise HumanStateError('Team or role identity changed; nothing executed')
        self.max_seconds = checkpoint.get('max_seconds')
        self._active_started = time.monotonic()
        self._prior_elapsed = checkpoint.get('active_seconds', 0)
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
        lead, proposals = self.negotiate(self.state['goal'], self.state['root_id'])
        self.state['lead'], self.state['proposals'] = lead, proposals
        if self.team is not None:
            public = {'task_id': self.state['root_id'], 'negotiation': {'lead': lead, 'proposals': proposals}}
            self.team.append_public(public)
            self.state['team_public'].append(public)

    def _graph_open_workspace(self):
        options = dict(run_log=self.log, root_task_id=self.state['root_id'])
        from .sandbox import ExecutionSession
        if self.execution_factory is ExecutionSession:
            options['roles'] = tuple(self.roles.values())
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
        return {'task_id': task_id, 'parent_id': parent, 'role': role, 'goal': goal,
                'recipient': recipient, 'ancestors': ancestors,
                'context': {'goal': goal, 'task_id': task_id, 'deliver_to': recipient,
                    # Both roles already receive this exact user input during
                    # negotiation. Preserve it independently of model-authored
                    # subgoals; never copy parent history, memories or answers.
                    'shared_task_input': {'source': 'user_task',
                        'root_task_id': self.state['root_id'], 'text': self.state['goal']},
                    'proposals': proposals or {}, 'history': [], 'human_answers': [],
                    'private_experiences': memories,
                    'delegation_targets': [r for r in self.roles if r != role and r not in ancestors]},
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
        frame['context']['available_evidence_ids'] = list(frame['evidence'])
        frame['context']['report_schema'] = NumericReport.model_json_schema()
        if self.team is not None:
            frame['context']['available_artifacts'] = [
                {k: a[k] for k in ('id', 'path', 'owner', 'root_id', 'sha256')}
                for a in self.team.authorized_artifacts(frame['evidence']).values()]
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
        from .orchestrator import ProtocolError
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
        if kind == 'finish':
            contract = self.state.get('result_contract') if frame['recipient'] == 'human' else None
            if contract is not None and 'report' not in value:
                raise ProtocolError('result_contract requires finish.report instead of free-form text; use report_schema in context')
            if 'report' in value:
                validate_report(value['report'], frame['evidence'], value['evidence_ids'], self._report_input(frame), contract, frame['role'])
        if kind == 'finish' and frame['unresolved_rejections']:
            raise ProtocolError('A delegated assignment is still unresolved. Revise and delegate it again to obtain a delivery, or end with fail.')
        if kind == 'finish' and frame['recipient'] == 'human':
            runs = {key for key, e in frame['evidence'].items() if e['owner'] != frame['role'] and e['operation'] == 'run'}
            if runs and not runs.intersection(value['evidence_ids']):
                raise ProtocolError('Final evidence_ids must cite the actual run result delivered by the child.')
        if kind == 'tool' and value['operation'] in ('create', 'read'):
            key = canonical([value['operation'], value['path'], tool_content(value), frame['revision']])
            if key in frame['observed']:
                raise ProtocolError('The file state has not changed. Use the existing result or modify the file before retrying.')

    def _graph_tool(self):
        self._tool(self.state['frames'][-1], self.state['action'])

    def _graph_delegate(self):
        frame, action = self.state['frames'][-1], self.state['action']
        child = self._frame(action['to'], action['goal'], frame['task_id'], frame['role'],
                            frame['ancestors'] + [frame['role']])
        for artifact_id in action.get('artifact_ids', []):
            artifact = self.team.authorized_artifacts(frame['evidence'])[artifact_id]
            child['evidence'][artifact_id] = dict(owner=artifact['owner'], operation='publish', path=artifact['path'], stdout=artifact['content'], artifact=artifact)
        if action.get('artifact_ids'):
            child['context']['received_artifacts'] = child['evidence'].copy()
        self.event('delegated', frame['task_id'], frame['role'], child_task_id=child['task_id'],
                   recipient=child['role'], goal=child['goal'],
                   artifact_ids=action.get('artifact_ids', []),
                   shared_input_digest=digest(child['context']['shared_task_input']))
        self.state['frames'].append(child)

    def _graph_reject(self):
        from .orchestrator import TaskRejected
        frame = self.state['frames'][-1]
        reason = self.state['action']['question']
        self.log.finish(frame['task_id'], 'failed', reason)
        self.remember(frame['role'], frame['goal'], frame['task_id'], rejection=reason)
        if len(self.state['frames']) == 1:
            raise TaskRejected('Role declined the assignment: ' + reason)
        self.state['frames'].pop()
        parent = self.state['frames'][-1]
        parent['unresolved_rejections'].append(frame['task_id'])
        parent['context']['history'].append({'rejected_task': frame['task_id'], 'recipient': frame['role'],
            'goal': frame['goal'], 'status': 'rejected',
            'notice': 'The child declined the assignment. Review the goal and authorized inputs you sent, then revise and delegate again within the remaining budget. Private diagnostics are unavailable.'})
        self.event('delegation_rejected', parent['task_id'], parent['role'],
                   child_task_id=frame['task_id'], recipient=frame['role'])

    def _graph_fail(self):
        from .orchestrator import ProtocolError
        frame, reason = self.state['frames'][-1], self.state['action']['reason']
        self.log.finish(frame['task_id'], 'failed', reason)
        self.remember(frame['role'], frame['goal'], frame['task_id'], rejection=reason)
        raise ProtocolError('Role could not complete the assignment: ' + reason)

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

    def _graph_verify(self):
        frame, action = self.state['frames'][-1], self.state['action']
        proposal = self._proposal(frame, action)
        policy = self._verification_policy(frame)
        outcome = check_delivery(policy, proposal)
        if frame['recipient'] == 'human':
            from .task_requirements import checks
            extra = checks(self.state.get('task_requirements'), proposal, frame, self.log, self.events)
            outcome['checks'].extend(extra)
            if extra:
                outcome['status'] = 'passed' if all(c['passed'] for c in outcome['checks']) else 'rejected'
        self.event('verification', frame['task_id'], frame['role'], **outcome,
                   proposal_digest=digest(proposal), policy_digest=digest(policy))
        if outcome['status'] == 'rejected':
            frame['context']['history'].append({'verification_feedback': outcome,
                'instruction': 'Proposal not accepted. Inspect real evidence and repair the failed properties; '
                               'select only the applicable results. Permission and remaining budget are unchanged.'})
            self.state.pop('verified_proposal', None)
            self.state['verification_route'] = 'choose'
        else:
            self.state['verified_proposal'] = {'digest': digest(proposal), 'policy_digest': digest(policy),
                                               'status': outcome['status'],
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
            text += ('\n\nIndependent verification: all configured checks passed. Other claims remain unverified.' if verified['status'] == 'passed'
                     else '\n\nIndependent verification: not independently verified. No acceptance checks were configured. The task status records workflow completion only.')
            if selected:
                text += '\n\nTool output (verbatim):\n' + json.dumps(selected, ensure_ascii=False, indent=2)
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
            self.event('delegation_recovered', parent['task_id'], parent['role'],
                rejected_task_ids=list(parent['unresolved_rejections']), replacement_task_id=frame['task_id'])
            parent['unresolved_rejections'].clear()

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
            text = 'The user rejected the request.' if decision == 'reject' else 'The request timed out while waiting for a human response.'
            if cleanup_error:
                text += '\nWorkspace cleanup incomplete: ' + cleanup_error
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
            if self.team is not None and frame['recipient'] == 'human':
                clarification = {'question': pending['question'], 'answer': answer, 'root_id': self.state['root_id']}
                self.team.append_public({'clarification': clarification})
                self.state['team_public'].append({'clarification': clarification})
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
        text = ('Waiting for human %s. Request ID: %s\nDeadline: %s\n%s' %
                ('clarification' if request['kind'] == 'clarify' else 'approval', request['request_id'], request['expires_at'],
                 json.dumps(json.loads(request['payload']), ensure_ascii=False, indent=2)))
        return Turn(self.state['root_id'], tuple(self.roles), 'task', 'waiting', (
            TaskResult(frame['task_id'], frame['parent_id'], frame['role'], ('human',), 'task', 'waiting', text),))

    def _discard_checkpoint(self):
        if self.team is not None:
            return None  # A task rejection is not a team close. Preserve files for inspection.
        try:
            self.execution_factory.discard(self.state['workspace'], self.log, self.state['root_id'])
        except Exception as exc:
            self.event('cleanup_error', self.state['root_id'], 'orchestrator', error=str(exc))
            return str(exc)

    def _close_workspace(self):
        if self.team is not None:
            return
        if self.execution is not None and not self._workspace_closed:
            self._workspace_closed = True
            context = self._execution_context or self.execution
            context.__exit__(None, None, None)
    def _tool(self, frame, action):
        from .orchestrator import ProtocolError
        role, task = frame['role'], frame['task_id']
        if self.team is not None and action['operation'] in ('publish', 'import_artifact'):
            self.team.artifact_tool(self, frame, action)
            return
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
        if action['operation'] not in ('search', 'fetch', 'publish', 'import_artifact'):
            self.remember(role, frame['goal'], task, result, action['operation'], action['path'])
        if result.status == 'succeeded' and result.stdout is not None:
            frame['evidence'][result.task_id] = {'owner': role, 'operation': action['operation'],
                                               'path': action['path'], 'stdout': result.stdout}
        if ((action['operation'] in ('create', 'update', 'delete', 'import_artifact') and result.status == 'succeeded') or
                action['operation'] in ('run', 'test')):
            frame['revision'] += 1
        recent = {'action': action, 'result_id': result.task_id, 'status': result.status, 'output': result.content}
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
            status, text = 'failed', text + '\nCleanup failed: ' + cleanup_error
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
            text = (record.error or record.status) + '\nCould not save the graph checkpoint. The recorded human decision still applies: ' + detail
            turn = Turn(root, tuple(self.roles), 'task', record.status, (
                TaskResult(root, None, 'orchestrator', ('human',), 'task', record.status, text),))
        else:
            turn = self._terminate('failed', detail)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise exc
        return turn
