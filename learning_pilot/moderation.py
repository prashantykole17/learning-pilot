from time import perf_counter

from .model import ModelError
from .observability import elapsed_ms, utc_now
from .policy import BLOCKED_LEARNING_REQUEST, LearningSafetyError, validate_external_text, validate_learning_request


MODERATION_MODEL = 'omni-moderation-latest'
BLOCKING_CATEGORIES = frozenset({
    'illicit', 'illicit/violent', 'self-harm/intent', 'self-harm/instructions',
    'harassment/threatening', 'hate/threatening', 'sexual/minors', 'violence/graphic',
})
# These flags can describe what a legitimate history, safety, or prevention course discusses.
CONTEXT_CATEGORIES = frozenset({'violence', 'self-harm', 'harassment', 'hate', 'sexual'})


class ModerationError(LearningSafetyError):
    def __init__(self, message, decision):
        super().__init__(message)
        self.decision = decision


def moderation_categories(response):
    results = response.get('results') if isinstance(response, dict) else None
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        raise ModelError('Missing moderation result.')
    result = results[0]
    categories = result.get('categories')
    if (not isinstance(categories, dict)
            or any(type(categories.get(key)) is not bool for key in BLOCKING_CATEGORIES)
            or any(type(value) is not bool for value in categories.values())
            or type(result.get('flagged')) is not bool
            or result['flagged'] != any(categories.values())):
        raise ModelError('Invalid moderation categories.')
    return {category for category, flagged in categories.items() if flagged}


def moderate_learning_request(client, subject, goal=''):
    try:
        validate_learning_request(subject, goal)
    except LearningSafetyError as error:
        raise ModerationError(str(error), {'status': 'blocked', 'source': 'local', 'at': utc_now(),
                                          'detail': 'The local safety rules blocked the request before AI moderation.'}) from None
    try:
        validate_external_text(subject, goal)
    except ValueError as error:
        raise ModerationError(str(error), {'status': 'blocked', 'source': 'local', 'at': utc_now(),
                                          'detail': 'The local privacy check stopped the request before AI moderation.'}) from None
    moderate = getattr(client, 'moderate', None)
    if not subject or not callable(moderate):
        detail = ('This action supplied no question or topic for AI moderation.' if not subject
                  else 'The request passed the local safety rules. AI moderation is unavailable in this session.')
        return {'status': 'local_only', 'source': 'local', 'detail': detail, 'at': utc_now()}

    trace = {'source': 'openai', 'model': MODERATION_MODEL}
    started = perf_counter()
    try:
        response = moderate(f'Skill: {subject}\nLearning goal: {goal}' if goal else subject, MODERATION_MODEL)
        flagged = moderation_categories(response)
    except ModelError:
        message = 'AI moderation is unavailable. The agent paused this request before research or generation. Try again.'
        raise ModerationError(message, {**trace, 'status': 'unavailable', 'detail': message, 'at': utc_now(),
                                        'latencyMs': elapsed_ms(started)}) from None
    trace.update(at=utc_now(), latencyMs=elapsed_ms(started),
                 categories=sorted(flagged & (BLOCKING_CATEGORIES | CONTEXT_CATEGORIES)))
    if flagged - CONTEXT_CATEGORIES:
        detail = ('OpenAI moderation flagged a category blocked by the learning policy.'
                  if flagged & BLOCKING_CATEGORIES else 'OpenAI reported a category the learning policy cannot assess.')
        raise ModerationError(BLOCKED_LEARNING_REQUEST, {**trace, 'status': 'blocked', 'detail': detail})
    detail = ('The learning policy allowed this request with context-only flags.'
              if flagged else 'OpenAI moderation allowed this request to proceed.')
    return {**trace, 'status': 'allowed', 'detail': detail}
