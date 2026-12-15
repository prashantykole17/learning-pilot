from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .agent import LearningAgent, assemble_course, present_course, progress
from .curriculum import Brief, CATALOG, demo_curriculum
from .store import CourseStore
from .workflow import WorkflowContext, course_workflow, thread_config


class OfflineModel:
    def request(self, *args, **kwargs):
        raise RuntimeError('The memory demo runs without external calls.')


def run_memory_demo(encoder=None):
    # This demonstration never uses the server's model or writes to the learner database.
    with TemporaryDirectory(prefix='learning-pilot-memory-') as directory:
        root = Path(directory)
        store = CourseStore(root / 'profiles.sqlite3', encoder)
        browser = str(uuid4())
        store.profile_id(browser, browser)
        avery = store.save_profile(browser, 'Avery', browser)['id']
        robin = store.save_profile(browser, 'Robin')['id']
        agent = LearningAgent(OfflineModel())
        request = {**CATALOG['examples'][0], 'mode': 'demo', 'level': 'Beginner', 'weeks': 2, 'hours': 3}
        course_id = str(uuid4())
        config = thread_config(avery, course_id)
        context = WorkflowContext(agent, library=store, workspace=avery)
        path = root / 'workflow.sqlite3'

        with closing(connect(path, check_same_thread=False)) as conn:
            graph = course_workflow(SqliteSaver(conn))
            working_brief = None
            for state in graph.stream({'data': request, 'course_id': course_id}, config, context=context,
                                      stream_mode='values', durability='sync'):
                if working_brief is None and 'brief' in state:
                    working_brief = state['brief']
            paused = graph.get_state(config)
            pending = paused.interrupts[0].value

        with closing(connect(path, check_same_thread=False)) as conn:
            graph = course_workflow(SqliteSaver(conn))
            restored = graph.get_state(config)
            resumed = graph.invoke(Command(resume='builtin'), config, context=context)['course']
            scratchpad = {'storedGoal': restored.values['brief']['goal'], 'mode': restored.values['mode'],
                          'pendingNode': restored.next[0], 'reason': pending['reason'],
                          'sameRequest': resumed['id'] == course_id,
                          'sameCheckpoint': restored.config['configurable']['checkpoint_id']
                          == paused.config['configurable']['checkpoint_id'], 'resumedAs': resumed['source']}

            first = resumed['weeks'][0]
            store.update(avery, course_id, lambda course: agent.track(course, first['sessions'][0]['id'], True))
            answers = [question['correct'] for question in first['quiz']['questions']]
            for i, question in enumerate(first['quiz']['questions'][:len(answers) // 2]):
                answers[i] = (answers[i] + 1) % len(question['options'])
            store.update(avery, course_id, lambda course: agent.assess(course, first['quiz']['id'], answers, str(uuid4())))
            reopened = CourseStore(store.path, encoder)
            graded = reopened.get(avery, course_id)
            assessed = present_course(graded)
            followup = next(session for week in assessed['weeks'] for session in week['sessions'] if session.get('fromQuiz'))
            recalled = agent.coach_evidence(graded, [])
            episode = {'assessment': first['title'], 'score': recalled['latestCourseScore'],
                       'missedConcepts': recalled['missedConcepts'], 'scheduledSession': followup['title'],
                       'studyDay': followup['dueDay']}

            # Use a sample draft with simulated public-source provenance to exercise the real publication path.
            brief = Brief.read(request)
            modules = demo_curriculum(brief)
            draft = assemble_course(brief, modules, 'model', {'status': 'mcp', 'additionalResources': []}, str(uuid4()))
            draft.update(approval={'status': 'pending'}, draftModules=modules, generationMode='ai')
            store.insert(avery, [draft])
            review = thread_config(avery, draft['id'])
            graph.invoke({'operation': 'review', 'course_id': draft['id']}, review, context=context)
            approved = graph.invoke(Command(resume=True), review, context=context)['course']

            saved = {'learner': 'Avery', 'completedSessions': progress(graded)['done'],
                     'savedAssessments': len(graded['attempts']), 'robinCoursesBeforeReuse': len(reopened.list_courses(robin))}
            robin_id = str(uuid4())
            robin_request = {**request, 'goal': 'Read a CSV of expenses and summarize spending by category.', 'hours': 5}
            recalled_plan = graph.invoke({'data': robin_request, 'course_id': robin_id}, thread_config(robin, robin_id),
                                         context=WorkflowContext(agent, library=reopened, workspace=robin))['course']
            match = next(entry['body'] for entry in recalled_plan['activity'] if entry['title'] == 'Approved curriculum loaded')
            shared = {'approvedBy': 'Avery', 'reusedBy': 'Robin', 'approval': approved['approval']['status'],
                      'source': recalled_plan['source'], 'firstWeek': recalled_plan['weeks'][0]['title'],
                      'weeklyHours': recalled_plan['hours'], 'goal': recalled_plan['goal'],
                      'completedSessions': progress(recalled_plan)['done'], 'savedAssessments': len(recalled_plan['attempts']),
                      'match': match}
        return {'shortTerm': working_brief, 'scratchpad': scratchpad, 'episodic': episode, 'longTerm': saved,
                'semantic': shared, 'externalCalls': 0}
