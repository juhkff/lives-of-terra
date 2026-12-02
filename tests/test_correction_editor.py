"""Offline workbench escaping, capabilities, and actual embedded JS behavior."""

from copy import deepcopy
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from lot.correction_editor import EDITOR_JS, render_editor


def target(target_id="line-1", *, editable=True):
    return {"target_id": target_id, "scope_id": "story-sample", "source": {
        "file_id": "source-version-1", "path": "story.txt", "line_start": 1, "line_end": 1},
        "basis": {"processor_version": "test-v1", "code_sha256": "a" * 64, "value_sha256": "b" * 64},
        "automatic": {"text": "原始显示名：自动文字", "kind": "text"},
        "editable": {"text": editable, "kind": ["text", "folded"] if editable else []}}


def record(record_id="first", *, source=None, changes=None, supersedes=None):
    return {"record_id": record_id, "target": source or target(), "action": "replace",
            "changes": {"text": "修订显示名：文字"} if changes is None else changes,
            "supersedes": supersedes or [], "author": "复核人", "reason": "原文核对",
            "created_at": "2026-12-02T17:00:00+08:00"}


def view():
    one = target()
    two = target("field-1", editable=False)
    two["source"] = {"file_id": "json-source", "pointer": "/stories/0/unLockParam"}
    two["automatic"] = {"text": "20", "kind": "condition"}
    return {"title": "人工校正", "report_id": "report-1", "targets": [
        {"target": one, "label": "剧情第一行", "sample_label": "剧情样本", "source_raw": '[name="显示名"]自动文字\n',
         "state": {"status": "applied", "changes": {"text": "修订显示名：文字"},
                   "heads": ["first"], "history": [record()], "issues": ["unknown_directive"]}},
        {"target": two, "label": "条件字段", "sample_label": "档案样本", "source_raw": "20",
         "state": {"status": "automatic", "changes": {}, "heads": [], "history": [], "issues": []}}],
        "records": [record()]}


class PageParser(HTMLParser):
    def __init__(self, page):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.scripts = {}
        self.script = None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.elements.append((tag, attributes))
        if tag == "script":
            self.script = attributes.get("id", "javascript")
            self.scripts[self.script] = ""

    def handle_data(self, data):
        if self.script:
            self.scripts[self.script] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = None


class CorrectionEditorPageTests(unittest.TestCase):
    def test_complete_embedded_view_and_determinism_without_mutating_input(self):
        data = view()
        before = deepcopy(data)
        page = render_editor(data)
        self.assertEqual(data, before)
        self.assertEqual(page, render_editor(data))
        parsed = PageParser(page)
        self.assertEqual(json.loads(parsed.scripts["correction-view"]), data)
        self.assertEqual(parsed.scripts["javascript"], EDITOR_JS)

    def test_html_and_script_closing_payloads_are_inert(self):
        payload = '</script><script>alert("&")</script><img src=x onerror=alert(1)>\u2028\u2029'
        data = view()
        data["title"] = payload
        data["targets"][0]["source_raw"] = payload
        data["records"][0]["changes"]["note"] = payload
        page = render_editor(data)
        parsed = PageParser(page)
        self.assertEqual(len(parsed.scripts), 2)
        self.assertEqual(json.loads(parsed.scripts["correction-view"]), data)
        self.assertNotIn("<img", page)
        self.assertIn("&lt;/script&gt;", page)
        embedded = parsed.scripts["correction-view"]
        for unsafe in ("<", ">", "&", "\u2028", "\u2029"):
            self.assertNotIn(unsafe, embedded)
        for safe in (r"\u003c", r"\u003e", r"\u0026", r"\u2028", r"\u2029"):
            self.assertIn(safe, embedded)

    def test_one_editor_and_explicit_workflow_no_remote_dependencies(self):
        data = view()
        data["targets"] *= 400
        page = render_editor(data)
        parsed = PageParser(page)
        # Text and note editors are shared, regardless of target count.
        self.assertEqual(sum(tag == "textarea" for tag, _ in parsed.elements), 2)
        ids = {attrs.get("id") for _, attrs in parsed.elements}
        self.assertTrue({"sample-filter", "search", "target-select", "edit-text", "edit-kind", "edit-note",
                         "edit-review", "edit-author", "edit-reason", "review-confirm", "retract-record",
                         "history", "issues", "source-address", "import-file", "export-package",
                         "export-workbench"} <= ids)
        for tag, attrs in parsed.elements:
            self.assertFalse(tag == "script" and "src" in attrs)
            self.assertFalse(tag == "link" and "href" in attrs)
        for dangerous in ("innerHTML", "eval(", "new Function", "fetch(", "XMLHttpRequest", "localStorage."):
            self.assertNotIn(dangerous, EDITOR_JS)
        self.assertIn("textContent", EDITOR_JS)
        self.assertIn("entry.target.editable.text", EDITOR_JS)
        self.assertIn("entry.target.editable.kind", EDITOR_JS)
        self.assertIn("entry.sample_label || entry.label", EDITOR_JS)
        for label in ("加入校正包", "尚未正式入库", "草稿只在本页", "Python", "SQLite", "重建报告", "不等于人物归一"):
            self.assertIn(label, page)

    def test_nonfinite_input_fails_instead_of_embedding_invalid_json(self):
        data = view()
        data["records"][0]["target"]["basis"]["bad"] = float("nan")
        with self.assertRaises(ValueError):
            render_editor(data)

    def test_embedded_numbers_preserve_python_javascript_record_identity(self):
        for invalid in (1.0, -0.0, 9007199254740992, -9007199254740992):
            with self.subTest(value=invalid):
                data = view()
                data["targets"][0]["target"]["basis"]["number"] = invalid
                with self.assertRaises(ValueError):
                    render_editor(data)
        data = view()
        data["targets"][0]["target"]["basis"]["boundary"] = [9007199254740991, -9007199254740991, 0]
        self.assertEqual(json.loads(PageParser(render_editor(data)).scripts["correction-view"]), data)


@unittest.skipUnless(shutil.which("node"), "Node is unavailable; JS behavior checks require Node")
class CorrectionEditorJavaScriptTests(unittest.TestCase):
    def run_js(self, body, data=None, preamble=""):
        program = (preamble + "\n" + EDITOR_JS + "\nconst assert = require('node:assert/strict');\n"
                   + "const E = globalThis.CorrectionEditor;\n"
                   + "const input = " + json.dumps(data or view(), ensure_ascii=False) + ";\n"
                   + "const copy = value => JSON.parse(JSON.stringify(value));\n" + body)
        result = subprocess.run([shutil.which("node"), "-e", program], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_dom_initialization_filtering_capabilities_and_add_button(self):
        # A small DOM double executes the actual event handlers without adding
        # a browser/DOM package dependency. HTML structure is checked separately.
        page = PageParser(render_editor(view()))
        ids = {attrs["id"]: tag for tag, attrs in page.elements if "id" in attrs}
        preamble = r"""
class Element {
  constructor(tag) { this.tagName=tag; this.children=[]; this.value=''; this.textContent=''; this.hidden=false; this.disabled=false; this.listeners={}; }
  append(...nodes) { this.children.push(...nodes); if (this.tagName==='select' && nodes.length && this.children.length===nodes.length) this.value=this.children[0].value; }
  replaceChildren(...nodes) { this.children=[]; this.value=''; this.append(...nodes); }
  addEventListener(name,handler) { this.listeners[name]=handler; }
  trigger(name,event={}) { return this.listeners[name]({...event,target:this}); }
}
const elements = new Map(Object.entries(IDS).map(([id,tag])=>[id,new Element(tag)]));
elements.get('correction-view').textContent=JSON.stringify(VIEW);
globalThis.document={getElementById:id=>elements.get(id),createElement:tag=>new Element(tag)};
globalThis.addEventListener=()=>{};
globalThis.confirm=()=>true;
""".replace("IDS", json.dumps(ids)).replace("VIEW", json.dumps(view(), ensure_ascii=False))
        self.run_js(r"""
assert.equal(elements.get('sample-filter').children.length,3);
assert.equal(elements.get('target-select').children.length,2);
assert.equal(elements.get('report-id').textContent,'report-1');
assert.equal(elements.get('edit-text').disabled,false);
assert.equal(elements.get('source-raw').textContent,input.targets[0].source_raw);
elements.get('edit-author').value='编辑人';
elements.get('edit-reason').value='核对文字';
const payload='<img src=x onerror=alert(1)>';
elements.get('edit-text').value=payload;
elements.get('edit-text').trigger('input');
elements.get('add-record').trigger('click');
assert.equal(elements.get('effective-text').textContent,payload);
assert.match(elements.get('message').textContent,/尚未正式入库/);
const history=JSON.parse(elements.get('history').textContent);
assert.equal(history.length,2);
assert.equal(history[1].changes.text,payload);
assert.deepEqual(history[1].supersedes,['first']);
elements.get('target-select').value='field-1';
elements.get('target-select').trigger('change');
assert.equal(elements.get('edit-text').disabled,true);
assert.equal(elements.get('edit-kind').disabled,true);
elements.get('edit-reason').value='条件待核';
elements.get('edit-note').value='不改变条件';
elements.get('add-record').trigger('click');
assert.deepEqual(JSON.parse(elements.get('history').textContent)[0].changes,{note:'不改变条件',review:'unreviewed'});
elements.get('sample-filter').value='剧情样本';
elements.get('sample-filter').trigger('change');
assert.equal(elements.get('target-select').children.length,1);
assert.equal(elements.get('target-select').children[0].value,'line-1');
elements.get('search').value='不存在的关键字';
elements.get('search').trigger('change');
assert.equal(elements.get('editor-panel').hidden,true);
assert.equal(elements.get('empty').hidden,false);
assert.match(elements.get('draft-count').textContent,/草稿 2 条/);
""", preamble=preamble)

    def test_replace_retract_and_roundtrip_do_not_reactivate_history(self):
        self.run_js(r"""
const model = E.createModel(input), entry = input.targets[0];
assert.equal(E.stateFor(entry, E.allRecords(model)).status, 'applied');
const second = E.addRecord(model, entry, 'replace', {note:'仅注记',review:'needs_review'}, '复核人', '改用注记');
assert.deepEqual(second.supersedes, ['first']);
let state = E.stateFor(entry, E.allRecords(model));
assert.deepEqual(state.changes, {note:'仅注记', review:'needs_review'});
assert.equal(Object.hasOwn(state.changes, 'text'), false); // complete override, no inherited text
const retract = E.addRecord(model, entry, 'retract', {}, '复核人', '恢复自动');
assert.deepEqual(retract.supersedes, [second.record_id]);
assert.equal(E.stateFor(entry, E.allRecords(model)).status, 'withdrawn');
const fresh = E.createModel({...input,records:[]});
const pack = E.exportPackage(model);
assert.equal(pack.records.length, 3);
assert.deepEqual(E.importPackage(fresh, JSON.parse(JSON.stringify(pack))), {added:3,pending:0});
assert.equal(E.stateFor(entry, E.allRecords(fresh)).status, 'withdrawn');
assert.deepEqual(E.importPackage(fresh, pack), {added:0,pending:0});
const rebuilt = E.createModel({...input, records:pack.records});
const next = E.addRecord(rebuilt, entry, 'replace', {}, '复核人', '显式恢复自动基准');
assert.deepEqual(next.supersedes, [retract.record_id]);
assert.match(next.record_id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
""")

    def test_conflicts_require_review_and_supersede_all_heads(self):
        self.run_js(r"""
const model = E.createModel(input), entry = input.targets[0];
const branch = {...copy(input.records[0]),record_id:'branch',changes:{text:'另一个分支'}};
E.importPackage(model,{schema_version:1,records:[branch]});
const state = E.stateFor(entry, E.allRecords(model));
assert.equal(state.status,'conflict');
assert.deepEqual(state.changes,{});
assert.throws(()=>E.addRecord(model,entry,'replace',{note:'决定'},'人','理由'),/确认/);
assert.equal(model.drafts.length,1);
const resolved = E.addRecord(model,entry,'replace',{note:'综合复核'},'人','已核对两分支',true);
assert.deepEqual(new Set(resolved.supersedes),new Set(['first','branch']));
assert.equal(E.stateFor(entry,E.allRecords(model)).status,'applied');
""")

    def test_mismatch_is_retained_without_application_and_explicitly_rebound(self):
        self.run_js(r"""
const altered = copy(input);
altered.targets[0].target.basis.processor_version = 'test-v2';
const model = E.createModel(altered), entry = altered.targets[0];
assert.equal(E.stateFor(entry,E.allRecords(model)).status,'needs_review');
assert.deepEqual(E.stateFor(entry,E.allRecords(model)).changes,{});
assert.throws(()=>E.addRecord(model,entry,'replace',{text:'新文字'},'人','新版本'),/确认/);
const fresh = E.createModel({...altered,records:[]});
assert.equal(E.importPackage(fresh,E.exportPackage(model)).pending,1);
assert.equal(E.stateFor(entry,E.allRecords(fresh)).status,'needs_review');
const rebound = E.addRecord(fresh,entry,'replace',{note:'复核后重新注记'},'人','核对v2原文',true);
assert.deepEqual(rebound.supersedes,['first']);
assert.deepEqual(E.stateFor(entry,E.allRecords(fresh)).changes,{note:'复核后重新注记'});
const orphan = {...copy(input.records[0]),record_id:'orphan',target:{...copy(input.records[0].target),target_id:'removed'}};
E.importPackage(fresh,{schema_version:1,records:[orphan]});
assert.ok(E.exportPackage(fresh).records.some(record=>record.record_id==='orphan'));
assert.equal(E.stateFor(entry,E.allRecords(fresh)).status,'applied');
""")

    def test_resolved_dynamic_issues_disappear_while_source_warnings_survive(self):
        self.run_js(r"""
const conflictIssue='当前有多个独立校正分支，需显式解决冲突。';
const mismatchIssue='校正绑定的源或处理基准与当前目标不一致；未套用旧修改。';
const dynamic=['multiple_heads','target_mismatch',conflictIssue,mismatchIssue];
for (const mode of ['conflict','needs_review']) {
  for (const explicitWarnings of [false,true]) {
    const data=copy(input), entry=data.targets[0];
    entry.state.issues=[...dynamic,'unknown_directive','unknown_directive'];
    if (explicitWarnings) entry.warnings=['原始未知参数','原始未知参数'];
    if (mode==='conflict') data.records.push({...copy(data.records[0]),record_id:'branch'});
    else entry.target.basis.processor_version='v2';
    const sourceWarning=explicitWarnings ? '原始未知参数' : 'unknown_directive';
    const model=E.createModel(data);
    let state=E.stateFor(entry,E.allRecords(model));
    assert.equal(state.status,mode);
    assert.deepEqual(state.issues,[sourceWarning,mode==='conflict' ? conflictIssue : mismatchIssue]);
    // A reloaded workbench contains JS-generated issues; re-evaluation must
    // neither duplicate those messages nor retain the other stale status.
    entry.state=copy(state);
    assert.deepEqual(E.stateFor(entry,E.allRecords(model)).issues,state.issues);
    E.addRecord(model,entry,'replace',{note:'已复核'},'复核人','核对原文与历史',true);
    state=E.stateFor(entry,E.allRecords(model));
    assert.equal(state.status,'applied');
    assert.deepEqual(state.issues,[sourceWarning]);
    E.addRecord(model,entry,'retract',{},'复核人','恢复自动');
    assert.deepEqual(E.stateFor(entry,E.allRecords(model)).issues,[sourceWarning]);
  }
}
""")

    def test_batch_validation_is_atomic_and_rejects_bad_graphs(self):
        self.run_js(r"""
const model = E.createModel(input), before = E.canonical(E.exportPackage(model));
const valid = {...copy(input.records[0]),record_id:'valid',supersedes:['first']};
const missing = {...copy(valid),record_id:'missing',supersedes:['not-found']};
const duplicate = {...copy(input.records[0]),changes:{note:'conflicting content'}};
const cycleA = {...copy(valid),record_id:'a',supersedes:['b']};
const cycleB = {...copy(valid),record_id:'b',supersedes:['a']};
const cross = {...copy(valid),record_id:'cross',target:copy(input.targets[1].target),changes:{note:'跨目标'}};
const crossScope = {...copy(valid),record_id:'cross-scope',target:{...copy(valid.target),scope_id:'other-scope'}};
const invalidReview = {...copy(valid),record_id:'invalid-review',changes:{review:'approved'}};
const invalidAction = {...copy(valid),record_id:'invalid-action',action:'delete'};
for (const records of [[valid,missing],[duplicate],[cycleA,cycleB],[cross],[crossScope],[invalidReview],[invalidAction]]) {
  assert.throws(()=>E.importPackage(model,{schema_version:1,records}));
  assert.equal(E.canonical(E.exportPackage(model)),before);
}
for (const pack of [{schema_version:2,records:[]},{schema_version:true,records:[]},{schema_version:1,records:{}},
  {schema_version:1,records:[],unknown:true}]) assert.throws(()=>E.importPackage(model,pack));
""")

    def test_capabilities_metadata_and_same_scope_targets_are_independent(self):
        self.run_js(r"""
const model = E.createModel(input), metadata = input.targets[1];
assert.equal(E.stateFor(metadata,E.allRecords(model)).status,'automatic');
const note = E.addRecord(model,metadata,'replace',{note:'条件原样保留',review:'needs_review'},'人','条件待核');
assert.deepEqual(note.supersedes,[]);
for (const changes of [{text:'错误改写条件'},{kind:'text'},{note:1},{review:'approved'}]) {
  assert.throws(()=>E.addRecord(model,metadata,'replace',changes,'人','理由'));
}
assert.equal(model.drafts.length,1);
assert.equal(E.stateFor(input.targets[0],E.allRecords(model)).heads[0],'first');
assert.throws(()=>E.addRecord(model,metadata,'replace',{},'   ','理由'));
assert.throws(()=>E.addRecord(model,metadata,'replace',{},'人',''));
""")

    def test_invalid_json_datetime_and_unknown_keys(self):
        self.run_js(r"""
for (const stamp of ['2026-12-02T10:00:00','2026-02-30T10:00:00Z','0000-01-01T00:00:00Z','2026-01-01T24:00:00Z']) {
  assert.throws(()=>E.validateRecord({...copy(input.records[0]),created_at:stamp}));
}
for (const stamp of ['2024-02-29T10:00:00Z','2026-12-02T17:00:00.123456+08:00']) {
  E.validateRecord({...copy(input.records[0]),created_at:stamp});
}
for (const mutate of [r=>r.extra=true,r=>r.author=' ',r=>r.reason='',r=>r.changes.note='\ud800',
  r=>r.target.basis.extra=Infinity,r=>r.target.basis.code_sha256='bad',r=>r.target.source={}]) {
  const record = copy(input.records[0]); mutate(record); assert.throws(()=>E.validateRecord(record));
}
""")

    def test_uuid_fallback_without_browser_crypto(self):
        self.run_js(r"""
Object.defineProperty(globalThis,'crypto',{value:undefined,configurable:true});
const ids = new Set(Array.from({length:50},()=>E.uuid()));
assert.equal(ids.size,50);
for (const id of ids) assert.match(id,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
""")

    def test_json_numeric_tokens_are_checked_before_parse_rounding(self):
        self.run_js(r"""
for (const token of ['9007199254740992','9007199254740993','-9007199254740992','1.0','1e0','1E+0','-0','-0.0','1e999']) {
  assert.throws(()=>E.parsePackage('{"extra":'+token+'}'), /安全整数/);
}
for (const token of ['9007199254740991','-9007199254740991','0','123']) {
  assert.equal(E.parsePackage('{"extra":'+token+'}').extra,Number(token));
}
assert.deepEqual(E.parsePackage('{"quoted":"1.0 -0 9007199254740993","escaped":"\\\"1e100"}'),
  {quoted:'1.0 -0 9007199254740993',escaped:'"1e100'});
const model = E.createModel(input);
const pack = E.exportPackage(model), original = E.canonical(pack);
const malformed = JSON.stringify(pack).replace('"source-version-1"', '9007199254740993');
assert.throws(()=>E.importPackage(model,E.parsePackage(malformed)));
assert.equal(E.canonical(E.exportPackage(model)),original);
assert.deepEqual(E.parsePackage(JSON.stringify(pack)),pack);
""")

    def test_exported_browser_records_import_into_sqlite_ledger(self):
        # Exercise the public package boundary, rather than a second Python schema.
        from lot import corrections

        output = self.run_js(r"""
const model = E.createModel(input);
E.addRecord(model,input.targets[0],'replace',{text:'浏览器生成修订'},'复核人','回查原文');
E.addRecord(model,input.targets[1],'replace',{note:'保留条件',review:'needs_review'},'复核人','不推断执行');
console.log(JSON.stringify(E.exportPackage(model)));
""")
        pack = json.loads(output)
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "corrections.sqlite3"
            corrections.import_bundle(db, pack)
            resolved = corrections.resolve(db, [entry["target"] for entry in view()["targets"]])
            self.assertEqual(resolved["by_target"]["line-1"]["changes"], {"text": "浏览器生成修订"})
            self.assertEqual(resolved["by_target"]["field-1"]["changes"], {"note": "保留条件", "review": "needs_review"})


if __name__ == "__main__":
    unittest.main()
