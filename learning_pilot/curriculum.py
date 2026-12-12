import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


LEVELS = ('Beginner', 'Intermediate', 'Advanced')
DURATIONS = tuple(range(1, 17))
WEEKLY_HOURS = tuple(range(1, 41))
CATALOG = json.loads(Path(__file__).with_name('catalog.json').read_text(encoding='utf-8'))
AWS_TOPIC = re.compile(r'\b(?:aws|amazon\s+web\s+services|amazon\s+s3|ec2|dynamodb|cloudwatch)\b', re.I)
AWS_EXAM_CODE = re.compile(r'\b(aif|clf|dea|dva|mla|mls|saa|sap|soa|dop|scs|ans|aip)[\s-]*c(\d{2})\b', re.I)
AWS_EXAM_NAMES = {
    'CLF-C02': re.compile(r'\bcloud\s+prac(?:t)?itioner\b', re.I),
    'AIF-C01': re.compile(r'\bai\s+practitioner\b', re.I),
    'SAA-C03': re.compile(r'\bsolutions architect[\s–-]+associate\b', re.I),
}


def valid_text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def parse_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('Choose a valid date.')
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError('Choose a valid date.') from None


@dataclass(frozen=True)
class Brief:
    skill: str
    goal: str
    level: str
    weeks: int
    hours: int
    start_date: date | None

    @classmethod
    def read(cls, data):
        if not isinstance(data, dict):
            raise ValueError('Enter a skill and a goal.')
        skill, goal = data.get('skill'), data.get('goal')
        if not valid_text(skill, 80) or not valid_text(goal, 500):
            raise ValueError('Enter a skill and a goal. Use up to 80 characters for the skill and 500 for the goal.')
        level, weeks, hours = data.get('level'), data.get('weeks'), data.get('hours')
        if level not in LEVELS or type(weeks) is not int or weeks not in DURATIONS or type(hours) is not int or hours not in WEEKLY_HOURS:
            raise ValueError('Select a supported experience level, duration, and weekly study time.')
        start = parse_date(data['startDate']) if data.get('startDate') is not None else None
        if start is not None and (date.max - start).days < weeks * 7:
            raise ValueError('Choose a start date that leaves room for the course.')
        return cls(skill.strip(), goal.strip(), level, weeks, hours, start)

    def as_json(self):
        return {'skill': self.skill, 'goal': self.goal, 'level': self.level, 'weeks': self.weeks,
                'hours': self.hours, 'startDate': self.start_date.isoformat() if self.start_date else None}


def public_url(value):
    if not valid_text(value, 1800) or any(char.isspace() or ord(char) < 32 for char in value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ''
        return (url.scheme == 'https' and not (url.username or url.password or url.port or '@' in url.netloc)
                and bool(re.search(r'\.[a-z]{2,}$', host)) and not re.search(r'\.(local|localhost|test|example|invalid|internal)$', host))
    except ValueError:
        return False


def unique_resources(resources):
    return list({item['url']: item for item in resources if public_url(item.get('url'))}.values())


def aws_exam_code(text):
    if match := AWS_EXAM_CODE.search(text):
        prefix, version = match.groups()
        return f'{prefix.upper()}-C{version}'
    return next((code for code, pattern in AWS_EXAM_NAMES.items() if pattern.search(text)), None)


def is_aws_topic(value):
    return isinstance(value, str) and bool(AWS_TOPIC.search(value) or aws_exam_code(value))


def is_aws_documentation(source):
    url = source.get('url')
    return public_url(url) and urlsplit(url).hostname == 'docs.aws.amazon.com'


def aws_exam_guide(brief):
    focus = f'{brief.skill} {brief.goal}'.lower()
    base = 'https://docs.aws.amazon.com/aws-certification/latest/'
    exam = aws_exam_code(focus)
    if exam == 'CLF-C02':
        title, path = 'AWS Certified Cloud Practitioner Exam Guide', 'cloud-practitioner-02/'
    elif exam == 'SAA-C03':
        title, path = 'AWS Certified Solutions Architect – Associate Exam Guide', 'solutions-architect-associate-03/'
    elif exam or re.search(r'\b(certification|certified|exam)\b', focus):
        title, path = 'AWS Certification Exam Guides', 'examguides/'
    else:
        return None
    return {'title': title, 'url': base + path, 'kind': 'Guide', 'origin': 'Curated',
            'use': 'Review the exam domains and in-scope services, then turn the objectives into a study checklist.'}


def combine(first, second):
    return {
        'title': f"{first['title']} and {second['title']}",
        **{key: f"{first[key]}\n\n{second[key]}" for key in ('lesson', 'example', 'practice', 'learnDone', 'practiceDone')},
        **{key: unique_resources(first[key] + second[key]) for key in ('learnResources', 'practiceResources')},
        'questions': first['questions'] + second['questions'],
    }


LABS = {
    'Practice': ('Recreate the example from memory and review your reasoning.',
                 'Repeat the exercise on a small sample and compare your results.',
                 'Save a fresh attempt and one correction you made after comparing results.'),
    'Transfer': ('Apply the technique to a fresh case with a new constraint.',
                 'Choose a different case and test a boundary condition.',
                 'Show your result for the new case and explain the effect of the added constraint.'),
    'Review': ('Explain which decisions produced your result and identify one weak point.',
               'Revise an earlier attempt, compare both versions, and document what improved.',
               'Save the before-and-after results and one choice you would apply next time.'),
}
LAB_ORDER = ((1, 'Practice'), (2, 'Transfer'), (0, 'Practice'), (3, 'Transfer'),
             (0, 'Transfer'), (1, 'Transfer'), (2, 'Practice'), (3, 'Practice'),
             (0, 'Review'), (1, 'Review'), (2, 'Review'), (3, 'Review'))


def practice_lab(module, brief, kind):
    lesson, practice, outcome = LABS[kind]
    return {**module, 'title': f"{kind} lab · {module['title']}", 'lesson': f"{module['lesson']} {lesson}",
            'practice': f'{practice} Apply what you learn to this goal: {brief.goal}', 'practiceDone': outcome}


def demo_curriculum(brief):
    topic = 'aws' if is_aws_topic(brief.skill) else next((item for item in CATALOG['topics']
                                                        if re.search(rf'\b{re.escape(item)}\b', brief.skill, re.I)), None)
    if topic:
        modules = CATALOG['topics'][topic]
    else:
        modules = [{**module, **{key: re.sub(r'\{(skill|goal)\}', lambda match: getattr(brief, match[1]), module[key])
                                for key in ('title', 'lesson', 'example', 'practice', 'learnDone', 'practiceDone')}}
                   for module in CATALOG['generic']]
    first, second, third, final = modules
    if topic == 'aws' and (guide := aws_exam_guide(brief)):
        first = {**first, 'learnResources': [guide, *first['learnResources']]}
    if brief.weeks == 1:
        return [first]
    if brief.weeks == 2:
        return [combine(first, second), combine(third, final)]
    if brief.weeks == 3:
        return [first, combine(second, third), final]
    groups = [[first], [second], [third], [final]]
    for index, kind in LAB_ORDER[:brief.weeks - len(groups)]:
        groups[index].append(practice_lab(groups[index][0], brief, kind))
    return [module for group in groups for module in group]


def get_curated_sources(brief):
    return unique_resources(source for module in demo_curriculum(brief)
                            for key in ('learnResources', 'practiceResources') for source in module[key])


def supply_aws_documentation(course):
    """Backfill official links in AWS plans created before the subject was in the catalog."""
    if course['source'] == 'coach' or not is_aws_topic(course.get('skill')):
        return
    base_weeks = [week for week in course['weeks'] if week.get('quiz')]
    brief = Brief.read({**course, 'weeks': len(base_weeks)})
    if course['source'] == 'demo':
        for week, module in zip(base_weeks, demo_curriculum(brief)):
            for session in week['sessions']:
                if session.get('fromQuiz'):
                    continue
                phase = 'practice' if '-practice' in session['id'] else 'learn'
                assigned = session.get('resources', [])
                session['resources'] = unique_resources([*module[f'{phase}Resources'], *assigned])
        return

    research = course.get('research') or {}
    extras = research.get('additionalResources', [])
    links = [*extras, *(source for week in course['weeks'] for session in week['sessions'] for source in session.get('resources', []))]
    if not any(map(is_aws_documentation, links)):
        research['additionalResources'] = unique_resources([*get_curated_sources(brief), *extras])
        if research.get('status') != 'mcp':
            research['status'] = 'curated'
        course['research'] = research
