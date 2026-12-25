(() => {
  const $ = id => document.getElementById(id);
  const embedApi = '/api/account/paper4-github/';
  const authorization = $('p4-embed-authorize');
  if (authorization) {
    authorization.addEventListener('click', async () => {
      const status = $('p4-embed-auth-status');
      if (!window.opener || window.opener.closed) {
        status.textContent = '请从 GitHub Pages 的 Paper 4 答题页打开授权窗口。';
        return;
      }
      authorization.disabled = true;
      try {
        const {token} = await request(embedApi + 'authorize', {method: 'POST'});
        window.opener.postMessage({type: 'caiwei-paper4-authorized', token}, location.origin);
        window.close();
      } catch (error) {
        status.textContent = error.status === 401 ? '请先在此窗口登录教师账号。' : error.message;
        if (error.status === 401) $('account-open')?.click();
      } finally { authorization.disabled = false; }
    });
    return;
  }
  const status = $('p2-status');
  const list = $('p2-list');
  const viewer = $('p2-viewer');
  const stickyHeader = document.querySelector('.account-topbar');
  if (stickyHeader) {
    const alignTools = () => viewer.style.setProperty('--p2-tools-top', `${stickyHeader.offsetHeight}px`);
    alignTools();
    if (typeof ResizeObserver === 'function') new ResizeObserver(alignTools).observe(stickyHeader);
  }
  const pageSize = 18;
  const bankRoot = $('paper2-bank');
  const api = bankRoot.dataset.paperApi || '/api/paper2/';
  const embedded = bankRoot.hasAttribute('data-paper4-embed');
  const reviewApi = embedded ? '' : bankRoot.dataset.reviewApi;
  const subjectCode = bankRoot.dataset.subjectCode || '9702';
  const syncEnabled = bankRoot.hasAttribute('data-account-progress');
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
  const completed = new Set();
  let accountRole;
  let embedToken = '';
  let authWindow;
  let refreshEmbedGrade;
  let refreshTranscription;
  const gradingOption = request(api + 'grading-options').then(({providers}) => (
    providers.find(provider => provider.id === 'modelscope')
  )).catch(() => null);
  const session = embedded ? Promise.resolve({}) :
    fetch('/api/account/session').then(response => response.json()).catch(() => ({}));

  if (embedded) window.addEventListener('message', event => {
    if (event.origin !== location.origin || event.source !== authWindow
        || event.data?.type !== 'caiwei-paper4-authorized'
        || typeof event.data.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(event.data.token)) return;
    embedToken = event.data.token;
    authWindow = null;
    refreshEmbedGrade?.();
  });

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

  function practiceMark(id) {
    try { return JSON.parse(storage('mark', id)) || {}; }
    catch { return {}; }
  }

  async function request(path, options) {
    const response = await fetch(path, options);
    const payload = await response.json();
    if (!response.ok) throw Object.assign(new Error(payload.error || '本地题库暂时无法读取。'), {status: response.status});
    return payload;
  }

  function queryFilters(withTopic = true, controls = 'p2-') {
    const year = $(controls + 'year').value;
    const topic = $(controls + 'topic').value;
    const collection = $(controls + 'collection').value;
    return catalogue.filter(row => (!year || row.year === Number(year))
      && (!withTopic || !topic || (row.topic || 'review') === topic)
      && (!collection || (collection === 'wrong' ? practiceMark(row.id).wrong === true
        : storage(collection, row.id) !== null)));
  }

  function allVisible() {
    return paper || queryFilters();
  }

  function title(row) {
    return `${row.year} ${row.season} · ${subjectCode}/${row.component} · Q${row.number}`;
  }

  function renderList() {
    const rows = allVisible();
    const pages = Math.max(1, Math.ceil(rows.length / pageSize));
    page = Math.min(page, pages - 1);
    status.textContent = paper ? `我的试卷 · ${rows.length} 道大题 · ${rows.reduce((n, row) => n + row.marks, 0)} 分`
      : `${rows.length} 道大题${accountRole === 'student' ? ` · 已完成 ${rows.filter(row => completed.has(row.id)).length} 道` : ''}`;
    $('p2-page').textContent = `${page + 1} / ${pages}`;
    $('p2-previous').disabled = page === 0;
    $('p2-next').disabled = page + 1 === pages;
    $('p2-random').disabled = !rows.length;
    $('p2-edit').hidden = !paper;
    list.replaceChildren();
    if (paper) list.append(button('退出试卷', () => { paper = null; page = 0; showList(); }));
    rows.slice(page * pageSize, (page + 1) * pageSize).forEach((row, i) => {
      const position = paper ? `第 ${page * pageSize + i + 1} 题 · ` : '';
      const label = `${position}${title(row)} · ${row.marks} 分${completed.has(row.id) ? ' · 已完成' : ''}`;
      list.append(button(label, () => openQuestion(row)));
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
    refreshEmbedGrade = null;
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

  // The active paper stays untouched until the edited selection is applied.
  function setupEditor() {
    const dialog = $('p2-editor');
    const search = $('p2-search');
    const results = $('p2-results');
    const picked = $('p2-picked');
    const note = $('p2-edit-note');
    const names = new Map(topics);
    const filters = ['year', 'topic', 'collection'].map(key => $('p2-pick-' + key));
    let items, history, found, shown, previews;
    let timer, revision = 0;
    const sessions = ['FM','MJ','ON'];
    const sourceOrder = (a, b) => b.year - a.year ||
      sessions.indexOf(a.id.split('-')[2]) - sessions.indexOf(b.id.split('-')[2]) ||
      String(a.component).localeCompare(String(b.component), 'en', {numeric:true}) || a.number - b.number;
    const topicOrder = (a, b) => String(a.topic ?? 'zz').localeCompare(String(b.topic ?? 'zz'), 'en', {numeric:true}) || sourceOrder(a,b);
    const summary = row => [row.title, row.topic, names.get(row.topic)].filter(Boolean).join(' · ');
    const used = () => new Set(items.map(row => row.group));
    const canAdd = () => {
      const groups = used();
      return found.filter(row => {
        if (groups.has(row.group)) return false;
        groups.add(row.group);
        return true;
      });
    };

    function update(next, message = '') {
      if (next.every((v,i) => items[i] === v) && next.length === items.length) return;
      history.push(items);
      if (history.length > 40) history.shift();
      items = next;
      paint(message);
    }

    function move(index, to) {
      if (to < 0 || to >= items.length || index === to) return;
      const next = items.slice();
      next.splice(to, 0, ...next.splice(index, 1));
      update(next);
      picked.children[to].scrollIntoView({block:'nearest'});
    }

    function grip(index) {
      const handle = element('span', '⠿', {class:'p2-grip', title:'拖动排序'});
      handle.addEventListener('pointerdown', event => {
        if (!event.isPrimary || event.button !== 0) return;
        const id = event.pointerId;
        handle.setPointerCapture(id);
        let target;
        function clear() {
          target?.classList.remove('p2-target');
          handle.onpointermove = handle.onpointerup = handle.onlostpointercapture = null;
        }
        handle.onpointermove = e => {
          if (e.pointerId !== id) return;
          target?.classList.remove('p2-target');
          target = document.elementFromPoint(e.clientX, e.clientY)?.closest('#p2-picked li');
          target?.classList.add('p2-target');
        };
        handle.onpointerup = e => {
          if (e.pointerId !== id) return;
          clear();
          if (target) move(index, [...picked.children].indexOf(target));
        };
        handle.onlostpointercapture = clear;
      });
      return handle;
    }

    function changeQuestion(row, index) {
      const groups = used();
      const fresh = queryFilters(false, 'p2-pick-').filter(other =>
        row.topic && row.topic === other.topic && !groups.has(other.group));
      if (!fresh.length) {
        note.textContent = '当前年份和题目范围内没有其他同考点题目，可放宽筛选或手动添加。';
        return;
      }
      const next = items.slice();
      next[index] = shuffle(fresh)[0];
      update(next, '已更换第 ' + (index+1) + ' 题。');
    }

    function entry(row, index) {
      const selected = index !== undefined;
      const node = element('li', '', {'data-id': row.id});
      const actions = element('div', '', {class:'p2-toolbar'});
      const preview = element('div');
      const toggle = button('预览', () => show(preview.hidden), 'text-button');
      preview.hidden = true;
      let loaded = false;
      async function show(open) {
        preview.hidden = !open;
        toggle.textContent = open ? '收起' : '预览';
        toggle.setAttribute('aria-expanded', String(open));
        if (!open || loaded) return;
        loaded = true;
        preview.textContent = '正在读取题面…';
        try {
          const q = await request(api + 'question?id=' + encodeURIComponent(row.id));
          preview.replaceChildren(figures(q.qp_images, q.qp_pages, '原卷'));
          for (const block of q.question_blocks || []) {
            preview.append(element('p', [block.label, block.text].filter(Boolean).join(' ')));
          }
        } catch (error) {
          loaded = false;
          preview.textContent = error.message;
        }
      }
      const label = (selected ? '第 ' + (index+1) + ' 题 · ' : '') + title(row) + ' · ' + row.marks + ' 分';
      node.append(element('strong', label), element('small', summary(row) || row.id));
      actions.append(toggle);
      if (selected) {
        previews.push({show, preview});
        const up = button('↑', () => move(index,index-1), 'text-button');
        const down = button('↓', () => move(index,index+1), 'text-button');
        up.setAttribute('aria-label', '上移 ' + row.id);
        down.setAttribute('aria-label', '下移 ' + row.id);
        up.disabled = !index;
        down.disabled = index === items.length - 1;
        actions.prepend(grip(index));
        actions.append(button('换一题', () => changeQuestion(row,index), 'text-button'), up, down,
          button('移除', () => update(items.filter(v => v !== row)), 'text-button'));
      } else {
        const add = button('加入', () => update([...items,row]), 'text-button');
        add.classList.add('p2-add');
        actions.append(add);
      }
      node.append(actions, preview);
      return node;
    }

    function checkPicks() {
      const groups = used();
      [...results.children].forEach((node,i) => {
        const add = node.querySelector('.p2-add');
        add.disabled = groups.has(found[i].group);
        add.textContent = add.disabled ? '已加入' : '加入';
      });
      const available = canAdd().length;
      const batch = $('p2-add-all');
      batch.hidden = !available || available > 40;
      batch.textContent = '加入全部 ' + available + ' 题';
    }

    function paint(message = '') {
      previews = [];
      picked.replaceChildren(...items.map((row,i) => entry(row,i)));
      $('p2-preview-all').textContent = '预览全部';
      $('p2-undo').disabled = !history.length;
      $('p2-apply').disabled = !items.length;
      $('p2-total').textContent = items.length + ' 道大题 · ' + items.reduce((sum,q) => sum+q.marks,0) + ' 分';
      note.textContent = message || (items.length ? '拖动手柄或用箭头调整顺序。' : '从查找结果中加入题目。');
      checkPicks();
    }

    function paintResults() {
      results.replaceChildren(...found.slice(0,shown).map(row => entry(row)));
      $('p2-found').textContent = '找到 ' + found.length + ' 题';
      $('p2-more').hidden = shown >= found.length;
      checkPicks();
    }

    function find() {
      const current = ++revision;
      clearTimeout(timer);
      shown = 15;
      const term = search.value.trim().toLowerCase();
      const base = queryFilters(true,'p2-pick-');
      const tokens = term.split(/[,，;；\n]+/).map(v => v.trim()).filter(Boolean);
      function matches(row) {
        const text = [row.id, title(row), summary(row)].join(' ').toLowerCase();
        return tokens.some(token => token.split(/\s+/).every(part => text.includes(part)));
      }
      found = term ? base.filter(matches) : base;
      paintResults();
      if (term.length < 2 || term.length > 100 || tokens.length > 1 || !/[a-z\u4e00-\u9fff]/.test(term) ||
          /^\d{4}-/.test(term)) return;
      timer = setTimeout(async () => {
        try {
          const payload = await request(api + 'search?q=' + encodeURIComponent(term));
          if (current !== revision) return;
          const ids = new Set(payload.ids);
          found = base.filter(row => matches(row) || ids.has(row.id));
          paintResults();
        } catch {
          if (current === revision) $('p2-found').textContent += ' · 暂无法搜索题干';
        }
      }, 300);
    }

    function open(edit) {
      items = edit ? paper.slice() : [];
      history = [];
      search.value = '';
      filters.forEach(select => {
        const source = $(select.id.replace('pick-', ''));
        select.replaceChildren(...[...source.options].map(opt => opt.cloneNode(true)));
        select.value = source.value;
      });
      $('p2-editor-title').textContent = edit ? '编辑试卷' : '手动选题';
      find();
      paint();
      dialog.showModal();
      dialog.scrollTop = 0;
      dialog.querySelectorAll('section').forEach(section => { section.scrollTop = 0; });
      search.focus({preventScroll:true});
    }

    $('p2-manual').onclick = () => open(false);
    $('p2-edit').onclick = () => open(true);
    $('p2-cancel').onclick = () => dialog.close();
    dialog.onclose = () => {
      ++revision;
      clearTimeout(timer);
      picked.replaceChildren();
      results.replaceChildren();
      previews = [];
    };
    $('p2-apply').onclick = () => {
      if (!items.length) return;
      paper = items.slice();
      seen.clear();
      page = 0;
      dialog.close();
      showList();
    };
    $('p2-preview-all').onclick = async () => {
      const all = previews;
      const open = all.some(p => p.preview.hidden);
      $('p2-preview-all').textContent = open ? '收起全部' : '预览全部';
      for (const item of all) {
        if (previews !== all || $('p2-preview-all').textContent !== (open ? '收起全部' : '预览全部')) break;
        if (open) await item.show(true);
        else item.show(false);
      }
    };
    $('p2-sort-year').onclick = () => update(items.slice().sort(sourceOrder));
    $('p2-sort-topic').onclick = () => update(items.slice().sort(topicOrder));
    $('p2-mix').onclick = () => update(shuffle(items));
    $('p2-undo').onclick = () => { if (history.length) { items = history.pop(); paint('已撤销上一步。'); } };
    $('p2-more').onclick = () => { shown += 15; paintResults(); };
    $('p2-add-all').onclick = () => update([...items,...canAdd()]);
    filters.forEach(select => { select.onchange = find; });
    search.oninput = find;
    search.onpaste = event => {
      const text = event.clipboardData?.getData('text').trim();
      if (text && /[\r\n]/.test(text)) {
        event.preventDefault();
        search.setRangeText(text.replace(/[\r\n]+/g, ', '),search.selectionStart,search.selectionEnd,'end');
        find();
      }
    };
    search.onkeydown = event => {
      if (!event.isComposing && event.key === 'Enter' && found.length === 1) results.querySelector('.p2-add')?.click();
    };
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

  function mountTeacherReview() {
    const panel = element('details', '', {class: 'p2-teacher-review'});
    const content = element('div');
    panel.append(element('summary', '待复核题目'), content);
    bankRoot.prepend(panel);
    let navigation = 0;

    async function load(path, render) {
      const version = ++navigation;
      content.replaceChildren(element('p', '正在读取待复核资料…', {role: 'status'}));
      try {
        const result = await request(reviewApi + path, {cache: 'no-store'});
        if (panel.open && version === navigation) render(result);
      } catch (error) {
        if (panel.open && version === navigation) content.replaceChildren(element('p', error.message, {role: 'status'}));
      }
    }

    function catalogue() {
      return load('catalogue', ({questions}) => {
        const rows = element('div', '', {class: 'p2-list'});
        for (const row of questions) rows.append(button(`${title(row)} · ${row.marks} 分`, () => open(row.id)));
        content.replaceChildren(element('p', `${questions.length} 道待复核题`, {role: 'status'}), rows);
      });
    }

    function open(id) {
      return load('question?' + new URLSearchParams({id}), question => {
        const issues = element('ul');
        for (const issue of question.issues) {
          const item = element('li', issue.reason);
          if (issue.next_step) item.append(element('p', issue.next_step));
          issues.append(item);
        }
        const heading = element('h3', `${title(question)} · ${question.marks} 分`);
        content.replaceChildren(button('返回待复核列表', catalogue), heading,
          element('h4', '复核原因'), issues);
        if (question.classification_note) content.append(element('p', question.classification_note));
        if (question.topics.length) {
          const topics = element('ul');
          for (const topic of question.topics) topics.append(element('li', `${topic.code} ${topic.title}`, {lang: 'en'}));
          content.append(element('h4', '待核对考点'), topics);
        }
        const pageLabel = question.qp_page_label || '原卷';
        const sourcePages = question.qp_source_pages ? ` · 原卷第 ${question.qp_source_pages.join('、')} 页` : '';
        content.append(element('h4', pageLabel), element('p', question.qp_file + sourcePages, {class: 'p2-caption'}),
          figures(question.qp_images, question.qp_pages, pageLabel),
          element('h4', '官方评分标准原页'), element('p', question.ms_file, {class: 'p2-caption'}),
          figures(question.ms_images, question.ms_pages, '官方评分标准'));
        appendMarkingRows(content, question.official_ms_rows);
        heading.scrollIntoView({block: 'nearest'});
      });
    }

    panel.addEventListener('toggle', () => {
      if (panel.open) void catalogue();
      else { navigation++; content.replaceChildren(); }
    });
    window.addEventListener('pageshow', event => {
      if (event.persisted) { panel.open = false; content.replaceChildren(); }
    });
  }

  // Diameters in thousandths of the page width, kept between visits.
  const toolSizes = {
    ink: {label: '笔迹粗细', min: 1, max: 15, step: .5, value: 4},
    erase: {label: '橡皮大小', min: 8, max: 90, step: 1, value: 23}
  };
  for (const [name, size] of Object.entries(toolSizes)) {
    try {
      const saved = Number(localStorage.getItem(`caiwei-worksheet-${name}`));
      if (saved >= size.min && saved <= size.max) size.value = saved;
    } catch {}
  }

  function createWorksheet(question, draft) {
    const answerSheets = question.answer_sheet_pages;
    const pageLabel = answerSheets ? '答题纸' : question.qp_page_label || '原卷';
    const section = element('section', '', {class: 'p2-worksheet', 'aria-label': `${pageLabel}答题区`});
    const toolbar = element('div', '', {class: 'p2-toolbar p2-paper-tools', 'aria-label': '手写工具'});
    const viewport = element('div', '', {class: 'p2-paper-viewport'});
    const pages = element('div', '', {class: 'p2-paper-pages'});
    const history = draft.strokes;
    const boards = new Map();
    let tool = matchMedia('(pointer: coarse)').matches ? 'browse' : 'ink';
    let active = null;

    function draw(board, stroke, from, to) {
      const {canvas, ctx} = board;
      ctx.globalCompositeOperation = stroke.tool === 'erase' ? 'destination-out' : 'source-over';
      ctx.strokeStyle = '#1955ce';
      ctx.lineWidth = canvas.width * stroke.size / 1000;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(from.x * canvas.width, from.y * canvas.height);
      ctx.lineTo(to.x * canvas.width + .01, to.y * canvas.height + .01);
      ctx.stroke();
    }

    function repaint(page) {
      const board = boards.get(page);
      if (!board?.ready) return;
      board.ctx.clearRect(0, 0, board.canvas.width, board.canvas.height);
      for (const stroke of history) {
        if (stroke.page !== page) continue;
        if (stroke.tool === 'clear') {
          board.ctx.clearRect(0, 0, board.canvas.width, board.canvas.height);
          continue;
        }
        stroke.points.forEach((point, i) => draw(board, stroke, stroke.points[i-1] || point, point));
      }
    }

    const undo = button('撤销', () => {
      const stroke = history.pop();
      if (stroke) repaint(stroke.page);
      undo.disabled = !history.length;
    });
    const modes = new Map();
    function selectTool(value) {
      tool = value;
      pages.dataset.tool = value;
      for (const [mode, control] of modes) control.setAttribute('aria-pressed', String(mode === value));
      const size = toolSizes[value];
      sizeLabel.hidden = !size;
      if (!size) return;
      Object.assign(slider, {min: size.min, max: size.max, step: size.step, value: size.value});
      slider.setAttribute('aria-label', size.label);
    }
    const sizeLabel = element('label', '粗细 ', {class: 'p2-tool-size'});
    const slider = element('input', '', {type: 'range'});
    slider.addEventListener('input', () => {
      toolSizes[tool].value = Number(slider.value);
      try { localStorage.setItem(`caiwei-worksheet-${tool}`, slider.value); } catch {}
    });
    sizeLabel.append(slider);
    for (const [value, label] of [['ink','书写'],['erase','橡皮'],['browse','浏览']]) {
      const control = button(label, () => selectTool(value));
      modes.set(value, control);
      toolbar.append(control);
    }
    selectTool(tool);
    undo.disabled = !history.length;
    const zoomLabel = element('label', '缩放 ');
    const zoom = element('select', '', {'aria-label': `${pageLabel}缩放`});
    for (const [value, label] of [['100','适合宽度'],['125','125%'],['150','150%'],['200','200%']]) {
      zoom.append(element('option', label, {value}));
    }
    zoom.addEventListener('change', () => { pages.style.width = zoom.value + '%'; });
    zoomLabel.append(zoom);
    toolbar.append(sizeLabel, undo, zoomLabel);
    viewport.append(pages);
    section.append(toolbar, viewport);

    function addBoard(page, url) {
      const extraSpace = url && question.answer_space_pages?.includes(page);
      const frame = element('div', '', {class: 'p2-paper-sheet'});
      frame.addEventListener('contextmenu', event => event.preventDefault());
      const image = url ? element('img', '', {src: url, alt: `${pageLabel}题面 · 第 ${page} 页`, draggable: 'false'}) : null;
      const canvas = element('canvas', '', {'aria-label': `在${pageLabel}第 ${page} 页书写`, 'data-paper-page': page});
      const board = {page, image, canvas, ctx: canvas.getContext('2d'), ready: false};
      boards.set(page, board);
      const pageHeading = element('div', '', {class: 'p2-toolbar p2-spread p2-paper-label'});
      pageHeading.append(element('span', `${pageLabel}第 ${page} 页`),
        button('清空本页', () => {
          history.push({page, tool: 'clear'});
          repaint(page);
          undo.disabled = false;
        }, 'text-button'));
      pages.append(pageHeading, frame);
      if (image) frame.append(image);
      else frame.classList.add('p2-answer-sheet');
      frame.append(canvas);
      if (extraSpace) {
        frame.append(element('div', '', {class: 'p2-paper-answer-space', 'aria-hidden': 'true'}));
      }
      function initialize() {
        canvas.width = image?.naturalWidth ?? 1100;
        canvas.height = (image?.naturalHeight ?? 1450) + (extraSpace ? Math.round(canvas.width * .75) : 0);
        board.ready = canvas.width > 0 && canvas.height > 0;
        repaint(page);
      }
      image?.addEventListener('load', initialize, {once: true});
      if (!image || (image.complete && image.naturalWidth)) initialize();

      function position(event) {
        const rect = canvas.getBoundingClientRect();
        return {x: (event.clientX - rect.left) / rect.width, y: (event.clientY - rect.top) / rect.height};
      }
      canvas.addEventListener('pointerdown', event => {
        if (!board.ready || active || tool === 'browse' || event.button !== 0) return;
        event.preventDefault();
        const point = position(event);
        const stroke = {page, tool, size: toolSizes[tool].value, points: [point]};
        active = {pointer: event.pointerId, stroke};
        canvas.setPointerCapture(event.pointerId);
        history.push(stroke);
        draw(board, stroke, point, point);
        undo.disabled = false;
      });
      canvas.addEventListener('pointermove', event => {
        if (active?.pointer !== event.pointerId) return;
        const {stroke} = active;
        const samples = event.getCoalescedEvents?.() || [];
        for (const sample of samples.length ? samples : [event]) {
          const point = position(sample);
          draw(board, stroke, stroke.points.at(-1), point);
          stroke.points.push(point);
        }
      });
      function finish(event) {
        if (active?.pointer === event.pointerId) active = null;
      }
      canvas.addEventListener('pointerup', finish);
      canvas.addEventListener('pointercancel', finish);
      canvas.addEventListener('lostpointercapture', finish);
    }

    if (answerSheets) {
      const writtenPages = Math.max(1, ...history.map(stroke => stroke.page));
      answerSheets.slice(0, writtenPages).forEach(page => addBoard(page));
      const addPage = button('添加答题纸', () => {
        const next = answerSheets[boards.size];
        if (next === undefined) return;
        addBoard(next);
        addPage.hidden = boards.size >= answerSheets.length;
      });
      addPage.hidden = boards.size >= answerSheets.length;
      section.append(addPage);
    } else {
      question.qp_images.forEach((url, i) => addBoard(question.qp_pages[i], url));
    }

    function markedBoards() {
      return [...boards.values()].filter(({ready, canvas, ctx}) => {
        if (!ready) return false;
        const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
        for (let i = 3; i < pixels.length; i += 4) if (pixels[i]) return true;
        return false;
      });
    }
    function submission(marked, operation) {
      const sheets = marked.map(({page, image, canvas}) => {
        const paper = document.createElement('canvas');
        const maxEncoded = (768 * 1024 / 3) * 4;
        for (const limit of [1600, 1250, 960]) {
          const scale = Math.min(1, limit / Math.max(canvas.width, canvas.height));
          paper.width = Math.round(canvas.width * scale);
          paper.height = Math.round(canvas.height * scale);
          const ctx = paper.getContext('2d', {alpha: false});
          ctx.fillStyle = '#fff';
          ctx.fillRect(0, 0, paper.width, paper.height);
          if (operation === 'grade' && image && question.delivery_mode !== 'OFFICIAL_IMAGE') {
            ctx.drawImage(image, 0, 0, paper.width, Math.round(image.naturalHeight * scale));
          }
          ctx.drawImage(canvas, 0, 0, paper.width, paper.height);
          const png = paper.toDataURL('image/png').split(',')[1];
          if (png.length <= maxEncoded) return {page, png};
        }
        throw new Error('该原卷页压缩后仍超出提交图片大小。');
      });
      const headers = {'Content-Type': 'application/json'};
      if (embedded) headers.Authorization = 'Bearer ' + embedToken;
      const params = new URLSearchParams({id: question.id, provider: 'modelscope'});
      return request((embedded ? embedApi : api) + operation + '?' + params, {
        method: 'POST', headers, body: JSON.stringify({pages: sheets}),
      });
    }
    return {section, markedBoards, submission};
  }

  function createTextWorksheet(question, draft) {
    const section = element('section', '', {class: 'p2-worksheet p2-text-answers', 'aria-label': '文字答题区'});
    section.append(element('h3', '文字答题区'), element('p', '按小问输入答案。需要作图时，可用文字说明坐标、曲线移动和标注，图形得分请对照官方评分标准。'));
    draft.answers ??= [];
    const fields = question.parts.map((part, index) => {
      const label = element('label', `${part.label} · ${part.marks} 分`);
      const input = element('textarea', '', {rows: part.marks >= 12 ? '8' : '4', maxlength: '12000', lang: 'en'});
      input.value = draft.answers[index] ?? '';
      input.addEventListener('input', () => { draft.answers[index] = input.value; });
      label.append(input);
      section.append(label);
      return input;
    });
    function markedBoards() {
      return fields.map((field, index) => ({index, text: field.value.trim()})).filter(answer => answer.text);
    }
    function submission(answers, operation) {
      if (answers.reduce((total, answer) => total + answer.text.length, 0) > 32000) {
        throw new Error('本题答案总长度最多为 32,000 字符。');
      }
      const params = new URLSearchParams({id: question.id, provider: 'modelscope'});
      return request(api + operation + '?' + params, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({answers}),
      });
    }
    return {section, markedBoards, submission};
  }

  function feedback(result, textMode) {
    const panel = element('div', '', {class: 'p2-feedback'});
    panel.append(element('h3', result.needs_review ? 'AI 批改 · 待复核' : `AI 批改 · ${result.score} / ${result.maximum} 分`));
    if (result.provider === 'modelscope') panel.append(element('p', '魔搭批改', {class: 'p2-caption'}));
    if (result.review_reason) panel.append(element('p', result.review_reason));
    for (const part of result.parts) {
      const score = part.needs_review ? '待复核' : `${part.score} / ${part.maximum} 分`;
      panel.append(element('p', `${part.label} · ${score}${part.answered ? '' : ' · 未作答'}`));
      if (part.transcription) panel.append(element('p', `${textMode ? '提交答案' : '识别结果'} ${part.transcription}`));
      if (part.feedback) panel.append(element('p', part.feedback));
      for (const point of part.points || []) panel.append(element('p', `${point.code} · ${point.reason}`));
    }
    return panel;
  }

  async function showSolution(question, target, draft, manualScore) {
    if (!draft.solution) draft.solution = await request(`${api}solution?id=${question.id}`);
    if (selected?.id !== question.id) return;
    const solution = draft.solution;
    target.replaceChildren();
    if (draft.result) target.append(feedback(draft.result, question.answer_mode === 'text'));
    target.append(element('h3', 'Syllabus topics', {lang: 'en'}));
    const topicList = element('ul');
    for (const topic of solution.topics) {
      const role = solution.classification === 'NEEDS_REVIEW' ? 'Candidate' : topic.role === 'PRIMARY' ? 'Primary' : 'Related';
      topicList.append(element('li', `${role} · ${topic.code} ${topic.title}`, {lang: 'en'}));
    }
    if (solution.classification === 'NEEDS_REVIEW') topicList.append(element('li', 'Classification pending review', {lang: 'en'}));
    target.append(topicList, element('h3', '官方评分标准'),
      element('p', `${solution.ms_file} · 页 ${solution.ms_pages.join(', ')}`, {class: 'p2-caption'}),
      figures(solution.ms_images, solution.ms_image_pages ?? solution.ms_pages, '官方评分标准'));
    appendMarkingRows(target, solution.official_ms_rows);
    target.append(manualScore);
  }

  function appendMarkingRows(target, rows = []) {
    for (const row of rows) {
      const part = element('section', '', {class: 'p2-official-row', lang: 'en'});
      part.append(element('h4', row.label));
      if (row.text) part.append(element('p', row.text));
      if (row.images?.length) part.append(figures(row.images, row.pages, '评分条目'));
      target.append(part);
    }
  }

  function selfAssessment(question, updateMark, completeProgress) {
    const section = element('section', '', {class: 'p2-self-score'});
    const form = element('form', '', {class: 'p2-toolbar'});
    const label = element('label', '本题得分 ');
    const input = element('input', '', {type: 'number', min: '0', max: question.marks, step: '1', required: ''});
    const message = element('p', '', {role: 'status'});
    const save = element('button', '保存自评分', {type: 'submit', class: 'secondary-button'});
    const previous = practiceMark(question.id).selfScore;
    if (Number.isInteger(previous) && previous >= 0 && previous <= question.marks) {
      input.value = String(previous);
      message.textContent = `已保存 ${previous} / ${question.marks} 分。`;
    }
    label.append(input);
    form.append(label, element('span', `/ ${question.marks} 分`), save);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const score = input.valueAsNumber;
      if (!input.checkValidity() || !Number.isInteger(score)) { input.reportValidity(); return; }
      if (!updateMark({selfScore: score, wrong: score < question.marks})) {
        message.textContent = '浏览器无法保存自评分。';
        return;
      }
      const saved = `已保存 ${score} / ${question.marks} 分。`;
      message.textContent = saved;
      save.disabled = true;
      try { await completeProgress(); }
      catch (error) { message.textContent = `${saved}${error.message}`; }
      finally { save.disabled = false; }
    });
    section.append(element('h3', '自助评分'), form, message);
    return section;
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
    const draft = drafts.get(question.id) || {strokes: []};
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
    const wrong = button('', () => {
      if (!updateMark({wrong: practiceMark(question.id).wrong !== true})) status.textContent = '浏览器无法保存错题。';
    });
    function paintWrong() {
      const marked = practiceMark(question.id).wrong === true;
      wrong.textContent = marked ? '移出错题本' : '加入错题本';
      wrong.setAttribute('aria-pressed', String(marked));
    }
    function updateMark(fields) {
      const saved = storage('mark', question.id, JSON.stringify({...practiceMark(question.id), ...fields}));
      paintWrong();
      return saved;
    }
    paintWrong();
    navigation.append(button(paper ? '返回试卷' : '返回题库', showList), favorite, wrong);
    if (paper) {
      const index = paper.findIndex(row => row.id === question.id);
      if (index > 0) navigation.append(button('试卷上一题', () => openQuestion(paper[index - 1])));
      if (index + 1 < paper.length) navigation.append(button('试卷下一题', () => openQuestion(paper[index + 1])));
    }
    const textMode = question.answer_mode === 'text';
    const worksheet = textMode ? createTextWorksheet(question, draft) : createWorksheet(question, draft);
    const syncProgress = accountRole === 'student';
    const canGrade = !syncEnabled || syncProgress || accountRole === 'teacher';
    const answer = element('section');
    if (!question.gradable) answer.append(element('p', textMode ? '评分依据待复核，可先查看官方评分标准。' : '评分依据待复核，可先查看笔迹识别全文。'));
    const actions = element('div', '', {class: 'p2-toolbar'});
    const message = element('p', '', {role: 'status'});
    const solution = element('section', '', {class: 'p2-solution', 'aria-label': '批改与评分标准'});
    const transcription = element('section', '', {class: 'p2-feedback', 'aria-label': '笔迹识别全文'});
    refreshTranscription = () => {
      transcription.hidden = !draft.transcription;
      if (!draft.transcription) return;
      transcription.replaceChildren(element('h3', '笔迹识别全文'));
      const pageLabel = question.answer_sheet_pages ? '答题纸' : question.qp_page_label || '原卷';
      for (const {page, transcription: text} of draft.transcription) {
        transcription.append(element('h4', `${pageLabel}第 ${page} 页`),
          element('p', text || '本页未识别到笔迹。'));
      }
    };
    refreshTranscription();
    async function completeProgress() {
      if (!syncProgress || completed.has(question.id)) return false;
      await request(`${api}complete?id=${question.id}`, {method: 'POST'});
      completed.add(question.id);
      return true;
    }
    const manualScore = selfAssessment(question, updateMark, completeProgress);
    const reveal = button('完成作答，查看评分标准', async () => {
      try {
        await showSolution(question, solution, draft, manualScore);
        if (worksheet.markedBoards().length && await completeProgress()) message.textContent = '作答进度已同步。';
      } catch (error) { message.textContent = error.message; }
    });
    if (!canGrade) {
      actions.append(element('a', '登录后使用 AI 批改', {href: '/?account=login', class: 'secondary-button'}));
    }
    if (canGrade) {
      const disclosure = element('p', '正在连接魔搭…');
      const resultNote = syncProgress ? '课堂账号同步得分与评语。' : (syncEnabled || embedded ? '教师试批结果显示在当前页面。' : '');
      let provider;
      let loading = true;
      let sending = false;
      const recognize = button('识别笔迹', () => submit('recognize'),
        question.gradable ? 'secondary-button' : 'primary-button');
      const grade = button('AI 批改', () => submit('grade'), 'primary-button');
      async function submit(operation) {
        if (embedded && !embedToken) {
          authWindow = window.open('/pages/physics-igcse-paper-4-github-auth.html', 'caiwei-paper4-auth', 'popup');
          if (!authWindow) message.textContent = '请允许弹出授权窗口后重试。';
          return;
        }
        if (sending || !provider?.available) return;
        const marked = worksheet.markedBoards();
        if (!marked.length) { message.textContent = '请先在答题区作答。'; return; }
        sending = true;
        paintGrade();
        const recognizeOnly = operation === 'recognize';
        message.textContent = textMode ? '正在按评分标准批改文字答案…'
          : recognizeOnly ? '正在逐页识别手写答案…' : '正在识别手写答案并按评分标准批改…';
        try {
          const result = await worksheet.submission(marked, operation);
          if (recognizeOnly) {
            draft.transcription = result.pages;
            if (selected?.id === question.id) refreshTranscription();
            message.textContent = '';
            return;
          }
          draft.result = result;
          const {score, needs_review: needsReview} = draft.result;
          const saved = needsReview || !Number.isInteger(score) || updateMark({wrong: score < question.marks});
          if (syncProgress) completed.add(question.id);
          await showSolution(question, solution, draft, manualScore);
          message.textContent = saved ? '' : '浏览器无法保存错题。';
        } catch (error) {
          if (embedded && error.status === 401) embedToken = '';
          message.textContent = error.message;
        }
        finally { sending = false; paintGrade(); }
      }
      function paintGrade() {
        const authorize = embedded && !embedToken;
        grade.textContent = authorize ? '教师授权 AI 批改' : 'AI 批改';
        grade.hidden = !authorize && !question.gradable;
        recognize.hidden = authorize;
        grade.disabled = sending || (!authorize && !provider?.available);
        recognize.disabled = sending || !provider?.available;
        const gradePages = question.answer_sheet_pages ? '答题纸页面' : '带笔迹的原卷页面';
        disclosure.textContent = loading ? '正在连接魔搭…' : provider?.available
          ? (textMode ? `AI 批改会把输入的答案发送给${provider.name}。${resultNote}`
            : `识别笔迹会把蓝色笔迹发送给${provider.name}。AI 批改会提交${gradePages}。${resultNote}`)
          : '魔搭暂不可用。';
      }
      if (embedded) refreshEmbedGrade = paintGrade;
      if (!textMode) actions.append(recognize);
      actions.append(grade);
      answer.append(disclosure);
      paintGrade();
      gradingOption.then(option => {
        provider = option;
        loading = false;
        paintGrade();
      });
    }
    actions.append(reveal);
    answer.append(actions, message, transcription, solution);
    const sourcePages = question.qp_source_pages ? ` · 原卷第 ${question.qp_source_pages.join('、')} 页` : '';
    viewer.replaceChildren(navigation, element('h2', `${title(question)} · ${question.marks} 分`),
      element('p', question.qp_file + sourcePages, {class: 'p2-caption'}), worksheet.section, answer, notesAndDifficulty(question));
    if (textMode || question.answer_sheet_pages) {
      const prompt = element('section', '', {class: 'p2-question-blocks', 'aria-label': '题面', lang: 'en'});
      if (question.qp_images.length) prompt.append(figures(question.qp_images, question.qp_pages, '原卷'));
      for (const block of question.question_blocks ?? []) {
        const suffix = Number.isInteger(block.marks) ? ` [${block.marks}]` : '';
        const prefix = block.label ? `${block.label} ` : '';
        prompt.append(element('p', prefix + block.text + suffix));
      }
      worksheet.section.before(prompt);
      if (!textMode) worksheet.section.before(element('p', '请在答题纸标明小问编号。需要续写时可添加答题纸。'));
    }
    if (draft.solution) showSolution(question, solution, draft, manualScore);
    else if (syncProgress && completed.has(question.id)) {
      request(`${api}progress?id=${question.id}`).then(saved => {
        draft.result = saved.result;
        return showSolution(question, solution, draft, manualScore);
      }).catch(error => { message.textContent = error.message; });
    }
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
      const question = await request(`${api}question?id=${row.id}`);
      if (version !== renderVersion) return;
      status.textContent = paper ? `我的试卷 · 第 ${paper.indexOf(row) + 1} / ${paper.length} 题` : '';
      renderQuestion(question);
    } catch (error) {
      if (version === renderVersion) status.textContent = error.message;
    }
  }

  async function start() {
    if (reviewApi) {
      void session.then(({account}) => { if (account?.role === 'teacher') mountTeacherReview(); });
    }
    const payload = await request(api + 'catalogue');
    catalogue = payload.questions;
    topics = payload.topics;
    if (syncEnabled) {
      accountRole = (await session).account?.role;
      if (accountRole === 'student') {
        try {
          const progress = await request(api + 'progress');
          for (const id of progress.completed) completed.add(id);
        } catch (error) { console.warn('Written practice progress is temporarily unavailable.', error.message); }
      }
    }
    for (const year of [...new Set(catalogue.map(row => row.year))]) {
      $('p2-year').append(element('option', String(year), {value: year}));
    }
    for (const [code, name] of topics) $('p2-topic').append(element('option', `${code} ${name}`, {value: code, lang: 'en'}));
    if (catalogue.some(row => !row.topic)) $('p2-topic').append(element('option', '待复核', {value: 'review'}));
    for (const id of ['p2-year','p2-topic','p2-collection']) $(id).addEventListener('change', () => {
      if (paper) { status.textContent = '筛选已更新，可用于编辑或重新组卷。'; return; }
      page = 0;
      seen.clear();
      showList();
    });
    $('p2-random').addEventListener('click', randomNext);
    setupEditor();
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
