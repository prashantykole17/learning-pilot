import re
from collections import defaultdict, deque
from threading import Lock
from time import monotonic


POLICY_VERSION = 'learning-pilot-v2'
TOOL_REGISTRY_VERSION = 'public-readonly-mcp-v1'
RETRIEVAL_VERSION = 'document-hybrid-v1'
PROMPT_VERSIONS = {'research': 'research-v1', 'learning_curriculum': 'public-course-v1',
                   'learning_coach_turn': 'coach-turn-v2', 'learning_material_curriculum': 'document-course-v2'}
MAX_MODEL_REQUESTS = 8
MAX_REQUEST_CONTEXT_BYTES = 240_000
MAX_OUTPUT_PER_REQUEST = 16_000

_PRIVATE_TOKEN = re.compile(
    r'\b(?:sk-[\w-]{15,}|AKIA[A-Z0-9]{16}|ASIA[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,}|'
    r'github_pat_[A-Za-z0-9_]{20,}|Bearer\s+[A-Za-z0-9._~+/=-]{12,})\b', re.I)
_CARD_CANDIDATE = re.compile(r'(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)')


def redact(text):
    def card(match):
        digits = [int(char) for char in match[0] if char.isdigit()]
        total = sum((2 * digit - 9 if digit > 4 else 2 * digit) if index % 2 else digit
                    for index, digit in enumerate(reversed(digits)))
        return '[redacted payment number]' if len(set(digits)) > 1 and total % 10 == 0 else match[0]

    return _CARD_CANDIDATE.sub(card, _PRIVATE_TOKEN.sub('[redacted credential]', text))


def validate_external_text(*values):
    if any(isinstance(value, str) and redact(value) != value for value in values):
        raise ValueError('Remove credentials or payment numbers before sending this request to AI.')


def redact_context(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_context(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_context(item) for key, item in value.items()}
    return value


class McpGate:
    """Limit outbound lookups and cool down providers that repeatedly fail."""

    def __init__(self, disabled=(), *, limit=12, threshold=3, cooldown=120, clock=monotonic):
        self.disabled = frozenset(disabled)
        self.limit, self.threshold, self.cooldown, self.clock = limit, threshold, cooldown, clock
        self.lock = Lock()
        self.requests = defaultdict(deque)
        self.failures = defaultdict(int)
        self.resume_at = {}

    def reserve(self, label):
        with self.lock:
            now = self.clock()
            if label in self.disabled or '*' in self.disabled:
                return 'Disabled by local policy'
            if label in self.resume_at:
                if self.resume_at[label] > now:
                    return 'Cooling down after repeated failures'
                del self.resume_at[label]
                self.failures[label] = 0
            recent = self.requests[label]
            while recent and recent[0] <= now - 60:
                recent.popleft()
            if len(recent) >= self.limit:
                return 'Per-provider lookup rate limit reached'
            recent.append(now)
            return None

    def observe(self, label, failed):
        with self.lock:
            self.failures[label] = self.failures[label] + 1 if failed else 0
            if self.failures[label] >= self.threshold:
                self.resume_at[label] = self.clock() + self.cooldown
