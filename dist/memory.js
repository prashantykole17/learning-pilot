const steps = [
  {
    key: 'shortTerm', title: 'Short-term memory',
    description: 'The agent reads the learner’s current brief while building the plan. These details guide this run.',
    fields: brief => [['Skill', brief.skill], ['Learning goal', brief.goal],
      ['Study schedule', `${brief.level} · ${brief.weeks} weeks · ${brief.hours} hours per week`]],
  },
  {
    key: 'scratchpad', title: 'External scratchpad',
    description: 'LangGraph pauses for research approval. A new graph instance restores the SQLite checkpoint and finds a matching plan approved while the request was paused.',
    fields: checkpoint => [['Paused at', 'Research approval'], ['Stored goal', checkpoint.storedGoal],
      ['Checkpoint after reopening', checkpoint.sameCheckpoint ? 'Same checkpoint recovered' : 'Checkpoint changed'],
      ['Result', checkpoint.sameRequest && checkpoint.resumedAs === 'library' ? 'Same request completed using the approved library' : 'Request did not resume as expected']],
  },
  {
    key: 'episodic', title: 'Episodic memory',
    description: 'The agent remembers what happened on Avery’s quiz. The missed concept becomes a targeted review in the study plan.',
    fields: episode => [['Assessment', episode.assessment], ['Score', `${episode.score}%`],
      ['Missed concepts', episode.missedConcepts.join(', ')], ['Scheduled follow-up', `Day ${episode.studyDay} · ${episode.scheduledSession}`]],
  },
  {
    key: 'longTerm', title: 'Long-term memory',
    description: 'After reopening the learner database, Avery’s study progress and assessment history are still available. Each learner has a separate record.',
    fields: saved => [['Learner', saved.learner], ['Completed study sessions', saved.completedSessions],
      ['Saved assessments', saved.savedAssessments], ['Robin’s courses before library reuse', saved.robinCoursesBeforeReuse]],
  },
  {
    key: 'semantic', title: 'Semantic memory',
    description: 'Avery approves a sample curriculum for the shared library. Library First finds it for Robin’s request and builds a schedule with Robin’s study time.',
    fields: shared => [['Robin’s goal', shared.goal], ['Library match', shared.match],
      ['Robin’s schedule', `${shared.weeklyHours} hours per week · ${shared.firstWeek}`],
      ['Robin’s starting progress', `${shared.completedSessions} completed sessions · ${shared.savedAssessments} assessments`]],
  },
];

export function memoryPage({ result, busy, error, index = 0 }, escape) {
  const heading = `<div class="page-heading heading-row"><div><h1>Memory demo</h1>
    <p>Follow an example study request through Learning Pilot with two sample learners, Avery and Robin.</p></div>
    <button class="button ${result ? 'secondary' : 'primary'}" id="run-memory-demo" type="button" ${busy ? 'disabled' : ''}>${result ? 'Run again' : 'Run memory demo'}</button></div>`;
  if (!result) return `${heading}<section class="panel"><h2>From learning goal to shared curriculum</h2>
    <p class="subtext">The demo runs the real workflow in temporary SQLite databases and uses zero external calls.</p>
    <p class="subtext ${error ? 'error' : ''}" role="status">${escape(error || (busy ? 'Running the memory demo…' : 'Run the demo to step through the saved records.'))}</p></section>`;

  const step = steps[index];
  const record = result[step.key];
  return `${heading}<div class="memory-grid">
    <nav class="panel memory-steps" aria-label="Memory demo steps">${steps.map((item, position) =>
      `<button type="button" class="button secondary" data-memory-step="${position}" ${position === index ? 'aria-current="step"' : ''}>${item.title}</button>`).join('')}</nav>
    <section class="panel" aria-labelledby="memory-step-title">
      <h2 id="memory-step-title" tabindex="-1">${step.title}</h2>
      <p class="subtext">${step.description}</p>
      <dl class="memory-fields">${step.fields(record).map(([label, value]) => `<div><dt>${label}</dt><dd>${escape(value)}</dd></div>`).join('')}</dl>
      <details class="memory-record"><summary>View recorded values</summary><pre>${escape(JSON.stringify(record, null, 2))}</pre></details>
      <div class="form-actions"><span class="form-status">${escape(result.externalCalls)} external calls</span>
        ${index < steps.length - 1 ? `<button class="button primary" type="button" data-memory-step="${index + 1}">Next memory</button>` : ''}</div>
    </section></div>`;
}
