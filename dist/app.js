import { coachCitations, coachWorkspace } from './coach.js';

const main = document.querySelector('#main');
const notice = document.querySelector('#notice');
const picker = document.querySelector('#course-picker');
const profilePicker = document.querySelector('#profile-picker');
const researchDialog = document.querySelector('#research-dialog');
const coachCostDialog = document.querySelector('#coach-cost-dialog');
const coachRemoveDialog = document.querySelector('#coach-remove-dialog');
const keys = { workspace: 'learning-pilot-workspace', profile: 'learning-pilot-profile', active: 'learning-pilot-active', legacy: 'learning-pilot-v1', imported: 'learning-pilot-imported', mode: 'learning-pilot-mode' };
const pendingResearchKey = 'learning-pilot-pending-research';
const pageNames = { planner: 'Course builder', coach: 'AI Learning Coach', courses: 'My courses', plan: 'Study plan', resources: 'Resources', assessments: 'Assessments', progress: 'Progress', memory: 'Memory demo', costs: 'AI costs', profiles: 'Profiles' };
pageNames.evaluations = 'Admin — Evaluations';
const pageNames = { planner: 'Course builder', coach: 'AI Learning Coach', courses: 'My courses', plan: 'Study plan', resources: 'Resources', assessments: 'Assessments', progress: 'Progress', costs: 'AI costs', profiles: 'Profiles' };
const modeLabels = { demo: 'Library First', ai: 'AI Research' };
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });
const dueFormat = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });
const eventDateTimeFormat = new Intl.DateTimeFormat(undefined, {
  year: 'numeric', month: 'short', day: 'numeric',
  hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short',
});
const tokenFormat = new Intl.NumberFormat();
const costFormat = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 4, maximumFractionDigits: 6 });
const workspace = readLocal(keys.workspace) || crypto.randomUUID();
writeLocal(keys.workspace, workspace);
let profileId = readLocal(keys.profile) || workspace;
let state = { courses: [], active: null };
let settings;
let preferredMode;
let connectionError = '';
let generating = false;
let mutationPending = false;
let profilePending = false;
let coachBusy = false;
let coachState = {};
let costState;
let pendingActivity = [];
let pendingUsage;
let pendingTrace;
let observabilityTab = 'activity';
let noticeTimer;

function readLocal(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function writeLocal(key, value) {
  try { localStorage.setItem(key, value); } catch { /* Workspace selection is temporary. */ }
}

function profileKey(key, profile = profileId) {
  return profile === workspace ? key : `${key}-${profile}`;
}

function pendingResearchRequest() {
  try { return JSON.parse(sessionStorage.getItem(profileKey(pendingResearchKey))); } catch { return null; }
}

function rememberResearchRequest(request) {
  try { sessionStorage.setItem(profileKey(pendingResearchKey), JSON.stringify(request)); } catch { /* The current tab can still approve. */ }
}

function forgetResearchRequest(requestId) {
  if (pendingResearchRequest()?.requestId !== requestId) return;
  try { sessionStorage.removeItem(profileKey(pendingResearchKey)); } catch { /* The request has already finished. */ }
}

function browserDate() {
  const date = new Date();
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].map(value => String(value).padStart(2, '0')).join('-');
}

async function api(path, data, profile = profileId) {
  const options = { headers: { 'X-Learning-Workspace': workspace, 'X-Learning-Profile': profile } };
  if (data) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const payload = await response.json();
    const error = new Error(payload.error || 'The agent could not complete this request.');
    error.status = response.status;
    error.moderation = payload.moderation;
    throw error;
  }
  return response;
}

async function openProfile(configuration) {
  let active = readLocal(profileKey(keys.active, configuration.profileId));
  if (configuration.profileId === workspace && readLocal(keys.imported) !== workspace) {
    let legacy;
    try { legacy = JSON.parse(readLocal(keys.legacy)); } catch { /* Ignore malformed browser data. */ }
    if (Array.isArray(legacy?.courses) && legacy.courses.length) {
      try {
        const imported = await (await api('/api/import', { courses: legacy.courses }, workspace)).json();
        configuration.courses = imported.courses;
        active ??= legacy.active;
        writeLocal(keys.imported, workspace);
        if (imported.skipped) announce(`${imported.skipped} saved courses could not be imported. Their browser data is still available.`);
      } catch {
        announce('Existing courses could not be imported. Your browser data is still available.');
      }
    }
  }
  settings = configuration;
  profileId = configuration.profileId;
  writeLocal(keys.profile, profileId);
  preferredMode = readLocal(profileKey(keys.mode));
  state = { courses: configuration.courses, active };
  coachState = {};
  costState = undefined;
  if (!activeCourse()) state.active = state.courses[0]?.id ?? null;
  if (state.active) writeLocal(profileKey(keys.active), state.active);
  pendingActivity = [];
  pendingUsage = null;
  pendingTrace = null;
}

async function connect() {
  connectionError = '';
  render();
  try {
    let response;
    try {
      response = await api('/api/workspace');
    } catch (error) {
      if (error.status !== 404 || profileId === workspace) throw error;
      response = await api('/api/workspace', undefined, workspace);
    }
    await openProfile(await response.json());
  } catch {
    connectionError = 'Could not connect to the Python agent. Check that the local server is running.';
  }
  render();
}

function announce(message) {
  clearTimeout(noticeTimer);
  notice.textContent = message;
  notice.hidden = false;
  noticeTimer = setTimeout(() => { notice.hidden = true; }, 4500);
}

function escape(value) {
  return String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function publicResourceUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function route() {
  const [page, detail, mode] = location.hash.slice(1).split('/');
  return { page: Object.hasOwn(pageNames, page) ? page : 'planner', detail, mode };
}

function navigate(path) {
  const hash = `#${path}`;
  if (location.hash === hash) render(true);
  else location.hash = hash;
}

function optionList(values, selected, label = value => value) {
  return values.map(value => `<option value="${escape(value)}" ${value === selected ? 'selected' : ''}>${escape(label(value))}</option>`).join('');
}

function select(id, values, defaultValue, label) {
  return `<span class="select-wrap"><select name="${id}" id="${id}">${optionList(values, defaultValue, label)}</select></span>`;
}

function eventTime(value) {
  const date = typeof value === 'string' ? new Date(value) : null;
  if (!date || !Number.isFinite(date.getTime())) return 'Time not recorded';
  return `<time datetime="${date.toISOString()}">${escape(eventDateTimeFormat.format(date))}</time>`;
}

function activityItems(entries) {
  return entries.map(entry => `<li><div class="agent-step">
    <div class="agent-step-meta"><span class="agent-tool">${escape(entry.tool)}</span><span class="trace-meta">${eventTime(entry.at)}</span></div>
    <strong>${escape(entry.title)}</strong><p>${escape(entry.body)}</p></div></li>`).join('');
}

function agentTimeline(entries, empty) {
  return entries.length ? `<ol class="agent-timeline">${activityItems(entries)}</ol>` : `<p class="agent-empty">${empty}</p>`;
}

const memoryKinds = { shortTerm: 'Short-term', semantic: 'Semantic', scratchpad: 'External scratchpad',
  longTerm: 'Long-term', episodic: 'Episodic' };
const priorMemoryEvents = new Map([
  ['Learning goal received', { kind: 'shortTerm', action: 'Loaded' }],
  ['Checking the approved plan library', { kind: 'semantic', action: 'Read' }],
  ['Approved curriculum loaded', { kind: 'semantic', action: 'Hit' }],
  ['No approved plan found', { kind: 'semantic', action: 'Miss' }],
  ['Study plan approved and shared', { kind: 'semantic', action: 'Saved' }],
  ['Waiting for research approval', { kind: 'scratchpad', action: 'Paused' }],
  ['Study plan ready for review', { kind: 'scratchpad', action: 'Paused' }],
  ['Course saved', { kind: 'longTerm', action: 'Saved' }],
  ['Study session completed', { kind: 'longTerm', action: 'Saved' }],
  ['Assessment graded', { kind: 'episodic', action: 'Saved' }],
  ['Study plan reviewed', { kind: 'episodic', action: 'Used' }],
]);

function memoryTimeline(entries, empty) {
  const rows = entries.flatMap(entry => {
    const memory = entry.memory ?? priorMemoryEvents.get(entry.title);
    if (!memory || !Object.hasOwn(memoryKinds, memory.kind)) return [];
    return [{ ...entry, tool: `${memoryKinds[memory.kind]} · ${memory.action}` }];
  });
  return rows.length ? `<ol class="agent-timeline">${activityItems(rows)}</ol>` : `<p class="agent-empty">${empty}</p>`;
}

const observabilityTabs = { activity: 'Activity', memory: 'Memory', mcp: 'MCP', usage: 'AI usage', moderation: 'Moderation' };

function moderationCard(decision, recordedAt) {
  if (!decision) return '<p class="agent-empty">No moderation decision to show yet.</p>';
  const status = { allowed: 'Allowed', blocked: 'Blocked', unavailable: 'Unavailable', local_only: 'Local check only' }[decision.status];
  const engine = decision.source === 'openai' ? decision.model ?? 'OpenAI' : 'Local rules';
  return `<div class="moderation-card">
    <div class="trace-row"><strong>${status}</strong><span class="trace-meta">${escape(engine)}${decision.latencyMs == null ? '' : ` · ${latencyLabel(decision.latencyMs)}`}</span></div>
    <p class="trace-meta">${eventTime(decision.at ?? recordedAt)}</p>
    <p class="subtext">${escape(decision.detail)}</p>
    ${decision.categories?.length ? `<p class="trace-meta">Flagged categories · ${decision.categories.map(escape).join(', ')}</p>` : ''}
  </div>`;
}

function moderationContent(entries, saved) {
  const entry = entries.findLast(item => item.moderation);
  return moderationCard(saved ?? entry?.moderation, entry?.at);
}

function observabilityPanel(course) {
  const live = !course;
  const entries = live ? pendingActivity : course.activity ?? [];
  const tabs = Object.entries(observabilityTabs);
  const idle = generating ? 'Waiting for the agent…' : 'Generate a study plan to see this request’s activity.';
  const bodies = {
    activity: agentTimeline(entries, live ? idle : 'No agent activity was saved with this course.'),
    memory: memoryTimeline(entries, live ? idle : 'No memory activity was saved with this course.'),
    mcp: traceContent(live ? pendingTrace : course.mcpTrace, live),
    usage: usageContent(live ? pendingUsage : course.usage,
      live ? 'Token usage and estimated cost appear after an OpenAI generation request.' : 'No OpenAI generation usage was recorded for this course.'),
    moderation: moderationContent(entries, course?.moderation),
  };
  return `<section class="panel observability" aria-labelledby="observability-title" ${live ? 'data-live-observability' : ''}>
    <div class="observability-heading"><h2 id="observability-title">Agent observability</h2><p class="subtext">${live ? 'Current request' : 'Saved course activity'}</p></div>
    <div class="observability-tabs" role="tablist" aria-label="Observability views">${tabs.map(([key, title]) =>
      `<button type="button" id="observe-tab-${key}" role="tab" data-observe-tab="${key}" aria-controls="observe-${key}" aria-selected="${key === observabilityTab}" tabindex="${key === observabilityTab ? 0 : -1}">${title}</button>`).join('')}</div>
    ${tabs.map(([key]) => `<div class="observability-body${key === 'mcp' ? ' trace-panel' : ''}" id="observe-${key}" role="tabpanel" aria-labelledby="observe-tab-${key}" tabindex="0" ${key === observabilityTab ? '' : 'hidden'} ${live ? 'aria-live="polite"' : ''}>${bodies[key]}</div>`).join('')}
  </section>`;
}

function activateObservabilityTab(tab) {
  observabilityTab = tab.dataset.observeTab;
  const panel = tab.closest('.observability');
  for (const button of panel.querySelectorAll('[data-observe-tab]')) {
    const selected = button === tab;
    button.setAttribute('aria-selected', String(selected));
    button.tabIndex = selected ? 0 : -1;
    panel.querySelector(`#observe-${button.dataset.observeTab}`).hidden = !selected;
  }
  tab.focus({ preventScroll: true });
}

function generationMode() {
  return settings?.live && preferredMode === 'ai' ? 'ai' : 'demo';
}

function courseMode(course) {
  if (course.source === 'demo') return 'demo';
  return course.generationMode ?? (course.source === 'model' ? 'ai' : 'demo');
}

function showMode(page, course) {
  let label = 'Python agent';
  if (settings) {
    const mode = page === 'planner' || !course ? generationMode() : courseMode(course);
    label = modeLabels[mode];
  }
  if (page === 'coach') label = 'AI Coach';
  if (page === 'evaluations') label = 'Evaluations';
  document.querySelector('#mode').textContent = label;
}

function modePicker() {
  const selected = generationMode();
  return `<fieldset class="mode-picker" ${generating ? 'disabled' : ''}>
    <legend>Generation mode</legend>
    <div class="mode-options">
      <label class="mode-choice" for="mode-demo"><input id="mode-demo" type="radio" name="mode" value="demo" aria-labelledby="demo-label" aria-describedby="demo-description" ${selected === 'demo' ? 'checked' : ''}>
        <span><strong id="demo-label">${modeLabels.demo}</strong><small id="demo-description">${settings.live ? 'Reuse an approved plan. Approve research if there’s no match.' : 'Reuse a course from the approved library.'}</small></span></label>
      <label class="mode-choice" for="mode-ai"><input id="mode-ai" type="radio" name="mode" value="ai" aria-labelledby="ai-label" aria-describedby="ai-description" ${selected === 'ai' ? 'checked' : ''} ${settings.live ? '' : 'disabled'}>
        <span><strong id="ai-label">${modeLabels.ai}</strong><small id="ai-description">${settings.live ? 'Approve live research to build a new plan.' : 'Set an OpenAI API key and restart to enable.'}</small></span></label>
    </div>
  </fieldset>`;
}

function planner() {
  return `
    <section class="hero" aria-labelledby="hero-title">
      <img class="hero-art" src="./hero.png" width="1536" height="1024" alt="">
      <div class="hero-content"><span class="hero-eyebrow"><span aria-hidden="true">✦</span> Learning Pilot agent</span>
        <h1 id="hero-title">A study plan built<br>around your goals.</h1>
        <p>Turn a skill into a course with study deadlines, learning resources, and assessments that shape what you study next.</p>
      </div>
    </section>
    <div class="planner-grid">
      <section class="panel" aria-labelledby="planner-title">
        <div class="panel-heading"><div class="panel-icon" aria-hidden="true">✦</div><div>
          <h2 id="planner-title">Build your course</h2><p class="subtext">Tell your learning agent what you want to achieve.</p>
        </div></div>
        ${pendingResearchRequest() ? '<div class="pending-research"><button id="resume-research" class="button secondary" type="button">Continue paused request</button></div>' : ''}
        <form id="course-form">
          ${modePicker()}
          <div class="field"><label for="skill">Skill to learn</label><input type="text" id="skill" name="skill" required maxlength="80" placeholder="e.g. Python, SQL, public speaking"></div>
          <div class="field"><label for="goal">Learning goals</label><textarea id="goal" name="goal" required maxlength="500" rows="2" placeholder="What would you like to be able to do by the end?"></textarea></div>
          <div class="field-row">
            <div class="field"><label for="level">Experience</label>${select('level', settings.levels, 'Beginner')}</div>
            <div class="field"><label for="weeks">Duration</label>${select('weeks', settings.durations, 4, value => `${value} ${value === 1 ? 'week' : 'weeks'}`)}</div>
            <div class="field"><label for="hours">Weekly time</label>${select('hours', settings.weeklyHours, 3, value => `${value} ${value === 1 ? 'hour' : 'hours'}`)}</div>
          </div>
          <div class="field start-field"><label for="start-date">Start date</label><input type="date" id="start-date" name="startDate" required value="${browserDate()}"></div>
          ${settings.aiModeration ? '<p class="subtext">Submitting sends your skill and goal to OpenAI for safety screening.</p>' : ''}
          <div class="form-actions"><button class="button primary" type="submit" ${generating ? 'disabled' : ''}><span aria-hidden="true">✦</span> Generate study plan</button><span id="form-status" class="form-status" role="status"></span></div>
        </form>
      </section>
      <aside aria-label="Learning agent" class="stack">
        ${observabilityPanel()}
        <section class="sample"><strong>Try an example</strong><p>Fill the form with a sample skill and goal.</p><div class="examples">${settings.examples.map((example, i) => `<button class="chip" type="button" data-example="${i}">${escape(example.skill)}</button>`).join('')}</div></section>
      </aside>
    </div>`;
}

function emptyPage(page) {
  return `<div class="page-heading"><h1>${pageNames[page]}</h1></div><section class="panel"><h2>Build a course to get started</h2><p class="subtext">Add a skill and a goal to create your first study plan.</p><div class="course-actions"><a class="button primary" href="#planner">Open course builder</a></div></section>`;
}

function coursesPage() {
  if (!state.courses.length) return emptyPage('courses');
  const courses = state.courses.map(course => {
    const draft = course.approval?.status === 'pending';
    const action = draft ? 'Review draft' : 'Open study plan';
    const { done, total } = course.progress;
    return `<article class="panel heading-row">
      <div><h2>${escape(course.skill)}</h2><p class="subtext">${escape(course.goal)}</p>
        <div class="meta"><span>${escape(course.level)}</span><span>${draft ? 'Awaiting approval' : `${done} of ${total} sessions complete`}</span></div>
      </div>
      <button class="button secondary" type="button" data-open-course="${escape(course.id)}" aria-label="${action} for ${escape(course.skill)}">${action}</button>
    </article>`;
  }).join('');
  return `<div class="page-heading heading-row"><h1>My courses</h1><a href="#planner" class="button primary">New course</a></div>
    <div class="stack course-list">${courses}</div>`;
}

function progressBar(percent) {
  return `<div class="bar" role="progressbar" aria-label="Sessions completed" aria-valuenow="${percent}" aria-valuemin="0" aria-valuemax="100"><span style="width:${percent}%"></span></div>`;
}

function costLabel(value) {
  const cost = Number(value);
  if (cost === 0) return '$0.00';
  return cost < 0.000001 ? '< $0.000001' : costFormat.format(cost);
}

function latencyLabel(milliseconds) {
  if (milliseconds == null) return '—';
  if (milliseconds >= 1000) return `${(milliseconds / 1000).toFixed(2)} s`;
  return `${milliseconds} ms`;
}

const traceStatuses = {
  queued: 'Queued', running: 'In progress', completed: 'Completed', failed: 'Failed',
  no_results: 'No usable links', incomplete: 'Incomplete',
};

function requestTiming({ startedAt, endedAt, observedAt }) {
  if (!startedAt) return observedAt ? `First reported ${eventTime(observedAt)}` : eventTime();
  return `Started ${eventTime(startedAt)}${endedAt ? ` · Ended ${eventTime(endedAt)}` : ''}`;
}

function traceCall(call, index, indices, scale) {
  const result = call.resultCount == null ? '' : `${call.resultCount} ${call.resultCount === 1 ? 'link' : 'links'}`;
  const peers = (call.overlapIds ?? []).map(id => indices.get(id)).filter(Number.isInteger);
  const execution = {
    parallel: `Parallel with ${peers.length === 1 ? 'call' : 'calls'} ${peers.join(', ')}`,
    sequential: 'Sequential',
    single: 'Single call',
    pending: 'Timing pending',
    unknown: 'Timing unavailable',
  }[call.execution] ?? 'Timing unavailable';
  const start = call.startOffsetMs;
  const end = call.endOffsetMs;
  const timed = Number.isFinite(start) && Number.isFinite(end);
  const parallel = call.execution === 'parallel';
  return `<li class="trace-call">
    <div class="trace-row"><strong>${index + 1}. ${escape(call.provider ?? 'MCP tool')}</strong><span class="trace-latency">${latencyLabel(call.latencyMs)}</span></div>
    ${call.tool ? `<code>${escape(call.tool)}</code>` : ''}
    ${call.query ? `<p>${escape(call.query)}</p>` : ''}
    <div class="trace-row"><span class="trace-execution${parallel ? ' parallel' : ''}">${execution}</span>${timed ? `<span class="trace-meta">+${latencyLabel(start)} to +${latencyLabel(end)}</span>` : ''}</div>
    ${timed ? `<div class="trace-time-track" aria-hidden="true"><span class="${parallel ? 'parallel' : ''}" style="left:${100 * start / scale}%;width:${100 * (end - start) / scale}%"></span></div>` : ''}
    <p class="trace-meta">${traceStatuses[call.status]}${result ? ` · ${result}` : ''}</p>
    <p class="trace-meta">${requestTiming(call)}</p>
    ${call.error ? `<p class="trace-error">${escape(call.error)}</p>` : ''}
  </li>`;
}

function traceCalls(lookup) {
  const calls = lookup.calls;
  const indices = new Map(calls.map((call, index) => [call.id, index + 1]));
  const scale = Math.max(1, lookup.latencyMs ?? 0, ...calls.map(call => call.endOffsetMs ?? 0));
  return `<ol class="trace-calls" aria-label="MCP calls">${calls.map((call, index) => traceCall(call, index, indices, scale)).join('')}</ol>`;
}

function traceRoute(route, at) {
  if (!route?.length) return '';
  const stages = route.map((providers, index) => {
    const title = index ? 'Fallback' : providers.length > 1 ? 'Matching specialists' : 'First choice';
    return `<li><span class="agent-tool">${title}</span>${providers.map(provider => `
      <div class="trace-route-provider"><strong>${escape(provider.name)}</strong>
        <p class="trace-meta">${escape(provider.reason)}</p></div>`).join('')}</li>`;
  });
  const multiple = route[0].length > 1;
  return `<section class="trace-route" aria-label="MCP provider selection">
    <h3>Provider selection</h3><p class="trace-meta">${eventTime(at)}</p><ol>${stages.join('')}</ol>
    ${multiple ? '<p class="trace-meta">The model can choose tools from the matching specialists.</p>' : ''}
  </section>`;
}

function traceContent(trace, live = false) {
  let content;
  const count = trace?.outcome?.liveSources ?? 0;
  const fallback = trace?.outcome?.curatedSources ?? 0;
  const outcome = trace?.outcome ? (count ? `${count} public ${count === 1 ? 'link' : 'links'} found through MCP.`
    : fallback ? `Used ${fallback} curated ${fallback === 1 ? 'source' : 'sources'} as a fallback.` : 'Research finished without usable public links.') : '';
  if (!trace?.lookups?.length) {
    const message = trace?.skipped?.length ? 'No public MCP lookup ran.'
      : trace?.route?.length ? 'Starting the selected lookup…'
      : live ? 'MCP calls appear here when live research runs.' : 'No MCP calls were recorded for this course.';
    content = `<p class="subtext">${message}</p>`;
  } else {
    const lookups = trace.lookups.map(lookup => `<details class="trace-lookup" data-lookup="${lookup.number}" ${live || lookup.number === 1 ? 'open' : ''}>
      <summary><span class="trace-row"><strong>${escape(lookup.providers.map(provider => provider.name).join(', '))}</strong><span class="trace-latency">${latencyLabel(lookup.latencyMs)}</span></span>
        <span class="trace-meta">Lookup ${lookup.number} · ${lookup.number > 1 ? 'Sequential fallback · ' : lookup.fallback ? 'Fallback lookup · ' : ''}${traceStatuses[lookup.status]}</span>
        <span class="trace-meta">${requestTiming(lookup)}</span></summary>
      <div class="trace-details">
        <ul class="trace-servers">${lookup.providers.map(provider => `<li><code>${escape(provider.url)}</code>${provider.discovery ? `<p class="trace-meta">${provider.discovery === 'ready' ? 'Tools listed' : escape(provider.error)} · ${eventTime(provider.discoveryAt)}</p>` : ''}</li>`).join('')}</ul>
        ${lookup.calls.length ? traceCalls(lookup) : `<p class="trace-meta">${lookup.status === 'running' ? 'Waiting for tool events.' : 'No tool invocation was reported.'}</p>`}
        ${lookup.error ? `<p class="trace-error">${escape(lookup.error)}</p>` : ''}
        ${lookup.responseId ? `<p class="trace-meta trace-response">Response <code>${escape(lookup.responseId)}</code></p>` : ''}
      </div></details>`).join('');
    content = `<div class="trace-lookups">${lookups}</div><p class="trace-meta trace-note">Tool timing comes from streamed events. Bars share a time scale within each lookup and start at the displayed offset from the request’s start.</p>`;
  }
  const skipped = trace?.skipped?.length ? `<ul class="trace-calls" aria-label="Skipped providers">${trace.skipped.map(item =>
    `<li class="trace-call"><strong>${escape(item.provider)}</strong><p class="trace-meta">${escape(item.reason)}</p><p class="trace-meta">${eventTime(item.at)}</p></li>`).join('')}</ul>` : '';
  return `${traceRoute(trace?.route, trace?.routeAt)}
    ${outcome ? `<p class="subtext">${outcome}</p><p class="trace-meta">${eventTime(trace.outcome.at)}</p>` : ''}
    ${content}${skipped}${trace?.registryVersion ? `<p class="trace-meta trace-note">Tool registry ${escape(trace.registryVersion)}</p>` : ''}`;
}

const usageStages = { intent: 'Intent validation', research: 'Research', drafting: 'Drafting' };

function modelTraceList(calls, ordered = false) {
  return `<ol class="trace-calls">${calls.map((call, index) => `<li class="trace-call">
      <div class="trace-row"><strong>${ordered ? `${index + 1}. ` : ''}${escape(call.stage === 'intent' ? usageStages.intent : costFeatures[call.feature] ?? usageStages[call.stage])}</strong><span>${latencyLabel(call.latencyMs)}</span></div>
      <p class="trace-meta">${requestTiming(call)}</p>
      <p class="trace-meta">${call.profileName ? `${escape(call.profileName)} · ` : ''}${escape(call.model ?? 'Unknown model')} · ${escape(call.status)} · ${escape(call.policyVersion)}${call.promptVersion ? ` · ${escape(call.promptVersion)}` : ''}</p>
      <p class="trace-meta">${call.totalTokens == null ? 'Usage unavailable' : `${tokenFormat.format(call.totalTokens)} tokens`} · up to ${tokenFormat.format(call.outputTokenLimit)} output tokens</p>
      ${call.runId ? `<p class="trace-meta trace-response">Run <code>${escape(call.runId)}</code></p>` : ''}
      ${call.responseId ? `<p class="trace-meta trace-response">Response <code>${escape(call.responseId)}</code></p>` : ''}</li>`).join('')}</ol>`;
}

function usageContent(usage, empty) {
  if (!usage) return `<p class="subtext">${empty}</p>`;
  const displayTokens = (stage, name) => stage.reportedRequests ? tokenFormat.format(stage[name]) : '—';
  const cost = usage.estimatedCostUsd == null ? 'Unavailable' : costLabel(usage.estimatedCostUsd);
  const costTitle = usage.pricedRequests > 0 && usage.pricedRequests < usage.requests ? 'Partial estimate (USD)' : 'Estimated cost (USD)';
  const model = (usage.models ?? []).join(', ');
  const stageEntries = Object.entries(usage.stages ?? {});
  const stages = stageEntries.map(([name, stage]) => {
    const label = usageStages[name] ?? 'Other';
    return `<tr><th scope="row">${label}</th><td>${displayTokens(stage, 'inputTokens')}</td><td>${displayTokens(stage, 'outputTokens')}</td></tr>`;
  }).join('');
  const totals = stageEntries.length > 1 ? `<tfoot><tr><th scope="row">Total</th><td>${displayTokens(usage, 'inputTokens')}</td><td>${displayTokens(usage, 'outputTokens')}</td></tr></tfoot>` : '';
  const calls = usage.calls?.length ? `<details class="coach-usage"><summary>Model request trace${usage.calls.length > 1 ? ' · Sequential' : ''}</summary>
    ${usage.stages?.research ? '<p class="trace-meta">Each OpenAI request finishes before the next begins. Open the MCP tab for tool timing inside research requests.</p>' : ''}
    ${modelTraceList(usage.calls, true)}</details>` : '';
  return `${model ? `<p class="usage-model">${escape(model)}</p>` : ''}
    <dl class="usage-totals"><div><dt>${usage.reportedRequests < usage.requests ? 'Reported tokens' : 'Total tokens'}</dt><dd>${displayTokens(usage, 'totalTokens')}</dd></div><div><dt>${costTitle}</dt><dd>${escape(cost)}</dd></div></dl>
    <table aria-label="Tokens by generation stage" class="usage-table"><thead><tr><th scope="col">Stage</th><th scope="col">Input</th><th scope="col">Output</th></tr></thead><tbody>${stages}</tbody>${totals}</table>
    ${usage.cachedInputTokens ? `<p class="usage-note">Input includes ${tokenFormat.format(usage.cachedInputTokens)} cached tokens.</p>` : ''}
    ${usage.pricedRequests < usage.requests ? `<p class="usage-note">Cost data is available for ${usage.pricedRequests} of ${usage.requests} requests.</p>` : ''}${calls}
    <p class="usage-note">Model token costs based on <a class="day-link" href="https://developers.openai.com/api/docs/pricing" target="_blank" rel="noopener noreferrer">OpenAI pricing</a>.</p>`;
}

function usagePanel(usage) {
  return `<section class="panel usage-panel"><h2>AI usage</h2>${usageContent(usage, 'Token usage is available after an OpenAI request.')}</section>`;
}

const costFeatures = {
  course_builder: 'Course Builder',
  material_course: 'Courses from uploaded material',
  coach_action: 'AI Coach actions',
};

function reportedCost(usage) {
  if (usage.estimatedCostUsd == null) return 'Unavailable';
  const price = costLabel(usage.estimatedCostUsd);
  return usage.pricedRequests < usage.requests ? `${price} (partial)` : price;
}

function reportedTokens(usage) {
  return usage.requests && !usage.reportedRequests ? '—' : tokenFormat.format(usage.totalTokens);
}

function costTable(label, column, rows) {
  return `<section class="panel cost-breakdown"><h2>${label}</h2>
    <table class="usage-table cost-table" aria-label="${label}">
      <thead><tr><th scope="col">${column}</th><th scope="col">Requests</th><th scope="col">Tokens</th><th scope="col">Estimated USD</th></tr></thead>
      <tbody>${rows.map(({ name, usage, selected }) => `<tr${selected ? ' class="cost-selected"' : ''}>
        <th scope="row">${escape(name)}${selected ? '<small>Current profile</small>' : ''}</th>
        <td>${tokenFormat.format(usage.requests)}</td><td>${reportedTokens(usage)}</td>
        <td>${escape(reportedCost(usage))}</td></tr>`).join('')}</tbody>
    </table>
  </section>`;
}

function costsPage() {
  const refresh = '<button class="button secondary" type="button" id="refresh-costs">Refresh totals</button>';
  const heading = `<div class="page-heading heading-row"><div><h1>AI costs</h1>
    <p>All-time OpenAI token usage across learner profiles in this workspace.</p></div>${costState?.report ? refresh : ''}</div>`;
  if (costState?.error) return `${heading}<section class="panel"><p role="status">${escape(costState.error)}</p>
    <div class="form-actions">${refresh}</div></section>`;
  if (!costState?.report) return `${heading}<section class="panel"><p role="status">Loading usage…</p></section>`;
  const { overall, profiles, features, recentCalls, profileId: selectedProfile } = costState.report;
  const featureRows = Object.entries(costFeatures).map(([kind, name]) => ({ name, usage: features[kind] })).filter(row => row.usage);
  return `${heading}<div class="stack"><section class="panel">
    <h2>Workspace total</h2>
    <dl class="usage-totals cost-totals">
      <div><dt>Estimated spend</dt><dd>${escape(reportedCost(overall))}</dd></div>
      <div><dt>${overall.reportedRequests < overall.requests ? 'Reported tokens' : 'Total tokens'}</dt><dd>${reportedTokens(overall)}</dd></div>
      <div><dt>OpenAI requests</dt><dd>${tokenFormat.format(overall.requests)}</dd></div>
    </dl>
    ${overall.pricedRequests < overall.requests ? `<p class="usage-note">A cost estimate is available for ${overall.pricedRequests} of ${overall.requests} requests.</p>` : ''}
    <p class="usage-note">Estimates use recorded model token usage and <a class="day-link" href="https://developers.openai.com/api/docs/pricing" target="_blank" rel="noopener noreferrer">OpenAI pricing</a>.</p>
  </section>
  ${costTable('By learner profile', 'Learner', profiles.map(item => ({ ...item, selected: item.id === selectedProfile })))}
  ${featureRows.length ? costTable('By feature', 'Feature', featureRows) : ''}
  ${recentCalls?.length ? `<section class="panel"><h2>Recent model requests</h2>${modelTraceList(recentCalls)}</section>` : ''}
  </div>`;
}

async function loadCosts() {
  const loading = {};
  costState = loading;
  render();
  try {
    loading.report = await (await api('/api/costs')).json();
  } catch (error) {
    loading.error = error.message;
  }
  if (costState === loading && route().page === 'costs') render();
}

function changePanel(attempt) {
  return `<section class="panel adjustments"><h2>Latest plan update</h2><p class="subtext">${escape(attempt.change)}</p></section>`;
}

function dueLabel({ dueDay, dueDate }, prefix = 'Day') {
  return `${prefix} ${dueDay}${dueDate ? ` <span aria-hidden="true">·</span> <time datetime="${dueDate}">${escape(dueFormat.format(new Date(`${dueDate}T00:00:00Z`)))}</time>` : ''}`;
}

function resourceLink(source) {
  const url = publicResourceUrl(source.url);
  if (!url) return '';
  return `<a class="source-link" href="${escape(url)}" target="_blank" rel="noopener noreferrer">${escape(source.title)}</a>`;
}

function sessionResources(resources) {
  const entries = (resources ?? []).filter(source => publicResourceUrl(source.url));
  if (!entries.length) return '';
  return `<div class="assigned-sources"><strong>Resources for this session</strong><ul>${entries.map(source => `<li>
    ${resourceLink(source)} <span class="source-meta">${escape(source.kind)} · ${escape(source.origin)}</span><p>${escape(source.use)}</p></li>`).join('')}</ul></div>`;
}

function listedSources(course) {
  const library = new Map();
  function add(source, assignment) {
    const url = publicResourceUrl(source.url);
    if (!url) return;
    if (!library.has(url)) library.set(url, { ...source, assignments: [], extra: '' });
    const entry = library.get(url);
    if (assignment) entry.assignments.push({ ...assignment, use: source.use });
    else entry.extra = source.use;
  }
  course.weeks.forEach(week => week.sessions.forEach(session => {
    (session.resources ?? []).forEach(source => add(source, { session }));
  }));
  (course.research?.additionalResources ?? []).forEach(source => add(source));
  return [...library.values()];
}

function coachMaterialLink(course) {
  return settings.materials?.some(material => material.id === course.materialId)
    ? `<a class="button secondary" href="#coach/${escape(course.materialId)}">Open in AI Coach</a>` : '';
}

function resourcesPage(course) {
  if (course.materialId) {
    const materialLink = coachMaterialLink(course);
    const readings = course.weeks.map((week, index) => {
      const sessions = week.sessions.filter(session => session.references?.length);
      if (!sessions.length) return '';
      return `<section class="panel"><p class="tag">Week ${index + 1}</p><h2>${escape(week.title)}</h2>
        <ol class="document-reading-list">${sessions.map(session => `<li>
          <a class="day-link" href="#plan/${escape(session.id)}">${dueLabel(session)} · ${escape(session.title)}</a>
          ${coachCitations(session.references, escape, true)}</li>`).join('')}</ol></section>`;
    }).join('');
    return `<div class="page-heading heading-row"><div><h1>Document readings</h1><p>${escape(course.materialName)}</p>
      ${materialLink ? '' : '<p>The original upload was removed. Saved excerpts are available below.</p>'}</div>
      <div class="plan-actions"><a href="#plan" class="button secondary">View study plan</a>${materialLink}</div></div>
      <div class="stack">${readings || '<section class="panel"><p>No saved document readings for this course.</p></section>'}</div>`;
  }
  const sources = listedSources(course);
  const status = course.research?.status;
  const description = sources.length ? `All ${sources.length} ${sources.length === 1 ? 'source' : 'sources'} in your ${escape(course.skill)} course, with what to use each one for.` : `Resources for your ${escape(course.skill)} course.`;
  const emptyText = course.source === 'demo' ? 'Built-in plans include source lists for the example skills. Use AI Research to find sources for other skills.'
    : status === 'unassigned' ? 'The search returned results, but none matched the planned work closely enough to assign.' : 'Public resource search returned no usable links for this course.';
  return `<div class="page-heading heading-row"><div><h1>Resources</h1><p>${description}</p></div><a href="#plan" class="button secondary">View study plan</a></div>
    <div class="stack resource-library">${sources.length ? sources.map(source => `<article class="panel resource-card">
      <div class="source-kinds"><span class="tag">${escape(source.kind)}</span><span class="source-meta">${escape(new URL(source.url).hostname)} · ${escape(source.origin)}</span></div>
      <h2>${resourceLink(source)}</h2>
      ${source.assignments.length ? `<ul class="source-assignments">${source.assignments.map(({ session, use }) => `<li><a class="day-link" href="#plan/${escape(session.id)}">${dueLabel(session)}</a><p>${escape(use)}</p></li>`).join('')}</ul>` : ''}
      ${source.extra ? `<p class="subtext"><strong>Extra practice or reading.</strong> ${escape(source.extra)}</p>` : ''}
    </article>`).join('') : `<section class="panel"><h2>No sources attached</h2><p class="subtext">${emptyText}</p></section>`}</div>`;
}

function plannedTime(minutes) {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return [hours ? `${hours} hr` : '', rest || !hours ? `${rest} min` : ''].filter(Boolean).join(' ');
}

function assessmentStatus(quiz) {
  if (quiz.status === 'passed') return 'Passed';
  if (quiz.pendingReviewId) return 'Review required';
  return quiz.status === 'retry' ? 'Retake ready' : 'Pending';
}

function plan(course, openSession) {
  const draft = course.approval?.status === 'pending';
  const sourceLabel = { model: 'AI-generated course', library: 'Approved library', demo: 'Built-in course', coach: 'Course from your material' };
  const approvalLabel = { pending: 'Draft for review', approved: 'Approved and shared' };
  const { done, total, percent, latest } = course.progress;
  const sources = listedSources(course);
  const sourceCount = `${sources.length} ${sources.length === 1 ? 'source' : 'sources'}`;
  const hasMcpSources = sources.some(source => source.origin.endsWith(' MCP'));
  const columns = course.weeks.map((week, i) => `<section class="panel" aria-labelledby="heading-${week.id}">
    <div class="heading-row"><div><span class="tag">Week ${i + 1}${week.complete && !draft ? ' · Complete' : ''}</span><h2 id="heading-${week.id}" style="margin-top:7px">${escape(week.title)}</h2></div><span class="meta">${plannedTime(week.plannedMinutes)} planned</span></div>
    ${week.outcome ? `<p class="subtext"><strong>Weekly outcome.</strong> ${escape(week.outcome)}</p>` : ''}
    <div class="session-list">${week.sessions.map(session => {
      const complete = Boolean(course.completed[session.id]);
      return `<details id="session-${escape(session.id)}" class="lesson" ${session.id === openSession ? 'open' : ''}>
        <summary><span><span class="day-label">${dueLabel(session, 'By Day')}</span>${escape(session.title)}</span><span class="tag">${complete ? '✓ Done' : `${session.minutes} min`}</span></summary>
        <div class="lesson-body"><p>${escape(session.content)}</p>${session.example ? `<div class="worked-example"><strong>Worked example</strong><p>${escape(session.example)}</p></div>` : ''}
          ${session.steps?.length ? `<div><strong>To complete</strong><ol class="study-steps">${session.steps.map(step => `<li>${escape(step)}</li>`).join('')}</ol></div>` : ''}
          ${session.doneWhen ? `<div class="done-when"><strong>Done when</strong><p>${escape(session.doneWhen)}</p></div>` : ''}
          ${sessionResources(session.resources)}
          ${coachCitations(session.references, escape, true)}
          ${draft ? '' : `<button class="button ${complete ? 'secondary' : 'primary'}" type="button" data-session="${session.id}">${complete ? 'Undo completion' : 'Mark complete'}</button>`}
        </div></details>`;
    }).join('')}</div>
    ${week.quiz ? `<div class="assessment-row"><div><span class="day-label">${dueLabel(week.quiz, 'By Day')}</span><strong>Weekly assessment</strong> <span class="meta">${week.quiz.questions.length} questions · ${week.quiz.minutes} min${draft ? '' : ` · ${assessmentStatus(week.quiz)}`}</span></div>${draft ? '' : `<a class="button secondary" href="#assessments/${week.quiz.id}">${week.quiz.status === 'pending' ? 'Take assessment' : 'View results'}</a>`}</div>` : ''}
  </section>`).join('');
  return `<div class="page-heading heading-row"><div><span class="tag">${approvalLabel[course.approval?.status] ?? sourceLabel[course.source]}</span><h1>${escape(course.skill)} study plan</h1><p>${escape(course.goal)}</p>
    <div class="meta"><span>${escape(course.level)}</span><span>${course.weeks.length} ${course.weeks.length === 1 ? 'week' : 'weeks'}</span><span>${course.hours} ${course.hours === 1 ? 'hour' : 'hours'} per week baseline</span><span><strong>${plannedTime(course.progress.plannedMinutes)} total planned</strong></span></div></div>
    <div class="plan-actions"><a href="#courses" class="button secondary">My courses</a>${course.materialId
      ? coachMaterialLink(course)
      : '<a href="#planner" class="button secondary">New course</a>'}</div></div>
    ${draft ? `<section class="panel plan-approval" aria-labelledby="approval-title">
      <h2 id="approval-title">Review your study plan</h2>
      <p class="subtext">Check the lessons, practice and sources below. Approving starts your course and shares its curriculum with future learners on this server. The content may include details from your goal.</p>
      <div class="form-actions"><button class="button primary" type="button" id="approve-plan">Approve and share plan</button><span id="approval-status" class="form-status error" role="status"></span></div>
    </section>` : ''}
    <div class="plan-grid"><div class="stack">${columns}</div><div class="stack">
      ${draft ? '' : nextTaskPanel(course.nextTask)}
      ${observabilityPanel(course)}
      ${latest ? changePanel(latest) : ''}
      ${draft ? '' : `<section class="panel side-panel"><h2>Course progress</h2>${progressBar(percent)}<p class="subtext">${done} of ${total} sessions complete</p><a href="#progress" class="button secondary">View progress</a></section>`}
      <section class="panel side-panel"><h2>${course.materialId ? 'Document readings' : 'Learning resources'}</h2><p class="subtext">${course.materialId
        ? `${escape(course.materialName)}${course.materialCoverage?.assigned ? ` · ${course.materialCoverage.assigned} assigned ${course.materialCoverage.assigned === 1 ? 'passage' : 'passages'}.` : ''}`
        : sources.length ? `${sourceCount} ${course.source === 'library' ? 'from the approved curriculum' : hasMcpSources ? 'found through public MCP search' : 'selected for this course'}.`
          : 'No public sources are linked to this plan.'}</p><a href="#resources" class="button secondary">${course.materialId ? 'Read by study day' : 'Open resource library'}</a></section>
    </div></div>`;
}

function nextTaskPanel(task) {
  if (!task) return '<section class="panel next-task"><h2>Course complete</h2><p class="subtext">All scheduled sessions and assessments are complete.</p></section>';
  const path = task.kind === 'assessment' ? 'assessments' : 'plan';
  return `<section class="panel side-panel next-task"><div class="agent-panel-heading"><span class="panel-icon" aria-hidden="true">✦</span><div><h2>Your next step</h2><p class="subtext">Day ${task.dueDay} · ${escape(task.title)}</p></div></div>
    <a class="button primary" href="#${path}/${escape(task.id)}${task.retry ? '/retry' : ''}">${task.kind === 'assessment' ? 'Open assessment' : 'Open study session'}</a></section>`;
}

function assessments(course) {
  return `<div class="page-heading"><h1>Assessments</h1><p>Check your understanding of ${escape(course.skill)}. Your result updates the study plan.</p></div>
    <div class="stack quiz-layout">${course.weeks.map((week, index) => {
      if (!week.quiz) return '';
      const last = course.attempts.findLast(attempt => attempt.quizId === week.quiz.id);
      return `<section class="panel"><div class="heading-row"><div><span class="tag">Week ${index + 1} · ${assessmentStatus(week.quiz)}</span><h2 style="margin-top:7px">${escape(week.title)}</h2><p class="subtext">${dueLabel(week.quiz, 'By Day')} · ${week.quiz.questions.length} questions${last ? ` · Latest score ${last.percent}%` : ''}</p></div>
        <a class="button ${last ? 'secondary' : 'primary'}" href="#assessments/${week.quiz.id}">${last ? 'View results' : 'Take assessment'}</a></div></section>`;
    }).join('')}</div>`;
}

function quizPage(course, week, retake) {
  const quiz = week.quiz;
  const last = course.attempts.findLast(attempt => attempt.quizId === quiz.id);
  const heading = `<div class="page-heading"><div class="heading-row"><div><span class="tag">Week ${course.weeks.indexOf(week) + 1} assessment</span><h1>${escape(week.title)}</h1></div><a href="#assessments" class="button secondary">All assessments</a></div></div>`;
  if (last && (!retake || quiz.pendingReviewId || quiz.status === 'passed')) {
    const nextAction = quiz.pendingReviewId
      ? `<a href="#plan/${escape(quiz.pendingReviewId)}" class="button primary">Open this week’s review</a>`
      : quiz.status === 'retry' ? `<a href="#assessments/${quiz.id}/retry" class="button primary">Retake assessment</a>` : '';
    return `${heading}<div class="stack quiz-layout">
      <section class="panel"><div class="heading-row"><div><div class="score">${last.percent}%</div><p class="subtext"><strong>${last.passed ? 'Passed' : 'Below passing score'}</strong> · ${last.correct} of ${last.total} correct · ${quiz.passPercent}% to pass</p></div>${nextAction}</div>
        <div class="stack">${quiz.questions.map((question, i) => `<div class="feedback ${last.answers[i] === question.correct ? '' : 'missed'}"><strong>${i + 1}. ${escape(question.prompt)}</strong><p>Your answer: ${escape(question.options[last.answers[i]])}</p><p><strong>Correct answer:</strong> ${escape(question.options[question.correct])}</p><p>${escape(question.explanation)}</p></div>`).join('')}</div>
      </section>
      ${changePanel(last)}<div><a class="button primary" href="#plan">View updated study plan</a></div></div>`;
  }
  return `${heading}<form class="panel quiz-layout" id="quiz-form" data-quiz="${quiz.id}">
    <p class="subtext">${quiz.questions.length} questions · ${quiz.minutes} min · ${quiz.passPercent}% required to complete the assessment</p>
    <div class="stack">${quiz.questions.map((question, i) => `<fieldset class="question"><legend>${i + 1}. ${escape(question.prompt)}</legend>
      ${question.options.map((option, n) => `<label class="answer"><input type="radio" name="question-${i}" value="${n}" required> <span>${escape(option)}</span></label>`).join('')}</fieldset>`).join('')}</div>
    <div class="form-actions"><button class="button primary" type="submit">Submit assessment</button><span id="quiz-status" class="form-status error" role="status"></span></div>
  </form>`;
}

function progress(course) {
  const { done, total, percent, minutes, plannedMinutes, latest } = course.progress;
  return `<div class="page-heading"><h1>Progress</h1><p>${escape(course.skill)} · ${escape(course.goal)}</p></div>
    <div class="stat-grid">
      <section class="panel"><h2>Sessions</h2><div class="score">${done}/${total}</div>${progressBar(percent)}</section>
      <section class="panel"><h2>Study time logged</h2><div class="score">${minutes} <small style="font-size:.45em">min</small></div><p class="subtext">${plannedTime(plannedMinutes)} total planned</p></section>
      <section class="panel"><h2>Latest score</h2><div class="score">${latest ? `${latest.percent}%` : '—'}</div></section>
    </div><div class="stack"><section class="panel"><h2>Assessment history</h2>${course.attempts.length ? `<ul class="history">${course.attempts.toReversed().map(attempt => `<li><span><strong>${escape(course.weeks.find(week => week.id === attempt.quizId)?.title)}</strong><br>${dateFormat.format(new Date(attempt.date))}</span><strong>${attempt.percent}% · ${attempt.passed ? 'Passed' : 'Below passing score'}</strong></li>`).join('')}</ul>` : '<p class="subtext">Your assessment scores will appear here after you take a quiz.</p>'}</section>${latest ? changePanel(latest) : ''}</div>`;
}

function activeCourse() {
  return state.courses.find(course => course.id === state.active);
}

function profilesPage() {
  const name = settings.profiles.find(profile => profile.id === profileId).name;
  return `<div class="page-heading"><h1>Learner profiles</h1>
    <p>Switch profiles to see each learner’s courses and progress. All profiles can use the approved course library.</p></div>
    <div class="profile-grid">
      <form class="panel" data-profile-form="rename">
        <h2>Current profile</h2>
        <div class="field"><label for="current-profile-name">Current profile name</label><input id="current-profile-name" name="name" type="text" maxlength="50" value="${escape(name)}" required></div>
        <div class="form-actions"><button class="button secondary" type="submit">Save name</button><span class="form-status error" role="status"></span></div>
      </form>
      <form class="panel" data-profile-form="create">
        <h2>Add a learner</h2>
        <div class="field"><label for="new-profile-name">New profile name</label><input id="new-profile-name" name="name" type="text" maxlength="50" placeholder="e.g. Maya" required></div>
        <div class="form-actions"><button class="button primary" type="submit">Create profile</button><span class="form-status error" role="status"></span></div>
      </form>
    </div>`;
}

function render(focus = false, openSession) {
  const { page, detail, mode } = route();
  const course = activeCourse();
  document.querySelector('#breadcrumb').textContent = pageNames[page];
  document.querySelectorAll('[data-nav]').forEach(link => {
    if (link.dataset.nav === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  showMode(page, course);
  profilePicker.innerHTML = settings ? `<span class="select-wrap"><select aria-label="Learner profile">${settings.profiles.map(profile => `<option value="${escape(profile.id)}" ${profile.id === profileId ? 'selected' : ''}>${escape(profile.name)}</option>`).join('')}</select></span>` : '';
  picker.innerHTML = state.courses.length > 1 ? `<span class="select-wrap"><select aria-label="Active course" id="active-course">${state.courses.map(item => `<option value="${item.id}" ${item.id === state.active ? 'selected' : ''}>${escape(item.skill)} · ${modeLabels[courseMode(item)]}</option>`).join('')}</select></span>` : '';
  if (!settings) main.innerHTML = `<section class="panel"><h1>${connectionError ? 'Agent unavailable' : 'Opening your workspace…'}</h1>${connectionError ? `<p class="subtext">${escape(connectionError)}</p><div class="course-actions"><button class="button primary" id="retry-connection" type="button">Try again</button></div>` : ''}</section>`;
  else if (page === 'planner') main.innerHTML = planner();
  else if (page === 'coach') {
    main.innerHTML = coachWorkspace(detail, coachState, settings, { escape, select, browserDate, usagePanel, moderationCard });
    if (detail && coachState.requested !== detail) void openCoachMaterial(detail);
  }
  else if (page === 'courses') main.innerHTML = coursesPage();
  else if (page === 'costs') {
    main.innerHTML = costsPage();
    if (!costState) void loadCosts();
  }
  else if (page === 'profiles') main.innerHTML = profilesPage();
  else if (page === 'evaluations') {
    main.innerHTML = '<p>Opening evaluations…</p>';
    import('./evaluations.js').then(({ evaluationsPage }) => {
      if (route().page === page) evaluationsPage(main, api, escape);
    }).catch(() => {
      if (route().page === page) main.textContent = 'Dashboard unavailable. Check that the updated server is running.';
    });
  }
  else if (!course) main.innerHTML = emptyPage(page);
  else if (page === 'plan') main.innerHTML = plan(course, openSession ?? detail);
  else if (page === 'resources') main.innerHTML = resourcesPage(course);
  else if (course.approval?.status === 'pending') main.innerHTML = `<section class="panel side-panel"><h1>Study plan awaiting approval</h1><a class="button primary" href="#plan">Review study plan</a></section>`;
  else if (page === 'progress') main.innerHTML = progress(course);
  else {
    const week = course.weeks.find(item => item.quiz?.id === detail);
    main.innerHTML = week ? quizPage(course, week, mode === 'retry') : assessments(course);
  }
  if (focus) main.focus({ preventScroll: true });
  if (page === 'plan' && detail && !openSession) document.getElementById(`session-${detail}`)?.scrollIntoView({ block: 'nearest' });
}

function setActive(id) {
  state.active = id;
  writeLocal(profileKey(keys.active), id);
}

function keepCourse(course) {
  const index = state.courses.findIndex(item => item.id === course.id);
  if (index === -1) state.courses.unshift(course);
  else state.courses[index] = course;
}

async function openCoachMaterial(id) {
  const loading = { requested: id, allowAI: false };
  coachState = loading;
  try {
    loading.current = await (await api(`/api/coach/materials/${encodeURIComponent(id)}`)).json();
  } catch (error) {
    loading.error = error.message;
  }
  if (coachState === loading && route().page === 'coach') render();
}

function encodeUpload(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(',', 2)[1]);
    reader.onerror = () => reject(new Error('Could not read the selected file.'));
    reader.readAsDataURL(file);
  });
}

function coachRequestId(form, data) {
  const signature = JSON.stringify(data);
  if (form.dataset.signature !== signature) {
    form.dataset.signature = signature;
    form.dataset.requestId = crypto.randomUUID();
  }
  return form.dataset.requestId;
}

function askCoachCost(estimate) {
  const { model, requests, maxRequests, estimatedInputTokens, maxOutputTokens, estimatedCostUsd } = estimate;
  coachCostDialog.querySelector('#coach-cost-amount').textContent = estimatedCostUsd === null
    ? `Cost estimate unavailable for ${model}. OpenAI may still charge for this request.`
    : `Estimated cost at the full output allowance is ${costFormat.format(estimatedCostUsd)} USD.`;
  const callBudget = maxRequests > requests ? `${requests} planned, up to ${maxRequests} calls with draft repair` : `${requests} ${requests === 1 ? 'call' : 'calls'}`;
  coachCostDialog.querySelector('#coach-cost-tokens').textContent = `${model} · ${callBudget} · about ${tokenFormat.format(estimatedInputTokens)} input tokens · up to ${tokenFormat.format(maxOutputTokens)} output tokens`;
  coachCostDialog.querySelector('#coach-cost-confirm').textContent = estimatedCostUsd === null
    ? 'Continue without a price' : 'Approve and run';
  coachCostDialog.returnValue = 'cancel';
  coachCostDialog.showModal();
  return new Promise(resolve => {
    coachCostDialog.addEventListener('close', () => resolve(coachCostDialog.returnValue === 'approve'), { once: true });
  });
}

async function requestCoachAI(path, form, data, status, runningMessage) {
  const request = { ...data, requestId: coachRequestId(form, data) };
  status.textContent = 'Estimating token cost…';
  let result = await (await api(path, request)).json();
  while (result.costEstimate && form.isConnected) {
    showCoachModeration(result.moderation);
    status.textContent = '';
    if (!await askCoachCost(result.costEstimate) || !form.isConnected || !coachState.allowAI) return null;
    status.textContent = runningMessage;
    result = await (await api(path, { ...request, costApproval: result.costApproval })).json();
  }
  return result.costEstimate ? null : result;
}

function showCoachModeration(decision) {
  if (!decision) return;
  coachState.moderation = decision;
  const panel = main.querySelector('[data-coach-moderation]');
  if (panel) panel.innerHTML = moderationCard(decision);
}

function keepCoachTurn(turn, current) {
  const position = current.turns.findIndex(item => item.id === turn.id);
  if (position < 0) current.turns.push(turn);
  else current.turns[position] = turn;
}

function confirmMaterialRemoval(name) {
  coachRemoveDialog.querySelector('#coach-remove-name').textContent = name;
  coachRemoveDialog.returnValue = 'cancel';
  coachRemoveDialog.showModal();
  return new Promise(resolve => {
    coachRemoveDialog.addEventListener('close', () => resolve(coachRemoveDialog.returnValue === 'remove'), { once: true });
  });
}

async function submitCoach(event) {
  event.preventDefault();
  if (coachBusy || profilePending || generating || mutationPending) return;
  const form = event.target;
  const type = form.dataset.coachForm;
  const fields = new FormData(form);
  const status = type === 'remove' ? main.querySelector('#coach-remove-status') : form.querySelector('[role=status]');
  const controls = [...form.querySelectorAll('button[type=submit]')];
  const current = coachState.current;
  const requiresAI = type === 'course' || type === 'turn';
  status.classList.remove('error');
  if (requiresAI && !coachState.allowAI) {
    status.textContent = 'Allow sending selected excerpts to OpenAI before continuing.';
    status.classList.add('error');
    main.querySelector('#coach-consent').focus();
    return;
  }
  try {
    coachBusy = true;
    if (type === 'remove' && (!await confirmMaterialRemoval(current.material.name) || !form.isConnected)) return;
    controls.forEach(button => { button.disabled = true; });
    if (type === 'upload') {
      const file = fields.get('file');
      if (!file?.size || file.size > 12 * 1024 * 1024) throw new Error('Choose a nonempty file up to 12 MB.');
      status.textContent = 'Extracting study text…';
      const result = await (await api('/api/coach/materials', { name: file.name, content: await encodeUpload(file) })).json();
      settings.materials.unshift(result.material);
      coachState = { current: { material: result.material, turns: [] }, requested: result.material.id, allowAI: false };
      navigate(`coach/${result.material.id}`);
      return;
    }
    const base = `/api/coach/materials/${encodeURIComponent(current.material.id)}`;
    if (type === 'remove') {
      status.textContent = 'Removing material…';
      const result = await (await api(`${base}/remove`, {})).json();
      settings.materials = result.materials;
      if (coachState.current === current) coachState = {};
      announce('Study material removed.');
      if (route().page === 'coach' && route().detail === current.material.id) {
        history.replaceState(null, '', '#coach');
        render(true);
      } else {
        render();
      }
      return;
    }
    if (type === 'course') {
      const data = { skill: fields.get('skill'), goal: fields.get('goal'), level: fields.get('coach-level'),
        weeks: Number(fields.get('coach-weeks')), hours: Number(fields.get('coach-hours')),
        startDate: fields.get('startDate'), allowAI: true };
      const result = await requestCoachAI(`${base}/course`, form, data, status, 'Drafting lessons and assessments from your material…');
      if (!result) return;
      const { course } = result;
      keepCourse(course);
      setActive(course.id);
      announce('Your course from the uploaded material is ready.');
      navigate('plan');
      return;
    }
    let result;
    if (type === 'quiz') {
      const turn = current.turns.find(item => item.id === form.dataset.turn);
      const answers = turn.questions.map((_, index) => Number(fields.get(`question-${index}`) ?? NaN));
      result = await (await api(`${base}/quiz/${turn.id}`, { answers })).json();
      announce(`Quiz graded. ${result.turn.attempt.correct} of ${result.turn.attempt.total} correct.`);
    } else {
      const data = { action: event.submitter?.value || 'answer', question: fields.get('question'),
        courseId: state.active, allowAI: true };
      result = await requestCoachAI(`${base}/turns`, form, data, status, 'Reading the relevant passages…');
      if (!result) return;
    }
    keepCoachTurn(result.turn, current);
    if (coachState.current === current && route().page === 'coach') {
      if (type === 'turn') showCoachModeration(result.turn.moderation);
      render();
      const card = document.getElementById(`coach-turn-${result.turn.id}`);
      card?.scrollIntoView({ block: 'nearest' });
      card?.focus({ preventScroll: true });
    }
  } catch (error) {
    if (requiresAI && coachState.current === current) showCoachModeration(error.moderation);
    status.textContent = error.message || 'The coach could not complete this request.';
    status.classList.add('error');
  } finally {
    coachBusy = false;
    controls.forEach(button => { button.disabled = false; });
  }
}

function showLiveActivity() {
  const panel = main.querySelector('[data-live-observability]');
  if (!panel) return;
  panel.querySelector('#observe-activity').innerHTML = agentTimeline(pendingActivity, 'Waiting for the agent…');
  panel.querySelector('#observe-memory').innerHTML = memoryTimeline(pendingActivity, 'Waiting for the agent…');
  panel.querySelector('#observe-moderation').innerHTML = moderationContent(pendingActivity);
}

function showLiveUsage() {
  const target = main.querySelector('[data-live-observability] #observe-usage');
  if (!target) return;
  const wasOpen = target.querySelector('details')?.open;
  target.innerHTML = usageContent(pendingUsage, 'Token usage and estimated cost appear after an OpenAI request.');
  if (wasOpen && pendingUsage?.calls?.length) target.querySelector('details').open = true;
}

function showLiveTrace() {
  const target = main.querySelector('[data-live-observability] #observe-mcp');
  if (!target) return;
  const prior = new Map([...target.querySelectorAll('details[data-lookup]')].map(item => [item.dataset.lookup, item.open]));
  target.innerHTML = traceContent(pendingTrace, true);
  for (const item of target.querySelectorAll('details[data-lookup]')) {
    if (prior.has(item.dataset.lookup)) item.open = prior.get(item.dataset.lookup);
  }
}

async function generationFromStream(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let result;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const rows = buffer.split('\n');
      buffer = done ? '' : rows.pop();
      for (const row of rows.filter(line => line.trim())) {
        const item = JSON.parse(row);
        if (item.type === 'error') throw Object.assign(new Error(item.error), { intentStopped: item.intentStopped });
        if (item.type === 'activity') {
          pendingActivity.push(item.activity);
          showLiveActivity();
        }
        if (item.type === 'usage') {
          pendingUsage = item.usage;
          showLiveUsage();
        }
        if (item.type === 'mcp_trace') {
          pendingTrace = item.trace;
          showLiveTrace();
        }
        if (item.type === 'course' || item.type === 'research_approval') result = item;
      }
      if (done) break;
    }
  } finally {
    reader.releaseLock();
  }
  if (!result) throw new Error('The agent connection closed before the course was ready. Try again.');
  return result;
}

function researchDecision(reason) {
  researchDialog.querySelector('#research-reason').textContent = reason === 'library_miss'
    ? 'The approved library has no matching plan for this request.'
    : 'AI Research finds public sources and drafts a new study plan.';
  const summary = researchDialog.querySelector('#research-memory');
  summary.open = false;
  summary.querySelector('div').innerHTML = memoryTimeline(pendingActivity, 'The request is waiting for your approval.');
  researchDialog.returnValue = 'cancel';
  researchDialog.showModal();
  return new Promise(resolve => {
    researchDialog.addEventListener('close', () => resolve(researchDialog.returnValue === 'live'), { once: true });
  });
}

async function generate(event) {
  event.preventDefault();
  if (generating || profilePending || coachBusy) return;
  const form = event.target;
  const fields = new FormData(form);
  const button = form.querySelector('button[type=submit]');
  const mode = fields.get('mode');
  const status = form.querySelector('#form-status');
  status.classList.remove('error');
  try {
    const brief = { mode, skill: fields.get('skill'), goal: fields.get('goal'), level: fields.get('level'), weeks: Number(fields.get('weeks')), hours: Number(fields.get('hours')), startDate: fields.get('startDate') };
    const signature = JSON.stringify(brief);
    if (form.dataset.signature !== signature) {
      form.dataset.signature = signature;
      const { requestId, ...pending } = pendingResearchRequest() ?? {};
      form.dataset.requestId = JSON.stringify(pending) === signature ? requestId : crypto.randomUUID();
    }
    generating = true;
    button.disabled = true;
    form.querySelector('.mode-picker').disabled = true;
    status.textContent = mode === 'ai' ? 'Preparing the research request…' : 'Checking for an approved course…';
    pendingActivity = [];
    pendingUsage = null;
    pendingTrace = null;
    showLiveActivity();
    showLiveUsage();
    showLiveTrace();
    const request = { ...brief, requestId: form.dataset.requestId };
    let result = await generationFromStream(await api('/api/courses', request));
    if (result.type === 'research_approval') {
      rememberResearchRequest(request);
      if (!form.isConnected) return;
      status.textContent = 'Waiting for research approval…';
      const approved = await researchDecision(result.reason);
      if (!approved) {
        forgetResearchRequest(request.requestId);
        main.querySelector('.pending-research')?.remove();
        try {
          const { activity } = await (await api(`/api/courses/${request.requestId}/cancel-research`, { token: result.token })).json();
          if (activity) {
            pendingActivity.push(activity);
            showLiveActivity();
          }
        } catch { /* A disconnected browser has not approved any paid work. */ }
        status.textContent = 'Research canceled.';
        return;
      }
      if (!form.isConnected) return;
      status.textContent = 'Checking your goal and preparing your course…';
      pendingActivity = [];
      showLiveActivity();
      result = await generationFromStream(await api('/api/courses', { ...request, researchDecision: { token: result.token, choice: 'live' } }));
    }
    const { course } = result;
    if (!course) throw new Error('Research approval is required. Generate the plan again.');
    forgetResearchRequest(request.requestId);
    keepCourse(course);
    setActive(course.id);
    announce(course.approval?.status === 'pending' ? 'Your draft is ready for review.' : 'Your course is ready.');
    navigate('plan');
  } catch (error) {
    if (error.intentStopped) {
      forgetResearchRequest(form.dataset.requestId);
      main.querySelector('.pending-research')?.remove();
    }
    status.textContent = error.message || 'Course generation failed. Please try again.';
    status.classList.add('error');
  } finally {
    generating = false;
    for (const control of main.querySelectorAll('#course-form .mode-picker, #course-form button[type=submit]')) control.disabled = false;
  }
}

main.addEventListener('change', event => {
  if (event.target.id === 'coach-consent') {
    coachState.allowAI = event.target.checked;
    return;
  }
  if (!event.target.matches('#course-form input[name="mode"]')) return;
  preferredMode = event.target.value;
  writeLocal(profileKey(keys.mode), preferredMode);
  const status = main.querySelector('#form-status');
  status.textContent = '';
  status.classList.remove('error');
  showMode('planner');
  showLiveUsage();
  showLiveTrace();
});

main.addEventListener('submit', async event => {
  if (event.target.matches('[data-coach-form]')) return void submitCoach(event);
  if (event.target.id === 'course-form') return void generate(event);
  if (event.target.matches('[data-profile-form]')) return void saveProfile(event);
  if (event.target.id !== 'quiz-form') return;
  event.preventDefault();
  if (mutationPending || profilePending) return;
  const form = event.target;
  const fields = new FormData(form);
  const course = activeCourse();
  const quizId = form.dataset.quiz;
  const quiz = course.weeks.find(week => week.quiz?.id === quizId).quiz;
  const button = form.querySelector('button[type=submit]');
  try {
    const answers = quiz.questions.map((_, i) => Number(fields.get(`question-${i}`) ?? NaN));
    const signature = JSON.stringify(answers);
    if (form.dataset.signature !== signature) {
      form.dataset.signature = signature;
      form.dataset.requestId = crypto.randomUUID();
    }
    mutationPending = true;
    button.disabled = true;
    const response = await api(`/api/courses/${course.id}/assessments/${quizId}`, { answers, requestId: form.dataset.requestId, today: browserDate() });
    const result = await response.json();
    keepCourse(result.course);
    announce(result.course.progress.latest?.passed ? 'Assessment passed.' : 'Assessment scored. Review added to this week.');
    if (state.active !== course.id) return;
    navigate(`assessments/${quizId}`);
  } catch (error) {
    form.querySelector('#quiz-status').textContent = error.message;
  } finally {
    mutationPending = false;
    button.disabled = false;
  }
});

main.addEventListener('click', async event => {
  const observeTab = event.target.closest('[data-observe-tab]');
  if (observeTab) return activateObservabilityTab(observeTab);
  if (event.target.closest('#retry-connection')) return void connect();
  if (event.target.closest('#refresh-costs')) return void loadCosts();
  if (event.target.closest('#resume-research')) {
    const pending = pendingResearchRequest();
    const form = main.querySelector('#course-form');
    if (!pending || generating || profilePending || coachBusy) return;
    for (const name of ['skill', 'goal', 'level', 'weeks', 'hours', 'startDate']) form.elements[name].value = pending[name];
    form.elements.mode.value = pending.mode;
    form.requestSubmit();
    return;
  }
  const open = event.target.closest('[data-open-course]');
  if (open) {
    setActive(open.dataset.openCourse);
    navigate('plan');
    return;
  }
  const approve = event.target.closest('#approve-plan');
  if (approve) {
    if (mutationPending || profilePending) return;
    const course = activeCourse();
    const status = main.querySelector('#approval-status');
    try {
      mutationPending = true;
      approve.disabled = true;
      const response = await api(`/api/courses/${course.id}/approve`, {});
      const result = await response.json();
      keepCourse(result.course);
      announce('Study plan approved and shared.');
      if (state.active === course.id && route().page === 'plan') render(true, route().detail);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      mutationPending = false;
      approve.disabled = false;
    }
    return;
  }
  const example = event.target.closest('[data-example]');
  if (example) {
    const { skill, goal } = settings.examples[Number(example.dataset.example)];
    const form = main.querySelector('#course-form');
    form.elements.skill.value = skill;
    form.elements.goal.value = goal;
    const status = form.querySelector('#form-status');
    status.textContent = '';
    status.classList.remove('error');
    form.elements.skill.focus();
    return;
  }
  const button = event.target.closest('[data-session]');
  if (!button || mutationPending || profilePending) return;
  const id = button.dataset.session;
  const course = activeCourse();
  const complete = !course.completed[id];
  try {
    mutationPending = true;
    button.disabled = true;
    const response = await api(`/api/courses/${course.id}/sessions/${id}`, { complete });
    const result = await response.json();
    keepCourse(result.course);
    announce(complete ? 'Study session completed.' : 'Completion removed.');
    if (state.active === course.id && route().page === 'plan') {
      render(false, id);
      document.getElementById(`session-${id}`)?.querySelector('button[data-session]')?.focus({ preventScroll: true });
    }
  } catch (error) {
    announce(error.message);
  } finally {
    mutationPending = false;
    button.disabled = false;
  }
});

main.addEventListener('keydown', event => {
  const tab = event.target.closest('[data-observe-tab]');
  if (!tab || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const tabs = [...tab.closest('[role="tablist"]').querySelectorAll('[data-observe-tab]')];
  const current = tabs.indexOf(tab);
  const adjacent = (current + (event.key === 'ArrowLeft' ? tabs.length - 1 : 1)) % tabs.length;
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : adjacent;
  event.preventDefault();
  activateObservabilityTab(tabs[next]);
});

async function saveProfile(event) {
  event.preventDefault();
  if (profilePending || generating || mutationPending || coachBusy) {
    announce('Wait for the current action to finish before updating profiles.');
    return;
  }
  const form = event.target;
  const button = form.querySelector('button[type=submit]');
  const status = form.querySelector('[role=status]');
  const name = new FormData(form).get('name');
  try {
    profilePending = true;
    button.disabled = true;
    status.textContent = '';
    if (form.dataset.profileForm === 'create') {
      const configuration = await (await api('/api/profiles', { name })).json();
      await openProfile(configuration);
      announce('Learner profile created.');
      navigate('planner');
    } else {
      const result = await (await api('/api/profiles/rename', { name })).json();
      settings.profiles = result.profiles;
      announce('Profile name saved.');
      render(true);
    }
  } catch (error) {
    status.textContent = error.message;
  } finally {
    profilePending = false;
    button.disabled = false;
  }
}

profilePicker.addEventListener('change', async event => {
  const select = event.target;
  if (select.value === profileId) return;
  if (profilePending || generating || mutationPending || coachBusy) {
    select.value = profileId;
    announce('Wait for the current action to finish before switching profiles.');
    return;
  }
  try {
    profilePending = true;
    select.disabled = true;
    const configuration = await (await api('/api/workspace', undefined, select.value)).json();
    await openProfile(configuration);
    announce(`Switched to ${configuration.profiles.find(profile => profile.id === profileId).name}.`);
    navigate(route().page);
  } catch (error) {
    select.value = profileId;
    announce(error.message);
  } finally {
    profilePending = false;
    select.disabled = false;
  }
});

picker.addEventListener('change', event => {
  setActive(event.target.value);
  navigate('plan');
});

window.addEventListener('hashchange', () => {
  if (route().page === 'costs') costState = undefined;
  window.scrollTo(0, 0);
  render(true);
});
void connect();
