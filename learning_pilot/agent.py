from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .assessment import MIN_QUESTIONS, PASS_PERCENT, assessment_questions, passed_assessment
from .curriculum import supply_aws_documentation, unique_resources
from .policy import McpGate


STUDY_STEPS = {
    'learn': ['Read the concept and any assigned resources.', 'Work through the example, then explain the key idea in your own words.'],
    'practice': ['Attempt the exercise independently.', 'Check the result against the completion criterion and save your work.'],
}
EXPERIENCE = {
    'Beginner': 'Work through one small case with notes, then repeat it on your own.',
    'Intermediate': 'Work independently and explain one choice you made.',
    'Advanced': 'Add a realistic constraint and justify the trade-offs in your approach.',
}
MAX_STUDY_BLOCK_MINUTES = 8 * 60


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def event(tool, title, body, *, memory=None):
    entry = {'tool': tool, 'title': title, 'body': body, 'at': timestamp()}
    if memory:
        kind, action = memory
        entry['memory'] = {'kind': kind, 'action': action}
    return entry


def remember(course, entry):
    course['activity'] = [*course.get('activity', [])[-59:], entry]


def core_details(module, phase):
    return {'day': 1 if phase == 'learn' else 4, 'steps': module.get(f'{phase}Steps', STUDY_STEPS[phase]),
            'doneWhen': module.get(f'{phase}Done', 'Save your work and explain how it meets the session goal.'),
            'resources': module.get(f'{phase}Resources', []),
            **({'references': module[f'{phase}References']} if module.get(f'{phase}References') else {})}


def study_blocks(session):
    count = (session['minutes'] + MAX_STUDY_BLOCK_MINUTES - 1) // MAX_STUDY_BLOCK_MINUTES
    if count == 1:
        return [session]
    minutes, remainder = divmod(session['minutes'], count)
    learning = session['day'] == 1
    first_milestone = 'Record an annotated first pass through the example.' if learning else 'Save a first pass at the weekly exercise.'
    blocks = [{**session, 'minutes': minutes + int(remainder > 0), 'doneWhen': first_milestone}]
    for offset in range(1, count):
        last = offset == count - 1
        if learning:
            title = 'Rework the example independently'
            content = 'Recreate the worked example from your notes, vary one input or constraint, and explain what changes.'
        else:
            title = 'Verify and finish the exercise' if last else 'Extend your first attempt'
            content = ('Test your work on a fresh case, fix one weakness, and save the final result.' if last
                       else 'Add a realistic case or constraint to your first attempt. Compare the new result with your first pass.')
        blocks.append({'id': f"{session['id']}-{offset + 1}", 'title': title, 'day': session['day'] + offset,
                       'minutes': minutes + int(offset < remainder), 'content': content,
                       'doneWhen': session['doneWhen'] if last else 'Save the updated attempt and the result of your comparison.'})
    return blocks


def assemble_course(brief, modules, source, research, course_id):
    budget = brief.hours * 60
    learn_minutes = ((budget * 40 // 100 + 2) // 5) * 5
    weeks = []
    for number, module in enumerate(modules, 1):
        week_id = f'week-{number}'
        questions = assessment_questions(module)
        assessment_minutes = 2 * len(questions)
        practice_text = module['practice']
        if source in ('demo', 'library'):
            practice_text += f'\n\n{EXPERIENCE[brief.level]}'
        weeks.append({
            'id': week_id, 'title': module['title'], 'outcome': module.get('outcome', module['practiceDone']),
            'sessions': [
                *study_blocks({'id': f'{week_id}-learn', 'title': f"Learn · {module['title']}" if source == 'coach' else 'Study the worked example', 'minutes': learn_minutes,
                               'content': module['lesson'], 'example': module['example'], **core_details(module, 'learn')}),
                *study_blocks({'id': f'{week_id}-practice', 'title': f"Practice · {module['title']}" if source == 'coach' else 'Apply it to your goal', 'minutes': budget - learn_minutes - assessment_minutes,
                               'content': f'{practice_text}\n\nGoal: {brief.goal}', **core_details(module, 'practice')}),
            ],
            'quiz': {'id': week_id, 'questions': questions, 'minutes': assessment_minutes},
        })
    return {**brief.as_json(), 'id': course_id, 'source': source, 'research': research, 'scheduleVersion': 1,
            'weeks': weeks, 'completed': {}, 'attempts': [], 'activity': []}


def study_day(course, week_index, day_in_week):
    return course['weeks'][week_index].get('startDay', week_index * 7 + 1) + day_in_week - 1


def deadline(course, index, day_in_week):
    day = study_day(course, index, day_in_week)
    start = course.get('startDate')
    due = date.fromisoformat(start) + timedelta(days=day - 1) if start else None
    return {'dueDay': day, 'dueDate': due.isoformat() if due else None}


def unstarted_questions(week):
    quiz = week['quiz']
    if len(quiz['questions']) >= MIN_QUESTIONS:
        return quiz['questions']
    sessions = [session for session in week['sessions'] if not session.get('fromQuiz')]
    lesson = next((session for session in sessions if session.get('day', 1) == 1), {})
    practice = next((session for session in sessions if session.get('day') == 4), {})
    return assessment_questions({
        'title': week['title'], 'questions': quiz['questions'],
        'learnDone': lesson.get('doneWhen') or 'Explain the worked example in your own words.',
        'practiceDone': practice.get('doneWhen') or week.get('outcome') or 'Save and verify the result of your exercise.',
        'practice': practice.get('content') or 'Repeat the exercise on a new case and compare the result.',
        'practiceSteps': practice.get('steps'),
    })


def week_progress(week, completed, attempts):
    sessions = week['sessions']
    done = [session for session in sessions if session['id'] in completed]
    total = len(sessions)
    planned = sum(session['minutes'] for session in sessions)
    logged = sum(completed[session['id']].get('minutes', session['minutes']) for session in done)
    count = len(done)
    if quiz := week.get('quiz'):
        total += 1
        quiz_attempts = [attempt for attempt in attempts if attempt['quizId'] == quiz['id']]
        passed = any(passed_assessment(attempt['correct'], attempt['total']) for attempt in quiz_attempts)
        count += int(passed)
        planned += quiz['minutes'] + sum(attempt.get('retryMinutes', 0) for attempt in quiz_attempts)
        # Legacy attempts did not record individual time. Count the original
        # assessment slot once if one of those attempts passed.
        logged += sum(attempt.get('minutes', 0) for attempt in quiz_attempts)
        if any('minutes' not in attempt and passed_assessment(attempt['correct'], attempt['total'])
               for attempt in quiz_attempts):
            logged += quiz['minutes']
    return {'total': total, 'done': count, 'plannedMinutes': planned, 'minutes': logged}


def progress(course):
    weeks = [week_progress(week, course['completed'], course['attempts']) for week in course['weeks']]
    status = {key: sum(week[key] for week in weeks) for key in ('total', 'done', 'plannedMinutes', 'minutes')}
    status['percent'] = int(status['done'] / status['total'] * 100 + .5) if status['total'] else 0
    status['latest'] = course['attempts'][-1] if course['attempts'] else None
    return status


def present_course(course):
    result = deepcopy({key: value for key, value in course.items() if key != 'draftModules'})
    supply_aws_documentation(result)
    for attempt in result['attempts']:
        attempt['passed'] = passed_assessment(attempt['correct'], attempt['total'])
    result['progress'] = progress(result)
    next_task = None
    for index, week in enumerate(result['weeks']):
        summary = week_progress(week, result['completed'], result['attempts'])
        week.update(plannedMinutes=summary['plannedMinutes'], complete=summary['done'] == summary['total'])
        for session in week['sessions']:
            session.update(deadline(result, index, session.get('day', 1)))
            if not next_task and session['id'] not in result['completed']:
                next_task = {'kind': 'session', 'id': session['id'], 'title': session['title'], 'dueDay': session['dueDay']}
        if quiz := week.get('quiz'):
            quiz.update(deadline(result, index, 7))
            attempts = [attempt for attempt in result['attempts'] if attempt['quizId'] == quiz['id']]
            passed = any(attempt['passed'] for attempt in attempts)
            review_id = attempts[-1].get('reviewSessionId') if attempts else None
            quiz.update(status='passed' if passed else 'retry' if attempts else 'pending', passPercent=PASS_PERCENT,
                        pendingReviewId=review_id if not passed and review_id not in result['completed'] else None)
            if not next_task and not passed:
                title = 'Retake the weekly assessment' if attempts else 'Take the weekly assessment'
                next_task = {'kind': 'assessment', 'id': quiz['id'], 'title': title, 'dueDay': quiz['dueDay'],
                             'retry': bool(attempts)}
            if not attempts:
                quiz['questions'] = [{'prompt': question['prompt'], 'options': question['options']}
                                     for question in unstarted_questions(week)]
    result['nextTask'] = next_task
    return result


def require_active(course):
    if course.get('approval', {}).get('status') == 'pending':
        raise ValueError('Approve the study plan before starting a session or assessment.')


def locate_quiz(course, quiz_id):
    for index, week in enumerate(course['weeks']):
        if (week.get('quiz') or {}).get('id') == quiz_id:
            return index, week['quiz']
    raise ValueError('Choose an assessment in this course.')


def score_answers(questions, answers):
    if (not isinstance(answers, list) or len(answers) != len(questions)
            or any(type(answer) is not int or not 0 <= answer < len(question['options'])
                   for question, answer in zip(questions, answers))):
        raise ValueError('Choose a valid answer for each question before submitting.')
    return [question for question, answer in zip(questions, answers) if answer != question['correct']]


def review_details(course, assessed_week, missed):
    concepts = ', '.join(dict.fromkeys(question['concept'] for question in missed))
    resources = unique_resources(source for session in assessed_week['sessions'] if not session.get('fromQuiz')
                                 for source in session.get('resources', []))
    references = {(item['id'], item['excerpt']): item for session in assessed_week['sessions'] if not session.get('fromQuiz')
                  for item in session.get('references', [])}
    readings = {'resources': resources, **({'references': list(references.values())} if references else {})}
    if missed:
        explanations = '\n\n'.join(f"Revisit: {question['prompt']}\n{question['explanation']}" for question in missed)
        return {'title': f'Review · {concepts}', 'content': f'{explanations}\n\nWrite a fresh example before retaking the assessment.',
                'steps': ['Review each explanation and revisit the supporting lesson.', 'Try a new example before retaking the assessment.'],
                'doneWhen': 'Solve a fresh example of the missed concept and explain your reasoning.', **readings}, f'review for {concepts}'
    return {'title': 'Stretch practice · try a new case',
            'content': f"Apply this week's concepts to a fresh case that brings you closer to your goal. Add one new constraint and check your work.\n\nGoal: {course['goal']}",
            'steps': ['Choose a case with a new constraint.', 'Check the outcome and explain how you adapted.'],
            'doneWhen': 'Save your result and explain one trade-off caused by the new constraint.', **readings}, 'stretch practice'


def stretch_slot(course, quiz_index, today):
    start_date = course.get('startDate')
    current_day = max(1, (today - date.fromisoformat(start_date)).days + 1) if start_date else 1
    for index in range(quiz_index + 1, len(course['weeks'])):
        week = course['weeks'][index]
        for position, session in enumerate(week['sessions']):
            if (session['id'] not in course['completed'] and not session.get('fromQuiz') and session['minutes'] >= 25
                    and study_day(course, index, session.get('day', 1)) >= current_day):
                minutes = min(30, session['minutes'] - 15)
                session['minutes'] -= minutes
                return index, position, minutes, session.get('day', 1)
    index = len(course['weeks'])
    start_day = max(study_day(course, index - 1, 7) + 1, current_day)
    course['weeks'].append({'id': str(uuid4()), 'title': 'Assessment follow-up', 'startDay': start_day, 'sessions': []})
    return index, 0, 30, 1


def add_review(course, quiz_index, missed):
    assessed = course['weeks'][quiz_index]
    details, action = review_details(course, assessed, missed)
    minutes = min(45, max(15, 10 * len({question['concept'] for question in missed})))
    review_id = str(uuid4())
    quiz = assessed['quiz']
    assessed['sessions'].append({'id': review_id, **details, 'minutes': minutes, 'day': 7, 'fromQuiz': quiz['id']})
    retry_minutes = quiz['minutes']
    change = (f'Added {minutes} minutes of {action} and {retry_minutes} minutes for a retake to '
              f'Week {quiz_index + 1} (Day {study_day(course, quiz_index, 7)}). '
              'Complete the review before retaking the assessment.')
    return {'change': change, 'reviewSessionId': review_id, 'retryMinutes': retry_minutes}


def add_stretch(course, quiz_index, today):
    assessed = course['weeks'][quiz_index]
    details, action = review_details(course, assessed, [])
    index, position, minutes, day = stretch_slot(course, quiz_index, today)
    course['weeks'][index]['sessions'].insert(position, {'id': str(uuid4()), **details, 'minutes': minutes,
                                                        'day': day, 'fromQuiz': assessed['quiz']['id']})
    return f'Passed. Added {minutes} minutes of {action} on Day {study_day(course, index, day)} (Week {index + 1}).'


class ResearchApprovalRequired(Exception):
    def __init__(self, reason):
        self.reason = reason


class ApprovedPlanUnavailable(ValueError):
    pass


class LearningAgent:
    """One learner-facing agent with LangGraph course and study workflows."""

    def __init__(self, model=None, *, disabled_mcp=(), coach_cost_limit=None):
        from .workflow import course_workflow, interaction_workflow

        self.model = model
        self.mcp_gate = McpGate(disabled_mcp)
        self.coach_cost_limit = coach_cost_limit
        self.course_graph = course_workflow(InMemorySaver())
        self.study_graph = interaction_workflow()

    def require_coach_access(self, data):
        if self.model is None:
            raise ValueError('Configure OpenAI to use the AI Learning Coach.')
        if data.get('allowAI') is not True:
            raise ValueError('Allow sending selected excerpts to OpenAI before continuing.')

    def coach_turn(self, data, material, history, course, approve_cost, on_usage=None, *, library=None, workspace=None):
        from .workflow import WorkflowContext

        result = self.study_graph.invoke({'operation': 'coach', 'data': data, 'material': material,
                                          'history': history, 'course': course},
                                         context=WorkflowContext(self, library=library, workspace=workspace,
                                                                 emit_usage=on_usage, approve_cost=approve_cost))
        return {'turn': result['turn']} if 'turn' in result else {
            'costEstimate': result['cost_estimate'], 'moderation': result['moderation']}

    @staticmethod
    def coach_evidence(course, history):
        evidence = {}
        missed = []
        if course:
            status = progress(course)
            evidence['sessions'] = {key: status[key] for key in ('done', 'total')}
            attempt = course['attempts'][-1] if course['attempts'] else None
            if attempt:
                _, quiz = locate_quiz(course, attempt['quizId'])
                missed.extend(item['concept'] for item in score_answers(quiz['questions'], attempt['answers']))
                evidence['latestCourseScore'] = attempt['percent']
        quiz_turn = next((turn for turn in reversed(history) if turn.get('attempt')), None)
        if quiz_turn:
            evidence['latestCoachScore'] = quiz_turn['attempt']['percent']
            missed.extend(item['concept'] for item in score_answers(quiz_turn['questions'], quiz_turn['attempt']['answers']))
        evidence['missedConcepts'] = list(dict.fromkeys(missed))
        return evidence

    def generate_material_course(self, data, course_id, material, approve_cost, on_usage=None):
        from .workflow import WorkflowContext

        result = self.study_graph.invoke({'operation': 'material', 'data': data, 'material': material, 'course_id': course_id},
                                         context=WorkflowContext(self, emit_usage=on_usage, approve_cost=approve_cost))
        return {'course': result['course']} if 'course' in result else {
            'costEstimate': result['cost_estimate'], 'moderation': result['moderation']}

    def generate(self, data, course_id, emit, emit_usage=None, emit_trace=None, library=None, research_choice=None):
        from .workflow import WorkflowContext, thread_config

        scope = thread_config('direct', str(uuid4()))
        context = WorkflowContext(self, library=library, emit=emit, emit_usage=emit_usage, emit_trace=emit_trace)
        try:
            result = self.course_graph.invoke({'data': data, 'course_id': course_id}, scope, context=context)
            if 'course' not in result:
                if research_choice is None:
                    raise ResearchApprovalRequired(result['research_prompt']['reason'])
                result = self.course_graph.invoke(Command(resume=research_choice), scope, context=context)
            return result['course']
        finally:
            self.course_graph.checkpointer.delete_thread(scope['configurable']['thread_id'])

    def track(self, course, session_id, complete):
        from .workflow import WorkflowContext

        self.study_graph.invoke({'operation': 'track', 'course': course,
                                 'data': {'sessionId': session_id, 'complete': complete}},
                                context=WorkflowContext(self))

    @staticmethod
    def record_session(course, session_id, complete):
        require_active(course)
        if type(complete) is not bool:
            raise ValueError('Choose whether the session is complete.')
        session = next((session for week in course['weeks'] for session in week['sessions'] if session['id'] == session_id), None)
        if not session:
            raise ValueError('Choose a study session in this course.')
        stored = course['completed']
        if complete and session_id not in stored:
            stored[session_id] = {'date': timestamp(), 'minutes': session['minutes']}
            remember(course, event('Progress', 'Study session completed', f"{session['title']} · {session['minutes']} min logged.",
                                   memory=('longTerm', 'Saved')))
        elif not complete and session_id in stored:
            del stored[session_id]
            remember(course, event('Progress', 'Completion removed', session['title'], memory=('longTerm', 'Updated')))

    def assess(self, course, quiz_id, answers, request_id, today=None):
        from .workflow import WorkflowContext

        self.study_graph.invoke({'operation': 'assess', 'course': course,
                                 'data': {'quizId': quiz_id, 'answers': answers, 'requestId': request_id, 'today': today}},
                                context=WorkflowContext(self))
