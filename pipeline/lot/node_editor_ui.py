"""Reading-first internal node editor. Rendering performs no I/O.

The Python service owns identity, revisions and persistence. This small page
uses the same node API that a future Astro front end can consume; a successful
HTTP response, rather than a local draft, is the only saved state.
"""

from __future__ import annotations

from .scene_review_ui import SCRIPT as SCENE_SCRIPT, STYLE as SCENE_STYLE

EDITOR_JS = r"""
'use strict';
(() => {
  const needsReview = node => ['conflict', 'needs_review'].includes(node.status);
  function createModel(view) {
    return {title: view.title || '文本校正', csrfToken: view.csrf_token,
      author: view.author || '本地编辑者',
      groups: view.groups.map(group => ({...group, nodes: group.nodes.slice()})),
      edit: null, messages: new Map(), expanded: new Set(), disclosures: new Set()};
  }
  function nodeFor(model, id) {
    for (const group of model.groups) {
      const found = group.nodes.find(node => node.id === id);
      if (found) return found;
    }
    return null;
  }
  function replaceNode(model, node) {
    for (const group of model.groups) {
      const index = group.nodes.findIndex(item => item.id === node.id);
      if (index !== -1) { group.nodes[index] = node; return true; }
    }
    return false;
  }
  function beginEdit(model, id) {
    const node = nodeFor(model, id);
    if (!node || !node.editable) return false;
    model.edit = {id, text: node.text, originalText: node.text, revision: node.revision,
      personId: node.person?.selected, originalPersonId: node.person?.selected,
      note: '', error: '', latest: null, stale: false, saving: false};
    model.messages.delete(id);
    return true;
  }
  function isDirty(model) {
    return Boolean(model.edit && (model.edit.text !== model.edit.originalText || model.edit.note !== '' ||
      model.edit.personId !== model.edit.originalPersonId));
  }
  function visibleNodes(group, search, showSecondary, editingId) {
    const query = search.trim().toLocaleLowerCase();
    return group.nodes.filter(node => node.id === editingId || (
      (showSecondary || !node.secondary) && (!query ||
        [node.text, node.label || '', node.person?.label || '', group.title].some(text => text.toLocaleLowerCase().includes(query)))));
  }
  function requestBody(model, action, reviewed) {
    const edit = model.edit;
    const body = {action, revision: reviewed && edit.latest ? edit.latest.revision : edit.revision,
      author: model.author.trim() || '本地编辑者', reviewed: Boolean(reviewed)};
    if (edit.personId !== undefined) {
      if (action === 'save') { body.person_id = edit.personId; body.note = edit.note; }
    } else {
      if (action === 'save') body.text = edit.text;
      if (edit.note.trim()) body.note = edit.note;
    }
    return body;
  }
  function validNode(node, id) {
    return node && node.id === id && typeof node.text === 'string' &&
      typeof node.automatic_text === 'string' && node.revision !== undefined;
  }
  async function refreshLatest(model, fetcher) {
    const edit = model.edit;
    if (!edit || edit.saving) return false;
    try {
      const response = await fetcher('/api/nodes', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const view = await response.json();
      const node = view.groups.flatMap(group => group.nodes).find(item => item.id === edit.id);
      if (!validNode(node, edit.id)) throw new Error();
      if (model.edit !== edit) return false;
      model.csrfToken = view.csrf_token;
      edit.latest = node;
      replaceNode(model, node);
      return true;
    } catch (_) {
      if (model.edit === edit) edit.error = '暂时无法获取最新内容。你的输入还在，请稍后重试。';
      return false;
    }
  }
  async function save(model, fetcher, action = 'save', reviewed = false) {
    const edit = model.edit;
    if (!edit || edit.saving) return false;
    const node = nodeFor(model, edit.id);
    if (!node || !node.editable) return false;
    if ((edit.stale || needsReview(node)) && (!reviewed || (edit.stale && !edit.latest))) {
      edit.error = '请先对照最新内容并确认，再保存你的修改。';
      return false;
    }
    const body = requestBody(model, action, reviewed);
    edit.saving = true;
    edit.error = '';
    try {
      const response = await fetcher('/api/nodes/' + encodeURIComponent(edit.id), {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': model.csrfToken},
        body: JSON.stringify(body)
      });
      let result;
      try { result = await response.json(); }
      catch (_) { throw new Error('服务器未能确认保存结果。你的输入还在，请稍后重试。'); }
      if (!response.ok) {
        edit.error = result.message || '暂时无法保存。你的输入还在，请稍后重试。';
        if (response.status === 409) {
          edit.stale = true;
          // A failed request never changes the buffer or silently adopts a revision.
          edit.latest = validNode(result.node, edit.id) ? result.node : null;
          if (edit.latest) replaceNode(model, edit.latest);
        }
        return false;
      }
      if (!validNode(result.node, edit.id)) {
        throw new Error('服务器未能确认保存结果。你的输入还在，请稍后重试。');
      }
      replaceNode(model, result.node);
      model.messages.set(edit.id, result.message || (action === 'restore' ? '已恢复原文' : '已保存'));
      model.edit = null;
      return true;
    } catch (error) {
      edit.error = error.message && error.message.startsWith('服务器未能确认') ? error.message :
        '暂时无法保存。你的输入还在，请检查连接后重试。';
      return false;
    } finally {
      edit.saving = false;
    }
  }
  function adoptLatest(model) {
    const edit = model.edit;
    if (!edit || !edit.latest || edit.saving) return false;
    replaceNode(model, edit.latest);
    return beginEdit(model, edit.id);
  }
  const api = {createModel, nodeFor, beginEdit, isDirty, visibleNodes, requestBody,
    needsReview, save, refreshLatest, adoptLatest};
  globalThis.NodeEditor = api;
  if (typeof document === 'undefined') return;

  const $ = id => document.getElementById(id);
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
  const disclosure = (title, content) => {
    const element = make('details');
    element.append(make('summary', title), content);
    return element;
  };
  let model = null, selectedGroup = '', unloadBound = false;
  let activeModule = 'story';
  function moduleGroups() {
    return model.groups.filter(group => (group.module || 'story') === 'story');
  }
  function chooseModule(module) {
    activeModule = module;
    $('node-module').hidden = module === 'people';
    $('scene-module').hidden = module !== 'people';
    $('editor-settings').hidden = module === 'people';
    $('module-description').textContent = module === 'people' ? '查看对白，确认是谁说的。' : '点对话展开，再修改或查看原文。';
    for (const id of ['story', 'people']) {
      $('module-' + id).setAttribute('aria-current', id === module ? 'page' : 'false');
    }
    if (activeModule === 'people') initSceneReview($('scene-module'));
  }
  function rememberDisclosure(nodeId, key, title, content) {
    const element = disclosure(title, content);
    const stateKey = nodeId + '\0' + key;
    element.open = model.disclosures.has(stateKey);
    element.addEventListener('toggle', () => {
      if (element.isConnected === false) return;
      if (element.open) model.disclosures.add(stateKey);
      else model.disclosures.delete(stateKey);
    });
    return element;
  }
  const beforeUnload = event => { event.preventDefault(); event.returnValue = ''; };
  function syncUnload() {
    const dirty = Boolean(model && isDirty(model));
    if (dirty === unloadBound) return;
    if (dirty) globalThis.addEventListener('beforeunload', beforeUnload);
    else globalThis.removeEventListener('beforeunload', beforeUnload);
    unloadBound = dirty;
  }
  function mayLeave() {
    if (model.edit && model.edit.saving) return false;
    return !isDirty(model) || globalThis.confirm('修改还没有保存。确定放弃这次输入？');
  }
  function startEditing(id) {
    if (!model.edit || model.edit.id !== id) {
      if (!mayLeave() || !beginEdit(model, id)) return;
    }
    model.expanded.add(id);
    render();
    $('paragraph-text').focus();
  }
  function toggleRow(id) {
    // Folding a row keeps its buffer, including errors and conflict comparison.
    if (model.expanded.has(id)) model.expanded.delete(id);
    else model.expanded.add(id);
    render();
    $('dialogue-summary-' + encodeURIComponent(id)).focus();
  }
  function statusText(node) {
    return {applied: '已修改', withdrawn: '已恢复原文', conflict: '有不同修改，待核对',
      needs_review: '内容有变化，待核对'}[node.status] || '';
  }
  function renderHistory(node) {
    const container = make('div', undefined, 'history-list');
    if (!node.history || !node.history.length) container.append(make('p', '还没有修改记录。', 'muted'));
    for (const item of node.history || []) {
      const entry = make('section', undefined, 'history-entry');
      entry.append(make('p', (item.author || '本地编辑者') + ' · ' + (item.created_at || ''), 'muted'),
        make('p', node.person ? (item.action === 'retract' ? '恢复自动归属' : '更正归属') :
          (item.action === 'retract' ? '恢复原文' : '修改文字'), 'history-action'));
      if (item.action !== 'retract') entry.append(make('div', item.text || '', 'prose'));
      if (item.note) entry.append(make('p', '说明：' + item.note, 'muted prose'));
      container.append(entry);
    }
    return rememberDisclosure(node.id, 'history', '修改记录', container);
  }
  function reviewPrompt(edit, action) {
    if (edit.stale && !edit.latest) return false;
    const node = nodeFor(model, edit.id);
    if (node.person) return globalThis.confirm(action === 'restore' ?
      '已核对最新归属，确定恢复自动归属？' : '已核对最新归属，确定保存你选择的人物？');
    if (edit.stale) return globalThis.confirm(action === 'restore' ?
      '已对照最新内容，仍要恢复原文吗？修改记录会保留。' :
      '已对照最新内容，确定保留我的修改并重新保存？这会替代当前这段文字，修改记录会保留。');
    if (needsReview(node)) return globalThis.confirm(
      '这段内容需要重新核对。请先查看原文和修改记录；确认已核对，并' +
      (action === 'restore' ? '恢复原文吗？' : '保存这次修改吗？'));
    return true;
  }
  async function submit(action = 'save', explicitReview = false) {
    const edit = model.edit;
    if (!edit || edit.saving) return;
    if (edit.stale && !explicitReview) return;
    const reviewed = edit.stale || needsReview(nodeFor(model, edit.id));
    if (reviewed && !reviewPrompt(edit, action)) return;
    const pending = save(model, globalThis.fetch.bind(globalThis), action, reviewed);
    render();
    await pending;
    if (model.edit && model.edit.stale && !model.edit.latest) {
      await refreshLatest(model, globalThis.fetch.bind(globalThis));
    }
    render();
  }
  async function restore(id) {
    if (model.edit && model.edit.id !== id && !mayLeave()) return;
    if (model.edit && model.edit.saving) return;
    const prompt = nodeFor(model, id).person ? '确定恢复自动归属？修改记录会保留。' :
      '确定恢复这段的原文？修改记录会保留。';
    if (!globalThis.confirm(prompt +
      (model.edit && model.edit.id === id && isDirty(model) ? '这段尚未保存的输入将在恢复成功后被替换。' : ''))) return;
    if (!model.edit || model.edit.id !== id) beginEdit(model, id);
    await submit('restore', true);
  }
  function renderEditor(node) {
    const edit = model.edit;
    const container = make('div', undefined, 'inline-editor');
    if (node.person) {
      const label = make('label', '选择人物', 'editor-label');
      label.htmlFor = 'paragraph-text';
      const selection = make('select');
      selection.id = 'paragraph-text';
      selection.disabled = edit.saving;
      for (const choice of node.person.options) {
        const option = make('option', choice.label);
        option.value = choice.id;
        selection.append(option);
      }
      selection.value = edit.personId;
      selection.addEventListener('change', () => { edit.personId = selection.value; syncUnload(); });
      const reasonLabel = make('label', '判断依据', 'editor-label person-reason');
      reasonLabel.htmlFor = 'paragraph-note';
      const reason = make('textarea');
      reason.id = 'paragraph-note';
      reason.rows = 2;
      reason.value = edit.note;
      reason.disabled = edit.saving;
      reason.addEventListener('input', () => { edit.note = reason.value; syncUnload(); });
      container.append(label, selection, reasonLabel, reason);
    } else {
    container.append(make('label', '修改这段文字', 'editor-label'));
    container.children[0].htmlFor = 'paragraph-text';
    const text = make('textarea');
    text.id = 'paragraph-text';
    text.value = edit.text;
    text.rows = Math.min(18, Math.max(6, edit.text.split('\n').length + 2));
    text.disabled = edit.saving;
    text.addEventListener('input', () => {
      edit.text = text.value;
      syncUnload();
    });
    container.append(text);
    const note = make('textarea');
    note.id = 'paragraph-note';
    note.rows = 2;
    note.value = edit.note;
    note.disabled = edit.saving;
    note.placeholder = '例如：补回遗漏的署名（可留空）';
    note.setAttribute('aria-label', '补充说明，可留空');
    note.addEventListener('input', () => { edit.note = note.value; syncUnload(); });
    const noteDetails = rememberDisclosure(node.id, 'note', '补充说明（可选）', note);
    if (edit.note) noteDetails.open = true;
    container.append(noteDetails);
    }
    if (edit.error) {
      const error = make('p', edit.error, 'error');
      error.setAttribute('role', 'alert');
      container.append(error);
    }
    if (edit.stale) {
      const comparison = make('section', undefined, 'comparison');
      comparison.append(make('h3', node.person ? '这处归属需要核对' : '这段文字已被更新'),
        make('p', '你的输入保留在上方。请先比较，再选择采用哪份内容。', 'muted'));
      if (edit.latest) {
        comparison.append(make('h4', '最新内容'),
          make('div', edit.latest.person?.label || edit.latest.text, 'prose latest-text'));
        for (const notice of edit.latest.notices || []) comparison.append(make('p', notice, 'notice'));
        comparison.append(button('采用最新内容', () => {
          if (!globalThis.confirm('采用最新内容会替换上方尚未保存的输入。确定采用？')) return;
          adoptLatest(model); render();
        }), button('保留我的修改并重新保存', () => submit('save', true), 'primary'));
      } else comparison.append(button('重新获取最新内容', async () => {
        await refreshLatest(model, globalThis.fetch.bind(globalThis)); render();
      }));
      for (const child of comparison.children) if (child.tagName === 'BUTTON') child.disabled = edit.saving;
      container.append(comparison);
    }
    const actions = make('div', undefined, 'editor-actions');
    const cancel = button('取消', () => {
      if (!mayLeave()) return;
      model.edit = null; render();
    });
    cancel.disabled = edit.saving;
    actions.append(cancel);
    const saveButton = button(edit.saving ? '正在保存…' : '保存', () => submit(), 'primary');
    saveButton.disabled = edit.saving || edit.stale;
    actions.append(saveButton);
    if (edit.saving) actions.append(make('span', '正在等待保存结果', 'muted'));
    container.append(actions);
    return container;
  }
  function renderCard(node) {
    const card = make('details', undefined, 'dialogue-row' +
      (node.status === 'applied' ? ' is-applied' : '') +
      (needsReview(node) ? ' is-review' : '') + (node.secondary ? ' secondary' : ''));
    card.setAttribute('data-node-id', node.id);
    card.setAttribute('data-status', node.status);
    card.open = model.expanded.has(node.id);
    const summary = make('summary', undefined, 'dialogue-summary');
    summary.id = 'dialogue-summary-' + encodeURIComponent(node.id);
    summary.setAttribute('aria-expanded', String(card.open));
    summary.append(make('span', node.person ? node.label + '：' + node.text :
      node.text || '（场景信息）', 'prose paragraph-text'));
    if (node.status === 'applied') summary.append(make('span', '已校正', 'row-badge applied-badge'));
    else if (needsReview(node)) summary.append(make('span', '待核对', 'row-badge review-badge'));
    summary.addEventListener('click', event => {
      // Native summary also dispatches click for Enter and Space. Handling this
      // activation preserves the single-editor buffer before changing rows.
      event.preventDefault();
      toggleRow(node.id);
    });
    const body = make('div', undefined, 'dialogue-body');
    const editing = model.edit && model.edit.id === node.id;
    const marker = model.messages.get(node.id) || (node.person ? '' : statusText(node));
    if (marker) {
      const status = make('p', marker, needsReview(node) ? 'notice' : 'saved');
      status.setAttribute('role', 'status');
      body.append(status);
    }
    if (node.person) body.append(make('p', '当前归属：' + node.person.label, 'person-current'));
    if (editing) body.append(renderEditor(node));
    for (const notice of node.notices || []) body.append(make('p', notice, 'notice'));
    const tools = make('div', undefined, 'paragraph-tools');
    if (node.editable && !editing) {
      const editButton = button(node.person ? '修改归属' : '修改', () => startEditing(node.id));
      editButton.disabled = Boolean(model.edit && model.edit.saving);
      tools.append(editButton);
    }
    if (node.editable && ['applied', 'conflict', 'needs_review'].includes(node.status)) {
      const restoreButton = button(node.person ? '恢复自动归属' : '恢复原文', () => restore(node.id));
      restoreButton.disabled = Boolean(model.edit && model.edit.saving);
      tools.append(restoreButton);
    }
    const references = make('div', undefined, 'reference-grid');
    const original = make('section', undefined, 'reference-original');
    if (node.person) {
      original.append(make('h3', '前后文'), make('p', node.person.source_path, 'muted'));
      for (const row of node.person.context) {
        const selected = row.line === node.person.line;
        original.append(make('div', row.line + '  ' + row.text.replace(/[\r\n]+$/, ''),
          'prose source-text' + (selected ? ' selected-source-line' : '')));
      }
    } else original.append(make('h3', '原文'), make('div', node.automatic_text, 'prose original-text'));
    const records = make('div', undefined, 'reference-records');
    records.append(renderHistory(node));
    if (node.source_text && node.source_text !== node.automatic_text) {
      records.append(rememberDisclosure(node.id, 'source', '查看源脚本',
        make('div', node.source_text, 'prose source-text')));
    }
    references.append(original, records);
    body.append(tools, references);
    card.append(summary, body);
    return card;
  }
  function renderNavigation() {
    const nav = $('chapter-nav');
    nav.replaceChildren();
    $('chapter-select').replaceChildren();
    for (const group of moduleGroups()) {
      const link = button(group.title, () => chooseGroup(group.id));
      link.setAttribute('aria-current', group.id === selectedGroup ? 'page' : 'false');
      nav.append(link);
      const option = make('option', group.title);
      option.value = group.id;
      $('chapter-select').append(option);
    }
    $('chapter-select').value = selectedGroup;
  }
  function chooseGroup(id) {
    if (id === selectedGroup) return;
    if (!mayLeave()) { $('chapter-select').value = selectedGroup; return; }
    model.edit = null;
    selectedGroup = id;
    renderNavigation(); render();
  }
  function render() {
    if (!model) return;
    const container = $('paragraphs');
    container.replaceChildren();
    const group = model.groups.find(item => item.id === selectedGroup);
    $('chapter-title').textContent = group ? group.title : '正文';
    const nodes = group ? visibleNodes(group, $('search').value, $('show-secondary').checked,
      model.edit && model.edit.id) : [];
    for (const node of nodes) container.append(renderCard(node));
    $('empty-state').hidden = nodes.length !== 0;
    $('empty-state').textContent = group ? '这里没有符合条件的段落。可换个关键词，或显示场景信息。' :
      '还没有可编辑的篇章。';
    const saving = Boolean(model.edit && model.edit.saving);
    $('search').disabled = saving;
    $('show-secondary').disabled = saving;
    $('chapter-select').disabled = saving;
    $('author').disabled = saving;
    syncUnload();
  }
  async function load() {
    $('load-state').hidden = false;
    $('load-state').textContent = '正在加载正文…';
    $('retry-load').hidden = true;
    try {
      const response = await globalThis.fetch('/api/nodes', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const view = await response.json();
      if (!Array.isArray(view.groups) || typeof view.csrf_token !== 'string') throw new Error();
      model = createModel(view);
      selectedGroup = moduleGroups()[0]?.id || '';
      $('page-title').textContent = model.title;
      document.title = model.title;
      $('author').value = model.author;
      $('workspace').hidden = false;
      $('load-state').hidden = true;
      renderNavigation(); render();
    } catch (_) {
      $('load-state').textContent = '正文加载失败，请检查连接后重试。';
      $('retry-load').hidden = false;
    }
  }
  $('retry-load').addEventListener('click', load);
  $('chapter-select').addEventListener('change', () => chooseGroup($('chapter-select').value));
  $('search').addEventListener('input', render);
  $('show-secondary').addEventListener('change', render);
  $('author').addEventListener('input', () => { if (model) model.author = $('author').value; });
  for (const id of ['story', 'people']) {
    $('module-' + id).addEventListener('click', () => chooseModule(id));
  }
  api.ready = load();
})();
"""


_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>方舟人物列传 · 校正台</title>
<style>
:root{font-family:system-ui,-apple-system,"Noto Sans SC","Microsoft YaHei",sans-serif;font-size:16px;line-height:1.6;color:#cbd4de;background:#0a0d12;color-scheme:dark;--surface:#11171d;--line:#29333d;--muted:#909eac;--accent:#81d1d8;--applied:#edc486;--review:#eda59a}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:#0a0d12}
button,input,textarea,select{font:inherit;border:1px solid var(--line);border-radius:0;max-width:100%}
button{cursor:pointer;min-height:40px;padding:.4rem .85rem;background:var(--surface);color:var(--accent)}
button:disabled{cursor:wait;opacity:.5}
button:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
button:hover{border-color:var(--accent);background:#19262e}
.primary{color:#0a1720;background:var(--accent);border-color:var(--accent);font-weight:600}
.primary:hover{color:#0a1720;background:#a6e1e5}
.quiet{background:transparent}
input,select,textarea{min-width:0;background:#0d1218;color:inherit;padding:.55rem .7rem}
input::placeholder,textarea::placeholder{color:#7e8d9b;opacity:1}
textarea{display:block;width:100%;resize:vertical;line-height:1.8;tab-size:2}
input[type=checkbox]{accent-color:var(--accent);width:16px;height:16px;margin:0}
h1,h2,h3,h4,p{overflow-wrap:anywhere}
h1{font-size:1.2rem;margin:0;font-weight:600;line-height:1.5;color:#e6edf3}
h2{font-size:1.05rem;font-weight:600;margin:0;padding:0 0 .8rem;border-bottom:1px solid var(--line);color:#e0e8ef}
h3,h4{font-size:.88rem;font-weight:600;margin:0 0 .6rem;color:#b1bfcb}
.site-header{max-width:1280px;margin:auto;padding:1.5rem 2rem 1.35rem;display:flex;align-items:start;justify-content:space-between;gap:1rem}
.eyebrow{font-size:.68rem;letter-spacing:.2em;color:var(--accent);margin:0 0 .25rem}
.intro,.muted{color:var(--muted);font-size:.83rem}
.intro{margin:.35rem 0 0}
.settings{font-size:.8rem;flex-shrink:0;max-width:100%;padding-top:.1rem}
.settings summary{color:var(--muted)}
.settings label{display:block;margin:.65rem 0 .25rem}
.settings input{width:180px}
.load-box{max-width:850px;margin:1rem auto;padding:0 1.5rem}
.layout{max-width:1280px;margin:0 auto;padding:0 2rem 4rem;display:grid;grid-template-columns:210px minmax(0,1fr);gap:2.2rem}
.sidebar{align-self:start;position:sticky;top:1.2rem;border-top:1px solid var(--line)}
.sidebar-title{font-size:.75rem;letter-spacing:.1em;color:var(--muted);margin:.8rem .7rem}
.chapter-nav{display:flex;flex-direction:column;gap:2px}
.chapter-nav button{text-align:left;border:0;border-left:2px solid transparent;background:transparent;font-size:.85rem;line-height:1.6;padding:.65rem .7rem;color:var(--muted);overflow-wrap:anywhere}
.chapter-nav button:hover{background:var(--surface);color:#dce6ef}
.chapter-nav [aria-current=page]{border-left-color:var(--accent);background:var(--surface);color:var(--accent)}
.mobile-chapter{display:none}
.reading{min-width:0}
.toolbar{display:flex;flex-wrap:wrap;gap:.7rem 1rem;align-items:center;margin-bottom:1.15rem}
.search-box{flex:1;min-width:160px}
.search-box input{width:100%;font-size:.85rem;min-height:40px}
.scene-toggle{display:flex;align-items:center;gap:.45rem;font-size:.76rem;color:var(--muted);white-space:nowrap}
.dialogue-row{margin:0;border:0;border-bottom:1px solid #202a33;border-left:2px solid transparent;background:transparent;min-width:0}
.dialogue-summary{display:flex;align-items:baseline;gap:.8rem;list-style:none;padding:.72rem .85rem;cursor:pointer;min-width:0}
.dialogue-summary::-webkit-details-marker{display:none}
.dialogue-summary::marker{content:""}
.dialogue-summary:hover{background:#111920}
.dialogue-summary:focus-visible{outline-offset:-2px}
.prose{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.85}
.paragraph-text{display:block;flex:1;min-width:0;color:#cbd4de;font-size:.96rem}
.dialogue-row:not([open]) .paragraph-text{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.dialogue-row[open]{background:var(--surface);border-left-color:var(--accent)}
.dialogue-row[open]>.dialogue-summary{border-bottom:1px solid var(--line)}
.row-badge{flex:none;font-size:.65rem;letter-spacing:.03em;white-space:nowrap;align-self:start;padding-top:.25rem}
.dialogue-row.is-applied{border-left-color:#b28b51;background:#181710}
.is-applied>.dialogue-summary .paragraph-text,.applied-badge{color:var(--applied)}
.dialogue-row.is-applied[open]{background:#191a17}
.dialogue-row.is-review{border-left-color:#c47f75}
.review-badge{color:var(--review)}
.dialogue-row.secondary:not(.is-applied) .paragraph-text{color:var(--muted);font-size:.82rem}
.dialogue-body{min-width:0;padding:1rem 1rem 1.25rem}
.inline-editor{min-width:0}
 .editor-label{display:block;margin:0 0 .5rem;font-size:.82rem;color:var(--accent)}
 .person-reason{margin-top:.8rem}
 .person-current{margin:0 0 .7rem;color:var(--accent);font-size:.85rem}
 .selected-source-line{border-left:2px solid var(--accent);padding-left:.4rem;color:#e6edf3}
.editor-actions{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;margin-top:.8rem}
.paragraph-tools{display:flex;gap:.6rem;flex-wrap:wrap}
.paragraph-tools:empty{display:none}
.paragraph-tools:not(:empty){margin:.5rem 0 .9rem}
.saved{font-size:.76rem;color:var(--accent);margin:0 0 .7rem}
.notice,.error{font-size:.83rem;color:var(--review);border-left:2px solid #a96d63;padding:.4rem .65rem;background:#211b1d;margin:.65rem 0}
.comparison{margin:1rem 0;padding:.9rem;border:1px solid #7b6550;background:#1d1d1a;min-width:0}
.comparison button{margin:.7rem .5rem 0 0}
.latest-text{font-size:.9rem;padding:.8rem;background:#0c1116}
.reference-grid{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:1rem;margin-top:1rem;padding-top:1rem;border-top:1px solid var(--line)}
.reference-original,.reference-records{min-width:0}
.original-text{color:#a0adba;font-size:.85rem}
.source-text{font-size:.78rem;color:var(--muted);font-family:ui-monospace,monospace}
summary{cursor:pointer;color:var(--muted);font-size:.8rem;overflow-wrap:anywhere}
.reference-records details,.inline-editor>details{border-top:1px solid var(--line);margin-top:.6rem;padding-top:.55rem}
.reference-records details:first-child{margin-top:0}
.reference-records details[open]>summary,.inline-editor>details[open]>summary{margin-bottom:.65rem;color:var(--accent)}
.history-entry{border-left:1px solid var(--line);padding-left:.7rem;margin:.8rem 0;font-size:.83rem}
.history-entry p{margin:.35rem 0}
.history-action{color:#b4c2ce}
.empty{padding:1.5rem 0;font-size:.88rem;color:var(--muted)}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:760px){
 .site-header{padding:1.15rem 1rem 1rem;gap:.75rem}
 .site-header>div{min-width:0}
 h1{font-size:1.05rem}
 .eyebrow{font-size:.62rem}
 .intro{font-size:.74rem}
 .layout{display:block;padding:0 .8rem 2rem}
 .sidebar{display:none}
 .mobile-chapter{display:block;margin:0 0 .8rem}
 .mobile-chapter label{display:block;font-size:.75rem;color:var(--muted);margin-bottom:.3rem}
 .mobile-chapter select{width:100%;min-width:0;font-size:.85rem}
 .toolbar{margin-bottom:.9rem;gap:.65rem}
 .search-box{flex-basis:100%}
 .scene-toggle{min-height:30px}
 .dialogue-summary{padding:.7rem .6rem;gap:.4rem}
 .paragraph-text{font-size:.92rem;line-height:1.85}
 .row-badge{font-size:.6rem}
 .dialogue-body{padding:.85rem .65rem 1rem}
 .reference-grid{grid-template-columns:minmax(0,1fr)}
 .settings{font-size:.74rem}
 .settings input{width:120px}
 .editor-actions button{flex:1}
 .comparison{padding:.7rem}
 .comparison button{display:block;width:100%;margin:.65rem 0 0;white-space:normal}
}
.module-nav{max-width:1280px;margin:0 auto 1.2rem;padding:0 2rem;display:flex;flex-wrap:wrap;gap:.35rem}
.module-nav button{background:transparent;color:var(--muted);font-size:.85rem;padding-inline:.75rem}
.module-nav [aria-current=page]{color:var(--accent);border-color:var(--accent);background:var(--surface)}
.scene-workspace{max-width:1280px;margin:auto;padding:0 2rem 3rem}
@media(max-width:760px){.module-nav{padding:0 .8rem}.scene-workspace{padding:0 .8rem 2rem}}
__SCENE_STYLE__
</style>
</head>
<body>
<header class="site-header">
 <div><h1 id="page-title">方舟人物列传 · 校正台</h1><p id="module-description" class="intro">点对话展开，再修改或查看原文。</p></div>
 <details id="editor-settings" class="settings"><summary>编辑设置</summary><label for="author">编辑人</label><input id="author" value="本地编辑者" autocomplete="name" maxlength="200"></details>
</header>
<nav class="module-nav" aria-label="工作模块">
 <button type="button" id="module-story" aria-current="page">剧情文本</button>
 <button type="button" id="module-people" aria-current="false">发言复核</button>
</nav>
<div id="node-module">
<div class="load-box"><p id="load-state" role="status" aria-live="polite">正在加载正文…</p><button id="retry-load" type="button" hidden>重新加载</button></div>
<div id="workspace" class="layout" hidden>
 <aside class="sidebar"><p class="sidebar-title">篇章</p><nav id="chapter-nav" class="chapter-nav" aria-label="篇章导航"></nav></aside>
 <main class="reading">
  <div class="mobile-chapter"><label for="chapter-select">篇章</label><select id="chapter-select"></select></div>
  <div class="toolbar"><label class="search-box"><span class="sr-only">搜索段落</span><input id="search" type="search" placeholder="搜索这一篇的文字" autocomplete="off"></label><label class="scene-toggle"><input id="show-secondary" type="checkbox">显示场景信息</label></div>
  <h2 id="chapter-title">正文</h2><div id="paragraphs"></div><p id="empty-state" class="empty" role="status" hidden></p>
 </main>
</div>
</div>
<main id="scene-module" class="scene-workspace scene-review" hidden></main>
<noscript><p class="load-box">请开启浏览器的 JavaScript 后编辑文字。</p></noscript>
<script>__SCENE_JS__</script>
<script>__EDITOR_JS__</script>
</body>
</html>
"""


def render_page() -> str:
    """Return the self-contained page served at the internal editor root."""
    return (_PAGE.replace("__EDITOR_JS__", EDITOR_JS)
            .replace("__SCENE_JS__", SCENE_SCRIPT).replace("__SCENE_STYLE__", SCENE_STYLE))
