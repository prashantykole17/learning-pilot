import json
from copy import deepcopy
from datetime import datetime, timezone
from time import perf_counter

from .policy import TOOL_REGISTRY_VERSION, redact


CALL_EVENTS = {
    'response.mcp_call.in_progress': 'running',
    'response.mcp_call.completed': 'completed',
    'response.mcp_call.failed': 'failed',
}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def elapsed_ms(start):
    return round((perf_counter() - start) * 1000, 1)


def search_query(arguments):
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    for key in ('query', 'search_phrase', 'search_query'):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            text = ' '.join(value.split())
            return redact(text)[:240]
    return None


def tool_error(error):
    if isinstance(error, dict):
        label = {'http_error': 'HTTP error', 'mcp_protocol_error': 'MCP protocol error',
                 'mcp_tool_execution_error': 'Tool execution error'}.get(error.get('type'), 'MCP error')
        if type(error.get('code')) is int:
            return f"{label} {error['code']}"
        return label
    return 'MCP provider reported an error.'


class LookupTrace:
    def __init__(self, number, providers, count_results, publish):
        self.started = perf_counter()
        self.call_starts = {}
        self.count_results = count_results
        self.publish = publish
        self.providers = {provider.label: {'label': provider.label, 'name': provider.title, 'url': provider.url,
                                           'tool': provider.tool} for provider in providers}
        self.calls = {}
        self.data = {'number': number, 'startedAt': utc_now(), 'status': 'running', 'latencyMs': None,
                     'resultCount': None, 'providers': list(self.providers.values())}

    def snapshot(self):
        return {**self.data, 'calls': list(self.calls.values())}

    def call(self, identifier):
        return self.calls.setdefault(identifier, {'id': identifier, 'status': 'queued', 'latencyMs': None, 'resultCount': None})

    def mark_call(self, identifier, status):
        call = self.call(identifier)
        call['status'] = status
        if status == 'running':
            self.call_starts.setdefault(identifier, perf_counter())
            call.setdefault('startedAt', utc_now())
        elif identifier in self.call_starts and call['latencyMs'] is None:
            call['latencyMs'] = elapsed_ms(self.call_starts[identifier])

    def collect_item(self, item, identifier, final=False, timed=False):
        provider = self.providers.get(item.get('server_label'))
        if item.get('type') == 'mcp_list_tools' and provider and final:
            provider['discovery'] = 'failed' if item.get('error') else 'ready'
            if item.get('error'):
                provider['error'] = tool_error(item['error'])
            return True
        if item.get('type') != 'mcp_call':
            return False
        call = self.call(identifier)
        if provider:
            call['provider'] = provider['name']
            call['tool'] = provider['tool']
        if query := search_query(item.get('arguments')):
            call['query'] = query
        if final:
            error = item.get('error')
            status = item.get('status')
            if error or status == 'failed':
                final_status = 'failed'
                call['error'] = tool_error(error)
            elif status in ('incomplete', 'in_progress', 'calling'):
                final_status = 'incomplete'
            else:
                final_status = 'failed' if call['status'] == 'failed' else 'completed'
            if timed:
                self.mark_call(identifier, final_status)
            else:
                call['status'] = final_status
            if final_status == 'completed':
                call['resultCount'] = self.count_results(item)
        return True

    def observe(self, event):
        kind = event.get('type')
        item = event.get('item') or {}
        identifier = event.get('item_id') or item.get('id') or f"output-{event.get('output_index')}"
        if kind in CALL_EVENTS:
            self.mark_call(identifier, CALL_EVENTS[kind])
        elif kind == 'response.mcp_call_arguments.done':
            query = search_query(event.get('arguments'))
            if not query:
                return
            self.call(identifier)['query'] = query
        elif kind in ('response.output_item.added', 'response.output_item.done'):
            if not self.collect_item(item, identifier, final=kind.endswith('.done'), timed=True):
                return
        else:
            return
        self.publish()

    def finish(self, response=None, result_count=0, error=None):
        response = response or {}
        for index, item in enumerate(response.get('output') or []):
            self.collect_item(item, item.get('id') or f'output-{index}', final=True)
        for call in self.calls.values():
            if call['status'] in ('running', 'queued'):
                call['status'] = 'incomplete'
        if error or response.get('status') == 'failed':
            status = 'failed'
            self.data['error'] = error or 'The model could not complete the lookup.'
        else:
            status = 'completed' if result_count else 'no_results'
        self.data.update(status=status, latencyMs=elapsed_ms(self.started), resultCount=result_count,
                         responseId=response.get('id'))
        self.publish()


class McpTrace:
    def __init__(self, emit=None):
        self.emit = emit
        self.lookups = []
        self.skipped = []
        self.outcome = None

    def snapshot(self):
        return deepcopy({'lookups': [lookup.snapshot() for lookup in self.lookups], 'outcome': self.outcome,
                         'skipped': self.skipped, 'registryVersion': TOOL_REGISTRY_VERSION})

    def publish(self):
        if self.emit:
            self.emit(self.snapshot())

    def start(self, providers, count_results):
        lookup = LookupTrace(len(self.lookups) + 1, providers, count_results, self.publish)
        self.lookups.append(lookup)
        self.publish()
        return lookup

    def skip(self, provider, reason):
        self.skipped.append({'provider': provider.title, 'reason': reason})
        self.publish()

    def finish(self, sources):
        live = sum(source['origin'] != 'Curated' for source in sources)
        self.outcome = {'liveSources': live, 'curatedSources': len(sources) - live}
        self.publish()
