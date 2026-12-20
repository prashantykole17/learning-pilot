import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from time import perf_counter

from .model import ModelError
from .observability import utc_now
from .policy import MAX_MODEL_REQUESTS, MAX_OUTPUT_PER_REQUEST, MAX_REQUEST_CONTEXT_BYTES, POLICY_VERSION, PROMPT_VERSIONS


# Standard text rates in USD per million tokens.
# https://developers.openai.com/api/docs/models/gpt-4.1-mini
# https://developers.openai.com/api/docs/models/gpt-4.1
# https://developers.openai.com/api/docs/models/gpt-5-mini
RATES = {
    'gpt-4.1-mini': ('0.40', '0.10', '1.60'),
    'gpt-4.1': ('2.00', '0.50', '8.00'),
    'gpt-5-mini': ('0.25', '0.025', '2.00'),
}


def token_count(value):
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class Tokens:
    input: int
    cached: int | None
    cache_write: int | None
    output: int
    total: int

    @classmethod
    def read(cls, usage):
        if not isinstance(usage, dict):
            return None
        input_tokens = token_count(usage.get('input_tokens'))
        output_tokens = token_count(usage.get('output_tokens'))
        if input_tokens is None or output_tokens is None:
            return None
        details = usage.get('input_tokens_details') or {}
        cached = token_count(details.get('cached_tokens', 0)) if isinstance(details, dict) else None
        cache_write = token_count(details.get('cache_write_tokens', 0)) if isinstance(details, dict) else None
        if cached is not None and cached > input_tokens:
            cached = None
        total = token_count(usage.get('total_tokens'))
        return cls(input_tokens, cached, cache_write, output_tokens, input_tokens + output_tokens if total is None else total)


def estimate_cost(model, tier, tokens):
    if not model or tier not in (None, 'default') or tokens is None or tokens.cached is None or tokens.cache_write != 0:
        return None
    family = re.sub(r'-\d{4}-\d{2}-\d{2}$', '', model)
    if family not in RATES:
        return None
    input_rate, cached_rate, output_rate = map(Decimal, RATES[family])
    return ((tokens.input - tokens.cached) * input_rate + tokens.cached * cached_rate
            + tokens.output * output_rate) / 1_000_000


@dataclass(frozen=True)
class ModelCall:
    stage: str
    model: str | None
    tokens: Tokens | None
    cost: Decimal | None
    trace: dict


def summarize(calls):
    tokens = [call.tokens for call in calls if call.tokens is not None]
    costs = [call.cost for call in calls if call.cost is not None]
    return {
        'requests': len(calls),
        'reportedRequests': len(tokens),
        'pricedRequests': len(costs),
        'inputTokens': sum(usage.input for usage in tokens),
        'cachedInputTokens': sum(usage.cached or 0 for usage in tokens),
        'outputTokens': sum(usage.output for usage in tokens),
        'totalTokens': sum(usage.total for usage in tokens),
        'estimatedCostUsd': format(sum(costs), 'f') if costs else None,
    }


def total_usage(snapshots):
    """Add recorded operation totals without rounding currency between requests."""
    keys = ('requests', 'reportedRequests', 'pricedRequests', 'inputTokens', 'cachedInputTokens', 'outputTokens', 'totalTokens')
    totals = dict.fromkeys(keys, 0)
    dollars = Decimal(0)
    for usage in snapshots:
        if not isinstance(usage, dict) or not token_count(usage.get('requests')):
            continue
        for field in keys:
            if field != 'pricedRequests':
                totals[field] += token_count(usage.get(field)) or 0
        try:
            amount = Decimal(str(usage.get('estimatedCostUsd')))
        except InvalidOperation:
            continue
        if amount.is_finite() and amount >= 0:
            priced = token_count(usage.get('pricedRequests')) or 0
            if priced:
                totals['pricedRequests'] += priced
                dollars += amount
    totals['estimatedCostUsd'] = format(dollars, 'f') if totals['pricedRequests'] or not totals['requests'] else None
    return totals


def combine_usage(*snapshots):
    snapshots = tuple(summary for summary in snapshots if summary)
    stages = {}
    for stage in ('intent', 'research', 'drafting'):
        breakdown = [summary['stages'][stage] for summary in snapshots if stage in summary['stages']]
        if breakdown:
            stages[stage] = total_usage(breakdown)
    return {**total_usage(snapshots), 'stages': stages,
            'models': list(dict.fromkeys(model for summary in snapshots for model in summary['models'])),
            'calls': [item for summary in snapshots for item in summary.get('calls', [])]}


class UsageMeter:
    """Collect Responses API usage for one course or coach action."""

    def __init__(self, client, on_update=None, *, max_requests=MAX_MODEL_REQUESTS):
        self.client = client
        self.on_update = on_update
        self.calls = []
        self.max_requests = max_requests

    def request(self, payload, timeout, on_event=None):
        output_limit = token_count(payload.get('max_output_tokens'))
        if len(self.calls) >= self.max_requests or not 0 < (output_limit or 0) <= MAX_OUTPUT_PER_REQUEST:
            raise ModelError('The AI request budget was reached. Try a shorter request.')
        if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_REQUEST_CONTEXT_BYTES:
            raise ModelError('The AI context is too large. Try a shorter request.')
        started, at = perf_counter(), utc_now()
        reply = None
        try:
            # Simple clients can still supply completed calls without timing events.
            if on_event and getattr(self.client, 'streams_events', False):
                reply = self.client.request(payload, timeout, on_event=on_event)
            else:
                reply = self.client.request(payload, timeout)
            return reply
        finally:
            ended_at = utc_now()
            latency = round((perf_counter() - started) * 1000, 1)
            response = reply if isinstance(reply, dict) else {}
            model = response.get('model') or getattr(self.client, 'model', None)
            model = model if isinstance(model, str) else None
            tokens = Tokens.read(response.get('usage'))
            cost = estimate_cost(model, response.get('service_tier'), tokens)
            prompt = 'research' if 'tools' in payload else payload.get('text', {}).get('format', {}).get('name')
            stage = {'learning_intent': 'intent', 'research': 'research'}.get(prompt, 'drafting')
            trace = {'stage': stage, 'model': model, 'status': response.get('status') or ('received' if reply else 'failed'),
                     'startedAt': at, 'endedAt': ended_at, 'latencyMs': latency, 'responseId': response.get('id'),
                     'policyVersion': POLICY_VERSION, 'promptVersion': PROMPT_VERSIONS.get(prompt),
                     'outputTokenLimit': output_limit, 'totalTokens': tokens.total if tokens else None}
            self.calls.append(ModelCall(stage, model, tokens, cost, trace))
            if self.on_update:
                self.on_update(self.snapshot())

    def snapshot(self):
        stages = {}
        for stage in ('intent', 'research', 'drafting'):
            calls = [call for call in self.calls if call.stage == stage]
            if calls:
                stages[stage] = summarize(calls)
        return {**summarize(self.calls), 'models': list(dict.fromkeys(call.model for call in self.calls if call.model)),
                'stages': stages, 'calls': [call.trace for call in self.calls]}
