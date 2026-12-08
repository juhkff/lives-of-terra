"""Independent literal-text expectations for the three audited commands."""

import re


PREFIX = re.compile(r"^[ \t]*\[[ \t]*(multiline|popupdialog|sticker)\b", re.I | re.ASCII)
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
VALUE = r'''(?:"(?:[^"\\\r\n]|\\[nt])*"|'(?:[^'\\\r\n]|\\[nt])*'|[A-Za-z0-9_.$#:+/\-]+)'''
PAIR = rf"{IDENT}[ \t]*=[ \t]*{VALUE}"
HEADER = re.compile(
    r"^[ \t]*\[[ \t]*(?P<command>multiline|popupdialog|sticker)[ \t]*"
    rf"(?:\([ \t]*(?P<fields>{PAIR}(?:[ \t]*,[ \t]*{PAIR})*)?[ \t]*\)[ \t]*)?\]",
    re.I | re.ASCII,
)
FIELD = re.compile(rf"({IDENT})[ \t]*=[ \t]*({VALUE})")
NON_TEXT_HEADER = re.compile(
    rf"^[ \t]*\[[ \t]*{IDENT}[ \t]*"
    rf"(?:\([ \t]*(?:{PAIR}(?:[ \t]*,[ \t]*{PAIR})*)?[ \t]*\)[ \t]*)?\][ \t]*$"
)
POSITIVE = re.compile(r"(?:0*[1-9][0-9]*(?:\.[0-9]*)?|[0-9]*\.[0-9]*[1-9][0-9]*)")
POPUP_FIELDS = frozenset(
    "dialoghead dialogx dialogy protecttime animstyle black focusstyle tilex tiley "
    "searchbtninchildren target anchor focusheight focuswidth focusx focusy".split()
)
STICKER_FIELDS = frozenset(
    "id text x y alignment size delay width multi duration hidelog block afrom ato".split()
)
TUTORIAL_FIELDS = frozenset(
    "abortforsignal anchor animstyle battletarget black cardindex charid dialoghead dialogx "
    "dialogy endanchor endbattletarget endtilex endtiley endx endy focusheight focusstyle "
    "focuswidth focusx focusy importantclick posx posy protecttime rightstart searchbtninchildren "
    "startanchor startbattletarget startcardindex startrightstart starttilex starttiley startx starty target "
    "tilex tiley waitforsignal".split()
)
SETTING = re.compile(r"^[ \t]*\[[ \t]*(tutorial|popupdialog)[ \t]*\(", re.I | re.ASCII)
FRAGMENT = rf"[ \t]*(?P<fields>{PAIR}(?:[ \t]*,[ \t]*{PAIR})*)[ \t]*"
SETTING_OPEN = re.compile(FRAGMENT + r",[ \t]*\\[ \t]*$")
SETTING_END = re.compile(FRAGMENT + r"\)[ \t]*\](?P<body>.*)", re.DOTALL)


def expected_settings(contents):
    """Use independent regex field rows to check setting spans across the corpus."""
    result = {}
    for start, line in enumerate(contents):
        lead = SETTING.match(line)
        if not lead:
            continue
        command = lead[1].lower()
        allowed = TUTORIAL_FIELDS if command == 'tutorial' else POPUP_FIELDS
        group = []
        for row in range(start, min(start + 4, len(contents))):
            fragment = contents[row][lead.end():] if row == start else contents[row]
            end = SETTING_END.fullmatch(fragment)
            match = end or SETTING_OPEN.fullmatch(fragment)
            if match is None:
                break
            group.append(FIELD.findall(match['fields']))
            fields = [pair for fragment_fields in group for pair in fragment_fields]
            names = {key.lower(): token for key, token in fields}
            if len(names) != len(fields) or names.keys() - allowed or any('\\' in token for _, token in fields):
                break
            if end is None:
                continue
            head = names.get('dialoghead', '')
            has_head = head.startswith(('"', "'")) and len(head) > 2
            suffix = end['body']
            spelling = suffix.strip(' \t')
            if row == start and spelling != '\\':
                if command == 'tutorial' and has_head and spelling and not spelling.startswith('[') and not spelling.endswith('\\'):
                    result[row] = {'kind': 'text', 'text': suffix, 'rule': 'text.tutorial-tail',
                                   'attributes': _literal_attributes(group[0])}
                break
            if (row == start or command == 'popupdialog') and not has_head:
                break
            if spelling == '\\':
                following = contents[row + 1].strip(' \t') if row + 1 < len(contents) else ''
                if not following or following.startswith('[') or following.endswith('\\'):
                    break
                suffix = ''
            elif spelling and (not has_head or spelling.startswith('[') or spelling.endswith('\\')):
                break
            for offset, local in enumerate(group):
                attrs = _literal_attributes(local)
                if offset == row - start and suffix.strip(' \t'):
                    expected = {'kind': 'text', 'text': suffix, 'rule': f'text.{command}-tail', 'attributes': attrs}
                else:
                    expected = {'kind': 'cue', 'text': '〔教程设置〕' if command == 'tutorial' else '〔弹窗设置〕',
                                'rule': f'cue.{command}-continued', 'attributes': attrs}
                result[start + offset] = expected
            break
    return result


def _literal_attributes(fields):
    return {key: token[1:-1] if token.startswith(('"', "'")) else token for key, token in fields}


def expected_text(content):
    """Return expected display fields for a supported literal, or None."""
    match = HEADER.match(content)
    if not match:
        return None
    command = match['command'].lower()
    fields = FIELD.findall(match['fields'] or '')
    tokens = {key.lower(): token for key, token in fields}
    if len(tokens) != len(fields):
        return None
    if any('\\' in token for key, token in tokens.items() if (command, key) != ('sticker', 'text')):
        return None
    quoted = {key for key, token in tokens.items() if token.startswith(('"', "'"))}
    values = {key: token[1:-1] if key in quoted else token for key, token in tokens.items()}
    attributes = {key: values[key.lower()] for key, _ in fields}
    tail = content[match.end():]
    if command == 'sticker':
        if (tail.strip(' \t') or tokens.keys() - STICKER_FIELDS or
                'text' not in quoted or not values['text'].strip(' \t')):
            return None
        return {'kind': 'text', 'text': values['text'], 'rule': 'text.sticker-literal',
                'attributes': attributes}
    if not tail.strip(' \t') or tail.strip(' \t') == '\\' or tail.lstrip(' \t').startswith('['):
        return None
    if command == 'popupdialog':
        if tokens.keys() - POPUP_FIELDS or 'dialoghead' not in quoted or not values['dialoghead']:
            return None
        return {'kind': 'text', 'text': tail, 'rule': 'text.popupdialog-tail', 'attributes': attributes}
    if tokens.keys() - {'name', 'end', 'delay'}:
        return None
    if 'end' in tokens and tokens['end'].lower() != 'true':
        return None
    if 'delay' in tokens and not POSITIVE.fullmatch(tokens['delay']):
        return None
    if 'name' in tokens:
        if 'name' not in quoted or not values['name'].strip(' \t'):
            return None
        return {'kind': 'dialogue', 'text': tail, 'rule': 'dialogue.multiline-name',
                'speaker': values['name'], 'attributes': attributes}
    return {'kind': 'text', 'text': tail, 'rule': 'text.multiline-tail', 'attributes': attributes}
