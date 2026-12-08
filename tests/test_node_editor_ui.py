"""The shipped node-editor script, including actual DOM event handlers."""

from html.parser import HTMLParser
import json
import shutil
import subprocess
import unittest

from lot.node_editor_ui import EDITOR_JS, SCENE_SCRIPT, render_page


def node(node_id="node/private-1", **changes):
    value = {"id": node_id, "group_id": "chapter/private", "text": "阿米娅：第一行\n第二行",
             "automatic_text": "自动第一行\n自动第二行", "source_text": '[name="阿米娅"]原始内容\n',
             "label": "对白", "status": "automatic", "revision": "private-revision-1",
             "secondary": False, "editable": True, "notices": [], "history": []}
    value.update(changes)
    return value


def view():
    return {"title": "阅读样本", "csrf_token": "private-csrf-token", "author": "本地编辑者", "groups": [
        {"id": "chapter/private", "title": "序章 · 苏醒", "nodes": [node(), node("node/two", text="旁白：远处传来声音。"),
          node("node/control", text="场景切换", secondary=True, editable=False)]},
        {"id": "archive/private", "title": "阿米娅 · 档案资料", "nodes": [
            node("node/archive", group_id="archive/private", text="档案正文。")]}]}


class PageParser(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.elements = []
        self.scripts = []
        self.in_script = False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))
        if tag == "script":
            self.in_script = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts[-1] += data


class NodeEditorPageTests(unittest.TestCase):
    def test_complete_deterministic_page_without_dependencies_or_data_io(self):
        page = render_page()
        self.assertEqual(page, render_page())
        parsed = PageParser(page)
        self.assertEqual(parsed.scripts, [SCENE_SCRIPT, EDITOR_JS])
        self.assertIn('<html lang="zh-CN">', page)
        self.assertIn('name="viewport"', page)
        self.assertIn("@media(max-width:760px)", page)
        self.assertIn("white-space:pre-wrap", page)
        for tag, attrs in parsed.elements:
            self.assertFalse(tag == "script" and "src" in attrs)
            self.assertFalse(tag == "link" and "href" in attrs)
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function", "localStorage"):
            self.assertNotIn(unsafe, EDITOR_JS + SCENE_SCRIPT)
        self.assertIn("textContent", EDITOR_JS)
        self.assertIn("encodeURIComponent(edit.id)", EDITOR_JS)
        self.assertIn("'X-CSRF-Token'", EDITOR_JS)
        self.assertIn('<meta name="color-scheme" content="dark">', page)
        self.assertIn("background:#0a0d12", page)
        self.assertIn("border-radius:0", page)
        self.assertIn("--applied:#edc486", page)
        self.assertIn(".dialogue-row.secondary:not(.is-applied) .paragraph-text", page)
        self.assertIn("-webkit-line-clamp:3", page)
        self.assertIn(".dialogue-row:not([open]) .paragraph-text", page)

    def test_default_markup_has_loading_and_no_protocol_form(self):
        parsed = PageParser(render_page())
        ids = {attrs.get("id"): attrs for _, attrs in parsed.elements if "id" in attrs}
        self.assertIn("hidden", ids["workspace"])
        self.assertNotIn("checked", ids["show-secondary"])
        self.assertEqual(ids["author"]["value"], "本地编辑者")
        self.assertFalse(any(tag == "details" and "open" in attrs for tag, attrs in parsed.elements))
        self.assertFalse(any(tag == "input" and attrs.get("type") == "file" for tag, attrs in parsed.elements))
        markup = render_page().split("<script>", 1)[0]
        for old_workflow in ("导入", "导出", "JSON", "SHA256", "SQLite", "supersedes", "哈希", "版本号"):
            self.assertNotIn(old_workflow, markup)


_DOM = r"""
class Element {
  constructor(tag) {
    this.tagName=tag.toUpperCase(); this.children=[]; this._text=''; this.value='';
    this.hidden=false; this.disabled=false; this.checked=false; this.open=false;
    this.listeners={}; this.attributes={}; this.id=''; this.focused=false;
  }
  set textContent(value) { this._text=String(value); this.children=[]; }
  get textContent() { return this._text+this.children.map(child=>child.textContent).join(''); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this._text=''; this.children=[]; this.append(...nodes); }
  setAttribute(name,value) { this.attributes[name]=String(value); }
  addEventListener(name,handler) { this.listeners[name]=handler; }
  focus() { this.focused=true; }
  trigger(name,event={}) { if(this.disabled) return; return this.listeners[name]?.({target:this,preventDefault(){},...event}); }
}
const staticElements=new Map(HTML_ELEMENTS.map(([tag,attrs])=> {
  const element=new Element(tag); element.id=attrs.id; element.hidden=Object.hasOwn(attrs,'hidden');
  element.value=attrs.value||''; element.checked=Object.hasOwn(attrs,'checked');
  return [attrs.id,element];
}));
function walk(root) { return [root,...root.children.flatMap(walk)]; }
function allElements() { return [...staticElements.values()].flatMap(walk); }
globalThis.document={getElementById:id=>allElements().find(element=>element.id===id),createElement:tag=>new Element(tag)};
const $=id=>document.getElementById(id);
const listeners=new Map(), confirmations=[], confirmAnswers=[];
globalThis.addEventListener=(name,fn)=>listeners.set(name,fn);
globalThis.removeEventListener=(name,fn)=>{ if(listeners.get(name)===fn) listeners.delete(name); };
globalThis.confirm=message=>{confirmations.push(message);return confirmAnswers.length?confirmAnswers.shift():true;};
const requests=[], replies=INITIAL_REPLIES;
function response(status,data) { return {ok:status>=200&&status<300,status,json:async()=>data}; }
globalThis.fetch=async(url,options={})=>{
  requests.push({url,options});
  const next=replies.shift();
  if(next instanceof Error) throw next;
  if(typeof next==='function') return next();
  if(!next) throw new Error('Unexpected fetch');
  return response(next.status,next.data);
};
function visibleElements(element) {
  if(element.hidden) return [];
  const children=element.tagName==='DETAILS'&&!element.open?element.children.filter(el=>el.tagName==='SUMMARY'):element.children;
  return [element,...children.flatMap(visibleElements)];
}
function row(index=0) { return $('paragraphs').children[index]; }
function toggleRow(index=0) { return row(index).children[0].trigger('click'); }
function openRow(index=0) { if(!row(index).open) toggleRow(index); }
function editRow(index=0) {
  openRow(index);
  const button=visibleElements(row(index)).find(el=>el.tagName==='BUTTON'&&el.textContent==='修改');
  assert.ok(button,'Missing edit action'); return button.trigger('click');
}
function buttons(label) { return visibleElements($('paragraphs')).filter(el=>el.tagName==='BUTTON'&&el.textContent===label); }
function click(label,index=0) { const b=buttons(label)[index]; assert.ok(b,'Missing button: '+label); return b.trigger('click'); }
function inputText(value) { $('paragraph-text').value=value; $('paragraph-text').trigger('input'); }
function visibleText(element) {
  if(element.hidden) return '';
  const children=element.tagName==='DETAILS'&&!element.open?element.children.filter(el=>el.tagName==='SUMMARY'):element.children;
  return element._text+children.map(visibleText).join('\n');
}
"""


@unittest.skipUnless(shutil.which("node"), "Node is unavailable; actual JS checks require Node")
class NodeEditorJavaScriptTests(unittest.TestCase):
    def run_js(self, body, *, data=None, dom=False, initial=None, before_ready=""):
        data = view() if data is None else data
        preamble = ""
        if dom:
            ids = [(tag, attrs) for tag, attrs in PageParser(render_page()).elements if "id" in attrs]
            preamble = _DOM.replace("HTML_ELEMENTS", json.dumps(ids)).replace(
                "INITIAL_REPLIES", initial or json.dumps([{"status": 200, "data": data}], ensure_ascii=False))
        program = ("const assert=require('node:assert/strict');\n" + preamble + "\n" + EDITOR_JS +
                   "\nconst E=globalThis.NodeEditor;\nconst data=" + json.dumps(data, ensure_ascii=False) +
                   ";\n(async()=>{\n" + before_ready + "\nawait E.ready;\n" + body +
                   "\n})().catch(error=>{console.error(error);process.exitCode=1;});")
        result = subprocess.run([shutil.which("node"), "-e", program], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_pure_model_filtering_and_independent_node_updates(self):
        self.run_js(r"""
const model=E.createModel(data);
assert.equal(E.visibleNodes(model.groups[0],'',false).length,2);
assert.equal(E.visibleNodes(model.groups[0],'',true).length,3);
assert.equal(E.visibleNodes(model.groups[0],'声音',false)[0].id,'node/two');
assert.equal(E.beginEdit(model,'node/control'),false);
assert.equal(E.beginEdit(model,'node/private-1'),true);
assert.equal(E.isDirty(model),false);
model.edit.text='新的文字\n保留换行'; model.edit.note='核对署名'; model.author=' 编辑人 ';
assert.equal(E.isDirty(model),true);
const latest={...data.groups[0].nodes[0],text:model.edit.text,revision:'next'};
let request;
assert.equal(await E.save(model,async(url,options)=>{request={url,options}; return {ok:true,json:async()=>({node:latest,message:'已保存'})};}),true);
assert.equal(request.url,'/api/nodes/node%2Fprivate-1');
assert.deepEqual(JSON.parse(request.options.body),{action:'save',revision:'private-revision-1',text:'新的文字\n保留换行',note:'核对署名',author:'编辑人',reviewed:false});
assert.equal(request.options.headers['X-CSRF-Token'],'private-csrf-token');
assert.equal(request.options.headers['Content-Type'],'application/json');
assert.equal(model.edit,null);
assert.equal(E.nodeFor(model,'node/two').revision,'private-revision-1');
assert.equal(data.groups[0].nodes[0].text,'阿米娅：第一行\n第二行');
assert.equal(E.isDirty(model),false);
""")

    def test_initial_loading_reading_default_and_folded_context(self):
        self.run_js(r"""
assert.equal($('workspace').hidden,false);
assert.equal($('load-state').hidden,true);
assert.equal($('page-title').textContent,'阅读样本');
assert.equal($('chapter-title').textContent,'序章 · 苏醒');
assert.equal($('chapter-nav').children.length,2);
assert.equal($('paragraphs').children.length,2);
const visible=visibleText($('paragraphs'));
assert.match(visible,/阿米娅：第一行\n第二行/);
for(const hidden of ['private','revision','csrf','自动第一行','name=','JSON','导入','导出','场景切换']) assert.equal(visible.includes(hidden),false,hidden);
for(const hidden of ['原文','修改记录','查看源脚本','修改','保存','恢复原文']) assert.equal(visible.includes(hidden),false,hidden);
assert.equal(buttons('修改').length,0);
assert.ok($('paragraphs').children.every(el=>el.tagName==='DETAILS'&&el.children[0].tagName==='SUMMARY'));
const details=walk($('paragraphs')).filter(el=>el.tagName==='DETAILS');
assert.ok(details.length>=4);
assert.ok(details.every(el=>!el.open));
$('show-secondary').checked=true; $('show-secondary').trigger('change');
assert.equal($('paragraphs').children.length,3);
assert.match(visibleText($('paragraphs')),/场景切换/);
assert.equal(buttons('修改').length,0);
openRow(2);
assert.equal(buttons('修改').length,0);
$('search').value='声音'; $('search').trigger('input');
assert.equal($('paragraphs').children.length,1);
$('search').value='不存在'; $('search').trigger('input');
assert.equal($('empty-state').hidden,false);
""", dom=True, before_ready="assert.equal($('workspace').hidden,true); assert.equal($('load-state').hidden,false);")

    def test_user_content_is_inserted_as_text_in_cards_sources_and_history(self):
        data = view()
        payload = '<img src=x onerror=alert(1)></script><script>throw 1</script>'
        data["title"] = payload
        data["groups"][0]["nodes"][0].update(text=payload, automatic_text=payload, source_text=payload + "script",
            notices=[payload], history=[{"author": payload, "created_at": "今日", "action": "replace", "text": payload, "note": payload}])
        self.run_js(r"""
assert.equal($('page-title').textContent,data.title);
assert.ok($('paragraphs').textContent.includes(data.title));
assert.ok(allElements().every(el=>!['IMG','SCRIPT'].includes(el.tagName)));
editRow();
assert.equal($('paragraph-text').value,data.title);
""", data=data, dom=True)

    def test_expanding_is_read_only_and_short_and_long_dialogue_keep_complete_text(self):
        data = view()
        long_text = "阿米娅：完整档案段落。\n" * 80
        data["groups"][0]["nodes"][1]["text"] = long_text
        self.run_js(r"""
const first=row();
assert.equal(first.children[0].tagName,'SUMMARY');
assert.equal(first.children[0].attributes['aria-expanded'],'false');
assert.equal(first.children[0].children[0].textContent,data.groups[0].nodes[0].text);
assert.equal(row(1).children[0].children[0].textContent,data.groups[0].nodes[1].text);
let prevented=false;
first.children[0].trigger('click',{preventDefault(){prevented=true;}});
assert.equal(prevented,true);
assert.equal(row().open,true);
assert.equal(row().children[0].attributes['aria-expanded'],'true');
assert.equal($('paragraph-text'),undefined);
assert.equal(listeners.has('beforeunload'),false);
assert.match(visibleText(row()),/原文/);
assert.match(visibleText(row()),/修改记录/);
assert.equal(buttons('修改').length,1);
openRow(1);
assert.equal(row(1).open,true);
assert.equal(row(1).children[0].children[0].textContent,data.groups[0].nodes[1].text);
assert.equal($('paragraph-text'),undefined);
editRow(1);
assert.equal($('paragraph-text').value,data.groups[0].nodes[1].text);
assert.equal(row().open,true);
assert.equal(row(1).open,true);
""", data=data, dom=True)

    def test_only_current_applied_status_gets_highlight_and_review_is_distinct(self):
        data = view()
        history = [{"author": "甲", "created_at": "今天", "action": "replace", "text": "旧修改", "note": ""}]
        statuses = ["automatic", "applied", "withdrawn", "conflict", "needs_review"]
        data["groups"][0]["nodes"] = [node("status/" + status, status=status, history=history) for status in statuses]
        data["groups"][0]["nodes"].append(node("secondary/applied", status="applied", secondary=True))
        self.run_js(r"""
const rows=$('paragraphs').children;
assert.deepEqual(rows.map(el=>el.attributes['data-status']),['automatic','applied','withdrawn','conflict','needs_review']);
assert.deepEqual(rows.map(el=>el.className.includes('is-applied')),[false,true,false,false,false]);
assert.deepEqual(rows.map(el=>el.className.includes('is-review')),[false,false,false,true,true]);
assert.equal(visibleText(rows[0]).includes('已校正'),false);
assert.match(visibleText(rows[1]),/已校正/);
assert.equal(visibleText(rows[2]).includes('已恢复原文'),false);
assert.match(visibleText(rows[3]),/待核对/);
assert.match(visibleText(rows[4]),/待核对/);
assert.equal(buttons('恢复原文').length,0);
openRow(2);
assert.equal(buttons('恢复原文').length,0);
$('show-secondary').checked=true; $('show-secondary').trigger('change');
assert.equal(row(5).className.includes('secondary'),true);
assert.equal(row(5).className.includes('is-applied'),true);
assert.match(visibleText(row(5)),/已校正/);
""", data=data, dom=True)

    def test_expanded_rows_and_disclosures_survive_fold_filter_errors_and_save(self):
        self.run_js(r"""
openRow(); openRow(1);
const history=walk(row()).find(el=>el.tagName==='DETAILS'&&el.children[0]?.textContent==='修改记录');
history.open=true; history.trigger('toggle');
editRow(); inputText('折叠后仍保留的输入');
toggleRow();
assert.equal(row().open,false);
assert.equal(listeners.has('beforeunload'),true);
toggleRow();
assert.equal(row().open,true);
assert.equal($('paragraph-text').value,'折叠后仍保留的输入');
$('search').value='不匹配'; $('search').trigger('input');
assert.equal(row().open,true);
assert.equal($('paragraph-text').value,'折叠后仍保留的输入');
const currentHistory=walk(row()).find(el=>el.tagName==='DETAILS'&&el.children[0]?.textContent==='修改记录');
assert.equal(currentHistory.open,true);
$('search').value=''; $('search').trigger('input');
assert.equal(row(1).open,true);
replies.push({status:500,data:{message:'请重试'}}); await click('保存');
assert.equal(row().open,true);
assert.equal($('paragraph-text').value,'折叠后仍保留的输入');
const latest={...data.groups[0].nodes[0],text:'折叠后仍保留的输入',revision:'saved',status:'applied'};
replies.push({status:200,data:{node:latest}}); await click('保存');
assert.equal(row().open,true);
assert.equal(row(1).open,true);
assert.equal(row().className.includes('is-applied'),true);
assert.equal($('paragraph-text'),undefined);
assert.equal(walk(row()).find(el=>el.tagName==='DETAILS'&&el.children[0]?.textContent==='修改记录').open,true);
assert.equal(listeners.has('beforeunload'),false);
""", dom=True)

    def test_save_waits_for_success_and_only_then_clears_unsaved_input(self):
        self.run_js(r"""
editRow();
assert.equal($('paragraph-text').focused,true);
assert.equal(listeners.has('beforeunload'),false);
inputText('人工修改\n第二行');
assert.equal(listeners.has('beforeunload'),true);
let prevented=false; const event={preventDefault(){prevented=true;}};
listeners.get('beforeunload')(event); assert.equal(prevented,true); assert.equal(event.returnValue,'');
let finish;
const latest={...data.groups[0].nodes[0],text:'人工修改\n第二行',status:'applied',revision:'saved'};
replies.push(()=>new Promise(resolve=>{finish=()=>resolve(response(200,{node:latest,message:'已保存'}));}));
const task=click('保存');
assert.equal(row().open,true);
assert.equal($('paragraph-text').disabled,true);
assert.equal(buttons('正在保存…').length,1);
assert.equal(visibleText($('paragraphs')).includes('已保存'),false);
assert.equal(listeners.has('beforeunload'),true);
finish(); await task;
assert.equal(row().open,true);
assert.equal($('paragraph-text'),undefined);
assert.match(visibleText($('paragraphs')),/已保存/);
assert.equal(listeners.has('beforeunload'),false);
const sent=JSON.parse(requests[1].options.body);
assert.equal(sent.text,'人工修改\n第二行');
assert.equal(sent.author,'本地编辑者');
assert.equal(Object.hasOwn(sent,'note'),false);
assert.equal(requests.length,2);
""", dom=True)

    def test_failures_preserve_text_note_revision_and_unload_guard(self):
        for failure in ("new Error('network')", "{status:500,data:{message:'保存暂时失败'}}",
                        "{status:400,data:{message:'请检查文字'}}", "{status:200,data:{message:'已保存'}}",
                        "()=>({ok:true,status:200,json:async()=>{throw new Error('invalid JSON')}})"):
            with self.subTest(failure=failure):
                self.run_js(r"""
editRow(); inputText('不能丢失的输入');
$('paragraph-note').value='不能丢失的说明'; $('paragraph-note').trigger('input');
replies.push(FAILURE); await click('保存');
assert.equal(row().open,true);
assert.equal($('paragraph-text').value,'不能丢失的输入');
assert.equal($('paragraph-note').value,'不能丢失的说明');
assert.equal($('paragraph-text').disabled,false);
assert.equal(listeners.has('beforeunload'),true);
assert.equal(visibleText($('paragraphs')).includes('已保存'),false);
assert.ok(walk($('paragraphs')).some(el=>el.attributes.role==='alert'));
assert.equal(JSON.parse(requests[1].options.body).revision,'private-revision-1');
""".replace("FAILURE", failure), dom=True)

    def test_conflict_preserves_buffer_and_requires_explicit_review_for_new_revision(self):
        self.run_js(r"""
editRow(); inputText('我的修改');
const latest={...data.groups[0].nodes[0],text:'别人刚保存的内容',revision:'latest-revision',status:'applied'};
replies.push({status:409,data:{message:'这段内容已更新，请核对。',node:latest}});
await click('保存');
assert.equal(row().open,true);
assert.equal($('paragraph-text').value,'我的修改');
assert.match(visibleText($('paragraphs')),/别人刚保存的内容/);
assert.equal(buttons('保存')[0].disabled,true);
assert.equal(buttons('采用最新内容').length,1);
assert.equal(buttons('保留我的修改并重新保存').length,1);
assert.equal(requests.length,2);
confirmAnswers.push(false); await click('保留我的修改并重新保存');
assert.equal(requests.length,2);
assert.equal($('paragraph-text').value,'我的修改');
inputText('对照后继续修改');
replies.push({status:200,data:{node:{...latest,text:'对照后继续修改',revision:'final'},message:'已保存'}});
await click('保留我的修改并重新保存');
const body=JSON.parse(requests[2].options.body);
assert.equal(body.revision,'latest-revision'); assert.equal(body.reviewed,true);
assert.equal(body.text,'对照后继续修改');
assert.equal(listeners.has('beforeunload'),false);
assert.match(visibleText($('paragraphs')),/已保存/);
""", dom=True)

    def test_adopting_latest_is_explicit_and_clears_only_current_buffer(self):
        self.run_js(r"""
editRow(); inputText('我的修改');
const latest={...data.groups[0].nodes[0],text:'最新内容',revision:'fresh'};
replies.push({status:409,data:{message:'请核对',node:latest}}); await click('保存');
confirmAnswers.push(false); click('采用最新内容');
assert.equal($('paragraph-text').value,'我的修改');
click('采用最新内容');
assert.equal($('paragraph-text').value,'最新内容');
assert.equal(listeners.has('beforeunload'),false);
assert.equal(buttons('保留我的修改并重新保存').length,0);
assert.equal(requests.length,2);
""", dom=True)

    def test_conflict_without_node_fetches_comparison_without_losing_input(self):
        self.run_js(r"""
editRow(); inputText('我的修改');
replies.push({status:409,data:{message:'请核对最新内容'}});
const fresh=JSON.parse(JSON.stringify(data)); fresh.csrf_token='new-token';
fresh.groups[0].nodes[0].text='服务器最新内容'; fresh.groups[0].nodes[0].revision='fresh';
replies.push({status:200,data:fresh}); await click('保存');
assert.equal($('paragraph-text').value,'我的修改');
assert.match(visibleText($('paragraphs')),/服务器最新内容/);
assert.equal(requests[2].url,'/api/nodes');
replies.push({status:200,data:{node:{...fresh.groups[0].nodes[0],text:'我的修改',revision:'saved'}}});
await click('保留我的修改并重新保存');
assert.equal(requests[3].options.headers['X-CSRF-Token'],'new-token');
assert.equal(JSON.parse(requests[3].options.body).revision,'fresh');
""", dom=True)

    def test_failed_conflict_refresh_can_retry_and_does_not_enable_overwrite(self):
        self.run_js(r"""
editRow(); inputText('我的修改');
replies.push({status:409,data:{message:'请核对最新内容'}},new Error('network'));
await click('保存');
assert.equal($('paragraph-text').value,'我的修改');
assert.equal(buttons('保留我的修改并重新保存').length,0);
assert.equal(buttons('保存')[0].disabled,true);
const fresh=JSON.parse(JSON.stringify(data));fresh.groups[0].nodes[0].text='最新';
replies.push({status:200,data:fresh});await click('重新获取最新内容');
assert.equal($('paragraph-text').value,'我的修改');
assert.equal(buttons('保留我的修改并重新保存').length,1);
""", dom=True)

    def test_initial_conflict_or_changed_basis_requires_plain_language_confirmation(self):
        for status in ("conflict", "needs_review"):
            with self.subTest(status=status):
                data = view()
                data["groups"][0]["nodes"][0].update(status=status, notices=["请对照原文核对修改。"])
                self.run_js(r"""
editRow();inputText('核对后的输入');
confirmAnswers.push(false);await click('保存');
assert.equal(requests.length,1);assert.equal($('paragraph-text').value,'核对后的输入');
assert.match(confirmations[0],/原文和修改记录/);
const latest={...data.groups[0].nodes[0],status:'applied',revision:'checked',text:'核对后的输入'};
replies.push({status:200,data:{node:latest}});await click('保存');
assert.equal(JSON.parse(requests[1].options.body).reviewed,true);
""", data=data, dom=True)

    def test_restore_requires_confirmation_and_waits_for_success(self):
        data = view()
        data["groups"][0]["nodes"][0].update(status="applied", text="已经修改的内容")
        self.run_js(r"""
openRow();
assert.equal(row().className.includes('is-applied'),true);
confirmAnswers.push(false); await click('恢复原文'); assert.equal(requests.length,1);
replies.push({status:500,data:{message:'暂时失败'}}); await click('恢复原文');
assert.equal($('paragraph-text').value,'已经修改的内容');
assert.equal(visibleText($('paragraphs')).includes('已恢复原文'),false);
const latest={...data.groups[0].nodes[0],text:data.groups[0].nodes[0].automatic_text,status:'withdrawn',revision:'restored'};
replies.push({status:200,data:{node:latest}}); await click('恢复原文');
const body=JSON.parse(requests[2].options.body);
assert.equal(body.action,'restore');assert.equal(Object.hasOwn(body,'text'),false);
assert.match(visibleText($('paragraphs')),/已恢复原文/);
assert.equal(row().open,true);
assert.equal(row().className.includes('is-applied'),false);
assert.equal(row().attributes['data-status'],'withdrawn');
assert.equal(row().children[0].children[0].textContent,data.groups[0].nodes[0].automatic_text);
assert.equal(buttons('恢复原文').length,0);
""", data=data, dom=True)

    def test_cancel_and_navigation_cannot_discard_unconfirmed_input(self):
        self.run_js(r"""
editRow();inputText('尚未保存');
confirmAnswers.push(false);click('取消');
assert.equal($('paragraph-text').value,'尚未保存');
$('search').value='不匹配';$('search').trigger('input');
assert.equal($('paragraph-text').value,'尚未保存');
assert.equal($('paragraphs').children.length,1);
confirmAnswers.push(false);$('chapter-select').value='archive/private';$('chapter-select').trigger('change');
assert.equal($('chapter-select').value,'chapter/private');
assert.equal($('paragraph-text').value,'尚未保存');
$('chapter-select').value='archive/private';$('chapter-select').trigger('change');
assert.equal($('chapter-title').textContent,'阿米娅 · 档案资料');
assert.equal(listeners.has('beforeunload'),false);
assert.equal($('paragraph-text'),undefined);
""", dom=True)

    def test_opening_another_row_keeps_draft_and_confirmed_cancel_keeps_rows_open(self):
        self.run_js(r"""
editRow(); inputText('继续保留我的输入');
openRow(1);
assert.equal(row().open,true);assert.equal(row(1).open,true);
assert.equal($('paragraph-text').value,'继续保留我的输入');
assert.equal(confirmations.length,0);
confirmAnswers.push(false); editRow(1);
assert.equal($('paragraph-text').value,'继续保留我的输入');
assert.equal(listeners.has('beforeunload'),true);
click('取消');
assert.equal($('paragraph-text'),undefined);
assert.equal(row().open,true);assert.equal(row(1).open,true);
assert.equal(row().children[0].children[0].textContent,data.groups[0].nodes[0].text);
assert.equal(listeners.has('beforeunload'),false);
editRow();
assert.equal($('paragraph-text').value,data.groups[0].nodes[0].text);
""", dom=True)

    def test_loading_failure_retry_and_empty_list(self):
        self.run_js(r"""
assert.equal($('workspace').hidden,true);
assert.equal($('retry-load').hidden,false);
assert.match($('load-state').textContent,/加载失败/);
replies.push({status:200,data:{title:'空样本',csrf_token:'token',author:'',groups:[]}});
await $('retry-load').trigger('click');
assert.equal($('workspace').hidden,false);assert.equal($('empty-state').hidden,false);
assert.match($('empty-state').textContent,/还没有/);
assert.equal($('author').value,'本地编辑者');
""", dom=True, initial="[new Error('offline')]")


if __name__ == "__main__":
    unittest.main()
