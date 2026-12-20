import argparse
import errno
import json
import logging
import os
import re
import sqlite3
import sys
import warnings
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from getpass import GetPassWarning, getpass
from hashlib import sha256
from hmac import compare_digest, digest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_bytes
from threading import Lock
from urllib.parse import urlsplit

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .agent import ApprovedPlanUnavailable, LearningAgent, event, present_course
from .coach import present_turn
from .curriculum import CATALOG, DURATIONS, LEVELS, WEEKLY_HOURS
from .embeddings import load_local_encoder
from .materials import MAX_UPLOAD_JSON, read_material
from .memory_demo import run_memory_demo
from .migration import import_legacy, uuid_string
from .model import LearningIntentError, ModelError, ResponsesClient
from .moderation import ModerationError
from .policy import LearningSafetyError, POLICY_VERSION
from .store import CourseStore
from .workflow import WorkflowContext, course_workflow, thread_config


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / 'dist'
ASSETS = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/index.html': ('index.html', 'text/html; charset=utf-8'),
    '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    '/evaluations.js': ('evaluations.js', 'text/javascript; charset=utf-8'),
    '/coach.js': ('coach.js', 'text/javascript; charset=utf-8'),
    '/memory.js': ('memory.js', 'text/javascript; charset=utf-8'),
    '/styles.css': ('styles.css', 'text/css; charset=utf-8'),
    '/hero.png': ('hero.png', 'image/png'),
}
MUTATION_ROUTE = re.compile(r'/api/courses/([a-f0-9-]{36})/(sessions|assessments)/([A-Za-z0-9-]{1,80})')
APPROVAL_ROUTE = re.compile(r'/api/courses/([a-f0-9-]{36})/approve')
RESEARCH_CANCEL_ROUTE = re.compile(r'/api/courses/([a-f0-9-]{36})/cancel-research')
COACH_ROUTE = re.compile(r'/api/coach/materials/([a-f0-9-]{36})(?:/(turns|course|remove|quiz/([a-f0-9-]{36})))?')
def research_fingerprint(data):
    brief = {key: value for key, value in data.items() if key not in ('requestId', 'researchDecision')}
    return sha256(json.dumps(brief, sort_keys=True).encode()).hexdigest()


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class LearningServer(ThreadingHTTPServer):
    def __init__(self, address, store, agent):
        from evaluations.dashboard import Dashboard
        self.evaluations = Dashboard(agent)
        self.store = store
        self.agent = agent
        self.coach_approval_key = token_bytes(32)
        self.request_lock = Lock()
        self.active_requests = set()
        self.workflow_db = sqlite3.connect(store.path.with_name(f'{store.path.stem}-workflow.sqlite3'),
                                           check_same_thread=False, timeout=10)
        try:
            saver = SqliteSaver(self.workflow_db)
            saver.setup()
            self.course_graph = course_workflow(saver)
            super().__init__(address, Handler)
        except BaseException:
            self.workflow_db.close()
            raise

    def server_close(self):
        super().server_close()
        self.workflow_db.close()

    def course_request(self, workspace, course_id):
        return self.request_slot(('course', workspace, course_id), HTTPStatus.BAD_REQUEST,
                                 'This study plan is already being generated.')

    def material_request(self, workspace, material_id):
        return self.request_slot(('material', workspace, material_id), HTTPStatus.CONFLICT,
                                 'This material has a request in progress. Try again when it finishes.')

    @contextmanager
    def request_slot(self, key, status, message):
        with self.request_lock:
            if key in self.active_requests:
                raise ApiError(status, message)
            self.active_requests.add(key)
        try:
            yield
        finally:
            with self.request_lock:
                self.active_requests.remove(key)

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data, content_type):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache' if self.command in ('GET', 'HEAD') and not self.path.startswith('/api/') else 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def send_json(self, data, status=HTTPStatus.OK):
        self.reply(status, json.dumps(data, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def body_json(self, limit=10000):
        if self.headers.get_content_type() != 'application/json':
            raise ApiError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, 'Send a JSON request.')
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= limit:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (ValueError, UnicodeError):
            raise ApiError(HTTPStatus.BAD_REQUEST, 'Send a valid JSON object within the request size limit.') from None

    def workspace_id(self):
        port = self.server.server_port
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        origin = self.headers.get('Origin')
        if self.headers.get('Host') not in hosts or (origin and origin not in {f'http://{host}' for host in hosts}):
            raise ApiError(HTTPStatus.FORBIDDEN, 'Open this workspace on the local server.')
        workspace = self.headers.get('X-Learning-Workspace')
        if not uuid_string(workspace):
            raise ValueError('Open a learning workspace before making requests.')
        return workspace

    def courses(self, workspace):
        return [present_course(course) for course in self.server.store.list_courses(workspace)]

    def selected_profile(self, browser):
        profile = self.headers.get('X-Learning-Profile', browser)
        if not uuid_string(profile):
            raise ValueError('Choose a valid learner profile.')
        profile_id = self.server.store.profile_id(browser, profile)
        if profile_id is None:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Learner profile not found in this browser.')
        return profile_id

    def workspace_configuration(self, browser, profile):
        model = self.server.agent.model
        return {'live': model is not None, 'aiModeration': callable(getattr(model, 'moderate', None)), 'courses': self.courses(profile),
                'profiles': self.server.store.list_profiles(browser), 'profileId': profile,
                'materials': self.server.store.materials(profile),
                'levels': LEVELS, 'durations': DURATIONS, 'weeklyHours': WEEKLY_HOURS, 'examples': CATALOG['examples']}

    def evaluation_request(self, path, data=None):
        try:
            result = self.server.evaluations.request(path.removeprefix('/api/evaluations/'), data)
        except FileNotFoundError:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Evaluation run not found.') from None
        except RuntimeError:
            raise ApiError(HTTPStatus.CONFLICT, 'Another evaluation or review is active.') from None
        self.send_json(result)

    def handle_get(self):
        path = urlsplit(self.path).path
        if path.startswith('/api/evaluations/'):
            self.workspace_id()
            return self.evaluation_request(path)
        if path == '/api/workspace':
            browser = self.workspace_id()
            return self.send_json(self.workspace_configuration(browser, self.selected_profile(browser)))
        if path == '/api/costs':
            browser = self.workspace_id()
            return self.send_json(self.server.store.cost_report(browser, self.selected_profile(browser)))
        if (match := COACH_ROUTE.fullmatch(path)) and not match[2]:
            workspace = self.selected_profile(self.workspace_id())
            return self.coach_material(workspace, match[1])
        if path not in ASSETS:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Page not found.')
        filename, content_type = ASSETS[path]
        self.reply(HTTPStatus.OK, (STATIC / filename).read_bytes(), content_type)

    def handle_post(self):
        path = urlsplit(self.path).path
        browser = self.workspace_id()
        if path.startswith('/api/evaluations/'):
            return self.evaluation_request(path, self.body_json())
        workspace = self.selected_profile(browser)
        if path == '/api/memory-demo':
            self.body_json()
            return self.send_json(run_memory_demo(self.server.store.encoder))
        if path == '/api/profiles':
            profile = self.server.store.save_profile(browser, self.body_json().get('name'))
            return self.send_json(self.workspace_configuration(browser, profile['id']), HTTPStatus.CREATED)
        if path == '/api/profiles/rename':
            self.server.store.save_profile(browser, self.body_json().get('name'), workspace)
            return self.send_json({'profiles': self.server.store.list_profiles(browser)})
        if path == '/api/import':
            data = self.body_json(4 * 1024 * 1024)
            courses = data.get('courses')
            if not isinstance(courses, list) or len(courses) > 128:
                raise ValueError('Send up to 128 saved courses to import.')
            restored = import_legacy(courses)
            # Browser history is newest first. The database lists by insertion order, newest first.
            self.server.store.insert(workspace, reversed(restored))
            return self.send_json({'courses': self.courses(workspace), 'skipped': len(courses) - len(restored)})
        if path == '/api/coach/materials':
            material = self.server.store.add_material(workspace, read_material(self.body_json(MAX_UPLOAD_JSON)))
            return self.send_json({'material': material}, HTTPStatus.CREATED)
        data = self.body_json()
        if (coach := COACH_ROUTE.fullmatch(path)) and coach[2]:
            with self.server.material_request(workspace, coach[1]):
                return self.handle_coach(workspace, coach, data)
        if path == '/api/courses':
            course_id = data.get('requestId')
            if not uuid_string(course_id):
                raise ValueError('A course request identifier is required.')
            return self.stream_course(workspace, course_id, data)
        if cancel := RESEARCH_CANCEL_ROUTE.fullmatch(path):
            activity = None
            with self.server.course_request(workspace, cancel[1]):
                graph = self.server.course_graph
                config = thread_config(workspace, cancel[1])
                pending = graph.get_state(config).interrupts
                if any(item.value['type'] == 'research_approval' and item.value['token'] == data.get('token')
                       for item in pending):
                    graph.checkpointer.delete_thread(config['configurable']['thread_id'])
                    activity = event('Memory', 'Research checkpoint cleared', 'Canceling removed the paused request from the workflow store.',
                                     memory=('scratchpad', 'Cleared'))
            return self.send_json({'ok': True, 'activity': activity})
        if approval := APPROVAL_ROUTE.fullmatch(path):
            try:
                with self.server.course_request(workspace, approval[1]):
                    course = self.publish_course(workspace, approval[1])
            except KeyError:
                raise ApiError(HTTPStatus.NOT_FOUND, 'Course not found.') from None
            return self.send_json({'course': present_course(course)})
        if not (match := MUTATION_ROUTE.fullmatch(path)):
            raise ApiError(HTTPStatus.NOT_FOUND, 'Action not found.')
        course_id, action, item_id = match.groups()
        if action == 'sessions':
            def change(course):
                self.server.agent.track(course, item_id, data.get('complete'))
        else:
            request_id = data.get('requestId')
            if not uuid_string(request_id):
                raise ValueError('An assessment request identifier is required.')

            def change(course):
                self.server.agent.assess(course, item_id, data.get('answers'), request_id, data.get('today'))

        try:
            course = self.server.store.update(workspace, course_id, change)
        except KeyError:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Course not found.') from None
        self.send_json({'course': present_course(course)})

    def coach_material(self, workspace, material_id):
        store = self.server.store
        material = store.get_material(workspace, material_id)
        if material is None:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Study material not found.')
        metadata = {key: value for key, value in material.items() if key != 'passages'}
        turns = [present_turn(turn) for turn in store.coach_turns(workspace, material_id)]
        self.send_json({'material': metadata, 'turns': turns})

    def handle_coach(self, workspace, match, data):
        material_id, action, quiz_id = match.groups()
        store = self.server.store
        if action == 'remove':
            try:
                store.remove_material(workspace, material_id)
            except KeyError:
                raise ApiError(HTTPStatus.NOT_FOUND, 'Study material not found.') from None
            return self.send_json({'materials': store.materials(workspace)})
        material = store.get_material(workspace, material_id)
        if material is None:
            raise ApiError(HTTPStatus.NOT_FOUND, 'Study material not found.')
        if quiz_id:
            try:
                turn = store.grade_coach_quiz(workspace, material_id, quiz_id, data.get('answers'))
            except KeyError:
                raise ApiError(HTTPStatus.NOT_FOUND, 'Quiz not found.') from None
            return self.send_json({'turn': present_turn(turn)})
        request_id = data.get('requestId')
        if not uuid_string(request_id):
            raise ValueError('A coach request identifier is required.')
        approval = data.pop('costApproval', '')

        def cost_token(estimate):
            details = json.dumps([workspace, material_id, action, data, estimate], sort_keys=True).encode()
            return digest(self.server.coach_approval_key, details, 'sha256').hex()

        def approve_cost(estimate):
            return isinstance(approval, str) and approval.isascii() and compare_digest(approval, cost_token(estimate))

        def send_estimate(result):
            self.send_json({**result, 'costApproval': cost_token(result['costEstimate'])})

        with self.server.course_request(workspace, request_id):
            if action == 'course':
                course = store.get(workspace, request_id)
                if course is not None and course.get('materialId') != material_id:
                    raise ValueError('This request belongs to a different course.')
                if course is None:
                    result = self.server.agent.generate_material_course(
                        data, request_id, material, approve_cost,
                        on_usage=store.usage_recorder(workspace, 'material_course', request_id))
                    if 'costEstimate' in result:
                        return send_estimate(result)
                    course = result['course']
                    store.insert(workspace, [course])
                return self.send_json({'course': present_course(course)})
            turn = store.get_turn(workspace, material_id, request_id)
            if turn is None:
                course_id = data.get('courseId')
                course = store.get(workspace, course_id) if uuid_string(course_id) else None
                if not course or course.get('materialId') != material_id:
                    course = next((item for item in store.list_courses(workspace) if item.get('materialId') == material_id), None)
                result = self.server.agent.coach_turn(
                    data, material, store.coach_turns(workspace, material_id), course, approve_cost,
                    on_usage=store.usage_recorder(workspace, 'coach_action', f'{material_id}/{request_id}'),
                    library=store, workspace=workspace)
                if 'costEstimate' in result:
                    return send_estimate(result)
                turn = result['turn']
                turn['id'] = request_id
                store.add_turn(workspace, material_id, turn)
            return self.send_json({'turn': present_turn(turn)})

    def stream_course(self, workspace, course_id, data):
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', 'application/x-ndjson; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        connected = True

        def emit(payload):
            nonlocal connected
            if connected:
                try:
                    self.wfile.write((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    connected = False

        try:
            with self.server.course_request(workspace, course_id):
                self.generate_course(workspace, course_id, data, emit)
        except LearningIntentError as error:
            emit({'type': 'error', 'error': str(error), 'intentStopped': True})
        except (ApiError, ValueError, ModelError) as error:
            emit({'type': 'error', 'error': str(error)})
        except Exception:
            logging.exception('Course generation failed')
            emit({'type': 'error', 'error': 'The agent could not save the course. Please try again.'})

    def publish_course(self, workspace, course_id):
        store, graph = self.server.store, self.server.course_graph
        course = store.get(workspace, course_id)
        if course is None:
            raise KeyError(course_id)
        status = course.get('approval', {}).get('status')
        if status == 'approved':
            return course
        if status != 'pending':
            raise ValueError('Only a draft with public research can be shared.')
        config = thread_config(workspace, course_id)
        context = WorkflowContext(self.server.agent, library=store, workspace=workspace)
        snapshot = graph.get_state(config)
        if not any(item.value['type'] == 'draft_review' for item in snapshot.interrupts):
            # Drafts saved before LangGraph can enter the same review workflow.
            graph.checkpointer.delete_thread(config['configurable']['thread_id'])
            graph.invoke({'operation': 'review', 'course_id': course_id}, config, context=context, durability='sync')
        result = graph.invoke(Command(resume=True), config, context=context, durability='sync')
        graph.checkpointer.delete_thread(config['configurable']['thread_id'])
        return result['course']

    def generate_course(self, workspace, course_id, data, emit):
        store, graph = self.server.store, self.server.course_graph
        course = store.get(workspace, course_id)
        if course is None:
            config = thread_config(workspace, course_id)
            snapshot = graph.get_state(config)
            pending = next((item.value for item in snapshot.interrupts if item.value['type'] == 'research_approval'), None)
            fingerprint = research_fingerprint(data)
            decision = data.get('researchDecision')
            if pending is not None and pending.get('policyVersion') != POLICY_VERSION:
                if decision is not None:
                    raise ValueError('The AI policy changed. Generate the plan again to review a new approval.')
                graph.checkpointer.delete_thread(config['configurable']['thread_id'])
                snapshot = graph.get_state(config)
                pending = None
            if decision is not None:
                if not isinstance(decision, dict) or decision.get('choice') != 'live':
                    raise ValueError('Choose Approve live research to continue.')
                if pending is None or snapshot.values.get('fingerprint') != fingerprint or pending['token'] != decision.get('token'):
                    raise ValueError('Research approval is missing or for a different request. Generate the plan again.')
                graph_input = Command(resume=decision['choice'])
                for item in snapshot.values.get('activity', []):
                    emit({'type': 'activity', 'activity': item})
            elif pending is not None:
                if snapshot.values.get('fingerprint') != fingerprint:
                    raise ValueError('This approval is for a different learning brief. Start a new request.')
                for item in snapshot.values.get('activity', []):
                    emit({'type': 'activity', 'activity': item})
                emit(pending)
                return
            else:
                if snapshot.values:
                    # Any retry after a failed paid node starts with a new approval decision.
                    graph.checkpointer.delete_thread(config['configurable']['thread_id'])
                brief_fields = ('skill', 'goal', 'level', 'weeks', 'hours', 'startDate', 'mode')
                graph_input = {'data': {key: data[key] for key in brief_fields if key in data},
                               'course_id': course_id, 'fingerprint': fingerprint}

            recorders = {}

            def record_usage(stage, usage):
                if stage not in recorders:
                    recorders[stage] = store.usage_recorder(workspace, 'course_builder', course_id)
                recorders[stage](usage)

            context = WorkflowContext(self.server.agent, library=store, workspace=workspace,
                                      emit=lambda activity: emit({'type': 'activity', 'activity': activity}),
                                      emit_usage=lambda usage: emit({'type': 'usage', 'usage': usage}),
                                      emit_trace=lambda trace: emit({'type': 'mcp_trace', 'trace': trace}),
                                      record_usage=record_usage)
            try:
                result = graph.invoke(graph_input, config, context=context, durability='sync')
            except (LearningSafetyError, ApprovedPlanUnavailable, LearningIntentError):
                graph.checkpointer.delete_thread(config['configurable']['thread_id'])
                raise
            course = result.get('course')
            if course is None:
                emit(result['research_prompt'])
                return
            if course.get('approval', {}).get('status') != 'pending':
                graph.checkpointer.delete_thread(config['configurable']['thread_id'])
        saved_mode = course.get('generationMode', 'ai' if course['source'] == 'model' else 'demo')
        if data.get('mode', saved_mode) != saved_mode:
            raise ValueError('This request identifier belongs to a course generated in a different mode.')
        emit({'type': 'course', 'course': present_course(course)})

    def respond(self, handler):
        try:
            handler()
        except ApiError as error:
            self.send_json({'error': str(error)}, error.status)
        except ModerationError as error:
            status = HTTPStatus.SERVICE_UNAVAILABLE if error.decision['status'] == 'unavailable' else HTTPStatus.BAD_REQUEST
            self.send_json({'error': str(error), 'moderation': error.decision}, status)
        except ValueError as error:
            self.send_json({'error': str(error)}, HTTPStatus.BAD_REQUEST)
        except ModelError as error:
            self.send_json({'error': str(error)}, HTTPStatus.BAD_GATEWAY)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            logging.exception('Request failed')
            self.send_json({'error': 'The workspace could not complete this request.'}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_GET(self):
        self.respond(self.handle_get)

    def do_HEAD(self):
        self.respond(self.handle_get)

    def do_POST(self):
        self.respond(self.handle_post)


def model_config(prompt=False):
    if os.environ.get('LEARNING_PILOT_DISABLE_AI') == '1':
        return None
    dotenv = ROOT / '.env'
    local = {}
    if dotenv.is_file():
        for line in dotenv.read_text(encoding='utf-8-sig').splitlines():
            name, separator, value = line.partition('=')
            if separator and name.strip() in ('OPENAI_API_KEY', 'OPENAI_MODEL'):
                local[name.strip()] = value.strip().strip('"\'')
    key = os.environ.get('OPENAI_API_KEY', local.get('OPENAI_API_KEY', '')).strip()
    model = os.environ.get('OPENAI_MODEL', local.get('OPENAI_MODEL', 'gpt-4.1-mini')).strip() or 'gpt-4.1-mini'
    if not key and prompt:
        if sys.stdin.isatty():
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', GetPassWarning)
                    key = getpass('OpenAI API key (press Enter for Library First only): ').strip()
            except (EOFError, GetPassWarning):
                print('Secure key entry is unavailable. Set OPENAI_API_KEY to enable AI Research.', flush=True)
        else:
            print('Set OPENAI_API_KEY to enable AI Research when launching without an interactive terminal.', flush=True)
    return ResponsesClient(key, model) if key else None


def main():
    parser = argparse.ArgumentParser(description='Run the Learning Pilot Python agent and demo UI.')
    parser.add_argument('--port', type=int, default=4173)
    parser.add_argument('--semantic-library', action='store_true', help='Also enable semantic approved-library search.')
    parser.add_argument('--database', type=Path, default=ROOT / 'runtime' / 'learning-pilot.sqlite3')
    parser.add_argument('--coach-cost-limit-usd', help='Optional maximum estimated USD for a single Coach action.')
    parser.add_argument('--prompt-key', action='store_true', help='Prompt for an OpenAI key if one is not configured.')
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error('--port must be between 0 and 65535.')
    coach_limit = None
    if args.coach_cost_limit_usd is not None:
        try:
            coach_limit = Decimal(args.coach_cost_limit_usd)
            if not coach_limit.is_finite() or coach_limit < 0:
                raise InvalidOperation
        except InvalidOperation:
            parser.error('--coach-cost-limit-usd must be a nonnegative dollar amount.')
    disabled_mcp = os.environ.get('LEARNING_PILOT_DISABLED_MCP', '')
    try:
        model = model_config(prompt=args.prompt_key)
    except KeyboardInterrupt:
        return
    agent = LearningAgent(model, disabled_mcp=(label.strip() for label in disabled_mcp.split(',') if label.strip()),
                          coach_cost_limit=coach_limit)
    encoder = load_local_encoder()
    store = CourseStore(args.database, encoder=encoder if args.semantic_library else None, coach_encoder=encoder)
    try:
        server = LearningServer(('127.0.0.1', args.port), store, agent)
    except OSError as error:
        if error.errno != errno.EADDRINUSE and getattr(error, 'winerror', None) != 10048:
            raise
        parser.exit(1, f'Port {args.port} is already in use. Stop the other server or run again with --port 0.\n')
    with server:
        mode = 'AI + public MCP research' if agent.model else 'approved library only'
        search = 'local semantic search' if store.encoder else 'skill and keyword search'
        coach_search = 'hybrid' if store.coach_encoder else 'keywords'
        print(f'Learning Pilot | LangGraph agent | {mode} | Library: {search} | Coach: {coach_search}', flush=True)
        print(f'Open Learning Pilot at http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
