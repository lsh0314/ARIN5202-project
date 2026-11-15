"""Side-effect-free checks of a proposed delivery against trusted task policy.

Policies are supplied by the caller, never by the model. Evidence is the role's
selected, authorized successful tool snapshots, not arbitrary files or history.
Passing establishes only the declared properties, not general semantic truth.
"""
from typing import Annotated, Literal
from pydantic import Field, model_validator
from .results import StrictModel, Name, numeric_fields

class TextContains(StrictModel):
    id: Name
    kind: Literal['text_contains']
    value: str = Field(min_length=1, max_length=4000)

class NumericEquals(StrictModel):
    id: Name
    kind: Literal['numeric_equals']
    field: Name
    expected: int | float
    path: str | None = Field(default=None, min_length=1, max_length=200)
    owner: Literal['any', 'self', 'delegated'] = 'any'

class ToolEvidence(StrictModel):
    id: Name
    kind: Literal['tool_evidence']
    operation: Literal['read', 'create', 'update', 'delete', 'test', 'run', 'publish', 'import_artifact', 'search', 'fetch']
    same_task_as: Literal['run', 'test'] | None = None
    path: str | None = Field(default=None, min_length=1, max_length=200)
    owner: Literal['any', 'self', 'delegated'] = 'any'

Rule = Annotated[TextContains | NumericEquals | ToolEvidence, Field(discriminator='kind')]

class VerificationPolicy(StrictModel):
    version: Literal[1] = 1
    scope: Literal['root', 'all'] = 'root'
    rules: list[Rule] = Field(min_length=1, max_length=50)

    @model_validator(mode='after')
    def unique_ids(self):
        ids=[r.id for r in self.rules]
        if len(ids)!=len(set(ids)):
            raise ValueError('Verification rule ids must be unique')
        return self


def normalize_policy(raw):
    return VerificationPolicy.model_validate(raw).model_dump() if raw is not None else None


def public_requirements(policy):
    # Publish required evidence shape, never evaluator answers. The user's task
    # must state the actual desired deliverable; checks cannot replace the task.
    return [{k:v for k,v in rule.items() if k not in ('value','expected')}
            for rule in policy['rules']]


def check_delivery(policy, proposal):
    """No tool execution, model calls, permissions or state changes here."""
    if policy is None:
        return {'status':'unverified','checks':[]}
    rules=VerificationPolicy.model_validate(policy).rules
    checks=[]
    for rule in rules:
        passing=False
        if isinstance(rule,TextContains):
            passing=rule.value in proposal['text']
        else:
            candidates=[e for e in proposal['evidence'].values()
                if e['operation']==('run' if isinstance(rule,NumericEquals) else rule.operation)
                and (rule.path is None or e['path']==rule.path)
                and (rule.owner=='any' or (e['owner']==proposal['role'])==(rule.owner=='self'))]
            if isinstance(rule,ToolEvidence):
                passing=bool(candidates)
                if rule.same_task_as is not None:
                    sources=proposal.get('source_tasks', {})
                    related={sources[key] for key,e in proposal['evidence'].items()
                             if e['operation']==rule.same_task_as and sources.get(key) is not None}
                    passing=any(e in candidates and sources.get(key) in related
                                for key,e in proposal['evidence'].items())
            else:
                # All selected matching executions must agree. Stale or
                # contradictory results cannot be hidden behind one good value.
                try:
                    values=[numeric_fields(e['stdout']).get(rule.field) for e in candidates]
                    passing=bool(values) and all(type(v) in (int,float) and v==rule.expected for v in values)
                except (ValueError,TypeError,OverflowError):
                    passing=False
        checks.append({'id':rule.id,'kind':rule.kind,'passed':passing,
            'reason': 'property_satisfied' if passing else (
                'required_text_missing' if isinstance(rule, TextContains) else
                'missing_selected_successful_tool_evidence' if isinstance(rule, ToolEvidence) else
                'missing_or_invalid_or_conflicting_numeric_run_evidence')})
    return {'status':'passed' if all(c['passed'] for c in checks) else 'rejected','checks':checks}
