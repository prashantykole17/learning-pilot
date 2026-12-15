const actionTitles = {
  answer: 'Coach answer',
  summary: 'Summary and key concepts',
  quiz: 'Quick quiz',
  practice: 'Targeted practice',
};

export function coachCitations(references, escape, assigned = false) {
  if (!references?.length) return '';
  return `<div class="coach-citations"><strong>${assigned ? 'Read from the document' : 'Supporting passages'}</strong>
    ${references.map(item => `<div class="coach-passage">
      ${item.use ? `<p>${escape(item.use)}</p>` : ''}
      <details ${assigned ? 'open' : ''}><summary>${escape(item.location)}</summary>
        <blockquote>${escape(item.excerpt)}</blockquote></details></div>`).join('')}
  </div>`;
}

function coachQuiz(turn, escape) {
  if (!turn.questions?.length) return '';
  const attempt = turn.attempt;
  if (attempt) {
    return `<p class="coach-score"><strong>${attempt.percent}% · ${attempt.passed ? 'Passed' : 'Below passing score'}</strong> · ${attempt.correct} of ${attempt.total} correct</p>
      <ol class="coach-feedback">${turn.questions.map((question, i) => `<li><strong>${escape(question.prompt)}</strong>
        <p>Your answer: ${escape(question.options[attempt.answers[i]])}</p>
        <p>Correct answer: ${escape(question.options[question.correct])}</p>
        <p>${escape(question.explanation)}</p></li>`).join('')}</ol>`;
  }
  return `<form data-coach-form="quiz" data-turn="${escape(turn.id)}" class="coach-quiz">
    <p class="subtext">${turn.questions.length} questions · ${turn.passPercent}% to pass</p>
    ${turn.questions.map((question, i) => `<fieldset class="question">
      <legend>${i + 1}. ${escape(question.prompt)}</legend>
      ${question.options.map((option, n) => `<label class="answer"><input type="radio" name="question-${i}" value="${n}" required> <span>${escape(option)}</span></label>`).join('')}
    </fieldset>`).join('')}
    <div class="form-actions"><button class="button primary" type="submit">Grade quiz</button><span class="form-status" role="status"></span></div>
  </form>`;
}

function coachTurn(turn, escape, usagePanel) {
  return `<article class="panel coach-turn" id="coach-turn-${escape(turn.id)}" tabindex="-1">
    <h2>${actionTitles[turn.action]}</h2>
    ${turn.question ? `<p class="coach-prompt">${escape(turn.question)}</p>` : ''}
    <p class="coach-answer">${escape(turn.answer)}</p>
    ${turn.concepts.length ? `<ul class="coach-concepts">${turn.concepts.map(concept => `<li>${escape(concept)}</li>`).join('')}</ul>` : ''}
    ${turn.coverage.used < turn.coverage.total ? `<p class="subtext">Used ${turn.coverage.used} of ${turn.coverage.total} passages.</p>` : ''}
    ${turn.retrieval ? `<p class="trace-meta">Retrieval ${escape(turn.retrieval.method)} · ${escape(turn.retrieval.version)}</p>` : ''}
    ${coachCitations(turn.references, escape)}
    ${coachQuiz(turn, escape)}
    ${turn.usage ? `<details class="coach-usage"><summary>Token usage and cost</summary>${usagePanel(turn.usage)}</details>` : ''}
  </article>`;
}

export function coachWorkspace(detail, state, settings, { escape, select, browserDate, usagePanel, moderationCard }) {
  const material = detail && state.current?.material.id === detail ? state.current.material : null;
  const turns = material ? state.current.turns : [];
  const library = `<aside class="stack coach-library" aria-label="Study materials">
    <section class="panel"><h2>Upload material</h2>
      <form data-coach-form="upload">
        <div class="field coach-field"><label for="coach-file">Choose a file</label><input id="coach-file" type="file" name="file" accept=".pdf,.docx,.epub,.txt,.md" required>
          <small>PDF, DOCX, EPUB, TXT, or Markdown. Up to 12 MB.</small></div>
        <div class="form-actions"><button class="button secondary" type="submit">Upload material</button><span class="form-status" role="status"></span></div>
      </form>
    </section>
    ${settings.materials?.length ? `<section class="panel"><h2>Your materials</h2>
      <nav class="coach-materials" aria-label="Uploaded materials">${settings.materials.map(file => `<a href="#coach/${escape(file.id)}" ${detail === file.id ? 'aria-current="page"' : ''}>
        <strong>${escape(file.name)}</strong><small>${escape(file.format)} · ${file.passageCount} ${file.passageCount === 1 ? 'passage' : 'passages'}</small></a>`).join('')}</nav>
    </section>` : ''}
  </aside>`;
  const heading = '<div class="page-heading"><h1>AI Learning Coach</h1><p>Build a custom course from your document with weekly lessons, assigned reading, practice, and quizzes.</p></div>';
  if (!material) {
    const content = state.error || (detail ? 'Opening your study material…' : 'Upload a document or choose one from your materials.');
    return `${heading}<div class="coach-grid">${library}<section class="panel"><p role="status">${escape(content)}</p></section></div>`;
  }
  const consent = settings.live ? `<label class="coach-consent"><input type="checkbox" id="coach-consent" ${state.allowAI ? 'checked' : ''}>
      <span>${settings.aiModeration ? 'Allow OpenAI to screen my question or learning brief for safety. ' : ''}Selected excerpts and learning context are sent for generation after I approve the cost estimate.</span></label>`
    : '<p class="subtext">Set an OpenAI API key and restart the app to use the coach. Uploaded materials stay in your workspace.</p>';
  const tools = `<section class="panel"><h2>Study with the Coach</h2>
    <form data-coach-form="turn" class="coach-entry">
      <div class="field"><label for="coach-question">Question or topic</label>
        <textarea id="coach-question" name="question" maxlength="1000" rows="3" placeholder="Ask about a concept in the document"></textarea></div>
      <div class="form-actions coach-tools">
        <button class="button primary" type="submit" name="action" value="answer">Ask the coach</button>
        <button class="button secondary" type="submit" name="action" value="summary">Summarize</button>
        <button class="button secondary" type="submit" name="action" value="quiz">Generate quiz</button>
        <button class="button secondary" type="submit" name="action" value="practice">Recommend practice</button>
        <span class="form-status" role="status"></span>
      </div>
    </form></section>`;
  return `${heading}<div class="coach-grid">${library}<div class="stack coach-content">
    <section class="panel"><div class="heading-row"><div><h2>${escape(material.name)}</h2>
      <p class="subtext">${material.passageCount} ${material.passageCount === 1 ? 'passage' : 'passages'} ready to study</p></div>
      <form data-coach-form="remove"><button class="button secondary" type="submit">Remove material</button></form></div>
      <p class="form-status" id="coach-remove-status" role="status"></p>${consent}</section>
    ${settings.live ? `<section class="panel"><h2>Create a custom course</h2>
      <form data-coach-form="course" class="coach-entry">
        <div class="field"><label for="coach-skill">Course topic</label><input id="coach-skill" name="skill" type="text" maxlength="80" required value="${escape(material.name.replace(/\.[^.]+$/, '').slice(0, 80))}"></div>
        <div class="field"><label for="coach-goal">Learning goal</label><textarea id="coach-goal" name="goal" maxlength="500" rows="2" required placeholder="What should you be able to do by the end?"></textarea></div>
        <div class="field-row">
          <div class="field"><label for="coach-level">Experience</label>${select('coach-level', settings.levels, 'Beginner')}</div>
          <div class="field"><label for="coach-weeks">Duration</label>${select('coach-weeks', settings.durations, 4, n => `${n} ${n === 1 ? 'week' : 'weeks'}`)}</div>
          <div class="field"><label for="coach-hours">Weekly time</label>${select('coach-hours', settings.weeklyHours, 3, n => `${n} ${n === 1 ? 'hour' : 'hours'}`)}</div>
        </div>
        <div class="field start-field"><label for="coach-date">Start date</label><input id="coach-date" type="date" name="startDate" value="${browserDate()}" required></div>
        <div class="form-actions"><button class="button primary" type="submit">Generate custom course</button><span class="form-status" role="status"></span></div>
      </form>
    </section>` : ''}
    ${settings.live ? tools : ''}
    ${settings.live ? `<section class="panel"><h2>Agent observability</h2><div data-coach-moderation aria-live="polite">${moderationCard(state.moderation ?? turns.at(-1)?.moderation)}</div></section>` : ''}
    ${turns.slice().reverse().map(turn => coachTurn(turn, escape, usagePanel)).join('')}
  </div></div>`;
}
