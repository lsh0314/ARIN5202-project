"""Typed numeric delivery anchored to selected, real tool output.

Natural-language wording is not an oracle. The task evaluator independently
checks expected values; this module checks provenance and renders the report.
"""
import json
import math
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,63}$')]
Unit = Annotated[str, StringConstraints(max_length=24, pattern=r'^[^\r\n\t|]*$')]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)


class Metric(StrictModel):
    name: Name
    evidence_id: str = Field(min_length=1)
    field: Name
    unit: Unit


class Comparison(StrictModel):
    metric: Name
    claimed: int | float
    source_quote: str = Field(min_length=1, max_length=2000)


class Presentation(StrictModel):
    """Display choices only: no model-authored values, verdicts or prose."""
    language: Literal['zh', 'en'] = 'zh'
    layout: Literal['lines', 'compact'] = 'lines'
    show_units: bool = True


class NumericReport(StrictModel):
    version: Literal['numeric-v1']
    metrics: list[Metric] = Field(min_length=1, max_length=50)
    comparisons: list[Comparison] = Field(max_length=50)
    presentation: Presentation = Field(default_factory=Presentation)


class NumericContract(StrictModel):
    version: Literal['numeric-v1'] = 'numeric-v1'
    metrics: dict[Name, Unit] = Field(min_length=1, max_length=50)
    comparisons: list[Name] = Field(default_factory=list, max_length=50)
    require_delegated_run: bool = False

    @model_validator(mode='after')
    def known_comparisons(self):
        if len(set(self.comparisons)) != len(self.comparisons) or not set(self.comparisons) <= set(self.metrics):
            raise ValueError('Contract comparisons must name unique declared metrics')
        return self


def numeric_fields(stdout):
    # The same strict JSON decoder as model responses rejects duplicate keys/NaN.
    from .orchestrator import _unique_json_object, _reject_json_constant
    source = stdout.strip()
    if source.startswith('{'):
        value = json.loads(source, object_pairs_hook=_unique_json_object,
                           parse_constant=_reject_json_constant)
        if not isinstance(value, dict):
            raise ValueError('Numeric evidence must be an object')
        return value
    values = {}
    for line in source.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'\s*([A-Za-z][A-Za-z0-9_]{0,63})\s*=\s*'
                             r'(-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*', line)
        if match is None or match[1] in values:
            raise ValueError('Numeric evidence requires one JSON object or unique name=number lines')
        values[match[1]] = json.loads(match[2])
    if not values:
        raise ValueError('Numeric evidence is empty')
    return values


def validate_report(raw, evidence, selected, goal, contract=None, owner=None):
    report = NumericReport.model_validate(raw)
    names = [m.name for m in report.metrics]
    if len(names) != len(set(names)):
        raise ValueError('Repeated metric name')
    comparison_names = [c.metric for c in report.comparisons]
    if len(comparison_names) != len(set(comparison_names)):
        raise ValueError('Repeated comparison metric')
    required = None
    if contract is not None:
        required = NumericContract.model_validate(contract)
        if {m.name: m.unit for m in report.metrics} != required.metrics:
            raise ValueError('Report metrics/units must match result_contract')
        if set(comparison_names) != set(required.comparisons):
            raise ValueError('Report comparisons must match result_contract')
    values = {}
    for metric in report.metrics:
        if metric.evidence_id not in selected or metric.evidence_id not in evidence:
            raise ValueError('Metric must cite selected authorized evidence')
        source = evidence[metric.evidence_id]
        if source['operation'] != 'run':
            raise ValueError('Numeric delivery requires actual run evidence, not test or a plan')
        if required is not None and required.require_delegated_run and (
                owner is None or source['owner'] == owner):
            raise ValueError('result_contract requires metrics from delegated run evidence')
        fields = numeric_fields(source['stdout'])
        value = fields.get(metric.field)
        try:
            finite = type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise ValueError('Evidence field must be a finite number: ' + metric.field)
        values[metric.name] = value
    comparisons = []
    for check in report.comparisons:
        if check.metric not in values or check.source_quote not in goal:
            raise ValueError('Comparison needs a known metric and an exact quote from authorized input')
        quote = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', check.source_quote)
        quoted_numbers = re.findall(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?', quote)
        if Decimal(str(check.claimed)) not in [Decimal(n) for n in quoted_numbers]:
            raise ValueError('Claimed numeric value does not occur in source_quote')
        actual = values[check.metric]
        difference = Decimal(str(check.claimed)) - Decimal(str(actual))
        comparisons.append(dict(metric=check.metric, claimed=check.claimed, actual=actual,
            matches=difference == 0, difference=int(difference) if difference == difference.to_integral() else float(difference)))
    return {'report':report.model_dump(), 'values':values, 'comparisons':comparisons}


def render_report(validated):
    # There is no second, model-authored verdict that can disagree with the data.
    units = {m['name']:m['unit'] for m in validated['report']['metrics']}
    presentation = Presentation.model_validate(validated['report'].get('presentation', {}))
    compact = presentation.layout == 'compact'
    def unit(name):
        return (' ' + units[name]) if presentation.show_units and units[name] else ''
    def number(value):
        text = format(Decimal(str(value)), 'f')
        return text.rstrip('0').rstrip('.') if '.' in text else text
    equals = '=' if compact else ' = '
    lines = [f"{name}{equals}{number(value)}{unit(name)}"
             for name, value in validated['values'].items()]
    for check in validated['comparisons']:
        name, delta = check['metric'], check['difference']
        if presentation.language == 'en':
            line = 'the claim %s=%s%s is %s' % (
                name, number(check['claimed']), unit(name),
                'correct' if check['matches'] else 'wrong')
            if not compact and not check['matches']:
                line += '; actual=%s%s; claim is %s than actual by %s%s' % (
                    number(check['actual']), unit(name), 'higher' if delta > 0 else 'lower',
                    number(abs(delta)), unit(name))
            lines.append(line)
            continue
        verdict = '一致' if check['matches'] else '不一致'
        detail = '' if check['matches'] else '；声称%s实际 %s%s' % (
            '高于' if delta > 0 else '低于', number(abs(delta)), unit(name))
        lines.append('核对 %s：声称 %s%s，实际 %s%s，结论%s%s。' % (
            name, number(check['claimed']), unit(name), number(check['actual']), unit(name), verdict, detail))
    return ('; ' if compact else '\n').join(lines)
