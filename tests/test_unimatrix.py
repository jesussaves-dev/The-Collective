"""Opt-in Unimatrix HTML publishing: `brain graph-index --unimatrix`.

Disposable vaults, real CLI (harness copied from tests/test_gate.py via its
Case, and from tests/test_graph.py for note/graph fixtures). Unlike
test_gate's Case, the whole brain/ directory is copied so UI assets shipped
beside brain.py travel into the isolated root. Pages are parsed through the
embedded <script id="data" type="application/json"> node-link JSON.
"""
import json
import re
import shutil
import stat
import unittest
from html.parser import HTMLParser
from pathlib import Path

from test_gate import Case


class _DataScript(HTMLParser):
    """Collect the contents of every <script id="data"> block, verbatim."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts = []
        self._capture = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "data":
            self._capture = []

    def handle_data(self, data):
        if self._capture is not None:
            self._capture.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._capture is not None:
            self.scripts.append("".join(self._capture))
            self._capture = None


class UniCase(Case):
    B = 'projects/bananaos'
    P = 'projects/peelosophy'
    S = 'shared'

    def setUp(self):
        super().setUp()  # copies brain/brain.py; replaced by the whole tree below
        src = Path(__file__).resolve().parents[1] / 'brain'
        shutil.copytree(src, self.root / 'brain', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    def put(self, rel, body='Body text.', **meta):
        meta.setdefault('title', Path(rel).stem.replace('-', ' ').title())
        return self.note(rel, body, **meta)

    def fact_note(self, rel, body, **over):
        meta = dict(status='verified', source='lab log:7', basis='current',
                    revision='rev-1', observed='2026-01-01',
                    claim='firmware.version', value='16k')
        meta.update(over)
        return self.put(rel, body, **meta)

    def graph_index(self, *args, project='bananaos', unimatrix=False):
        extra = ('--unimatrix',) if unimatrix else ()
        out = json.loads(self.ok('graph-index', '--project', project, *extra, *args).stdout)
        self.assertIsInstance(out.get('changed'), int)
        return out

    def publish(self, project='bananaos', *args):
        return self.graph_index(*args, project=project, unimatrix=True)

    @property
    def uni_dir(self):
        return self.root / 'index' / 'unimatrix'

    def page_path(self, project='bananaos'):
        return self.uni_dir / f'{project}.html'

    @property
    def landing_path(self):
        return self.uni_dir / 'index.html'

    def page_html(self, project='bananaos'):
        page = self.page_path(project)
        self.assertTrue(page.is_file(), page)
        return page.read_text(encoding='utf-8')

    def directory(self):
        parser = _DataScript()
        parser.feed(self.landing_path.read_text())
        parser.close()
        return json.loads(parser.scripts[0])

    def page_data(self, project='bananaos'):
        """Return (html, data) with the node-link shape checked once, here."""
        html = self.page_html(project)
        parser = _DataScript()
        parser.feed(html)
        parser.close()
        self.assertEqual(len(parser.scripts), 1, 'exactly one embedded data script')
        data = json.loads(parser.scripts[0])
        self.assertIsInstance(data, dict)
        self.assertIsInstance(data.get('nodes'), list)
        self.assertIsInstance(data.get('links'), list)
        ids = []
        for n in data['nodes']:
            self.assertIsInstance(n, dict)
            self.assertTrue(str(n.get('id', '')).endswith('.md'), n)
            self.assertTrue(n.get('label'), n)                    # search by label
            self.assertEqual(n.get('source_file', n['id']), n['id'])  # search by path
            self.assertTrue(n.get('status'), n)                   # provenance
            self.assertEqual(type(n.get('unresolved')), int, n)   # numeric count, not bool
            self.assertGreaterEqual(n['unresolved'], 0, n)
            ids.append(n['id'])
        self.assertEqual(len(ids), len(set(ids)), 'one node per published note')
        for link in data['links']:
            self.assertIn(link['source'], set(ids), link)
            self.assertIn(link['target'], set(ids), link)
            self.assertTrue(link.get('relation'), link)
            self.assertEqual(link.get('confidence', 'EXTRACTED'), 'EXTRACTED', link)
            self.assertNotEqual(link['relation'], 'same_claim', link)  # no inferred edges
            if 'source_file' in link:
                self.assertEqual(link['source_file'], link['source'], link)
            if 'source_location' in link:
                if link['relation'] == 'references':
                    self.assertRegex(link['source_location'], r'^L\d+$', link)
                else:
                    self.assertEqual(link['source_location'], link['relation'])
        return html, data

    @staticmethod
    def nodes(data):
        return {n['id']: n for n in data['nodes']}

    @staticmethod
    def triples(data):
        return {(l['source'], l['target'], l['relation']) for l in data['links']}

    @staticmethod
    def canon(data):
        nodes = sorted((json.dumps(n, sort_keys=True) for n in data['nodes']))
        links = sorted((json.dumps(l, sort_keys=True) for l in data['links']))
        return nodes, links

    def assert_private(self, path):
        mode = stat.S_IMODE(path.stat().st_mode)
        self.assertEqual(mode & 0o077, 0, f'{path} is group/other accessible: {oct(mode)}')


class OptIn(UniCase):
    def test_plain_graph_index_publishes_nothing_until_enrolled_then_refreshes(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(c, 'Cee body.', status='hypothesis')

        self.graph_index()  # ordinary: database projection only
        self.assertFalse(self.page_path().exists())
        self.assertFalse(self.landing_path.exists())

        self.publish()
        page_before = self.page_path().read_bytes()
        landing_before = self.landing_path.read_bytes()
        self.assertEqual(self.directory(), {'projects': ['bananaos']})

        # Once enrolled, a plain graph-index refreshes the enrolled project
        # (1.4 incremental enrollment); it never publishes for other projects.
        p = self.vault / a
        p.write_text(p.read_text() + '\nAlso [[c]].\n')
        self.graph_index()
        self.assertNotEqual(self.page_path().read_bytes(), page_before)

        # The same --unimatrix command is the refresh path.
        self.publish()
        _, data = self.page_data()
        self.assertIn((a, c, 'references'), self.triples(data))

        # Publishing another project does not publish this one via plain runs,
        # and does not rewrite this project's page.
        banana_before = self.page_path().read_bytes()
        self.put(f'{self.P}/p.md', 'Peelo body.', status='hypothesis')
        self.graph_index(project='peelosophy')
        self.assertFalse(self.page_path('peelosophy').exists())
        self.assertNotIn('peelosophy', self.directory()['projects'])
        self.publish('peelosophy')
        self.assertEqual(self.page_path().read_bytes(), banana_before)
        self.assertEqual(self.directory(), {'projects': ['bananaos', 'peelosophy']})

    def test_unimatrix_rejects_all_projects(self):
        self.put(f'{self.B}/a.md', 'Body.', status='hypothesis')
        r = self.run_cli('graph-index', '--project', 'all', '--unimatrix')
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn('Traceback', r.stderr)
        self.assertFalse(self.page_path('all').exists())
        self.assertFalse(self.landing_path.exists())


class ShapeScope(UniCase):
    def test_scoped_all_statuses_extracted_only_no_bodies_provenance_search(self):
        hub, v1, stale, goal, plain = (f'{self.B}/{n}.md'
                                       for n in ('hub', 'v1', 'stale', 'goal', 'plain'))
        old, new = f'{self.B}/old.md', f'{self.B}/new.md'
        d1, d2 = f'{self.B}/d1.md', f'{self.B}/d2.md'
        x, y, z = (f'{self.B}/{n}.md' for n in ('x', 'y', 'z'))
        sentinels = {'BODY-SENTINEL-hub-9182': hub, 'BODY-SENTINEL-v1-9182': v1,
                     'BODY-SENTINEL-x-9182': x}
        self.put(hub, 'BODY-SENTINEL-hub-9182 links [[v1]], [[stale]], [[goal]], '
                      '[[plain]], [[new]].', status='hypothesis', title='Hub Page')
        self.fact_note(v1, 'BODY-SENTINEL-v1-9182 verified body.',
                       origin='observed', outcome='supported')
        self.put(stale, 'Stale body back to [[hub]].', status='stale')
        self.put(goal, 'Goal body.', type='objective', status='unresolved')
        self.put(plain, 'Plain body.', status='hypothesis')
        self.put(old, 'Old body.', status='hypothesis')
        self.put(new, 'New body without wikilinks.', status='hypothesis',
                 supersedes='"[[projects/bananaos/old]]"',
                 objective='"[[projects/bananaos/goal]]"')
        self.fact_note(d1, 'Twin one body.', claim='pump.pressure', value='80',
                       origin='observed')
        self.fact_note(d2, 'Twin two body.', claim='pump.pressure', value='81',
                       origin='observed')
        self.put(x, 'BODY-SENTINEL-x-9182 to [[y]].', status='hypothesis')
        self.put(y, 'Why body to [[z]].', status='hypothesis')
        self.put(z, 'Zed body.', status='hypothesis')
        # Out-of-scope neighbours that must never leak into this project's page.
        self.put(f'{self.P}/p.md', 'Other project [[projects/bananaos/hub]].',
                 status='hypothesis', title='Other-Project-Only')
        self.put(f'{self.S}/shared-note.md', 'Shared [[projects/bananaos/hub]].',
                 status='hypothesis', title='Shared-Only')
        hub_file = self.vault / hub
        hub_file.write_text(hub_file.read_text()
                            + ' Plus [[projects/peelosophy/p]] and [[shared-note]].\n')

        banana = {hub, v1, stale, goal, plain, old, new, d1, d2, x, y, z}
        self.assertEqual(self.publish('bananaos', '--full')['changed'], len(banana))
        html, data = self.page_data()
        nodes = self.nodes(data)

        self.assertEqual(set(nodes), banana)  # one scoped projection, stale included
        self.assertEqual((nodes[v1]['status'], nodes[hub]['status'],
                          nodes[stale]['status'], nodes[goal]['status']),
                         ('verified', 'hypothesis', 'stale', 'unresolved'))
        self.assertEqual(nodes[hub]['label'], 'Hub Page')
        # Provenance travels with the node (and is what search matches besides
        # label and path); links carry their source location.
        self.assertEqual(nodes[v1].get('source'), 'lab log:7')
        self.assertEqual(nodes[v1].get('claim'), 'firmware.version')
        self.assertEqual(nodes[v1].get('source_file'), v1)

        expected = {(hub, v1, 'references'), (hub, stale, 'references'),
                    (hub, goal, 'references'), (hub, plain, 'references'),
                    (hub, new, 'references'), (stale, hub, 'references'),
                    (new, old, 'supersedes'),
                    (new, goal, 'objective'), (x, y, 'references'),
                    (y, z, 'references')}
        self.assertEqual(self.triples(data), expected)  # extracted only: no
        # same_claim twins, no transitive hub->... / x->z, no cross-project edges
        for sentinel in sentinels:
            self.assertNotIn(sentinel, html)                 # no bodies ...
            self.assertNotIn(sentinel, json.dumps(data))     # ... in data either
        self.assertNotIn('Other-Project-Only', html)
        self.assertNotIn('Shared-Only', html)
        self.assertNotIn(f'{self.P}/p.md', html)
        self.assertNotIn(f'{self.S}/shared-note.md', html)

        self.assertEqual(nodes[hub]['unresolved'], 2)
        self.assertEqual(nodes[d1]['status'], 'conflict')

        # The other project publishes its own page without touching this one.
        self.publish('peelosophy')
        _, peelo = self.page_data('peelosophy')
        self.assertEqual(set(self.nodes(peelo)), {f'{self.P}/p.md'})
        self.assertNotIn('Hub Page', self.page_html('peelosophy'))

    def test_shared_publishes_separately_and_stays_scoped(self):
        s1, s2 = f'{self.S}/s1.md', f'{self.S}/s2.md'
        self.put(s1, 'Shared one to [[s2]] and [[projects/bananaos/a]].',
                 status='hypothesis')
        self.put(s2, 'Shared two.', status='hypothesis')
        self.put(f'{self.B}/a.md', 'Banana to [[s1]].', status='hypothesis',
                 title='Banana-Scoped-Only')

        self.publish('shared')
        html, data = self.page_data('shared')
        self.assertEqual(set(self.nodes(data)), {s1, s2})
        self.assertEqual(self.triples(data), {(s1, s2, 'references')})
        self.assertNotIn('Banana-Scoped-Only', html)
        self.assertFalse(self.page_path().exists())  # banana page not implied
        self.assertEqual(self.directory(), {'projects': ['shared']})


class Incremental(UniCase):
    def test_edit_delete_and_noop_refresh(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'To [[b]].', status='hypothesis', title='A')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(c, 'Cee body.', status='hypothesis')

        self.assertEqual(self.publish()['changed'], 3)
        _, data = self.page_data()
        self.assertEqual(self.triples(data), {(a, b, 'references')})

        self.assertEqual(self.publish()['changed'], 0)  # unchanged: no re-extraction
        _, again = self.page_data()
        self.assertEqual(self.canon(again), self.canon(data))

        p = self.vault / b  # edit: new link, and the new body must stay out
        p.write_text(p.read_text() + '\nNow [[c]] BODY-SENTINEL-edited-4471.\n')
        # Enrolled (1.4): the freshness check inside publish already extracted
        # the edit, so the explicit pass reports no further re-extraction.
        self.assertEqual(self.publish()['changed'], 0)
        html, data = self.page_data()
        self.assertIn((b, c, 'references'), self.triples(data))
        self.assertNotIn('BODY-SENTINEL-edited-4471', html)

        p = self.vault / a  # edit: label follows title
        p.write_text(p.read_text().replace('title: A', 'title: A Renamed'))
        self.assertEqual(self.publish()['changed'], 0)  # auto-extracted, as above
        _, data = self.page_data()
        self.assertEqual(self.nodes(data)[a]['label'], 'A Renamed')

        (self.vault / c).unlink()  # delete: node and its edges disappear,
        self.publish()             # and b's reference becomes unresolved
        _, data = self.page_data()
        self.assertEqual(set(self.nodes(data)), {a, b})
        self.assertFalse([t for t in self.triples(data) if c in t[:2]])
        self.assertEqual(self.nodes(data)[b]['unresolved'], 1)


class Secrets(UniCase):
    def test_secret_note_never_published(self):
        a, b, secret = (f'{self.B}/{n}.md' for n in ('a', 'b', 'secret-note'))
        self.put(a, 'To [[b]] and [[secret-note]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(secret, 'Hiddensecretbody to [[a]]. password: syntheticsecretvalue',
                 status='hypothesis', title='Hiddensecretlabel')

        self.publish()
        html, data = self.page_data()
        self.assertEqual(set(self.nodes(data)), {a, b})
        self.assertEqual(self.triples(data), {(a, b, 'references')})
        for leaked in (secret, 'Hiddensecretlabel', 'Hiddensecretbody',
                       'syntheticsecretvalue'):
            self.assertNotIn(leaked, html)
            self.assertNotIn(leaked, json.dumps(data))
        # A reference to a hidden note resolves to nothing in this projection.
        self.assertEqual(self.nodes(data)[a]['unresolved'], 1)


class Gaps(UniCase):
    def test_unresolved_ambiguous_and_isolated(self):
        a, b, lonely = (f'{self.B}/{n}.md' for n in ('a', 'b', 'lonely'))
        d = f'{self.B}/linker.md'
        g1, g2 = f'{self.B}/deep-one/guide.md', f'{self.B}/deep-two/guide.md'
        self.put(a, 'To [[b]], [[missing-one]] and [[missing-two]].', status='hypothesis')
        self.put(b, 'Back [[a]].', status='hypothesis')
        self.put(lonely, 'No links either way.', status='hypothesis')
        self.put(d, 'Bare [[guide]] and [[deep-one/guide]].', status='hypothesis')
        self.put(g1, 'Guide one.', status='hypothesis')
        self.put(g2, 'Guide two.', status='hypothesis')

        self.publish()
        _, data = self.page_data()
        nodes = self.nodes(data)
        self.assertEqual(set(nodes), {a, b, lonely, d, g1, g2})
        self.assertEqual(self.triples(data), {(a, b, 'references'),
                                              (b, a, 'references'),
                                              (d, g1, 'references')})
        self.assertEqual(nodes[a]['unresolved'], 2)   # both missing targets, counted
        self.assertEqual(nodes[d]['unresolved'], 1)   # ambiguous stem: never guessed
        self.assertEqual(nodes[b]['unresolved'], 0)
        self.assertEqual(nodes[lonely]['unresolved'], 0)
        self.assertFalse([l for l in data['links'] if lonely in (l['source'], l['target'])])
        for n in nodes.values():  # every fixture here is a gap: none is verified
            self.assertNotEqual(n['status'], 'verified')


class Hostile(UniCase):
    def test_hostile_label_is_inert_data(self):
        hostile = ("</script><script>alert(1)</script>"
                   "<img src=x onerror=alert(2)> \" onmouseover=\"alert(3)")
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis', title=hostile)
        self.put(b, 'Bee body.', status='hypothesis', title='Plain Bee')

        self.publish()
        html, data = self.page_data()  # still parses: one clean data script
        self.assertEqual(self.nodes(data)[a]['label'], hostile)  # preserved as data
        for payload in ('</script><script>alert(1)</script>',
                        '<script>alert(1)</script>',
                        '<img src=x onerror=alert(2)>'):
            self.assertNotIn(payload, html)  # never live markup in the page
        self.assertIsNone(re.search(r'<\s*img\b[^>]*onerror\s*=', html))


class Privacy(UniCase):
    def test_pages_private_and_self_contained(self):
        self.put(f'{self.B}/a.md', 'To [[b]].', status='hypothesis')
        self.put(f'{self.B}/b.md', 'Bee body.', status='hypothesis')
        self.put(f'{self.P}/p.md', 'Peelo body.', status='hypothesis')
        self.publish()
        self.publish('peelosophy')

        self.assert_private(self.uni_dir)
        for page in (self.page_path(), self.page_path('peelosophy'), self.landing_path):
            self.assert_private(page)
            html = page.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'<script\b[^>]*\bsrc\s*=', html), page)
            self.assertIsNone(re.search(r'(?:src|href)\s*=\s*["\']?\s*https?://', html), page)
            self.assertIsNone(re.search(r'@import\b|url\(\s*["\']?\s*https?://', html), page)

        # The directory discloses only the selected slugs, not note metadata.
        self.assertEqual(self.directory(), {'projects': ['bananaos', 'peelosophy']})


if __name__ == '__main__':
    unittest.main()
