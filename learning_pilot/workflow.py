from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from secrets import token_urlsafe
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from .agent import (add_review, add_stretch, assemble_course, event, locate_quiz, remember, require_active, score_answers,
                    timestamp, unstarted_questions)
from .assessment import passed_assessment
from .coach import (ACTIONS, coach_passages, coach_payload, coach_response, estimate_material_course,
                    estimate_requests, material_batches, material_curriculum)
from .curriculum import Brief, demo_curriculum, get_curated_sources, parse_date, supply_aws_documentation, valid_text
from .library import reuse_curriculum
from .model import ModelError, research_sources, write_curriculum
from .moderation import ModerationError, moderate_learning_request
from .observability import McpTrace
from .policy import POLICY_VERSION, validate_external_text, validate_learning_content, validate_learning_request
from .usage import UsageMeter, combine_usage


class WorkflowState(TypedDict, total=False):
    operation: str
    course_id: str
    fingerprint: str
    data: dict
    brief: dict
    mode: str
    route: str
    activity: list
    approved: dict
    research_prompt: dict
    sources: list
    modules: list
    research: dict
    source: str
    usage: dict
    trace: dict
    course: dict
    material: dict
    history: list
    evidence: dict
    passages: list
    retrieval: str
    question: str
    turn: dict
    coach_payload: dict
    cost_estimate: dict
    material_batches: list
    coverage: dict
    assessment: dict
    moderation: dict


@dataclass
class WorkflowContext:
    agent: object
    library: object = None
    workspace: str | None = None
    emit: Callable | None = None
    emit_usage: Callable | None = None
    emit_trace: Callable | None = None
    record_usage: Callable | None = None
    approve_cost: Callable | None = None


def thread_config(workspace, course_id):
    return {'configurable': {'thread_id': f'course:{workspace}:{course_id}'}}


def reporter(state, context):
    activity = list(state.get('activity', []))

    def report(tool, title, body, *, memory=None, moderation=None):
        entry = event(tool, title, body, memory=memory)
        if moderation:
            entry['moderation'] = moderation
        activity.append(entry)
        if context.emit:
            context.emit(entry)

    return activity, report


def report_moderation(report, decision):
    title = {'allowed': 'Learning request allowed', 'blocked': 'Learning request blocked',
             'local_only': 'Local safety check passed', 'unavailable': 'AI moderation unavailable'}[decision['status']]
    report('Safety', title, decision['detail'], moderation=decision)


def meter_for(state, context, stage):
    def update(usage):
        if context.record_usage:
            context.record_usage(stage, usage)
        if context.emit_usage:
            context.emit_usage(combine_usage(state.get('usage'), usage))

    return UsageMeter(context.agent.model, update, max_requests=2 if stage == 'research' else 4)


def prepare_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    brief = Brief.read(state['data'])
    mode = state['data'].get('mode', 'ai' if context.agent.model else 'demo')
    if mode not in ('demo', 'ai'):
        raise ValueError('Choose Library First or AI Research.')
    if mode == 'ai' and context.agent.model is None:
        raise ValueError('AI Research requires an OPENAI_API_KEY. Configure the key and restart the server, or select Library First.')
    activity, report = reporter(state, context)
    try:
        decision = moderate_learning_request(context.agent.model, brief.skill, brief.goal)
    except ModerationError as error:
        report_moderation(report, error.decision)
        raise
    report_moderation(report, decision)
    report('Goal', 'Learning goal received', brief.goal, memory=('shortTerm', 'Loaded'))
    if mode == 'ai':
        report('Memory', 'Approved library lookup skipped', 'AI Research was selected to build a fresh course.',
               memory=('semantic', 'Skipped'))
    route = 'research_prompt' if mode == 'ai' else 'lookup' if context.library is not None else 'builtin'
    return {'mode': mode, 'brief': brief.as_json(), 'activity': activity, 'moderation': decision, 'route': route}


def lookup_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    brief = Brief.read(state['brief'])
    activity, report = reporter(state, context)
    report('Memory', 'Checking the approved plan library', f'Looking for a shared curriculum for {brief.skill}.',
           memory=('semantic', 'Read'))
    approved = context.library.find_approved(brief)
    if approved is not None:
        return {'approved': approved, 'activity': activity, 'route': 'reuse'}
    report('Memory', 'No approved plan found', 'The local library has no matching curriculum.',
           memory=('semantic', 'Miss'))
    if context.agent.model is not None:
        return {'activity': activity, 'route': 'research_prompt'}
    return {'activity': activity, 'route': 'builtin'}


def prepare_research_prompt(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    activity, report = reporter(state, runtime.context)
    report('Approval', 'Waiting for research approval',
           'The checkpoint holds the learning brief and next step while you decide.', memory=('scratchpad', 'Paused'))
    return {'activity': activity, 'research_prompt': {'type': 'research_approval', 'token': token_urlsafe(24),
            'policyVersion': POLICY_VERSION,
            'reason': 'library_miss' if state['mode'] == 'demo' else 'fresh_plan'}}


def await_research_approval(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    choice = interrupt(state['research_prompt'])
    if choice not in ('live', 'builtin'):
        raise ValueError('Choose live research or a built-in plan.')
    context = runtime.context
    brief = Brief.read(state['brief'])
    validate_learning_request(brief.skill, brief.goal)
    activity, report = reporter(state, context)
    report('Memory', 'Research decision restored', 'The workflow resumed the same request from its saved brief and approval step.',
           memory=('scratchpad', 'Resumed'))
    if choice == 'live':
        if state['mode'] == 'demo' and context.library is not None:
            report('Memory', 'Rechecking the approved plan library', 'A matching plan may have been approved while this request was paused.',
                   memory=('semantic', 'Read'))
            approved = context.library.find_approved(brief)
            if approved is not None:
                return {'approved': approved, 'activity': activity, 'route': 'reuse'}
        if context.agent.model is None:
            raise ValueError('Configure OpenAI before approving live research.')
        validate_external_text(brief.skill, brief.goal)
        report('Approval', 'Live research approved', 'The learner approved OpenAI and public MCP research for this plan.')
    else:
        report('Approval', 'Built-in plan selected', 'The learner chose to use the local curriculum.')
    return {'activity': activity, 'route': 'research' if choice == 'live' else 'builtin'}


def research_public_sources(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    brief = Brief.read(state['brief'])
    activity, report = reporter(state, context)
    meter = meter_for(state, context, 'research')
    trace = McpTrace(context.emit_trace)
    report('Research', 'Selecting a search provider', 'The agent matches the skill to the MCP tools that cover it.')
    sources = research_sources(meter, brief, trace, context.agent.mcp_gate)
    retrieved = [source for source in sources if source['origin'] != 'Curated']
    if retrieved:
        providers = ', '.join(dict.fromkeys(source['origin'] for source in retrieved))
        report('Research', 'Public sources retrieved', f'Found {len(retrieved)} public candidates through {providers}.')
    elif sources:
        report('Research', 'Curated sources loaded', f'Public search returned no usable links. Loaded {len(sources)} curated sources.')
    else:
        report('Research', 'Search finished', 'No usable public links were found for this brief.')
    return {'sources': sources, 'usage': meter.snapshot(), 'trace': trace.snapshot(), 'activity': activity}


def draft_public_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    brief = Brief.read(state['brief'])
    activity, report = reporter(state, context)
    meter = meter_for(state, context, 'drafting')
    report('Memory', 'Research results loaded for drafting',
           f"The workflow passed {len(state['sources'])} source candidates into the course draft.",
           memory=('scratchpad', 'Read'))
    report('Planning', 'Drafting the course with the model', f'Building {brief.weeks} weeks with a {brief.hours}-hour weekly study budget.')
    try:
        modules, research = write_curriculum(meter, brief, state['sources'], on_batch=lambda first, last: report(
            'Planning', f'Weeks {first}–{last} drafted' if first != last else f'Week {first} drafted',
            f'{last} of {brief.weeks} weeks ready.'))
        result = {'modules': modules, 'research': research, 'source': 'model', 'route': 'schedule'}
    except ModelError:
        if state['mode'] == 'ai':
            raise
        report('Research', 'Live drafting unavailable', 'Using the built-in curriculum for this request.')
        result = {'route': 'builtin'}
    return {**result, 'activity': activity, 'usage': combine_usage(state['usage'], meter.snapshot())}


def use_approved_plan(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    brief = Brief.read(state['brief'])
    approved = state['approved']
    activity, report = reporter(state, runtime.context)
    modules, research = reuse_curriculum(brief, approved)
    validate_learning_content(modules)
    validate_learning_content(research)
    search = 'Local semantic search' if approved.get('semanticMatch') else 'Skill and keyword search'
    report('Memory', 'Approved curriculum loaded',
           f"{search} matched a {approved['weeks']}-week {approved['level'].lower()} curriculum for {brief.skill}. The agent schedules it for this learner with fresh progress.",
           memory=('semantic', 'Hit'))
    return {'modules': modules, 'research': research, 'source': 'library', 'activity': activity}


def use_builtin_plan(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    brief = Brief.read(state['brief'])
    activity, report = reporter(state, runtime.context)
    count = len(get_curated_sources(brief))
    report('Research', 'Checking the sample resource library',
           f'Found {count} curated sources for this skill.' if count else 'This skill uses the general study template.')
    report('Planning', 'Building the course from the built-in curriculum', f'Building {brief.weeks} weeks with a {brief.hours}-hour weekly study budget.')
    return {'modules': demo_curriculum(brief), 'research': None, 'source': 'demo', 'activity': activity}


def schedule_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    activity, report = reporter(state, runtime.context)
    course = assemble_course(Brief.read(state['brief']), state['modules'], state['source'], state['research'], state['course_id'])
    course['generationMode'] = state['mode']
    course['moderation'] = state.get('moderation')
    if state.get('usage') is not None:
        course['usage'] = state['usage']
        course['mcpTrace'] = state['trace']
    report('Scheduling', 'Study deadlines assigned',
           f"Used the current brief to schedule {len(course['weeks'])} weeks at {course['hours']} hours per week. Each week starts with lessons on Day 1, practice on Day 4, and an assessment by Day 7.",
           memory=('shortTerm', 'Used'))
    if state['source'] == 'model' and runtime.context.library is not None and state['research']['status'] == 'mcp':
        course['approval'] = {'status': 'pending'}
        course['draftModules'] = state['modules']
        report('Memory', 'Study plan ready for review',
               'The workflow pauses before adding the draft to the shared curriculum library.',
               memory=('scratchpad', 'Paused'))
    course['activity'] = activity
    return {'course': course}


def save_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    course = state['course']
    if context.workspace is None:
        return {'course': course}
    saved = event('Memory', 'Course saved', 'The plan and its sources are stored in the selected learner profile.',
                  memory=('longTerm', 'Saved'))
    remember(course, saved)
    context.library.insert(context.workspace, [course])
    if context.emit:
        context.emit(saved)
    return {'course': context.library.get(context.workspace, course['id'])}


def review_draft(state: WorkflowState):
    approved = interrupt({'type': 'draft_review', 'courseId': state['course_id']})
    if approved is not True:
        raise ValueError('Choose Approve and share plan to publish this curriculum.')
    return {}


def publish_draft(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    return {'course': context.library.approve_plan(context.workspace, state['course_id'])}


def course_workflow(checkpointer):
    graph = StateGraph(WorkflowState, context_schema=WorkflowContext)
    graph.add_node('prepare_course', prepare_course)
    graph.add_node('lookup_approved_curriculum', lookup_course)
    graph.add_node('prepare_research_prompt', prepare_research_prompt)
    graph.add_node('await_research_approval', await_research_approval)
    graph.add_node('research_public_sources', research_public_sources)
    graph.add_node('draft_course', draft_public_course)
    graph.add_node('reuse_approved_curriculum', use_approved_plan)
    graph.add_node('use_builtin_curriculum', use_builtin_plan)
    graph.add_node('schedule_course', schedule_course)
    graph.add_node('save_course', save_course)
    graph.add_node('await_draft_review', review_draft)
    graph.add_node('publish_approved_curriculum', publish_draft)
    graph.add_conditional_edges(START, lambda state: state.get('operation', 'generate'),
                                {'generate': 'prepare_course', 'review': 'await_draft_review'})
    graph.add_conditional_edges('prepare_course', lambda state: state['route'], {
        'lookup': 'lookup_approved_curriculum', 'research_prompt': 'prepare_research_prompt', 'builtin': 'use_builtin_curriculum',
    })
    graph.add_conditional_edges('lookup_approved_curriculum', lambda state: state['route'], {
        'reuse': 'reuse_approved_curriculum', 'research_prompt': 'prepare_research_prompt', 'builtin': 'use_builtin_curriculum',
    })
    graph.add_edge('prepare_research_prompt', 'await_research_approval')
    graph.add_conditional_edges('await_research_approval', lambda state: state['route'],
                                {'research': 'research_public_sources', 'builtin': 'use_builtin_curriculum',
                                 'reuse': 'reuse_approved_curriculum'})
    graph.add_edge('research_public_sources', 'draft_course')
    graph.add_conditional_edges('draft_course', lambda state: state['route'],
                                {'schedule': 'schedule_course', 'builtin': 'use_builtin_curriculum'})
    for node in ('reuse_approved_curriculum', 'use_builtin_curriculum'):
        graph.add_edge(node, 'schedule_course')
    graph.add_edge('schedule_course', 'save_course')
    graph.add_conditional_edges('save_course', lambda state: state['course'].get('approval', {}).get('status'),
                                {'pending': 'await_draft_review', None: END, 'approved': END})
    graph.add_edge('await_draft_review', 'publish_approved_curriculum')
    graph.add_edge('publish_approved_curriculum', END)
    return graph.compile(checkpointer=checkpointer, name='Learning Pilot course workflow')


def prepare_coach_turn(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    agent = runtime.context.agent
    data = state['data']
    question = data.get('question', '')
    if not isinstance(question, str) or not isinstance(data.get('action'), str):
        raise ValueError('Choose a coach action and enter a text question.')
    question = question.strip()
    if data['action'] not in ACTIONS:
        raise ValueError('Choose a coach action.')
    if data['action'] == 'answer' and not valid_text(question, 1000):
        raise ValueError('Enter a question of up to 1,000 characters.')
    if question and not valid_text(question, 1000):
        raise ValueError('Keep your request within 1,000 characters.')
    agent.require_coach_access(data)
    decision = moderate_learning_request(agent.model, question)
    return {'question': question, 'moderation': decision,
            'evidence': agent.coach_evidence(state.get('course'), state['history'])}


def retrieve_material_passages(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    material = state['material']

    def rank_semantic(query):
        if context.library is not None and context.workspace is not None:
            return context.library.material_similarity(context.workspace, material, query)
        return None

    passages, retrieval = coach_passages(material, state['data']['action'], state['question'],
                                         state['history'], state['evidence'], rank_semantic)
    validate_learning_content(passages)
    return {'passages': passages, 'retrieval': retrieval}


def cost_review(estimate, context):
    if (limit := context.agent.coach_cost_limit) is not None:
        estimated = estimate['estimatedCostUsd']
        if estimated is None:
            raise ValueError('This model has no price in the local rate table. The Coach cost limit cannot be checked.')
        if Decimal(estimated) > limit:
            raise ValueError(f'The estimated cost exceeds the local ${limit:f} Coach limit. Try a shorter request.')
    approved = context.approve_cost is not None and context.approve_cost(estimate)
    return {'cost_estimate': estimate, 'route': 'approved' if approved else 'preview'}


def review_coach_cost(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    payload = coach_payload(state['material'], state['data']['action'], state['question'],
                            state['history'], state['evidence'], state['passages'])
    estimate = estimate_requests(context.agent.model.model, [payload])
    return {'coach_payload': payload, **cost_review(estimate, context)}


def answer_from_material(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    turn = coach_response(context.agent.model, state['material'], state['data']['action'],
                          state['question'], state['passages'], state['coach_payload'], state['retrieval'],
                          context.emit_usage)
    return {'turn': {**turn, 'moderation': state['moderation']}}


def prepare_material_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    brief = Brief.read(state['data'])
    context = runtime.context
    context.agent.require_coach_access(state['data'])
    decision = moderate_learning_request(context.agent.model, brief.skill, brief.goal)
    batches = material_batches(state['material'], brief)
    validate_learning_content(batches)
    activity, report = reporter(state, context)
    report_moderation(report, decision)
    report('Reading', 'Document organized into weekly readings',
           f"Selected passages from {state['material']['name']} for {brief.weeks} weeks.")
    return {'brief': brief.as_json(), 'moderation': decision, 'material_batches': batches, 'activity': activity}


def review_material_course_cost(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    estimate = estimate_material_course(context.agent.model.model, state['material'], Brief.read(state['brief']),
                                        state['material_batches'])
    return cost_review(estimate, context)


def draft_material_course(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    context = runtime.context
    activity, report = reporter(state, context)
    modules, usage, coverage = material_curriculum(
        context.agent.model, state['material'], Brief.read(state['brief']), state['material_batches'],
        lambda first, last: report('Planning', 'Study modules drafted', f'Completed weeks {first} through {last}.'),
        on_usage=context.emit_usage, on_repair=lambda first, last: report(
            'Verification', 'Revising a draft after validation', f'One revision for weeks {first} through {last}.'))
    return {'modules': modules, 'usage': usage, 'coverage': coverage, 'activity': activity}


def schedule_material_course(state: WorkflowState):
    material = state['material']
    course = assemble_course(Brief.read(state['brief']), state['modules'], 'coach', None, state['course_id'])
    course.update(materialId=material['id'], materialName=material['name'], materialCoverage=state['coverage'],
                  generationMode='ai', usage=state['usage'], activity=list(state['activity']), moderation=state['moderation'])
    remember(course, event('Scheduling', 'Study plan saved', 'Lessons and quizzes are ready in your workspace.'))
    return {'course': course}


def record_study_session(state: WorkflowState, runtime: Runtime[WorkflowContext]):
    runtime.context.agent.record_session(state['course'], state['data']['sessionId'], state['data']['complete'])
    return {}


def grade_assessment(state: WorkflowState):
    course, data = state['course'], state['data']
    require_active(course)
    if any(attempt.get('requestId') == data['requestId'] for attempt in course['attempts']):
        return {'route': 'done'}
    index, quiz = locate_quiz(course, data['quizId'])
    prior = [attempt for attempt in course['attempts'] if attempt['quizId'] == quiz['id']]
    if any(passed_assessment(attempt['correct'], attempt['total']) for attempt in prior):
        raise ValueError('You have already passed this assessment.')
    review_id = prior[-1].get('reviewSessionId') if prior else None
    if review_id and review_id not in course['completed']:
        raise ValueError('Complete the review in this assessment’s week before retaking it.')
    questions = quiz['questions'] if prior else unstarted_questions(course['weeks'][index])
    missed = score_answers(questions, data['answers'])
    study_date = parse_date(data['today']) if data['today'] is not None else date.today()
    quiz['questions'] = questions
    total = len(questions)
    return {'route': 'adapt', 'assessment': {'index': index, 'missed': missed, 'date': study_date,
                                            'total': total, 'firstAttempt': not prior, 'minutes': quiz['minutes']}}


def adapt_study_plan(state: WorkflowState):
    course, data, result = state['course'], state['data'], state['assessment']
    supply_aws_documentation(course)
    correct = result['total'] - len(result['missed'])
    percent = int(correct / result['total'] * 100 + .5)
    passed = passed_assessment(correct, result['total'])
    if not passed:
        adaptation = add_review(course, result['index'], result['missed'])
    elif not result['missed'] and result['firstAttempt']:
        adaptation = {'change': add_stretch(course, result['index'], result['date'])}
    else:
        adaptation = {'change': 'Passed. Your weekly assessment is complete.'}
    course['attempts'].append({'quizId': data['quizId'], 'requestId': data['requestId'], 'answers': data['answers'],
                               'correct': correct, 'total': result['total'], 'percent': percent, 'passed': passed,
                               'date': timestamp(), 'minutes': result['minutes'], **adaptation})
    outcome = 'Passed' if passed else 'Review required'
    remember(course, event('Assessment', 'Assessment graded', f"{outcome} · {correct} of {result['total']} correct ({percent}%).",
                           memory=('episodic', 'Saved')))
    remember(course, event('Adaptation', 'Study plan reviewed', adaptation['change'], memory=('episodic', 'Used')))
    return {}


def interaction_workflow():
    graph = StateGraph(WorkflowState, context_schema=WorkflowContext)
    graph.add_node('prepare_coach_turn', prepare_coach_turn)
    graph.add_node('retrieve_material_passages', retrieve_material_passages)
    graph.add_node('review_coach_cost', review_coach_cost)
    graph.add_node('answer_from_material', answer_from_material)
    graph.add_node('prepare_material_course', prepare_material_course)
    graph.add_node('review_material_course_cost', review_material_course_cost)
    graph.add_node('draft_material_course', draft_material_course)
    graph.add_node('schedule_material_course', schedule_material_course)
    graph.add_node('record_study_session', record_study_session)
    graph.add_node('grade_assessment', grade_assessment)
    graph.add_node('adapt_study_plan', adapt_study_plan)
    graph.add_conditional_edges(START, lambda state: state['operation'], {
        'coach': 'prepare_coach_turn', 'material': 'prepare_material_course',
        'track': 'record_study_session', 'assess': 'grade_assessment',
    })
    graph.add_edge('prepare_coach_turn', 'retrieve_material_passages')
    graph.add_edge('retrieve_material_passages', 'review_coach_cost')
    graph.add_conditional_edges('review_coach_cost', lambda state: state['route'],
                                {'preview': END, 'approved': 'answer_from_material'})
    graph.add_edge('prepare_material_course', 'review_material_course_cost')
    graph.add_conditional_edges('review_material_course_cost', lambda state: state['route'],
                                {'preview': END, 'approved': 'draft_material_course'})
    graph.add_edge('draft_material_course', 'schedule_material_course')
    graph.add_conditional_edges('grade_assessment', lambda state: state['route'], {'done': END, 'adapt': 'adapt_study_plan'})
    for node in ('answer_from_material', 'schedule_material_course', 'record_study_session', 'adapt_study_plan'):
        graph.add_edge(node, END)
    return graph.compile(name='Learning Pilot study and coach workflow')
