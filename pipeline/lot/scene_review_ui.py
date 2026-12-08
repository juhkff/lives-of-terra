"""Browser panel for reviewing unresolved scene attribution."""

SCRIPT = r"""
const initSceneReview = (() => {
  const panels = new WeakMap();
  const endpoint = '/api/speakers';
  const pageSize = 40;
  const itemKey = item => JSON.stringify([item.result_id, item.line]);
  const detailUrl = item => `${endpoint}/${encodeURIComponent(item.result_id)}/${encodeURIComponent(item.line)}`;
  const rowKey = (jobId, line) => JSON.stringify([jobId, line]);
  const make = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  const button = (text, handler, className = 'quiet') => {
    const element = make('button', text, className);
    element.type = 'button';
    element.addEventListener('click', handler);
    return element;
  };
  const liveText = () => {
    const element = make('p', '', 'sr-message');
    element.setAttribute('role', 'status');
    return element;
  };
  async function request(url, options) {
    const response = await fetch(url, {cache: 'no-store', ...options});
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.message || `请求失败（${response.status}）`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  return function initSceneReview(panel) {
    if (panels.has(panel)) return panels.get(panel)();
    panels.set(panel, load);
    panel.classList.add('scene-review');
    const state = {
      items: [], people: [], csrf: '', selected: null, detail: null, drafts: new Map(),
      detailRequest: 0, refreshing: false, loadingDetail: false, saving: false, stale: false,
      visibleLimit: pageSize, batchMode: false, checked: new Map(),
    };
    const refresh = button('刷新', load);
    const listStatus = liveText();
    const list = make('div', undefined, 'sr-queue');
    const search = make('input', undefined, 'sr-search');
    search.type = 'search';
    search.placeholder = '搜索发言或原文路径';
    search.setAttribute('aria-label', search.placeholder);
    search.addEventListener('input', () => {
      state.visibleLimit = pageSize;
      list.scrollTop = 0;
      renderList();
    });
    const listCount = make('p', '', 'sr-meta');
    listCount.setAttribute('role', 'status');
    const more = button('显示更多', () => {
      const firstNew = state.visibleLimit;
      state.visibleLimit += pageSize;
      renderList();
      list.children[firstNew]?.focus();
    });
    const queue = make('section', undefined, 'sr-queue-pane');
    queue.setAttribute('aria-label', '发言列表');
    const batchToggle = button('批量确认', () => {
      state.batchMode = !state.batchMode;
      if (!state.batchMode) state.checked.clear();
      delete batchStatus.dataset.result;
      renderList();
    });
    const batchForm = make('form', undefined, 'sr-section');
    const batchStatus = liveText();
    const batchSelect = make('select');
    batchSelect.required = true;
    const batchLabel = make('label', '说话人', 'sr-field');
    batchLabel.append(batchSelect);
    const batchReason = reasonField('', () => {});
    const batchSubmit = make('button', '确认所选发言', 'primary');
    batchSubmit.type = 'submit';
    batchForm.append(batchStatus, batchLabel, batchReason, batchSubmit);
    batchForm.addEventListener('submit', confirmBatch);
    queue.append(search, batchToggle, batchForm, listCount, list, more);
    const detailPane = make('section', undefined, 'sr-detail');
    const detailStatus = liveText();
    const detailContent = make('div');
    detailPane.append(detailStatus, detailContent);
    const layout = make('div', undefined, 'sr-layout');
    layout.append(queue, detailPane);
    const header = make('div', undefined, 'sr-toolbar');
    header.append(listStatus, refresh);
    panel.replaceChildren(header, layout);
    layout.hidden = true;

    const personLabel = id => state.people.find(person => person.id === id)?.label || id;
    function statusLabel(item) {
      if (item.attribution_conflict) return '归属冲突';
      if (item.person_confirmation) return `已归属 · ${item.person_confirmation.label}`;
      return item.status === 'accepted' ? `已归属 · ${item.person_label || personLabel(item.person_id)}` : '待确认';
    }
    function draftFor(item) {
      const key = itemKey(item);
      if (!state.drafts.has(key)) {
        state.drafts.set(key, {personId: '', reason: '', evidence: new Set(), decisions: new Map(), windows: new Map(), showSources: false});
      }
      return state.drafts.get(key);
    }
    function renderList() {
      const query = search.value.trim().toLocaleLowerCase();
      const matching = state.items.filter(item => !query || [item.text, item.path].some(text => text.toLocaleLowerCase().includes(query)));
      const pending = matching.filter(item => item.status === 'pending');
      const accepted = matching.filter(item => item.status === 'accepted');
      const visible = [...pending, ...accepted].slice(0, state.visibleLimit);
      const rows = document.createDocumentFragment();
      for (const item of visible) {
        const row = button('', () => openItem(item, true), 'sr-item');
        row.append(make('span', statusLabel(item), item.status === 'accepted' ? 'sr-applied' : 'sr-pending'),
          make('span', item.text, 'sr-item-text'), make('span', `${item.path.split('/').at(-1)} · 第 ${item.line} 行`, 'sr-meta'));
        row.disabled = state.saving || state.refreshing;
        if (state.selected && itemKey(item) === itemKey(state.selected)) {
          row.setAttribute('aria-current', 'true');
        }
        if (state.batchMode && item.batch) {
          const wrapper = make('div', undefined, 'sr-select-row');
          const checkbox = make('input');
          checkbox.type = 'checkbox';
          const key = itemKey(item);
          checkbox.checked = state.checked.has(key);
          checkbox.disabled = row.disabled || (!checkbox.checked && state.checked.size >= 40);
          checkbox.setAttribute('aria-label', `选择第 ${item.line} 行 · ${item.text}`);
          checkbox.addEventListener('change', () => {
            delete batchStatus.dataset.result;
            if (checkbox.checked) state.checked.set(key, item);
            else state.checked.delete(key);
            renderList();
          });
          wrapper.append(checkbox, row);
          rows.append(wrapper);
        } else rows.append(row);
      }
      list.replaceChildren(rows);
      listCount.textContent = matching.length ? `显示 ${visible.length} / ${matching.length} 条` : '没有匹配的发言。';
      more.hidden = visible.length >= matching.length;
      renderBatch();
    }
    function renderBatch() {
      const picked = [...state.checked.values()];
      batchForm.hidden = !state.batchMode;
      batchToggle.textContent = state.batchMode ? '退出批量确认' : '批量确认';
      const options = picked[0]?.batch.people.filter(person => picked.every(item =>
        item.batch.people.some(option => option.id === person.id))) || [];
      const selected = batchSelect.value;
      batchSelect.replaceChildren(new Option('请选择人物', ''), ...options.map(person => new Option(person.label, person.id)));
      if (options.some(person => person.id === selected)) batchSelect.value = selected;
      if (!state.saving && !batchStatus.dataset.result) {
        batchStatus.textContent = `已选 ${picked.length} 条，最多 40 条。` +
          (picked.length && !options.length ? ' 所选发言没有共同可选的人物。' : '');
      }
      batchSubmit.disabled = !options.length || state.saving || state.refreshing;
    }
    async function confirmBatch(event) {
      event.preventDefault();
      if (batchSubmit.disabled) return;
      const reason = batchReason.querySelector('textarea');
      if (!requireReason(reason)) return;
      const person_id = batchSelect.value;
      const items = [...state.checked.values()].map(item => ({file_id: item.result_id, line: item.line,
        revision: item.batch.revision, scene_revision: item.batch.scene_revision}));
      state.saving = true;
      batchStatus.dataset.result = 'true';
      batchStatus.textContent = '正在确认所选发言…';
      updateLock();
      renderList();
      renderDetail();
      try {
        const data = await request(`${endpoint}/batch`, {method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': state.csrf},
          body: JSON.stringify({items, person_id, reason: reason.value.trim()})});
        const failed = data.results.filter(result => !result.ok);
        for (const result of data.results.filter(result => result.ok)) {
          state.checked.delete(itemKey({result_id: result.file_id, line: result.line}));
        }
        batchStatus.textContent = `已确认 ${data.results.length - failed.length} 条。` + (failed.length ?
          ` ${failed.length} 条未保存。${failed.map(result => `第 ${result.line} 行 ${result.message}`).join(' ')}` : '');
        if (!failed.length) reason.value = '';
      } catch (error) {
        batchStatus.textContent = `未收到批量保存结果。${error.message}`;
      } finally {
        state.saving = false;
        await load();
      }
    }
    function updateLock() {
      refresh.disabled = state.saving || state.refreshing;
      more.disabled = refresh.disabled;
      batchToggle.disabled = refresh.disabled;
      for (const control of list.querySelectorAll('button, input')) {
        control.disabled = refresh.disabled || (control.type === 'checkbox' && !control.checked && state.checked.size >= 40);
      }
      renderBatch();
    }
    async function load() {
      if (state.saving || state.refreshing) return;
      state.refreshing = true;
      // Invalidate in-flight detail reads when refreshing the catalogue.
      state.detailRequest += 1;
      state.loadingDetail = false;
      updateLock();
      renderDetail();
      listStatus.textContent = '正在读取场景复核列表…';
      let selected;
      try {
        const data = await request(endpoint);
        state.items = data.items;
        for (const [key, original] of state.checked) {
          const current = state.items.find(item => itemKey(item) === key);
          if (!current?.batch || current.batch.revision !== original.batch.revision ||
              current.batch.scene_revision !== original.batch.scene_revision) state.checked.delete(key);
        }
        state.people = data.people;
        state.csrf = data.csrf_token;
        selected = state.selected && state.items.find(item => itemKey(item) === itemKey(state.selected));
        state.selected = selected || null;
        state.detail = null;
        state.stale = false;
        const pending = state.items.filter(item => item.status === 'pending').length;
        layout.hidden = !data.configured || !state.items.length;
        listStatus.textContent = !data.configured ? '当前编辑服务未配置场景复核数据。' :
          !state.items.length ? '没有可复核的发言。' : `待确认 ${pending} 条，已归属 ${state.items.length - pending} 条。`;
        detailStatus.textContent = '';
        renderList();
      } catch (error) {
        listStatus.textContent = `无法刷新列表。${error.message}`;
        if (state.selected && !state.detail) detailStatus.textContent = '请选择发言以重试读取。';
      } finally {
        state.refreshing = false;
        updateLock();
      }
      if (selected) await openItem(selected);
      else renderDetail();
    }
    async function openItem(item, focus = false) {
      if (state.saving || state.refreshing) return;
      const sequence = ++state.detailRequest;
      state.selected = item;
      state.detail = null;
      state.stale = false;
      state.loadingDetail = true;
      detailStatus.textContent = '正在读取发言与原文…';
      renderList();
      renderDetail();
      try {
        const detail = await request(detailUrl(item));
        if (sequence !== state.detailRequest) return;
        if (!validDetail(detail, item)) throw new Error('响应未包含这条发言的完整复核信息。');
        applyDetail(detail);
        detailStatus.textContent = '';
      } catch (error) {
        if (sequence !== state.detailRequest) return;
        detailStatus.textContent = `无法读取发言。${error.message} 可重新选择或刷新列表。`;
      } finally {
        if (sequence === state.detailRequest) {
          state.loadingDetail = false;
          renderDetail();
          if (focus) detailContent.querySelector('h3')?.focus();
        }
      }
    }

    const validDetail = (detail, item) => detail && itemKey(detail) === itemKey(item) &&
      Array.isArray(detail.inputs) && Array.isArray(detail.proposals);
    function applyDetail(detail) {
      state.detail = detail;
      const index = state.items.findIndex(item => itemKey(item) === itemKey(detail));
      if (index !== -1) state.items[index] = detail;
      if (!detail.batch) state.checked.delete(itemKey(detail));
      const pending = state.items.filter(item => item.status === 'pending').length;
      listStatus.textContent = `待确认 ${pending} 条，已归属 ${state.items.length - pending} 条。`;
      renderList();
    }

    async function save(item, body) {
      if (state.saving || state.refreshing || state.stale || state.detail !== item) return;
      state.saving = true;
      detailStatus.textContent = '正在保存复核…';
      updateLock();
      renderDetail();
      try {
        const detail = await request(detailUrl(item), {
          method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': state.csrf},
          body: JSON.stringify(['save', 'restore'].includes(body.action) ? body :
            {...body, scene_revision: item.scene_revision}),
        });
        if (!validDetail(detail, item)) throw new Error('服务器未能确认保存结果。');
        const draft = draftFor(item);
        if (['assign', 'save', 'restore'].includes(body.action)) {
          draft.personId = '';
          draft.reason = '';
          draft.evidence.clear();
        } else {
          draft.decisions.delete(body.proposal_id);
        }
        applyDetail(detail);
        detailStatus.textContent = body.action === 'reject' && detail.status === 'pending' ?
          '已否决该候选，发言仍待确认。' : '已保存复核。';
      } catch (error) {
        state.stale = error.status === 409;
        detailStatus.textContent = state.stale ? `记录已更新。${error.message} 请先刷新列表。草稿已保留。` :
          `保存未获确认。${error.message} 草稿已保留。`;
      } finally {
        state.saving = false;
        updateLock();
        renderDetail();
      }
    }

    function evidenceView(item, draft, editable, count) {
      const section = make('section', undefined, 'sr-section');
      section.append(make('h4', '原文上下文'));
      if (!item.inputs.length) {
        section.append(make('p', '当前结果没有可显示的输入。', 'sr-meta'));
        return section;
      }
      if (editable) section.append(make('p', '判读范围内的原文可勾选为证据。待复核发言自动纳入。', 'sr-meta'));
      const cited = new Map();
      for (const proposal of item.proposals) {
        for (const ref of proposal.evidence) {
          if (!cited.has(ref.job_id)) cited.set(ref.job_id, new Set());
          cited.get(ref.job_id).add(ref.line);
        }
      }
      for (const [index, input] of item.inputs.entries()) {
        const source = make('div', undefined, 'sr-source');
        const header = make('p', `${index === 0 ? '发言所在输入' : '关联输入'} · ${input.path}`, 'sr-source-title');
        const version = make('details', undefined, 'sr-source-version');
        version.append(make('summary', '查看来源版本'), make('p', `文件版本 ${input.file_id} · SHA ${input.sha} · 输入 ${input.job_id}`, 'sr-meta'));
        const rendered = make('div', undefined, 'sr-lines');
        const anchor = index === 0 ? item.line : (cited.get(input.job_id)?.values().next().value ?? input.rows[0]?.line);
        const center = Math.max(0, input.rows.findIndex(row => row.line === anchor));
        const windowKey = JSON.stringify([item.scene_revision, input.job_id, input.file_id]);
        if (!draft.windows.has(windowKey)) {
          draft.windows.set(windowKey, {rows: input.rows.slice(Math.max(0, center - 3), center + 4),
            lineCount: null, loading: false, message: ''});
        }
        const context = draft.windows.get(windowKey);
        const citable = new Set(input.rows.map(row => row.line));
        const status = liveText();
        const previous = button('向前加载 3 条', () => loadContext('before'));
        const next = button('向后加载 3 条', () => loadContext('after'));
        async function loadContext(direction) {
          if (context.loading) return;
          const before = direction === 'before';
          const anchor = (before ? context.rows[0] : context.rows.at(-1)).line;
          context.loading = true;
          context.message = '正在读取原文…';
          renderRows();
          try {
            const data = await request(`/api/speaker-context/${encodeURIComponent(input.file_id)}/${anchor}?${direction}`);
            if (data.file_id !== input.file_id || data.sha !== input.sha) throw new Error('原文版本不匹配。');
            context.lineCount = data.line_count;
            context.rows = before ? [...data.rows, ...context.rows] : [...context.rows, ...data.rows];
            context.message = data.rows.length ? '' : before ? '已到文件开头。' : '已到文件末尾。';
          } catch (error) {
            context.message = `加载失败。${error.message} 可重试。`;
          } finally {
            context.loading = false;
            if (source.isConnected) renderRows();
            else if (state.detail === item) renderDetail();
          }
        }
        function renderRows() {
          previous.hidden = !context.rows.length || context.rows[0].line === 1;
          next.hidden = !context.rows.length || (context.lineCount !== null && context.rows.at(-1).line >= context.lineCount);
          previous.disabled = next.disabled = context.loading;
          status.textContent = context.message;
          const rowElements = document.createDocumentFragment();
          for (const row of context.rows) {
            const isTarget = index === 0 && row.line === item.line;
            const isCited = cited.get(input.job_id)?.has(row.line);
            const key = rowKey(input.job_id, row.line);
            const canCite = editable && citable.has(row.line);
            const label = make(canCite ? 'label' : 'div', undefined, 'sr-line');
            if (isTarget) label.classList.add('sr-target');
            if (canCite) {
              const checkbox = make('input');
              checkbox.type = 'checkbox';
              checkbox.checked = isTarget || draft.evidence.has(key);
              checkbox.disabled = isTarget || state.saving || state.refreshing || state.stale;
              checkbox.addEventListener('change', () => {
                if (checkbox.checked) draft.evidence.add(key);
                else draft.evidence.delete(key);
                count();
              });
              label.append(checkbox);
            }
            label.append(make('span', `${row.line}${isTarget ? ' · 待复核发言' : isCited ? ' · 候选引用' : ''}`, 'sr-meta'),
              make('span', row.text, 'sr-line-text'));
            rowElements.append(label);
          }
          rendered.replaceChildren(rowElements);
        }
        renderRows();
        source.append(header, version, previous, rendered, next, status);
        section.append(source);
      }
      return section;
    }

    function reasonField(text, update) {
      const label = make('label', undefined, 'sr-field');
      label.append(make('span', '复核理由'));
      const input = make('textarea');
      input.value = text;
      input.rows = 2;
      input.required = true;
      input.addEventListener('input', () => update(input.value));
      label.append(input);
      return label;
    }
    function proposalView(item, draft, locked) {
      const section = make('section', undefined, 'sr-section');
      section.append(make('h4', '现有候选'));
      if (!item.proposals.length) section.append(make('p', '暂无候选。', 'sr-meta'));
      for (const proposal of item.proposals) {
        const card = make('div', undefined, 'sr-proposal');
        const decision = proposal.action === 'accept' ? '已接受' : proposal.action === 'reject' ? '已否决' : '待复核';
        card.append(make('p', `${personLabel(proposal.person_id)} · ${decision}`, 'sr-source-title'));
        if (proposal.rationale) card.append(make('p', proposal.rationale, 'sr-prose'));
        for (const ref of proposal.evidence) {
          const input = item.inputs.find(source => source.job_id === ref.job_id);
          const row = input?.rows.find(row => row.line === ref.line);
          card.append(make('p', `${input?.path || ref.job_id} · 第 ${ref.line} 行`, 'sr-meta'));
          if (row) card.append(make('p', row.text, 'sr-prose'));
        }
        if (proposal.action) {
          card.append(make('p', `${proposal.author} · ${proposal.reason}`, 'sr-prose sr-meta'));
        } else if (!item.person_confirmation) {
          const controls = make('fieldset', undefined, 'sr-controls');
          controls.disabled = locked;
          const reason = reasonField(draft.decisions.get(proposal.id) || '', value => draft.decisions.set(proposal.id, value));
          const submit = action => {
            const input = reason.querySelector('textarea');
            if (requireReason(input)) save(item, {action, proposal_id: proposal.id, reason: input.value.trim()});
          };
          const actions = make('div', undefined, 'sr-actions');
          const accept = button('接受候选', () => submit('accept'), 'primary');
          accept.disabled = item.status === 'accepted';
          actions.append(accept, button('否决候选', () => submit('reject')));
          controls.append(reason, actions);
          card.append(controls);
        }
        section.append(card);
      }
      return section;
    }
    function requireReason(input) {
      if (input.value.trim()) return true;
      detailStatus.textContent = '请填写复核理由。';
      input.focus();
      return false;
    }

    function personEditor(item, draft, locked) {
      const node = item.person_node;
      const section = make('section', undefined, 'sr-section');
      const controls = make('fieldset', undefined, 'sr-controls');
      controls.disabled = locked;
      const field = make('label', undefined, 'sr-field');
      field.append(make('span', '说话人'));
      const select = make('select');
      for (const option of node.person.options) select.append(new Option(option.label, option.id));
      select.append(new Option('请选择人物', ''));
      const preferred = draft.personId || item.person_id || '';
      select.value = node.person.options.some(option => option.id === preferred) ? preferred : '';
      select.required = true;
      select.addEventListener('change', () => { draft.personId = select.value; });
      field.append(select);
      const reason = reasonField(draft.reason, value => { draft.reason = value; });
      const actions = make('div', undefined, 'sr-actions');
      const reviewed = ['conflict', 'needs_review'].includes(node.status);
      actions.append(button('确认说话人', () => {
        if (select.reportValidity() && requireReason(reason.querySelector('textarea'))) {
          save(item, {action: 'save', person_id: select.value, note: draft.reason.trim(), revision: node.revision, reviewed});
        }
      }, 'primary'));
      if (!['automatic', 'withdrawn'].includes(node.status)) {
        actions.append(button('撤回人工归属', () => save(item, {action: 'restore', revision: node.revision, reviewed})));
      }
      controls.append(field, reason, actions);
      section.append(controls);
      return section;
    }
    function renderDetail() {
      detailContent.replaceChildren();
      const item = state.detail;
      if (!item) {
        if (!state.selected && !state.loadingDetail) detailContent.append(make('p', '从列表选择一条发言。', 'sr-meta'));
        return;
      }
      const draft = draftFor(item);
      const locked = state.saving || state.refreshing || state.stale;
      const editable = item.status === 'pending' && !item.person_node;
      const title = make('h3', statusLabel(item), item.status === 'pending' ? 'sr-pending' : 'sr-applied');
      title.tabIndex = -1;
      detailContent.append(title, make('p', item.text, 'sr-target sr-prose'));
      if (item.attribution_conflict) {
        detailContent.append(make('p', `人工归属「${item.person_confirmation.label}」与已有的发言复核决定不同。可在此核对并修订或撤回人工归属。`, 'notice'));
      }
      const target = item.inputs[0];
      const hasTarget = target?.rows.some(row => row.line === item.line);
      const available = item.inputs.flatMap(input => input.rows.map(row => ({job_id: input.job_id, line: row.line})));
      const selectedEvidence = () => available.filter(ref =>
        (ref.job_id === target?.job_id && ref.line === item.line) || draft.evidence.has(rowKey(ref.job_id, ref.line)));
      const count = liveText();
      const updateCount = () => { count.textContent = `已选 ${selectedEvidence().length} 行证据`; };
      updateCount();
      if (item.person_node) detailContent.append(personEditor(item, draft, locked));
      if (editable) {
        const assignment = make('section', undefined, 'sr-section');
        const controls = make('fieldset', undefined, 'sr-controls');
        controls.disabled = locked;
        const personField = make('label', undefined, 'sr-field');
        personField.append(make('span', '说话人'));
        const people = make('select');
        people.required = true;
        people.append(new Option('请选择人物', ''));
        for (const person of state.people) people.append(new Option(person.label, person.id));
        people.value = draft.personId;
        people.addEventListener('change', () => { draft.personId = people.value; });
        personField.append(people);
        const reason = reasonField(draft.reason, value => { draft.reason = value; });
        const actions = make('div', undefined, 'sr-actions');
        const assign = button('确认说话人', () => {
          if (!people.reportValidity() || !requireReason(reason.querySelector('textarea'))) return;
          save(item, {action: 'assign', person_id: draft.personId, reason: draft.reason.trim(), evidence: selectedEvidence()});
        }, 'primary');
        assign.disabled = !hasTarget || !state.people.length;
        actions.append(assign, button('保留待确认', () => {
          detailStatus.textContent = '这条发言仍待确认。草稿已保留，未写入复核记录。';
        }));
        controls.append(personField, reason, actions);
        assignment.append(controls);
        if (!hasTarget) assignment.append(make('p', '输入中缺少待复核发言，暂不能保存人工归属。', 'sr-meta'));
        if (!state.people.length) assignment.append(make('p', '当前没有可选人物。', 'sr-meta'));
        detailContent.append(assignment);
      }
      const sources = make('details', undefined, 'sr-section');
      sources.open = draft.showSources;
      sources.addEventListener('toggle', () => { if (sources.isConnected) draft.showSources = sources.open; });
      sources.append(make('summary', '查看原文上下文和依据'), make('p', `${item.path} · 第 ${item.line} 行`, 'sr-meta'));
      if (item.automatic_label) sources.append(make('p', `别名匹配 · ${item.automatic_label}`, 'sr-meta'));
      if (item.scene_read) sources.append(make('p', '逐段判读 · 待确认', 'sr-meta'));
      if (editable) sources.append(count);
      sources.append(evidenceView(item, draft, editable, updateCount));
      if (item.proposals.length) sources.append(proposalView(item, draft, locked));
      if (item.person_node?.history.length) {
        sources.append(make('h4', '修改记录'));
        for (const record of item.person_node.history) {
          const action = record.action === 'retract' ? '撤回' : record.text;
          sources.append(make('p', `${record.created_at} · ${record.author} · ${action} · ${record.note}`, 'sr-prose'));
        }
      }
      detailContent.append(sources);
    }

    load();
  };
})();
"""

STYLE = """
.scene-review{min-width:0;overflow-wrap:anywhere}
.scene-review .sr-toolbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.65rem;border-bottom:1px solid var(--line);padding-bottom:.7rem}
.scene-review .sr-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,2.3fr);gap:1rem;align-items:start}
.scene-review .sr-queue-pane,.scene-review .sr-detail{min-width:0;border:1px solid var(--line);padding:.8rem;background:var(--surface)}
.scene-review .sr-search{width:100%;font-size:.83rem}
.scene-review .sr-queue{max-height:65vh;overflow:auto}
.scene-review .sr-queue+button{margin-top:.55rem}
.scene-review .sr-item{width:100%;min-width:0;display:grid;text-align:left;gap:.25rem;padding:.55rem;border:0;border-left:2px solid transparent;border-bottom:1px solid var(--line);color:inherit;line-height:1.55;overflow-wrap:anywhere}
 .scene-review .sr-item[aria-current]{background:#19262e;border-left-color:var(--accent)}
 .scene-review .sr-select-row{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:.45rem}
.scene-review .sr-item-text{font-size:.85rem;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
.scene-review .sr-message{margin:.5rem 0;color:var(--accent);font-size:.84rem}
.scene-review .sr-message:empty{margin:0}
.scene-review .sr-detail>.sr-message:not(:empty){padding:.45rem .6rem;border-left:2px solid var(--accent);background:#0d1218}
.scene-review .sr-meta{font-size:.75rem;color:var(--muted);margin:.25rem 0}
.scene-review .sr-applied{color:var(--applied);font-size:.8rem}
.scene-review .sr-pending{color:var(--review);font-size:.8rem}
.scene-review .sr-prose,.scene-review .sr-line-text{white-space:pre-wrap;overflow-wrap:anywhere}
.scene-review .sr-section{border-top:1px solid var(--line);margin-top:1rem;padding-top:.85rem}
.scene-review .sr-source,.scene-review .sr-proposal{border:1px solid var(--line);margin:.65rem 0;padding:.6rem;background:#0d1218}
.scene-review .sr-source-title{margin:0 0 .3rem;font-size:.84rem;color:#e0e8ef}
.scene-review .sr-source-version{margin-bottom:.45rem}
.scene-review .sr-lines{margin:.4rem 0}
.scene-review .sr-line{display:flex;flex-wrap:wrap;align-items:baseline;gap:.2rem .6rem;min-width:0;padding:.25rem .45rem;border-top:1px solid var(--line);font-size:.78rem}
.scene-review label.sr-line{cursor:pointer;min-height:32px}
.scene-review label.sr-line:focus-within{outline:1px solid var(--accent);outline-offset:-1px}
.scene-review .sr-line input{align-self:center;flex:none}
.scene-review .sr-line-text{flex:1 1 65%;min-width:0;font-family:ui-monospace,monospace}
.scene-review .sr-target{color:#e6edf3;background:#17282f;border-left:2px solid var(--accent);padding:.4rem .55rem}
.scene-review .sr-controls{min-width:0;margin:.75rem 0 0;padding:0;border:0}
.scene-review .sr-field{display:grid;gap:.25rem;margin:0 0 .65rem;color:var(--accent);font-size:.84rem}
.scene-review .sr-field select,.scene-review .sr-field textarea{width:100%;color:#cbd4de}
.scene-review .sr-actions{display:flex;flex-wrap:wrap;align-items:center;gap:.55rem}
@media(max-width:760px){
  .scene-review .sr-layout{grid-template-columns:minmax(0,1fr);gap:.65rem}
  .scene-review .sr-queue{max-height:32vh}
  .scene-review .sr-queue-pane,.scene-review .sr-detail{padding:.55rem}
  .scene-review .sr-actions button{flex:1 1 auto}
  .scene-review .sr-line-text{flex-basis:100%}
}
"""
