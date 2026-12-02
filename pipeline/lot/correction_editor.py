"""Self-contained, offline correction workbench; this module performs no I/O.

``render_editor`` consumes the report assembler's view, without mutating it.
The embedded ``CorrectionEditor`` API also exposes the record graph operations
for browser-independent checks. Drafts never imply a successful SQLite import.
"""

from __future__ import annotations

from html import escape
import json


EDITOR_JS = r"""
'use strict';
(() => {
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const own = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
  const nonempty = value => typeof value === 'string' && value.trim().length > 0;
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const clone = value => JSON.parse(JSON.stringify(value));
  function validateJSON(value) {
    if (typeof value === 'number') assert(Number.isSafeInteger(value) && !Object.is(value, -0), 'JSON 数值必须是安全整数，不能使用小数、指数或负零');
    else if (typeof value === 'string') {
      for (let i = 0; i < value.length; i++) {
        const code = value.charCodeAt(i);
        if (code >= 0xd800 && code <= 0xdbff) {
          const next = value.charCodeAt(++i);
          assert(next >= 0xdc00 && next <= 0xdfff, 'JSON 中不能包含孤立 surrogate');
        } else assert(code < 0xdc00 || code > 0xdfff, 'JSON 中不能包含孤立 surrogate');
      }
    } else if (Array.isArray(value)) value.forEach(validateJSON);
    else if (object(value)) {
      for (const key of Object.keys(value)) { validateJSON(key); validateJSON(value[key]); }
    } else assert(value === null || typeof value === 'boolean', '必须是有效 JSON 值');
  }
  function parsePackage(source) {
    assert(typeof source === 'string', 'JSON 输入必须为文本');
    // Inspect numeric tokens before JSON.parse can round large integers or
    // erase distinctions such as 1.0 / 1e0 / -0 used by Python record identity.
    let inString = false, escaped = false;
    for (let i = 0; i < source.length; i++) {
      const character = source[i];
      if (inString) {
        if (escaped) escaped = false;
        else if (character === '\\') escaped = true;
        else if (character === '"') inString = false;
      } else if (character === '"') inString = true;
      else if (character === '-' || /[0-9]/.test(character)) {
        let end = i + 1;
        while (end < source.length && /[0-9.eE+-]/.test(source[end])) end++;
        const token = source.slice(i, end);
        assert(/^(?:0|-?[1-9][0-9]*)$/.test(token) && Number.isSafeInteger(Number(token)),
          'JSON 数值必须是安全整数，不能使用小数、指数或负零');
        i = end - 1;
      }
    }
    const parsed = JSON.parse(source);
    validateJSON(parsed);
    return parsed;
  }
  function validTimestamp(value) {
    if (typeof value !== 'string') return false;
    const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(?:Z|[+-](\d{2}):(\d{2}))$/.exec(value);
    if (!match || !Number.isFinite(Date.parse(value))) return false;
    const [year, month, day, hour, minute, second] = match.slice(1, 7).map(Number);
    const zoneHour = Number(match[7] || 0), zoneMinute = Number(match[8] || 0);
    const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
    const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    return year >= 1 && month >= 1 && month <= 12 && day >= 1 && day <= days[month - 1]
      && hour <= 23 && minute <= 59 && second <= 59 && zoneHour <= 23 && zoneMinute <= 59;
  }
  function canonical(value) {
    if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
    if (object(value)) return '{' + Object.keys(value).sort().map(
      key => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
    return JSON.stringify(value);
  }
  function keys(value, expected, label) {
    assert(object(value) && canonical(Object.keys(value).sort()) === canonical(expected.slice().sort()),
      label + '字段不完整或包含未知字段');
  }
  function validateTarget(target) {
    keys(target, ['target_id', 'scope_id', 'source', 'basis', 'automatic', 'editable'], 'target ');
    assert(nonempty(target.target_id) && nonempty(target.scope_id), '目标标识不能为空');
    assert(object(target.source) && Object.keys(target.source).length > 0, 'source 必须是非空定位对象');
    assert(object(target.basis) && nonempty(target.basis.processor_version)
      && ['code_sha256', 'value_sha256'].every(key => typeof target.basis[key] === 'string'
        && /^[0-9a-f]{64}$/.test(target.basis[key])), 'basis 缺少处理版本或小写 SHA256 摘要');
    keys(target.automatic, ['text', 'kind'], 'automatic ');
    assert(typeof target.automatic.text === 'string' && typeof target.automatic.kind === 'string',
      '自动结果必须为文本');
    keys(target.editable, ['text', 'kind'], 'editable ');
    assert(typeof target.editable.text === 'boolean' && Array.isArray(target.editable.kind)
      && target.editable.kind.every(nonempty)
      && new Set(target.editable.kind).size === target.editable.kind.length, '编辑能力格式错误');
  }
  function validateRecord(record) {
    validateJSON(record);
    keys(record, ['record_id', 'target', 'action', 'changes', 'supersedes', 'author', 'reason', 'created_at'], 'record ');
    assert(nonempty(record.record_id), 'record_id 不能为空');
    validateTarget(record.target);
    assert(['replace', 'retract'].includes(record.action), '未知校正操作');
    assert(object(record.changes), 'changes 必须是对象');
    assert(Array.isArray(record.supersedes) && record.supersedes.every(nonempty)
      && new Set(record.supersedes).size === record.supersedes.length, 'supersedes 必须是无重复的 ID 数组');
    assert(nonempty(record.author) && nonempty(record.reason), '修改人和理由不能为空');
    assert(validTimestamp(record.created_at), 'created_at 必须是带时区的 ISO 时间');
    const changes = record.changes;
    assert(Object.keys(changes).every(key => ['text', 'kind', 'note', 'review'].includes(key)), '未知 changes 字段');
    if (record.action === 'retract') {
      assert(Object.keys(changes).length === 0 && record.supersedes.length > 0,
        '撤回必须 changes={} 并引用当前记录');
    } else {
      if (own(changes, 'text')) assert(record.target.editable.text && typeof changes.text === 'string', '该目标不允许编辑 text');
      if (own(changes, 'kind')) assert(typeof changes.kind === 'string'
        && record.target.editable.kind.includes(changes.kind), '该目标不允许此 kind');
      if (own(changes, 'note')) assert(typeof changes.note === 'string', 'note 必须是文本');
      if (own(changes, 'review')) assert(['unreviewed', 'needs_review'].includes(changes.review), 'review 值无效');
    }
  }
  function validatePackage(pack, existing = []) {
    keys(pack, ['schema_version', 'records'], '校正包 ');
    assert(pack.schema_version === 1 && Array.isArray(pack.records), '仅支持 schema_version=1 的 records 数组');
    const byId = new Map();
    for (const record of [...existing, ...pack.records]) {
      validateRecord(record);
      if (byId.has(record.record_id)) {
        assert(canonical(byId.get(record.record_id)) === canonical(record), '重复 record_id 内容冲突：' + record.record_id);
      } else byId.set(record.record_id, record);
    }
    const scopes = new Map();
    for (const record of byId.values()) {
      const target = record.target;
      assert(!scopes.has(target.target_id) || scopes.get(target.target_id) === target.scope_id,
        '同一 target_id 不能跨 scope');
      scopes.set(target.target_id, target.scope_id);
      for (const id of record.supersedes) {
        assert(byId.has(id), 'supersedes 引用不存在：' + id);
        assert(byId.get(id).target.scope_id === target.scope_id
          && byId.get(id).target.target_id === target.target_id, 'supersedes 不能跨目标或范围');
      }
    }
    // Iterative topological traversal avoids stack limits on long imported histories.
    const pending = new Map(), children = new Map();
    for (const record of byId.values()) {
      pending.set(record.record_id, record.supersedes.length);
      for (const id of record.supersedes) {
        if (!children.has(id)) children.set(id, []);
        children.get(id).push(record.record_id);
      }
    }
    const ready = [...pending.keys()].filter(id => pending.get(id) === 0);
    let visited = 0;
    for (let i = 0; i < ready.length; i++) {
      const id = ready[i];
      visited++;
      for (const child of children.get(id) || []) {
        pending.set(child, pending.get(child) - 1);
        if (pending.get(child) === 0) ready.push(child);
      }
    }
    assert(visited === byId.size, 'supersedes 不能形成环');
    return [...byId.values()].map(clone);
  }
  function stateFor(entry, records) {
    const history = records.filter(record => record.target.target_id === entry.target.target_id);
    const superseded = new Set(history.flatMap(record => record.supersedes));
    const active = history.filter(record => !superseded.has(record.record_id));
    const conflictIssue = '当前有多个独立校正分支，需显式解决冲突。';
    const mismatchIssue = '校正绑定的源或处理基准与当前目标不一致；未套用旧修改。';
    const dynamicIssues = new Set(['multiple_heads', 'target_mismatch', conflictIssue, mismatchIssue]);
    const inherited = Array.isArray(entry.warnings) ? entry.warnings : ((entry.state || {}).issues || []);
    const issues = [...new Set(inherited.filter(issue => !dynamicIssues.has(issue)))];
    const base = {status: 'automatic', changes: {}, heads: active.map(record => record.record_id), history, issues};
    if (active.length > 1) {
      base.status = 'conflict';
      issues.push(conflictIssue);
    } else if (active.length === 1) {
      if (canonical(active[0].target) !== canonical(entry.target)) {
        base.status = 'needs_review';
        issues.push(mismatchIssue);
      } else if (active[0].action === 'retract') base.status = 'withdrawn';
      else { base.status = 'applied'; base.changes = clone(active[0].changes); }
    }
    return base;
  }
  function uuid() {
    if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') return globalThis.crypto.randomUUID();
    const bytes = new Uint8Array(16);
    if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === 'function') globalThis.crypto.getRandomValues(bytes);
    else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }
  function createModel(view) {
    validateJSON(view);
    assert(object(view) && Array.isArray(view.targets) && Array.isArray(view.records), '报告视图格式错误');
    const targets = new Set();
    for (const entry of view.targets) {
      validateTarget(entry.target);
      assert(!targets.has(entry.target.target_id), '报告中目标 target_id 重复');
      targets.add(entry.target.target_id);
    }
    const original = validatePackage({schema_version: 1, records: view.records});
    return {view: clone(view), original, drafts: []};
  }
  const allRecords = model => [...model.original, ...model.drafts];
  const sampleLabel = entry => entry.sample_label || entry.label;
  function importPackage(model, pack) {
    // No mutation occurs until every record and reference has passed validation.
    const before = allRecords(model);
    const records = validatePackage(pack, before);
    const known = new Set(model.original.map(record => record.record_id));
    model.drafts = records.filter(record => !known.has(record.record_id));
    const entries = new Map(model.view.targets.map(entry => [entry.target.target_id, entry]));
    const pending = records.filter(record => !entries.has(record.target.target_id)
      || canonical(record.target) !== canonical(entries.get(record.target.target_id).target)).length;
    return {added: records.length - before.length, pending};
  }
  function addRecord(model, entry, action, changes, author, reason, reviewed = false) {
    assert(model.view.targets.some(item => canonical(item.target) === canonical(entry.target)), '目标不属于本报告');
    assert(nonempty(author) && nonempty(reason), '请填写修改人和修改理由');
    const current = stateFor(entry, allRecords(model));
    if (['conflict', 'needs_review'].includes(current.status)) assert(reviewed, '请先确认已复核当前原文与全部历史分支');
    const record = {record_id: uuid(), target: clone(entry.target), action, changes: clone(changes),
      supersedes: current.heads.slice(), author: author.trim(), reason: reason.trim(), created_at: new Date().toISOString()};
    importPackage(model, {schema_version: 1, records: [record]});
    return clone(record);
  }
  function exportPackage(model) {
    return {schema_version: 1, records: validatePackage({schema_version: 1, records: allRecords(model)})};
  }
  globalThis.CorrectionEditor = {canonical, parsePackage, validateTarget, validateRecord, validatePackage,
    stateFor, uuid, createModel, allRecords, importPackage, addRecord, exportPackage};
  if (typeof document === 'undefined') return;
  const $ = id => document.getElementById(id);
  const text = (id, value) => { $(id).textContent = value; };
  const option = (value, label) => { const element = document.createElement('option'); element.value = value; element.textContent = label; return element; };
  const statuses = {automatic: '自动结果', applied: '人工展示修订', withdrawn: '已撤回，使用自动结果', conflict: '分支冲突，未套用', needs_review: '版本不匹配，待复核'};
  let model, selected = null, dirty = false, exportedCount = 0, historyNeedsReview = false;
  function notify(message, error = false) {
    text('message', message);
    $('message').className = error ? 'error' : 'message';
  }
  function entryNow() { return model.view.targets.find(entry => entry.target.target_id === selected); }
  function summary() {
    const records = allRecords(model);
    const known = new Map(model.view.targets.map(entry => [entry.target.target_id, entry]));
    const unmatched = records.filter(record => !known.has(record.target.target_id)
      || canonical(record.target) !== canonical(known.get(record.target.target_id).target));
    text('draft-count', `本页草稿 ${model.drafts.length} 条；工作包共 ${records.length} 条（含原报告历史）。`);
    text('unmatched', unmatched.length ? `工作包保留 ${unmatched.length} 条当前目标不匹配的历史记录；不会自动迁移或套用。` : '工作包中目标均与当前报告匹配。');
    text('pending-records', JSON.stringify(unmatched, null, 2));
  }
  function refreshTargets() {
    const sample = $('sample-filter').value;
    const query = $('search').value.trim().toLocaleLowerCase();
    const matches = model.view.targets.filter(entry => (!sample || sampleLabel(entry) === sample)
      && (!query || [sampleLabel(entry), entry.label, entry.target.target_id, JSON.stringify(entry.target.source),
        entry.target.automatic.text, entry.source_raw].join('\n').toLocaleLowerCase().includes(query)));
    const select = $('target-select');
    select.replaceChildren();
    for (const entry of matches) {
      const state = stateFor(entry, allRecords(model));
      const source = entry.target.source;
      const address = own(source, 'pointer') ? source.pointer : `行 ${source.line_start ?? '?'}–${source.line_end ?? '?'}`;
      select.append(option(entry.target.target_id, `${entry.label} · ${address} · ${statuses[state.status]} · ${entry.target.automatic.text.slice(0, 65)}`));
    }
    text('target-count', `${matches.length} / ${model.view.targets.length} 个目标`);
    if (matches.some(entry => entry.target.target_id === selected)) select.value = selected;
    else { selected = matches.length ? matches[0].target.target_id : null; if (selected) select.value = selected; }
    renderSelected();
  }
  function renderSelected() {
    const entry = entryNow();
    $('editor-panel').hidden = !entry;
    $('empty').hidden = Boolean(entry);
    dirty = false;
    historyNeedsReview = false;
    summary();
    if (!entry) return;
    const state = stateFor(entry, allRecords(model));
    const changes = state.changes;
    text('selected-label', entry.label + ' · ' + entry.target.target_id);
    text('automatic-text', entry.target.automatic.text);
    text('automatic-kind', entry.target.automatic.kind);
    text('source-raw', entry.source_raw);
    text('source-address', JSON.stringify(entry.target.source, null, 2));
    text('target-basis', JSON.stringify(entry.target.basis, null, 2));
    text('state-status', statuses[state.status]);
    text('effective-text', own(changes, 'text') ? changes.text : entry.target.automatic.text);
    text('issues', state.issues.length ? state.issues.join('\n') : '无额外告警。');
    text('history', JSON.stringify(state.history, null, 2));
    $('edit-text').value = own(changes, 'text') ? changes.text : entry.target.automatic.text;
    $('edit-text').disabled = !entry.target.editable.text;
    text('text-capability', entry.target.editable.text ? '可修订阅读文字与展示署名。' : '此字段原值只读；可添加注记或待核标记。');
    const kind = $('edit-kind');
    kind.replaceChildren();
    // An empty value means no kind override, including an automatic kind that is not editable.
    kind.append(option('', `使用自动分类（${entry.target.automatic.kind}）`));
    for (const value of entry.target.editable.kind) kind.append(option(value, value));
    kind.value = own(changes, 'kind') ? changes.kind : '';
    kind.disabled = entry.target.editable.kind.length === 0;
    $('edit-note').value = changes.note || '';
    $('edit-review').value = changes.review || 'unreviewed';
    $('edit-reason').value = '';
    $('review-confirm').checked = false;
    const exceptional = ['conflict', 'needs_review'].includes(state.status);
    $('review-confirm-label').hidden = !exceptional;
    $('add-record').textContent = state.status === 'conflict' ? '解决冲突并加入校正包'
      : state.status === 'needs_review' ? '复核并重绑到当前版本' : '加入校正包';
    $('retract-record').disabled = state.heads.length === 0;
    const history = $('history-select');
    history.replaceChildren(option('', '选择历史修订（不会自动载入）'));
    for (const record of state.history.filter(record => record.action === 'replace')) {
      history.append(option(record.record_id, `${record.record_id} · ${record.author} · ${record.created_at}`));
    }
  }
  function allowDiscard() {
    return !dirty || globalThis.confirm('当前输入还未加入校正包；切换会丢失这些输入。继续？');
  }
  function add(action) {
    try {
      const entry = entryNow();
      assert(entry, '请先选择目标');
      assert(!historyNeedsReview || $('review-confirm').checked, '载入旧版本历史后，请确认已复核当前原文与基准');
      const changes = {};
      if (action === 'replace') {
        if (entry.target.editable.text && $('edit-text').value !== entry.target.automatic.text) changes.text = $('edit-text').value;
        if ($('edit-kind').value) changes.kind = $('edit-kind').value;
        changes.note = $('edit-note').value;
        changes.review = $('edit-review').value;
      }
      const record = addRecord(model, entry, action, changes, $('edit-author').value,
        $('edit-reason').value, $('review-confirm').checked);
      dirty = false;
      refreshTargets();
      notify(`已加入本页校正包：${record.record_id}。尚未正式入库；离开前请导出。`);
    } catch (error) { notify(error.message, true); }
  }
  function download(name, content, type) {
    const url = URL.createObjectURL(new Blob([content], {type}));
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  try {
    model = createModel(parsePackage($('correction-view').textContent));
    text('report-id', model.view.report_id);
    const labels = [...new Set(model.view.targets.map(sampleLabel))];
    $('sample-filter').replaceChildren(option('', '全部样本'));
    for (const label of labels) $('sample-filter').append(option(label, label));
    $('sample-filter').addEventListener('change', () => { if (allowDiscard()) refreshTargets(); });
    $('search').addEventListener('change', () => { if (allowDiscard()) refreshTargets(); });
    $('target-select').addEventListener('change', () => {
      if (allowDiscard()) { selected = $('target-select').value; renderSelected(); }
      else $('target-select').value = selected;
    });
    for (const id of ['edit-text', 'edit-kind', 'edit-note', 'edit-review', 'edit-reason']) {
      $(id).addEventListener('input', () => { dirty = true; });
    }
    $('add-record').addEventListener('click', () => add('replace'));
    $('retract-record').addEventListener('click', () => add('retract'));
    $('load-history').addEventListener('click', () => {
      try {
        const entry = entryNow();
        const record = allRecords(model).find(item => item.record_id === $('history-select').value);
        assert(record && record.target.target_id === entry.target.target_id, '请选择本目标的一条历史修订');
        assert(allowDiscard(), '已保留当前输入');
        const changes = record.changes;
        $('edit-text').value = entry.target.editable.text && own(changes, 'text') ? changes.text : entry.target.automatic.text;
        $('edit-kind').value = entry.target.editable.kind.includes(changes.kind) ? changes.kind : '';
        $('edit-note').value = changes.note || '';
        $('edit-review').value = changes.review || 'unreviewed';
        $('review-confirm').checked = false;
        historyNeedsReview = canonical(record.target) !== canonical(entry.target);
        if (historyNeedsReview) $('review-confirm-label').hidden = false;
        dirty = true;
        notify('已将指定历史载入编辑区。请复核当前原文，填写理由，再加入新记录；尚未修改草稿。');
      } catch (error) { notify(error.message, true); }
    });
    $('import-file').addEventListener('change', async event => {
      const file = event.target.files[0];
      if (!file) return;
      try {
        assert(allowDiscard(), '已取消导入，保留当前输入');
        const result = importPackage(model, parsePackage(await file.text()));
        dirty = false;
        refreshTargets();
        notify(`整批校验通过，新增 ${result.added} 条本页草稿；保留 ${result.pending} 条目标不匹配记录待核。尚未正式入库。`);
      } catch (error) { notify('导入未接收：' + error.message, true); }
      event.target.value = '';
    });
    $('export-package').addEventListener('click', () => {
      try {
        assert(!dirty || globalThis.confirm('当前输入尚未加入校正包，本次导出只包含已加入的记录。继续导出？'), '请先加入校正包');
        const pack = exportPackage(model);
        download('corrections.json', JSON.stringify(pack, null, 2) + '\n', 'application/json;charset=utf-8');
        exportedCount = model.drafts.length;
        notify('校正包已发起下载，包含原报告历史与本页草稿。请确认文件落盘，再用 Python 导入正式 SQLite 并重建报告。');
      } catch (error) { notify(error.message, true); }
    });
    $('export-workbench').addEventListener('click', () => {
      try {
        assert(!dirty, '请先将当前输入加入校正包，再下载工作页');
        const view = clone(model.view);
        view.records = exportPackage(model).records;
        for (const entry of view.targets) entry.state = stateFor(entry, view.records);
        const page = document.documentElement.cloneNode(true);
        const json = JSON.stringify(view).replace(/[<>&\u2028\u2029]/g,
          ch => ({'<': '\\u003c', '>': '\\u003e', '&': '\\u0026', '\u2028': '\\u2028', '\u2029': '\\u2029'})[ch]);
        page.querySelector('#correction-view').textContent = json;
        download('correction-workbench.html', '<!doctype html>\n' + page.outerHTML, 'text/html;charset=utf-8');
        exportedCount = model.drafts.length;
        notify('工作页已发起下载；重开该文件可继续编辑，且可再次导出完整校正包。草稿仍未正式入库。');
      } catch (error) { notify(error.message, true); }
    });
    globalThis.addEventListener('beforeunload', event => {
      if (dirty || model.drafts.length !== exportedCount) { event.preventDefault(); event.returnValue = ''; }
    });
    refreshTargets();
    notify('离线工作页已加载；本页工作包中的记录尚不能代表已正式导入 SQLite。');
  } catch (error) {
    notify('报告初始化失败：' + error.message, true);
    $('editor-panel').hidden = true;
  }
})();
"""


EDITOR_CSS = """
:root{font-family:system-ui,sans-serif;color:#1e293b;background:#f4f6f8;line-height:1.6}
body{max-width:1500px;margin:auto;padding:1.2rem}h1{font-size:1.5rem}h2{font-size:1.15rem}
.notice,.toolbar,.panel{background:white;border:1px solid #cbd5e1;border-radius:8px;padding:1rem;margin-bottom:1rem}
.toolbar{display:flex;flex-wrap:wrap;gap:.8rem;align-items:end}.toolbar label{min-width:12rem;flex:1}
label{display:block;margin:.6rem 0}input,select,textarea,button{font:inherit;box-sizing:border-box}
input:not([type=checkbox]),select,textarea{width:100%;padding:.45rem;border:1px solid #94a3b8;border-radius:4px}
textarea{min-height:7rem;resize:vertical}button{padding:.45rem .75rem;cursor:pointer}button:disabled{cursor:default}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:1rem}.grid>*{min-width:0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f8fafc;padding:.7rem;max-height:27rem;overflow:auto}
.message{color:#14532d}.error,#issues{color:#9a3412}small,.muted{color:#475569}
#target-select{min-height:3rem}details{margin:.8rem 0}summary{cursor:pointer}
[hidden]{display:none!important}@media(max-width:800px){.grid{grid-template-columns:1fr}}
"""


def render_editor(view: dict) -> str:
    """Render a standalone workbench containing the complete report view.

    No evidence files or databases are read. Input data appears only in an
    escaped JSON script and a separately HTML-escaped page title; JavaScript
    renders all remaining values using textContent or form control values.
    """
    _validate_json(view)
    payload = json.dumps(view, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    for character, replacement in (("&", r"\u0026"), ("<", r"\u003c"), (">", r"\u003e"),
                                   ("\u2028", r"\u2028"), ("\u2029", r"\u2029")):
        payload = payload.replace(character, replacement)
    title = escape(str(view.get("title", "人工校正工作页")), quote=True)
    return ("<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title><style>{EDITOR_CSS}</style></head><body>"
            f"<h1>{title}</h1>" + r"""
<section class="notice" aria-label="离线校正流程">
<p>报告版本：<code id="report-id"></code></p>
<p>本页修改仅是阅读展示修订、分类或注记，不等于人物归一、条件执行结论或已审核事实。原始证据始终保留。</p>
<p><strong>编辑并导出 → 用 Python 校验并导入正式 SQLite → 重建报告。</strong>
“加入校正包”只加入本页草稿，未正式入库。草稿只在本页内存中，离开前请导出；本页不依赖 localStorage。</p>
<p>导出校正包含原报告历史及草稿，可在新报告导入继续编辑。下载工作页可保留原文、目标与完整工作包，断网重开继续工作。</p>
<div class="toolbar">
<label>导入校正 JSON<input id="import-file" type="file" accept=".json,application/json"></label>
<button type="button" id="export-package">导出完整校正包</button>
<button type="button" id="export-workbench">下载可重载工作页</button>
</div>
<p id="draft-count"></p><p id="unmatched"></p>
<details><summary>不匹配目标记录（只保留待核）</summary><pre id="pending-records"></pre></details>
<p id="message" role="status" aria-live="polite"></p>
</section>
<nav class="toolbar" aria-label="定位校正目标">
<label>样本<select id="sample-filter"><option value="">全部样本</option></select></label>
<label>搜索原文、自动文字或地址<input id="search" type="search" placeholder="输入关键字后回车或离开输入框"></label>
<label>目标<select id="target-select"></select></label><span id="target-count"></span>
</nav>
<p id="empty" hidden>当前筛选没有目标。</p>
<main id="editor-panel">
<h2 id="selected-label"></h2><p id="state-status"></p>
<div class="grid">
<section class="panel" aria-label="自动结果与原文对照">
<h2>自动结果与原文</h2><p>自动分类：<span id="automatic-kind"></span></p>
<pre id="automatic-text"></pre><h3>当前人工展示</h3><pre id="effective-text"></pre>
<h3>原始证据</h3><pre id="source-raw"></pre>
<details open><summary>固定源版本与证据地址</summary><pre id="source-address"></pre></details>
<details><summary>处理与内容基准</summary><pre id="target-basis"></pre></details>
<h3>告警与待核事项</h3><pre id="issues"></pre>
<details><summary>完整历史（追加记录，未覆盖旧值）</summary><pre id="history"></pre></details>
</section>
<section class="panel" aria-label="人工编辑">
<h2>人工编辑</h2>
<label>阅读文字／展示署名<textarea id="edit-text"></textarea></label><small id="text-capability"></small>
<label>展示分类<select id="edit-kind"></select></label>
<label>注记<textarea id="edit-note"></textarea></label>
<label>复核标记<select id="edit-review"><option value="unreviewed">未审核</option><option value="needs_review">需要复核</option></select></label>
<label>修改人／来源<input id="edit-author" autocomplete="name" required></label>
<label>修改理由<input id="edit-reason" required></label>
<label id="review-confirm-label" hidden><input id="review-confirm" type="checkbox">我已复核当前原文、版本基准及全部历史分支，确认以本次内容解决冲突／重绑旧版本。</label>
<p><button type="button" id="add-record">加入校正包</button>
<button type="button" id="retract-record">撤回当前人工覆盖／恢复自动</button></p>
<small>每次替换是相对自动结果的完整覆盖，并承接本目标全部当前 head。空注记也会覆盖前次注记；撤回不会重新激活旧决定。</small>
<details><summary>恢复指定历史内容（生成新的修订）</summary>
<label>历史修订<select id="history-select"></select></label>
<button type="button" id="load-history">将选定历史载入编辑区</button>
<p>此操作只载入输入，不迁移或套用旧草稿。需核对当前原文并填写理由，再加入新校正记录。</p>
</details>
</section>
</div>
</main>
<noscript>本页编辑、校验和导出需要浏览器启用 JavaScript；无需联网。</noscript>
""" + f'<script id="correction-view" type="application/json">{payload}</script>'
            + f"<script>{EDITOR_JS}</script></body></html>\n")


def _validate_json(value: object) -> None:
    """Keep workbench round trips lossless across Python and JavaScript."""
    if type(value) is int:
        if abs(value) > 2**53 - 1:
            raise ValueError("编辑器 JSON 数值必须是 JavaScript 安全整数")
    elif isinstance(value, str):
        value.encode("utf-8")  # Reject lone surrogates before producing HTML.
    elif isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("编辑器 JSON 对象键必须是字符串")
            _validate_json(key)
            _validate_json(child)
    elif isinstance(value, list):
        for child in value:
            _validate_json(child)
    elif value is not None and type(value) is not bool:
        raise ValueError("编辑器 JSON 只接受 JSON 值，数值仅支持安全整数")
