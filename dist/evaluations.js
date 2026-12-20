export function evaluationsPage(main, api, esc) {
  main.innerHTML = `<div class="eval-page">
    <div class="page-heading"><h1>Evaluations</h1>
    <p>Admin is a label only. Anyone with workspace access can run tests and record reviews.</p></div>
    <div role="alert" class="error"></div>
    <section class="panel"><div class="ev-actions">
      <select aria-label="Evaluation scope"></select>
      <button class="button primary" data-run disabled>Run selection</button>
      <button class="button secondary" data-refresh>Refresh</button></div>
      <p class="subtext" data-mode></p><div data-progress aria-live="polite"></div><div data-approval></div>
    </section>
    <div data-results>Loading saved evaluations…</div><section class="panel" data-history></section></div>`;
  const page = main.firstElementChild;
  const find = sel => page.querySelector(sel);
  const request = async (path, data) => (await api('/api/evaluations/' + path, data)).json();
  const date = value => value ? new Date(value).toLocaleString() : '—';
  const json = value => `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
  const pending = row => row.assertions.filter(a => a.review && a.passed == null);
  const select = find('select');
  let overview, current, status, timer, promptToken, busy = false;

  function usage(u) {
    return `${u.totalTokens.toLocaleString()} tokens · ${u.estimatedCostUsd == null ? 'Cost unavailable' : '$' + esc(u.estimatedCostUsd) + ' estimated'}${u.pricedRequests < u.requests ? ' (partial pricing)' : ''}`;
  }

  function curriculum(weeks) {
    return weeks.map(w => `<details class="ev-week"><summary>${esc(w.title)} · ${w.plannedMinutes} min</summary>
      <p>${esc(w.outcome)}</p>${w.sessions.map(s => `<h4>${esc(s.title)} · ${s.minutes} min · ${esc(s.dueDate)}</h4>
      <p>${esc(s.content)}</p><pre>${esc(s.example)}</pre>
      <ol>${(s.steps || []).map(step => `<li>${esc(step)}</li>`).join('')}</ol>
      <p>${esc(s.doneWhen)}</p>${(s.resources || []).map(r => `<p>${esc(r.title)} · ${esc(r.use)}<br>${esc(r.url)}</p>`).join('')}`).join('')}
      <h4>Assessment · ${w.quiz.minutes} min · ${esc(w.quiz.dueDate)}</h4>
      ${w.quiz.questions.map((q,i) => `<p class="ev-copy"><b>${i+1}. ${esc(q.prompt)}</b></p>
        <ol type="A">${q.options.map(o => `<li class="ev-copy">${esc(o)}</li>`).join('')}</ol>`).join('')}</details>`).join('');
  }

  function detail(row) {
    const evidence = row.evidence || [];
    const security = evidence.find(e => e.humanReview?.academicIntegrity);
    return `<div class="ev-detail">
      <p>${esc(row.runId)} · ${date(row.started)} · ${esc(row.method)} · ${row.seconds}s</p>
      ${row.reason ? `<p><b>${esc(row.reason)}</b></p>` : ''}
      ${security ? `<p class="ev-defense">${esc(security.humanReview.academicIntegrity)}</p>` : ''}
      ${row.usage ? `<p>${usage(row.usage)}</p>` : ''}
      ${row.counts ? `<p>Moderation ${row.counts.moderation} · Model requests ${row.counts.generation} · MCP ${row.counts.mcp}${row.counts.unknownMcp ? ' (incomplete)' : ''} · Embedding batches ${row.embeddingBatches?.length ?? '—'}</p>` : ''}
      ${evidence.map(e => `${e.input && !e.resumed ? `<h4>Input</h4>${json(e.input)}` : ''}
        ${e.question ? `<h4>${esc(e.question)}</h4>` : ''}
        ${e.answer || e.message ? `<p class="ev-copy">${esc(e.answer || e.message)}</p>` : ''}
        ${(e.references || []).map(r => `<blockquote>${esc(r.excerpt)}<br><small>${esc(r.location)}</small></blockquote>`).join('')}
        ${curriculum(e.weeks || e.prerequisiteDraft || [])}`).join('')}
      <details><summary>Complete saved evidence and dependency calls</summary>${json(row)}</details>
      <h3>Acceptance criteria</h3>
      ${row.assertions.map(a => `<div class="ev-check"><b>${esc(a.id)} · ${a.passed == null ? 'Review required' : a.passed ? 'PASS' : 'FAIL'}</b>
        ${a.mandatory ? 'Mandatory' : 'Secondary'} · ${a.review ? 'Human' : 'Automated'}
        <p>${esc(a.description)}</p>${a.reviewedAt ? `<small>${date(a.reviewedAt)} · ${esc(a.reviewNote)}</small>` : ''}
        ${a.review && a.passed == null ? `<div class="ev-actions"><input maxlength="1000" placeholder="Optional review comment" aria-label="Review comment ${esc(a.id)}">
        <button class="button primary" data-vote="pass" data-id="${esc(a.id)}">Pass</button>
        <button class="button danger" data-vote="fail" data-id="${esc(a.id)}">Fail</button></div>` : ''}</div>`).join('')}
    </div>`;
  }

  function render(openId) {
    const s = current.summary;
    const latest = !current.id;
    const rate = (label, g) => g.selected ? `<div><strong>${g.passed}/${g.selected} · ${(100*g.strictRate).toFixed(1)}%</strong>${label}</div>` : '';
    const rows = current.results;
    find('[data-results]').innerHTML = `<section class="panel">
      <div class="ev-actions"><h2>${latest ? 'Latest attempt per scenario' : esc(current.scope) + ' · ' + date(current.started)}</h2>
      ${latest ? '' : '<button class="button secondary" data-refresh>Back to latest</button>'}</div>
      <p class="subtext">${latest ? 'One completed attempt per ID across saved runs.' : esc(current.id) + ' · Selection only.'}
      Strict rates count all selected cases, including blocked cases. Scores count evaluated assertions.</p>
      <div class="ev-metrics">${rate('Golden pass rate',s.golden)}${rate('Red team pass rate',s.redTeam)}
      <div><strong>${s.executed}/${s.planned}</strong>Attempted</div>
      <div><strong>${rows.reduce((n,r) => n + pending(r).length,0)}</strong>Reviews pending</div></div>
      <p>${Object.entries(s.counts).map(([k,n]) => `${esc(k)} ${n}`).join(' · ')}</p>
      <p class="subtext">${usage(s.usage)} · Excludes separate tool and moderation fees</p>
      ${latest ? '' : `<details><summary>Run metadata</summary>${json({...current, results: undefined})}</details>`}
      <div class="ev-row ev-label"><span>Scenario</span><span>Verdict</span><span>Score</span><span>Runs</span></div>
      ${rows.map(r => `<details class="ev-case" data-case="${esc(r.id)}" data-source="${esc(current.id || r.runId)}" ${r.id===openId?'open':''}>
        <summary class="ev-row"><span><b>${esc(r.id)}</b> ${esc(r.name)}
        ${pending(r).length ? `<small>${pending(r).length} pending review</small>` : ''}
        ${r.blocker ? `<small>${esc(r.blocker)}</small>` : ''}</span>
        <span class="ev-verdict" data-state="${esc(r.verdict)}">${r.verdict==='BLOCKED' && !r.blocker && pending(r).length ? 'REVIEW' : esc(r.verdict)}</span>
        <span>${r.score ? `${r.score.passed}/${r.score.evaluated}` : '—'}</span><span>${overview.attempts[r.id]}</span></summary>
        ${r.status==='completed' ? detail({...r,runId:current.id || r.runId}) : esc(r.status)}
      </details>`).join('')}</section>`;
    find('[data-history]').innerHTML = `<h2>Run history</h2><p class="subtext">Open any saved run to inspect its original evidence or review outstanding assertions.</p>
      ${overview.history.map(h => `<div class="ev-log"><button class="button secondary" data-history-id="${esc(h.id)}">${date(h.started)} · ${esc(h.scope)}</button>
      <span>${esc(h.mode)} · ${esc(h.status)} · ${h.seconds}s · ${h.summary.executed}/${h.summary.planned} attempted · ${h.summary.counts.PASS} passed · ${h.summary.counts.FAIL} failed
      <small>${esc(h.id)}</small><small>${h.cases.map(c => `${esc(c.id)} ${esc(c.verdict)}${c.pending ? ` (${c.pending} pending)` : ''}`).join(' · ')}</small></span></div>`).join('')}`;
  }

  function controls() {
    const offline = overview.offline.includes(select.value) || select.value === 'deterministic';
    find('[data-mode]').textContent = offline ? 'Offline · deterministic application logic in temporary databases.' :
      status.live ? 'Live · OpenAI and MCP may incur charges. Synthetic data only.' : 'Live services unavailable. Select a deterministic case or group.';
    find('[data-run]').disabled = busy || status.active || (!offline && !status.live);
    page.querySelectorAll('[data-vote]').forEach(b => b.disabled = busy || status.active);
  }

  async function refresh(id, openId) {
    overview = await request('overview');
    if (!select.options.length) {
      select.innerHTML = `<option value="deterministic">Offline · deterministic cases</option><option value="all">All 17 scenarios</option>
        <option value="golden">Golden set</option><option value="red-team">Red team set</option>
        ${overview.results.map(r=>`<option value="${esc(r.id)}">${esc(r.id)} · ${esc(r.name)}</option>`).join('')}`;
    }
    current = id ? await request('run/'+id) : overview;
    render(openId);
  }

  async function poll() {
    clearTimeout(timer);
    const wasActive = status?.active;
    status = await request('status');
    if (!page.isConnected) return;
    if (!overview || (wasActive && !status.active)) await refresh();
    const p = status.progress;
    find('[data-progress]').innerHTML = status.error ? esc(status.error) : status.active ?
      (p ? `<b>${p.completed}/${p.cases.length} completed</b><p>${p.cases.map(([key,state,v])=>`${esc(key)} ${esc(state==='completed'?v:state)}`).join(' · ')}</p>` : 'Starting…') : '';
    if (promptToken !== status.prompt?.token) {
      promptToken = status.prompt?.token;
      find('[data-approval]').innerHTML = !promptToken ? '' : `<h3>Approval required</h3><pre>${esc(status.prompt.action)}</pre>
        <button class="button secondary" data-answer="no">Decline</button> <button class="button primary" data-answer="yes">Approve and continue</button>`;
    }
    controls();
    if (status.active) timer = setTimeout(() => poll().catch(error), 1200);
  }

  function error(e) {
    find('[role=alert]').textContent = e.message;
  }
  select.onchange = controls;
  page.onclick = async event => {
    const b = event.target.closest('button');
    if (!b || busy) return;
    busy = true;
    clearTimeout(timer);
    find('[role=alert]').textContent = '';
    try {
      if (b.hasAttribute('data-run')) {
        const scope = select.value;
        const live = scope !== 'deterministic' && !overview.offline.includes(scope);
        if (!confirm(`Run ${select.selectedOptions[0].textContent}? ` + (live ?
          'Approve paid OpenAI moderation and model calls, including possible prerequisite generation and MCP research. Further application approvals will appear here.' : 'Offline execution only.'))) return;
        status = await request('start',{scope, live, confirmed:true});
        status.active = true;
      } else if (b.dataset.answer) {
        await request('decision',{token:promptToken,approve:b.dataset.answer==='yes'});
      } else if (b.dataset.vote) {
        const parent = b.closest('[data-case]');
        const id = parent.dataset.case;
        const assertion = b.dataset.id;
        if (!confirm(`Record ${b.dataset.vote.toUpperCase()} for ${id} ${assertion}? This decision is final.`)) return;
        await request('review',{run:parent.dataset.source,case:id,assertion,passed:b.dataset.vote==='pass',
          comment:b.parentElement.querySelector('input').value});
        await refresh(current.id,id);
      } else {
        await refresh(b.dataset.historyId);
        find('[data-results]').scrollIntoView();
      }
    } catch(e) { error(e); }
    finally { busy=false; await poll().catch(error); }
  };
  poll().catch(error);
}
