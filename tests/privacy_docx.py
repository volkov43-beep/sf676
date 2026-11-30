"""Read the owner-supplied PRIVACY-01 DOCX without losing Word numbering or links.

Used for the source reconciliation, never shipped in the public build.
"""
from hashlib import sha256
from html import escape
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
      'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
W, R = (f'{{{NS[key]}}}' for key in ('w', 'r'))


def normalize(text):
    return ' '.join(text.split())


def digest(text):
    return sha256(normalize(text).encode()).hexdigest()


def read_docx(path):
    path = Path(path)
    with ZipFile(path) as archive:
        assert archive.testzip() is None, 'Damaged DOCX archive'
        document = ET.fromstring(archive.read('word/document.xml'))
        numbering = ET.fromstring(archive.read('word/numbering.xml'))
        relationships = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
        styles = ET.fromstring(archive.read('word/styles.xml'))
    assert not document.findall('.//w:tbl', NS), 'Review table extraction before proceeding'
    assert not document.findall('.//w:ins', NS) and not document.findall('.//w:del', NS)
    assert not styles.findall('.//w:numPr', NS), 'Inherited numbering requires explicit review'
    relations = {e.get('Id'): e.get('Target') for e in relationships}
    abstracts = {e.get(W + 'abstractNumId'): e for e in numbering.findall('w:abstractNum', NS)}
    nums = {e.get(W + 'numId'): e.find('w:abstractNumId', NS).get(W + 'val')
            for e in numbering.findall('w:num', NS)}
    assert not numbering.findall('.//w:lvlOverride', NS), 'Numbering overrides require review'
    counters = {}
    blocks = []
    paragraph_count = 0
    links = []

    def text(node):
        return ''.join(e.text or '' if e.tag == W + 't' else ' '
                       for e in node.iter() if e.tag in (W + 't', W + 'br', W + 'tab'))

    def inline(node):
        if node.tag == W + 'r':
            value = escape(text(node))
            bold = node.find('w:rPr/w:b', NS)
            if bold is not None and bold.get(W + 'val') not in ('0', 'false', 'off'):
                value = '<strong>' + value + '</strong>'
            return value
        value = ''.join(inline(child) for child in node if child.tag != W + 'pPr')
        if node.tag == W + 'hyperlink':
            target = relations[node.get(R + 'id')]
            # The supplied relationship accidentally includes closing punctuation.
            if target == 'mailto:472941@vsp-kirov.ru);':
                target = 'mailto:472941@vsp-kirov.ru'
            assert target.startswith(('https://', 'mailto:')), target
            links.append(target)
            value = '<a href="' + escape(target, quote=True) + '">' + value + '</a>'
        return value

    for para in document.find('w:body', NS):
        if para.tag != W + 'p' or not normalize(text(para)):
            continue
        paragraph_count += 1
        content = text(para).strip()
        markup = inline(para).strip()
        block = {'kind': 'paragraph', 'text': content, 'html': markup, 'number': '', 'level': 0}
        num = para.find('w:pPr/w:numPr', NS)
        if num is not None:
            num_id = num.find('w:numId', NS).get(W + 'val')
            level = int(num.find('w:ilvl', NS).get(W + 'val'))
            definition = abstracts[nums[num_id]].find(f'w:lvl[@w:ilvl="{level}"]', NS)
            fmt = definition.find('w:numFmt', NS).get(W + 'val')
            if fmt == 'bullet':
                block['kind'] = 'bullet'
            else:
                assert fmt == 'decimal'
                state = counters.setdefault(num_id, [0] * 9)
                start = definition.find('w:start', NS)
                state[level] = state[level] + 1 if state[level] else int(start.get(W + 'val'))
                state[level + 1:] = [0] * (8 - level)
                template = definition.find('w:lvlText', NS).get(W + 'val')
                number = re.sub(r'%(\d)', lambda m: str(state[int(m[1]) - 1]), template)
                block.update(kind='section' if level == 0 else 'clause', level=level, number=number)
                block['text'] = number + ' ' + content
                block['html'] = '<span class="policy-number">' + number + '</span> ' + markup
        else:
            manual = re.match(r'^(\d+(?:\.\d+)+\.?)(\s+)', content)
            if manual:
                block.update(kind='clause', level=len(manual[1].rstrip('.').split('.')) - 1,
                             number=manual[1])
            elif content.startswith('- ') and not re.match(r'- \d', content):
                # Printed list markers become semantic HTML list markers.
                assert markup.startswith('- '), 'Review formatted manual bullet'
                block.update(kind='bullet', text=content[2:], html=markup[2:])
        blocks.append(block)

    assert normalize(blocks[0]['text']) == 'ПОЛИТИКА'
    blocks[0].update(kind='title', text=blocks[0]['text'] + ' ' + blocks[1]['text'],
                     html=escape(normalize(blocks[0]['text'] + ' ' + blocks[1]['text'])))
    del blocks[1]
    blocks[1]['kind'] = 'date'
    # A page-layout split in section 7 is part of the same heading.
    index = next(i for i, b in enumerate(blocks) if b['kind'] == 'section' and b['number'] == '7.')
    assert normalize(blocks[index + 1]['text']) == 'обработке в ИСПДн)'
    blocks[index]['text'] += ' ' + blocks[index + 1]['text']
    blocks[index]['html'] += ' ' + blocks[index + 1]['html']
    del blocks[index + 1]
    # The range "2 - 11" in 6.4 is also split by print layout, not a new list.
    index = next(i for i, b in enumerate(blocks) if b['number'] == '6.4')
    assert blocks[index]['text'].endswith('пунктами 2')
    assert blocks[index + 1]['text'].startswith('- 11 части 1 статьи 6,')
    blocks[index]['text'] += ' ' + blocks[index + 1]['text']
    blocks[index]['html'] += ' ' + blocks[index + 1]['html']
    del blocks[index + 1]
    assert len([b for b in blocks if b['kind'] == 'section']) == 10
    return {'source_sha256': sha256(path.read_bytes()).hexdigest(),
            'source_paragraphs': paragraph_count, 'links': links, 'blocks': blocks}


def manifest(source):
    return {key: value for key, value in source.items() if key != 'blocks'} | {
        'blocks': [{'kind': b['kind'], 'number': b['number'], 'sha256': digest(b['text'])}
                   for b in source['blocks']]}
