"""Verify the legal source fingerprint, public build and relative routes (stdlib only)."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, unquote

from privacy_docx import digest, manifest, normalize, read_docx

ROOT = Path(__file__).resolve().parents[1]
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}


class Node:
    def __init__(self, tag, attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def text(self):
        return ''.join(c if isinstance(c, str) else c.text() for c in self.children)

    def all(self, tag=None):
        result = []
        for child in self.children:
            if isinstance(child, Node):
                if tag is None or child.tag == tag:
                    result.append(child)
                result.extend(child.all(tag))
        return result


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.root = self.current = Node('document')
        self.feed(path.read_text())

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_endtag(self, tag):
        assert self.current.tag == tag, f'Invalid nesting: {self.current.tag} / {tag}'
        self.current = self.current.parent

    def handle_data(self, data):
        self.current.children.append(data)


def check(site, expected):
    policy = Page(site / 'privacy-policy/index.html').root
    blocks = [n for n in policy.all() if 'data-policy-block' in n.attrs]
    assert len(blocks) == len(expected['blocks']) == 357, 'Missing or additional legal blocks'
    for i, (actual, source) in enumerate(zip(blocks, expected['blocks'])):
        assert actual.attrs['data-policy-block'] == source['kind'], f'Block kind/order {i}'
        assert digest(actual.text()) == source['sha256'], f'Legal text mismatch in block {i}'
        if source['number']:
            assert normalize(actual.text()).startswith(source['number'] + ' '), f'Number {i}'
    assert len(policy.all('h1')) == 1 and len(policy.all('h2')) == 10
    assert [n.attrs['id'] for n in policy.all('h2')] == [f'policy-section-{i}' for i in range(1, 11)]
    assert len([b for b in blocks if b.attrs['data-policy-block'] == 'bullet']) == 256
    assert all(b.parent.tag == 'li' for b in blocks if b.attrs['data-policy-block'] in ('bullet', 'clause'))
    assert len(policy.all('strong')) >= 12, 'Term emphasis lost'
    assert not policy.all('script') and not policy.all('iframe') and not policy.all('form')
    assert policy.all('html')[0].attrs['lang'] == 'ru'
    assert any(n.attrs == {'name': 'robots', 'content': 'noindex, nofollow'} for n in policy.all('meta'))
    assert not any('download' in n.attrs for n in policy.all('a'))
    ids = [n.attrs['id'] for n in policy.all() if 'id' in n.attrs]
    assert len(ids) == len(set(ids)), 'Duplicate policy IDs'
    for link in policy.all('a'):
        href = link.attrs['href']
        if href.startswith('#'):
            assert href[1:] in ids
    toc, = [n for n in policy.all('nav') if n.attrs.get('aria-label') == 'Оглавление политики']
    assert [a.attrs['href'] for a in toc.all('a')] == [f'#policy-section-{i}' for i in range(1, 11)]
    external = [n.attrs['href'] for n in policy.all('a') if n.attrs['href'].startswith(('https:', 'mailto:'))]
    assert external == expected['links'] == ['https://sf676.vsp-kirov.ru/privacy-policy/', 'https://sf676.vsp-kirov.ru/', 'mailto:472941@vsp-kirov.ru']

    landing = Page(site / 'index.html').root
    ctas = [n for n in landing.all('a') if 'data-request-form' in n.attrs]
    assert len(ctas) == len({n.attrs['data-source-cta'] for n in ctas}) == 19
    policy_links = [n for n in landing.all('a') if n.attrs.get('href') == 'privacy-policy/']
    assert len(policy_links) == 2, 'Footer and modal must each link to the policy'
    assert all(normalize(n.text()) == 'Политика обработки персональных данных' for n in policy_links)
    modal, = [n for n in policy_links if n.attrs.get('class') == 'request-policy']
    assert modal.attrs['target'] == '_blank' and modal.attrs['rel'] == 'noopener'
    assert modal.parent.attrs.get('id') == 'request-form' and modal.parent.tag == 'form'
    label, = [n for n in landing.all('label') if n.attrs.get('class') == 'request-legal']
    checkbox, = label.all('input')
    assert 'disabled' in checkbox.attrs and not {'checked', 'required', 'name'} & checkbox.attrs.keys()
    assert not label.all('a') and normalize(label.text()) == 'Я согласен на обработку персональных данных'

    # Resolve the actual interfaces/resources for both deployment prefixes.
    for prefix in ('/', '/sf676/'):
        origin = 'https://preview.invalid' + prefix
        policy_url = urljoin(origin, policy_links[0].attrs['href'])
        assert policy_url == origin + 'privacy-policy/'
        assert urljoin(policy_url, '../') == origin
        for n in policy.all():
            attr = 'src' if n.tag == 'img' else 'href' if n.tag == 'link' else None
            if not attr:
                continue
            target = urlsplit(urljoin(policy_url, n.attrs[attr])).path
            assert target.startswith(prefix + 'assets/'), target
            assert (site / unquote(target[len(prefix):])).is_file(), target
        for url in re.findall(r'url\("([^\"]+)"\)', (site / 'assets/css/privacy-policy.css').read_text()):
            assert (site / 'assets/css' / url).resolve().is_file(), url
    assert (site / 'privacy-policy/index.html').read_bytes() == (ROOT / 'privacy-policy/index.html').read_bytes()
    if site != ROOT:
        assert {p.name for p in site.iterdir()} <= {'index.html', 'assets', 'privacy-policy', 'CNAME'}
        assert {p.name for p in (site / 'privacy-policy').iterdir()} == {'index.html'}
        assert not any(p.suffix.lower() in ('.docx', '.doc') for p in site.rglob('*'))
        assert not any(p.name in ('tests', 'docs', '.git') for p in site.iterdir())
    print(f'PASS {site}: 357 source blocks, 10 sections, 71 clauses, 256 list items; links, consent, 19 CTA, root/prefix routes and assets')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('build', nargs='?', type=Path)
    parser.add_argument('--docx', type=Path)
    args = parser.parse_args()
    expected = json.loads((ROOT / 'tests/fixtures/privacy-policy-source.json').read_text())
    if args.docx:
        assert manifest(read_docx(args.docx)) == expected, 'Supplied DOCX differs from the captured source'
        print(f'PASS DOCX: {expected["source_paragraphs"]} nonempty paragraphs; SHA-256 {expected["source_sha256"]}')
    check(ROOT, expected)
    if args.build:
        check(args.build.resolve(), expected)
