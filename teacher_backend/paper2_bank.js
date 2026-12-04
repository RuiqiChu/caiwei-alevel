(() => {
  const $ = id => document.getElementById(id);
  const status = $('p2-status');
  const list = $('p2-list');
  const viewer = $('p2-viewer');
  const pageSize = 18;
  const prefix = 'caiwei-physics:practice:';
  const seed = '9702-2025-MJ-24-Q01';
  let catalogue = [];
  let topics = [];
  let selected = null;
  let paper = null;
  let page = 0;
  let renderVersion = 0;
  const seen = new Set();
  const drafts = new Map();
  const session = fetch('/api/account/session').then(response => response.json()).catch(() => ({}));

  function element(tag, text, attributes = {}) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }

  function button(text, click, className = 'secondary-button') {
    const node = element('button', text, {type: 'button', class: className});
    node.addEventListener('click', click);
    return node;
  }

  function storage(key, id, value) {
    const full = `${prefix}${key}:${id}`;
    try {
      if (value === undefined) return localStorage.getItem(full);
      if (value === null) localStorage.removeItem(full);
      else localStorage.setItem(full, value);
      return true;
    } catch {
      return value === undefined ? null : false;
    }
  }

  async function request(path, options) {
    const response = await fetch(path, options);
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || '本地题库暂时无法读取。');
    return payload;
  }

  function queryFilters(withTopic = true) {
    const year = $('p2-year').value;
    const topic = $('p2-topic').value;
    const collection = $('p2-collection').value;
    return catalogue.filter(row => (!year || row.year === Number(year))
      && (!withTopic || !topic || (row.topic || 'review') === topic)
      && (!collection || storage(collection, row.id) !== null));
  }

  function allVisible() {
    return paper || queryFilters();
  }

  function title(row) {
    return `${row.year} ${row.season} · 9702/${row.component} · Q${row.number}`;
  }

  function renderList() {
    const rows = allVisible();
    const pages = Math.max(1, Math.ceil(rows.length / pageSize));
    page = Math.min(page, pages - 1);
    status.textContent = paper ? `随机试卷 · ${rows.length} 道大题 · ${rows.reduce((n, row) => n + row.marks, 0)} 分`
      : `${rows.length} 道大题`;
    $('p2-page').textContent = `${page + 1} / ${pages}`;
    $('p2-previous').disabled = page === 0;
    $('p2-next').disabled = page + 1 === pages;
    $('p2-random').disabled = !rows.length;
    list.replaceChildren();
    if (paper) list.append(button('退出随机试卷', () => { paper = null; showList(); }));
    rows.slice(page * pageSize, (page + 1) * pageSize).forEach((row, i) => {
      const position = paper ? `第 ${page * pageSize + i + 1} 题 · ` : '';
      list.append(button(`${position}${title(row)} · ${row.marks} 分`, () => openQuestion(row)));
    });
    if (!rows.length) list.append(element('p', '当前筛选没有题目。'));
  }

  function setQuestionAddress(id) {
    const url = new URL(location.href);
    if (id) url.searchParams.set('question', id);
    else url.searchParams.delete('question');
    history.replaceState(null, '', url);
  }

  function showList() {
    renderVersion += 1;
    selected = null;
    setQuestionAddress(null);
    viewer.hidden = true;
    $('p2-listing').hidden = false;
    renderList();
  }

  function shuffle(items) {
    const result = [...items];
    for (let i = result.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [result[i], result[j]] = [result[j], result[i]];
    }
    return result;
  }

  function uniqueGroup(rows) {
    return [...new Map(rows.map(row => [row.group, row])).values()];
  }

  function randomNext() {
    const candidates = uniqueGroup(shuffle(allVisible()).filter(row => row.group !== selected?.group));
    let fresh = candidates.filter(row => !seen.has(row.group));
    if (!fresh.length) {
      seen.clear();
      if (selected) seen.add(selected.group);
      fresh = candidates;
    }
    if (fresh.length) openQuestion(fresh[0]);
    else status.textContent = '当前筛选里没有其他不同的题目。';
  }

  function compose() {
    const controls = $('p2-quota-controls');
    controls.replaceChildren();
    $('p2-quota-error').textContent = '';
    const base = queryFilters(false);
    for (const [code, name] of topics) {
      const max = uniqueGroup(base.filter(row => row.topic === code)).length;
      if (!max) continue;
      const label = element('label', '', {class: 'p2-quota'});
      label.append(element('span', `${code} ${name} (${max})`, {lang: 'en'}),
        element('input', '', {type: 'number', name: code, min: '0', max, step: '1', value: '0'}));
      controls.append(label);
    }
    if (!controls.childElementCount) controls.append(element('p', '当前筛选没有已分类的题目。'));
    $('p2-compose-dialog').showModal();
  }

  function fillSlots(slots) {
    const used = new Map();
    const picks = [];
    function place(index, visited) {
      for (const row of slots[index]) {
        if (visited.has(row.group)) continue;
        visited.add(row.group);
        const previous = used.get(row.group);
        if (previous === undefined || place(previous, visited)) {
          used.set(row.group, index);
          picks[index] = row;
          return true;
        }
      }
      return false;
    }
    return slots.every((_, index) => place(index, new Set())) ? picks : null;
  }

  function generate(event) {
    event.preventDefault();
    const inputs = new FormData(event.currentTarget);
    const base = queryFilters(false);
    const slots = [];
    for (const [code, count] of inputs) {
      if (!Number(count)) continue;
      const candidates = uniqueGroup(shuffle(base.filter(row => row.topic === code)));
      for (let i = 0; i < Number(count); i++) slots.push(candidates);
    }
    const error = $('p2-quota-error');
    if (!slots.length) { error.textContent = '请至少选择一道题。'; return; }
    const picks = fillSlots(slots);
    if (!picks) { error.textContent = '去重后题量不足，请减少部分考点的抽题数量。'; return; }
    paper = shuffle(picks);
    seen.clear();
    page = 0;
    $('p2-compose-dialog').close();
    showList();
  }

  function figures(urls, pages, label) {
    const container = element('div', '', {class: 'p2-figures'});
    urls.forEach((url, index) => {
      const link = element('a', '', {href: url, target: '_blank', rel: 'noopener'});
      link.append(element('img', '', {src: url, loading: 'lazy', alt: `${label} · 第 ${pages[index]} 页`}));
      container.append(link);
    });
    return container;
  }

  function createPad(part, index, draft) {
    const section = element('section', '', {class: 'p2-pad'});
    const label = element('div', `答题区 ${part.label}${part.marks === null ? '' : ` · ${part.marks} 分`}`, {class: 'p2-toolbar p2-spread'});
    const canvas = element('canvas', '', {class: 'p2-canvas', width: '1080', height: '320',
      'aria-label': `书写 ${part.label}`});
    const ctx = canvas.getContext('2d');
    let pointer = null;
    let previous;
    const pad = {canvas, hasInk: false, label: part.label};
    function reset() {
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      pad.hasInk = false;
      draft.ink.delete(index);
    }
    const ink = draft.ink.get(index);
    reset();
    if (ink) { ctx.putImageData(ink, 0, 0); pad.hasInk = true; draft.ink.set(index, ink); }
    label.append(button('清空', reset, 'text-button'));
    section.append(label, canvas);
    function point(event) {
      const rect = canvas.getBoundingClientRect();
      return [(event.clientX - rect.left) * canvas.width / rect.width,
        (event.clientY - rect.top) * canvas.height / rect.height];
    }
    function draw(from, to) {
      ctx.strokeStyle = '#182c35';
      ctx.lineWidth = 4;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(...from);
      ctx.lineTo(...to);
      ctx.stroke();
      pad.hasInk = true;
    }
    canvas.addEventListener('pointerdown', event => {
      if (pointer !== null || event.button !== 0) return;
      pointer = event.pointerId;
      canvas.setPointerCapture(pointer);
      previous = point(event);
      draw(previous, [previous[0] + 0.1, previous[1]]);
    });
    canvas.addEventListener('pointermove', event => {
      if (event.pointerId !== pointer) return;
      const next = point(event);
      draw(previous, next);
      previous = next;
    });
    function finish(event) {
      if (event.pointerId !== pointer) return;
      pointer = null;
      draft.ink.set(index, ctx.getImageData(0, 0, canvas.width, canvas.height));
    }
    canvas.addEventListener('pointerup', finish);
    canvas.addEventListener('lostpointercapture', finish);
    return {section, pad};
  }

  function composeSheets(question, pads) {
    const sheets = [];
    for (let first = 0; first < pads.length; first += 4) {
      const block = pads.slice(first, first + 4);
      const indices = block.map((_, offset) => first + offset);
      const submitted = indices.filter(i => pads[i].hasInk);
      if (!submitted.length) continue;
      const image = document.createElement('canvas');
      image.width = 1080;
      image.height = block.length * 364;
      const ctx = image.getContext('2d');
      block.forEach((pad, offset) => {
        const top = offset * 364;
        ctx.fillStyle = '#e5e5e5';
        ctx.fillRect(0, top, image.width, 44);
        ctx.fillStyle = '#25383b';
        ctx.font = '22px sans-serif';
        ctx.fillText(`${pad.label}${pad.hasInk ? '' : ' — blank'}`, 18, top + 31);
        ctx.drawImage(pad.canvas, 0, top + 44);
      });
      sheets.push({indices, submitted, png: image.toDataURL('image/png').split(',')[1]});
    }
    return request(`/api/paper2/grade?id=${question.id}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(sheets),
    });
  }

  function feedback(result) {
    const panel = element('div', '', {class: 'p2-feedback'});
    panel.append(element('h3', result.needs_review ? 'AI 批改 · 有小问需复核' : `AI 批改 · ${result.score} / ${result.maximum} 分`));
    for (const part of result.parts) {
      const score = part.needs_review ? '待复核' : `${part.score} / ${part.maximum} 分`;
      panel.append(element('p', `${part.label} · ${score}${part.answered ? '' : ' · 未作答'}`));
      if (part.transcription) panel.append(element('p', `识别结果 ${part.transcription}`));
      if (part.feedback) panel.append(element('p', part.feedback));
      for (const point of part.points || []) panel.append(element('p', `${point.code} · ${point.reason}`));
    }
    return panel;
  }

  async function showSolution(question, target, draft) {
    if (!draft.solution) draft.solution = await request(`/api/paper2/solution?id=${question.id}`);
    if (selected?.id !== question.id) return;
    const solution = draft.solution;
    target.replaceChildren();
    if (draft.result) target.append(feedback(draft.result));
    target.append(element('h3', 'Syllabus topics', {lang: 'en'}));
    const topicList = element('ul');
    for (const topic of solution.topics) {
      const role = solution.classification === 'NEEDS_REVIEW' ? 'Candidate' : topic.role === 'PRIMARY' ? 'Primary' : 'Related';
      topicList.append(element('li', `${role} · ${topic.code} ${topic.title}`, {lang: 'en'}));
    }
    if (solution.classification === 'NEEDS_REVIEW') topicList.append(element('li', 'Classification pending review', {lang: 'en'}));
    target.append(topicList, element('h3', '官方评分标准'),
      element('p', `${solution.ms_file} · 页 ${solution.ms_pages.join(', ')}`, {class: 'p2-caption'}),
      figures(solution.ms_images, solution.ms_pages, '官方评分标准'));
  }

  function notesAndDifficulty(question) {
    const panel = element('section');
    const notes = element('details', '', {class: 'p2-notes'});
    const input = element('textarea', '', {rows: '4', maxlength: '12000', 'aria-label': '题目笔记'});
    input.value = storage('note', question.id) || '';
    const message = element('p', '', {role: 'status'});
    notes.append(element('summary', '题目笔记'), input, button('保存笔记', () => {
      message.textContent = storage('note', question.id, input.value.trim() || null) ? '笔记已保存。' : '浏览器无法保存笔记。';
    }), message);
    const difficulty = element('fieldset');
    const buttons = element('div', '', {class: 'p2-rating'});
    const ratingStatus = element('p', '', {role: 'status'});
    const labels = ['拉完了','NPC','人上人','顶级','夯'];
    const path = `/api/account/ratings?question=${question.id}`;
    function paint(score) {
      [...buttons.children].forEach((node, i) => node.setAttribute('aria-pressed', String(i + 1 === score)));
    }
    labels.forEach((label, i) => buttons.append(button(label, async () => {
      const score = i + 1;
      try {
        if ((await session).account?.role === 'student') {
          const result = await request(path, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({score})});
          ratingStatus.textContent = `平均难度 ${result.average.toFixed(1)} / 5 · ${result.count} 人评分`;
        } else {
          if (!storage('rating', question.id, String(score))) throw new Error('浏览器无法保存评分。');
          ratingStatus.textContent = `本机试评 · 已选 ${label}`;
        }
        paint(score);
      } catch (error) { ratingStatus.textContent = error.message; }
    })));
    paint(Number(storage('rating', question.id)));
    session.then(async ({account}) => {
      if (account?.role !== 'student') return;
      try { paint((await request(path)).myScore); }
      catch (error) { ratingStatus.textContent = error.message; }
    });
    difficulty.append(element('legend', '题目难度'), buttons, ratingStatus);
    panel.append(notes, difficulty);
    return panel;
  }

  function renderQuestion(question) {
    const draft = drafts.get(question.id) || {ink: new Map()};
    drafts.set(question.id, draft);
    const navigation = element('div', '', {class: 'p2-toolbar'});
    const favorite = button('', () => {
      const current = storage('favorite', question.id) === '1';
      if (!storage('favorite', question.id, current ? null : '1')) status.textContent = '浏览器无法保存收藏。';
      updateFavorite();
    });
    function updateFavorite() {
      const saved = storage('favorite', question.id) === '1';
      favorite.textContent = saved ? '取消收藏' : '收藏题目';
      favorite.setAttribute('aria-pressed', String(saved));
    }
    updateFavorite();
    navigation.append(button(paper ? '返回试卷' : '返回题库', showList), favorite);
    if (paper) {
      const index = paper.findIndex(row => row.id === question.id);
      if (index > 0) navigation.append(button('试卷上一题', () => openQuestion(paper[index - 1])));
      if (index + 1 < paper.length) navigation.append(button('试卷下一题', () => openQuestion(paper[index + 1])));
    }
    const columns = element('div', '', {class: 'p2-paper'});
    const source = element('section');
    source.append(element('h3', '原卷题面'), element('p', `${question.qp_file} · 页 ${question.qp_pages.join(', ')}`,
      {class: 'p2-caption'}), figures(question.qp_images, question.qp_pages, '原卷题面'));
    const answer = element('section');
    answer.append(element('h3', '答题区'));
    if (!question.gradable) answer.append(element('p', '分值或评分细则待复核。完成后可对照官方评分标准。'));
    const parts = question.parts.length ? question.parts : [{label: '整题', marks: null}];
    const pads = parts.map((part, index) => {
      const {section, pad} = createPad(part, index, draft);
      answer.append(section);
      return pad;
    });
    const actions = element('div', '', {class: 'p2-toolbar'});
    const message = element('p', '', {role: 'status'});
    const solution = element('section', '', {class: 'p2-solution', 'aria-label': '批改与评分标准'});
    const reveal = button('完成作答，查看评分标准', async () => {
      try { await showSolution(question, solution, draft); }
      catch (error) { message.textContent = error.message; }
    });
    if (question.gradable) {
      const grade = button('AI 批改', async () => {
        if (!pads.some(pad => pad.hasInk)) { message.textContent = '请先在答题区填写答案。'; return; }
        grade.disabled = true;
        message.textContent = '正在识别手写答案并按评分标准批改…';
        try {
          draft.result = await composeSheets(question, pads);
          await showSolution(question, solution, draft);
          message.textContent = '';
        } catch (error) { message.textContent = error.message; }
        finally { grade.disabled = false; }
      }, 'primary-button');
      actions.append(grade);
    }
    actions.append(reveal);
    answer.append(actions, message, solution);
    columns.append(source, answer);
    viewer.replaceChildren(navigation, element('h2', `${title(question)} · ${question.marks} 分`),
      columns, notesAndDifficulty(question));
    if (draft.solution) showSolution(question, solution, draft);
  }

  async function openQuestion(row) {
    const version = ++renderVersion;
    selected = row;
    seen.add(row.group);
    setQuestionAddress(row.id);
    viewer.hidden = false;
    $('p2-listing').hidden = true;
    status.textContent = '正在读取试题…';
    viewer.replaceChildren(button('返回题库', showList));
    try {
      const question = await request(`/api/paper2/question?id=${row.id}`);
      if (version !== renderVersion) return;
      status.textContent = paper ? `随机试卷 · 第 ${paper.indexOf(row) + 1} / ${paper.length} 题` : '';
      renderQuestion(question);
    } catch (error) {
      if (version === renderVersion) status.textContent = error.message;
    }
  }

  async function start() {
    const payload = await request('/api/paper2/catalogue');
    catalogue = payload.questions;
    topics = payload.topics;
    for (const year of [...new Set(catalogue.map(row => row.year))]) {
      $('p2-year').append(element('option', String(year), {value: year}));
    }
    for (const [code, name] of topics) $('p2-topic').append(element('option', `${code} ${name}`, {value: code, lang: 'en'}));
    $('p2-topic').append(element('option', '待复核', {value: 'review'}));
    for (const id of ['p2-year','p2-topic','p2-collection']) $(id).addEventListener('change', () => {
      paper = null;
      page = 0;
      seen.clear();
      showList();
    });
    $('p2-random').addEventListener('click', randomNext);
    $('p2-compose').addEventListener('click', compose);
    $('p2-close-compose').addEventListener('click', () => $('p2-compose-dialog').close());
    $('p2-quotas').addEventListener('submit', generate);
    $('p2-previous').addEventListener('click', () => { page--; renderList(); });
    $('p2-next').addEventListener('click', () => { page++; renderList(); });
    renderList();
    const requested = new URLSearchParams(location.search).get('question');
    const initial = catalogue.find(row => row.id === (requested === 'pilot' ? seed : requested));
    if (initial) openQuestion(initial);
  }
  start().catch(error => { status.textContent = error.message; });
})();
