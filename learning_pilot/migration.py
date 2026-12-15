import re
from datetime import datetime
from uuid import UUID

from .agent import MAX_STUDY_BLOCK_MINUTES, core_details, event, present_course, score_answers
from .assessment import MAX_QUESTIONS
from .curriculum import Brief, demo_curriculum, public_url, valid_text
from .model import valid_question


def uuid_string(value):
    try:
        return isinstance(value, str) and len(value) == 36 and str(UUID(value)) == value
    except ValueError:
        return False


def item_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9-]{1,80}', value))


def clean_resources(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict) and public_url(item.get('url'))
            and all(valid_text(item.get(key), 500) for key in ('title', 'origin', 'kind', 'use'))]


def date_logged(value):
    if not isinstance(value, str):
        raise ValueError('Invalid saved timestamp.')
    return datetime.fromisoformat(value)


def restore_course(course):
    if not isinstance(course, dict) or not uuid_string(course.get('id')) or course.get('source') not in ('demo', 'model'):
        raise ValueError('Invalid saved course.')
    # Legacy data came from the browser. Shared drafts must originate on the server.
    for key in ('approval', 'draftModules', 'generationMode', 'moderation'):
        course.pop(key, None)
    weeks = course['weeks']
    if not isinstance(weeks, list) or len(weeks) > 256:
        raise ValueError('Invalid saved schedule.')
    brief = Brief.read({**course, 'weeks': sum(bool(week.get('quiz')) for week in weeks)})
    sample = demo_curriculum(brief) if course['source'] == 'demo' else []
    legacy = course.get('scheduleVersion') != 1
    quizzes, sessions = {}, set()
    for index, week in enumerate(weeks):
        if not item_id(week.get('id')) or not valid_text(week.get('title'), 300):
            raise ValueError('Invalid saved week.')
        if 'startDay' in week and (type(week['startDay']) is not int or week['startDay'] < 1):
            raise ValueError('Invalid saved deadline.')
        if quiz := week.get('quiz'):
            questions = quiz['questions']
            if (quiz.get('id') != week['id'] or quiz['id'] in quizzes
                    or not 2 <= len(questions) <= MAX_QUESTIONS or not all(map(valid_question, questions))):
                raise ValueError('Invalid saved assessment.')
            quizzes[quiz['id']] = questions
        module = sample[index] if index < len(sample) else {}
        if legacy and module:
            week['outcome'] = week.get('outcome') or module['practiceDone']
        for item in week['sessions']:
            session_id = item.get('id')
            if not item_id(session_id) or session_id in sessions or not valid_text(item.get('title'), 800) or not valid_text(item.get('content'), 8000):
                raise ValueError('Invalid saved session.')
            if type(item.get('minutes')) is not int or not 1 <= item['minutes'] <= MAX_STUDY_BLOCK_MINUTES:
                raise ValueError('Invalid study time.')
            sessions.add(session_id)
            if legacy and not item.get('fromQuiz'):
                phase = 'practice' if '-practice' in session_id else 'learn'
                for key, value in core_details(module, phase).items():
                    item.setdefault(key, value)
            if type(item.get('day', 1)) is not int or not 1 <= item.get('day', 1) <= 7:
                raise ValueError('Invalid saved session deadline.')
            item['resources'] = clean_resources(item.get('resources'))
    for session_id, completion in course['completed'].items():
        if session_id not in sessions or type(completion.get('minutes')) is not int or not 1 <= completion['minutes'] <= MAX_STUDY_BLOCK_MINUTES:
            raise ValueError('Invalid saved completion.')
        date_logged(completion.get('date'))
    for attempt in course['attempts']:
        questions = quizzes[attempt['quizId']]
        date_logged(attempt.get('date'))
        missed = score_answers(questions, attempt['answers'])
        total = len(questions)
        correct = total - len(missed)
        for key in ('minutes', 'retryMinutes', 'reviewSessionId', 'passed'):
            attempt.pop(key, None)
        attempt.update(total=total, correct=correct, percent=int(correct / total * 100 + .5))
    research = course.get('research')
    if isinstance(research, dict):
        research['additionalResources'] = clean_resources(research.get('additionalResources'))
    else:
        course['research'] = None
    course.update(scheduleVersion=1, startDate=brief.as_json()['startDate'],
                  activity=[event('Memory', 'Existing course imported', 'Your saved plan and progress are now in the Python workspace.')])
    present_course(course)
    return course


def import_legacy(courses):
    restored = []
    for course in courses:
        try:
            restored.append(restore_course(course))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    return restored
