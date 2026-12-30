"""`brain unimatrix` exploration commands (status/neighbors/deps/impact/path/
gaps/hubs/map) on disposable vaults via the real CLI.

Harness follows tests/test_gate.py (`Case`) and tests/test_unimatrix.py /
tests/test_graph.py (whole brain/ tree copied so the HTML template ships,
wikilink fixtures, graph-index helper). Every subprocess runs with
BRAIN_NO_METRICS=1 and a temporary root. Expectations pin the implemented
contract: status reports enrollment/indexed/eligible/stale (edge and
unresolved counts are reported by hubs/gaps and cross-checked there).
"""
import json
import re
import shutil
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gate import Case


class ExploreCase(Case):
    B = 'projects/bananaos'
    P = 'projects/peelosophy'
    S = 'shared'

    def setUp(self):
        super().setUp()  # copies brain/brain.py; replaced by the whole tree below
        src = Path(__file__).resolve().parents[1] / 'brain'
        shutil.copytree(src, self.root / 'brain', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    def run_cli(self, *args, **kw):
        kw.setdefault('BRAIN_NO_METRICS', '1')
        return super().run_cli(*args, **kw)

    def put(self, rel, body='Body text.', **meta):
        meta.setdefault('title', Path(rel).stem.replace('-', ' ').title())
        return self.note(rel, body, **meta)

    def fact_note(self, rel, body, **over):
        meta = dict(status='verified', source='lab log:7', basis='current',
                    revision='rev-1', observed='2026-01-01',
                    claim='firmware.version', value='16k')
        meta.update(over)
        return self.put(rel, body, **meta)

    def graph_index(self, project='bananaos', *args, unimatrix=False):
        extra = ('--unimatrix',) if unimatrix else ()
        out = json.loads(self.ok('graph-index', '--project', project, *extra, *args).stdout)
        self.assertIsInstance(out.get('changed'), int)
        return out

    # -- unimatrix CLI helpers -------------------------------------------------
    def uni(self, *args):
        return self.run_cli('unimatrix', *args)

    def uni_ok(self, *args):
        r = self.uni(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def uni_json(self, *args):
        return json.loads(self.uni_ok(*args).stdout)

    def traverse(self, cmd, path, *args, project='bananaos'):
        return self.uni_json(cmd, path, '--project', project, '--json', *args)

    def seed_chain(self, names=('a', 'b', 'c', 'd', 'e')):
        """a -> b -> c -> d -> e in bananaos, graph-indexed. Returns paths."""
        paths = {n: f'{self.B}/{n}.md' for n in names}
        for i, n in enumerate(names):
            nxt = f'Links to [[{names[i + 1]}]].' if i + 1 < len(names) else 'Leaf body.'
            self.put(paths[n], nxt, status='hypothesis')
        return paths

    @staticmethod
    def node_ids(data):
        return {n['id'] for n in data['nodes']}

    @staticmethod
    def triples(data):
        return {(l['source'], l['target'], l['relation']) for l in data['links']}

    @staticmethod
    def nodes(data):
        return {n['id']: n for n in data['nodes']}

    @property
    def uni_dir(self):
        return self.root / 'index' / 'unimatrix'

    def page_path(self, project='bananaos'):
        return self.uni_dir / f'{project}.html'

    def page_data(self, project='bananaos'):
        page = self.page_path(project)
        self.assertTrue(page.is_file(), page)
        html = page.read_text(encoding='utf-8')
        m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(m, 'embedded data script')
        return html, json.loads(m.group(1))


class StatusTests(ExploreCase):
    def test_unenrolled_before_publish_text_and_json_counts(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')

        # Even before any graph-index, status answers (it is not freshness-gated).
        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(data['project'], 'bananaos')
        self.assertEqual(data['enrolled']['state'], 'unenrolled')
        self.assertEqual(data['enrolled']['unimatrix'], 'unpublished')
        self.assertEqual(data['indexed_nodes'], 0)
        self.assertEqual(data['eligible_notes'], 2)
        self.assertEqual(data['enrolled']['stale_notes'], 2)

        # Plain graph-index extracts but does not enroll/publish.
        self.graph_index()
        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(data['enrolled']['state'], 'unenrolled')
        self.assertEqual(data['enrolled']['unimatrix'], 'unpublished')
        self.assertEqual((data['indexed_nodes'], data['eligible_notes']), (2, 2))
        self.assertEqual(data['enrolled']['stale_notes'], 0)
        # Edge structure is cross-checked via hubs/gaps (status has no edge field).
        hubs = self.uni_json('hubs', '--project', 'bananaos', '--json')
        self.assertEqual(sum(h['degree'] for h in hubs['hubs']), 2)  # one a->b edge
        gaps = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(gaps['isolated'], [])
        self.assertEqual(gaps['unresolved_links'], [])

        text = self.uni_ok('status', '--project', 'bananaos').stdout
        self.assertIn('Unimatrix [bananaos]: state=unenrolled html=unpublished '
                      'indexed=2/2 stale=0', text)

    def test_enrolled_published_then_unpublished(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]] and [[missing-one]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.graph_index(unimatrix=True)

        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(data['enrolled']['state'], 'enrolled')
        self.assertEqual(data['enrolled']['unimatrix'], 'published')
        self.assertEqual((data['indexed_nodes'], data['eligible_notes']), (2, 2))
        self.assertEqual(data['enrolled']['stale_notes'], 0)
        text = self.uni_ok('status', '--project', 'bananaos').stdout
        self.assertIn('state=enrolled html=published indexed=2/2 stale=0', text)
        # The one resolved edge / one unresolved ref show up in gaps/hubs.
        gaps = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(gaps['unresolved_links'],
                         [{'path': a, 'unresolved_count': 1}])

        # Unpublish keeps graph enrollment, withdraws the page.
        self.ok('graph-index', '--project', 'bananaos', '--unpublish')
        self.assertFalse(self.page_path().exists())
        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(data['enrolled']['state'], 'enrolled')
        self.assertEqual(data['enrolled']['unimatrix'], 'unpublished')
        text = self.uni_ok('status', '--project', 'bananaos').stdout
        self.assertIn('state=enrolled html=unpublished', text)

    def test_status_stale_after_new_note_until_reindex(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        # Unenrolled: status reports staleness instead of auto-refreshing the
        # graph (enrolled projects reconcile inside ensure_index).
        self.graph_index()
        self.put(f'{self.B}/c.md', 'New since index.', status='hypothesis')

        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(data['enrolled']['state'], 'unenrolled')
        self.assertEqual((data['indexed_nodes'], data['eligible_notes']), (2, 3))
        self.assertEqual(data['enrolled']['stale_notes'], 1)
        self.assertIn('indexed=2/3 stale=1',
                      self.uni_ok('status', '--project', 'bananaos').stdout)

        self.graph_index()
        data = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual((data['indexed_nodes'], data['eligible_notes']), (3, 3))
        self.assertEqual(data['enrolled']['stale_notes'], 0)

    def test_status_all_text_and_json(self):
        # Nothing enrolled anywhere.
        data = self.uni_json('status', '--json')
        self.assertEqual(data['projects'], {})
        self.assertTrue(data['unimatrix_dir'].endswith('unimatrix'))
        self.assertIn('no enrolled projects', self.uni_ok('status').stdout)

        self.put(f'{self.B}/a.md', 'Body.', status='hypothesis')
        self.graph_index(unimatrix=True)
        data = self.uni_json('status', '--json')
        self.assertEqual(data['projects']['bananaos']['state'], 'enrolled')
        self.assertEqual(data['projects']['bananaos']['unimatrix'], 'published')
        text = self.uni_ok('status').stdout
        self.assertIn('bananaos: state=enrolled html=published stale=0', text)


class TraverseTests(ExploreCase):
    def test_neighbors_depths_1_2_3_json_and_text(self):
        p = self.seed_chain()
        self.graph_index()

        d1 = self.traverse('neighbors', p['a'], '--depth', '1')
        self.assertEqual(self.node_ids(d1), {p['a'], p['b']})
        self.assertEqual(self.triples(d1), {(p['a'], p['b'], 'references')})
        self.assertEqual(d1['graph'], {'project': 'bananaos', 'seed': p['a'],
                                       'mode': 'neighbors', 'depth': 1, 'truncated': False})
        self.assertEqual(self.nodes(d1)[p['a']]['hop'], 0)
        self.assertEqual(self.nodes(d1)[p['b']]['hop'], 1)

        d2 = self.traverse('neighbors', p['a'], '--depth', '2')
        self.assertEqual(self.node_ids(d2), {p['a'], p['b'], p['c']})
        d3 = self.traverse('neighbors', p['a'], '--depth', '3')
        self.assertEqual(self.node_ids(d3), {p['a'], p['b'], p['c'], p['d']})
        self.assertEqual(self.nodes(d3)[p['d']]['hop'], 3)
        self.assertNotIn(p['e'], self.node_ids(d3))  # 4 hops away: beyond bound

        # Both directions: from c, depth 1 reaches b (in) and d (out).
        mid = self.traverse('neighbors', p['c'], '--depth', '1')
        self.assertEqual(self.node_ids(mid), {p['b'], p['c'], p['d']})
        self.assertEqual(self.triples(mid),
                         {(p['b'], p['c'], 'references'), (p['c'], p['d'], 'references')})

        text = self.uni_ok('neighbors', p['a'], '--project', 'bananaos',
                           '--depth', '2').stdout
        self.assertIn('REFERENCE ONLY', text)
        self.assertIn(p['b'], text)
        self.assertIn(p['c'], text)
        self.assertNotIn(p['d'], text)

    def test_deps_outgoing_only_and_impact_incoming_only(self):
        pre, seed, mid, leaf = (f'{self.B}/{n}.md'
                                for n in ('pre', 'seed', 'mid', 'leaf'))
        self.put(pre, 'Before [[seed]].', status='hypothesis')
        self.put(seed, 'Seed to [[mid]].', status='hypothesis')
        self.put(mid, 'Mid to [[leaf]].', status='hypothesis')
        self.put(leaf, 'Leaf body.', status='hypothesis')
        self.graph_index()

        deps = self.traverse('deps', seed, '--depth', '2')
        self.assertEqual(deps['graph']['mode'], 'deps')
        self.assertEqual(self.node_ids(deps), {seed, mid, leaf})
        self.assertEqual(self.triples(deps), {(seed, mid, 'references'),
                                              (mid, leaf, 'references')})
        self.assertNotIn(pre, json.dumps(deps))

        impact = self.traverse('impact', seed, '--depth', '2')
        self.assertEqual(impact['graph']['mode'], 'impact')
        self.assertEqual(self.node_ids(impact), {pre, seed})
        self.assertEqual(self.triples(impact), {(pre, seed, 'references')})

        # Impact walks the chain backwards, hop by hop.
        self.assertEqual(self.node_ids(self.traverse('impact', leaf, '--depth', '1')),
                         {mid, leaf})
        deep = self.traverse('impact', leaf, '--depth', '3')
        self.assertEqual(self.node_ids(deep), {pre, seed, mid, leaf})
        self.assertEqual(self.triples(deep), {(pre, seed, 'references'),
                                              (seed, mid, 'references'),
                                              (mid, leaf, 'references')})
        # Deps from the leaf goes nowhere.
        none = self.traverse('deps', leaf, '--depth', '3')
        self.assertEqual(self.node_ids(none), {leaf})
        self.assertEqual(none['links'], [])

        # Text modes name the right neighbours only.
        self.assertIn(mid, self.uni_ok('deps', seed, '--project', 'bananaos',
                                       '--depth', '2').stdout)
        self.assertNotIn(pre, self.uni_ok('deps', seed, '--project', 'bananaos',
                                          '--depth', '2').stdout)
        impact_text = self.uni_ok('impact', leaf, '--project', 'bananaos',
                                  '--depth', '3').stdout
        self.assertIn(pre, impact_text)
        self.assertIn('REFERENCE ONLY', impact_text)

    def test_cycle_terminates_without_duplicate_loops(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Back [[a]] and on [[c]].', status='hypothesis')
        self.put(c, 'Back [[b]].', status='hypothesis')
        self.graph_index()

        for cmd in ('neighbors', 'deps'):
            data = self.traverse(cmd, a, '--depth', '3')
            self.assertEqual(self.node_ids(data), {a, b, c}, cmd)
            keys = [(l['source'], l['target'], l['relation'], l['source_location'])
                    for l in data['links']]
            self.assertEqual(len(keys), len(set(keys)), f'{cmd}: duplicate edges {keys}')
            self.assertEqual(self.triples(data), {(a, b, 'references'),
                                                  (b, a, 'references'),
                                                  (b, c, 'references'),
                                                  (c, b, 'references')}, cmd)
        text = self.uni_ok('neighbors', a, '--project', 'bananaos', '--depth', '3').stdout
        self.assertIn(b, text)
        self.assertIn(c, text)

    def test_limit_caps_links_json_and_zero(self):
        a, b, c, d = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c', 'd'))
        self.put(a, 'To [[b]], [[c]] and [[d]].', status='hypothesis')
        for x in (b, c, d):
            self.put(x, 'Target body.', status='hypothesis')
        self.graph_index()

        one = self.traverse('neighbors', a, '--limit', '1')
        self.assertEqual(len(one['links']), 1)
        self.assertEqual(self.node_ids(one), {a, one['links'][0]['target']})
        self.assertEqual(one['links'][0]['source'], a)

        zero = self.traverse('neighbors', a, '--limit', '0')
        self.assertEqual(zero['links'], [])
        self.assertEqual(self.node_ids(zero), {a})
        text = self.uni_ok('neighbors', a, '--project', 'bananaos', '--limit', '0').stdout
        self.assertIn('(no resolved links in scope)', text)

        self.assertEqual(len(self.traverse('neighbors', a, '--limit', '100')['links']), 3)

    def test_budget_truncates_text_but_not_json(self):
        p = self.seed_chain()
        self.graph_index()

        # A 1-token text budget cannot fit even the header: nothing is emitted.
        r = self.uni_ok('neighbors', p['a'], '--project', 'bananaos',
                        '--depth', '3', '--budget', '1')
        self.assertEqual(r.stdout, '')
        # JSON is not budget-packed: the same budget still returns every link.
        data = self.traverse('neighbors', p['a'], '--depth', '3', '--budget', '1')
        self.assertEqual(len(data['links']), 3)

        # A moderate budget keeps the first hop, drops later ones, and says so.
        # (Header + first line fit at the default-ish small budget probed below;
        # assert the invariant, not exact counts, so wording tweaks stay safe.)
        out = self.uni_ok('neighbors', p['a'], '--project', 'bananaos',
                          '--depth', '3', '--budget', '60').stdout
        full = self.uni_ok('neighbors', p['a'], '--project', 'bananaos',
                           '--depth', '3').stdout
        self.assertIn('REFERENCE ONLY', out)
        self.assertIn(p['b'], out)
        self.assertLess(len(out), len(full))
        self.assertIn('(truncated by limit/budget)', out)


class PathTests(ExploreCase):
    def test_shortest_undirected_path_and_same_note(self):
        a, b, c, d = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c', 'd'))
        self.put(a, 'To [[b]] and shortcut [[d]].', status='hypothesis')
        self.put(b, 'To [[c]].', status='hypothesis')
        self.put(c, 'To [[d]].', status='hypothesis')
        self.put(d, 'End body.', status='hypothesis')
        self.graph_index()

        # Shortcut beats the 3-hop chain.
        data = self.uni_json('path', a, d, '--project', 'bananaos', '--json')
        self.assertEqual((data['found'], data['hops']), (True, 1))
        self.assertEqual([(s['from'], s['to']) for s in data['steps']], [(a, d)])

        # Undirected: d -> b is 2 hops via the shortcut edge walked backwards
        # (d <- a) then forwards (a -> b); BFS picks this shortest route.
        data = self.uni_json('path', d, b, '--project', 'bananaos', '--json')
        self.assertEqual((data['found'], data['hops']), (True, 2))
        self.assertEqual([(s['from'], s['to']) for s in data['steps']],
                         [(d, a), (a, b)])
        text = self.uni_ok('path', d, b, '--project', 'bananaos').stdout
        self.assertIn('REFERENCE ONLY', text)
        self.assertIn(f'{d} <-', text)
        self.assertIn(a, text)

        same = self.uni_json('path', a, a, '--project', 'bananaos', '--json')
        self.assertEqual((same['found'], same['hops'], same['steps']), (True, 0, []))
        self.assertIn('same note', self.uni_ok('path', a, a,
                                                '--project', 'bananaos').stdout)

    def test_path_respects_max_depth_and_disconnected(self):
        p = self.seed_chain()
        self.put(f'{self.B}/lonely.md', 'Isolated body.', status='hypothesis')
        lonely = f'{self.B}/lonely.md'
        self.graph_index()

        ok = self.uni_json('path', p['a'], p['d'], '--project', 'bananaos',
                           '--max-depth', '3', '--json')
        self.assertEqual((ok['found'], ok['hops']), (True, 3))
        self.assertEqual([s['to'] for s in ok['steps']], [p['b'], p['c'], p['d']])

        short = self.uni_json('path', p['a'], p['d'], '--project', 'bananaos',
                              '--max-depth', '2', '--json')
        self.assertEqual((short['found'], short['hops'], short['steps']),
                         (False, None, []))
        text = self.uni_ok('path', p['a'], p['d'], '--project', 'bananaos',
                           '--max-depth', '2').stdout
        self.assertIn('no path', text)

        gone = self.uni_json('path', p['a'], lonely, '--project', 'bananaos', '--json')
        self.assertEqual((gone['found'], gone['hops']), (False, None))
        self.assertIn('no path', self.uni_ok('path', p['a'], lonely,
                                             '--project', 'bananaos').stdout)


class GapsTests(ExploreCase):
    def _fixture(self):
        a, b, lonely = (f'{self.B}/{n}.md' for n in ('a', 'b', 'lonely'))
        goal = f'{self.B}/goal.md'
        c1, c2 = f'{self.B}/conflict-one.md', f'{self.B}/conflict-two.md'
        self.put(a, 'To [[b]] and [[missing-one]].', status='hypothesis')
        self.put(b, 'Back [[a]].', status='hypothesis')
        self.put(lonely, 'No links either way.', status='hypothesis')
        self.put(goal, 'Goal body.', type='objective', status='unresolved')
        self.fact_note(c1, 'One.', claim='pump.pressure', value='80')
        self.fact_note(c2, 'Two.', claim='pump.pressure', value='81')
        self.graph_index()
        return dict(a=a, b=b, lonely=lonely, goal=goal, c1=c1, c2=c2)

    def test_gaps_json_reports_unresolved_isolated_conflicts_objectives(self):
        f = self._fixture()
        data = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(data['project'], 'bananaos')
        self.assertEqual(data['total_nodes'], 6)
        self.assertEqual(set(data['isolated']), {f['lonely'], f['goal'],
                                                 f['c1'], f['c2']})
        self.assertNotIn(f['a'], data['isolated'])
        self.assertEqual(data['unresolved_links'],
                         [{'path': f['a'], 'unresolved_count': 1}])
        self.assertEqual(set(data['conflicts']), {f['c1'], f['c2']})
        self.assertEqual(data['objectives_without_checkpoint'], [f['goal']])
        self.assertNotIn('missing-one', json.dumps(data))  # names never disclosed

    def test_gaps_text_and_limit(self):
        f = self._fixture()
        text = self.uni_ok('gaps', '--project', 'bananaos').stdout
        self.assertIn('REFERENCE ONLY', text)
        self.assertIn('(6 graph nodes)', text)
        self.assertIn('isolated (4):', text)
        self.assertIn(f['lonely'], text)
        self.assertIn(f"unresolved_links (1): {f['a']}(1)", text)
        self.assertIn('conflicts (2):', text)
        self.assertIn(f['c1'], text)
        self.assertIn(f"objectives_without_checkpoint (1): {f['goal']}", text)

        limited = self.uni_json('gaps', '--project', 'bananaos', '--limit', '1', '--json')
        self.assertLessEqual(len(limited['isolated']), 1)
        self.assertLessEqual(len(limited['conflicts']), 1)
        self.assertLessEqual(len(limited['unresolved_links']), 1)
        self.assertLessEqual(len(limited['objectives_without_checkpoint']), 1)

    def test_gaps_stale_nodes_excluded_until_stale_flag(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        stale_iso = f'{self.B}/stale-iso.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(stale_iso, 'Stale and alone.', status='stale')
        self.graph_index()

        plain = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(plain['total_nodes'], 2)
        self.assertNotIn(stale_iso, plain['isolated'])
        self.assertNotIn(stale_iso, json.dumps(plain))

        with_stale = self.uni_json('gaps', '--project', 'bananaos', '--stale', '--json')
        self.assertEqual(with_stale['total_nodes'], 3)
        self.assertEqual(with_stale['isolated'], [stale_iso])

    def test_gaps_cross_project_handoff_does_not_satisfy_local_objective_checkpoint(self):
        # An objective in bananaos has NO handoff in bananaos, while another project
        # has a handoff pointing to the same basename. bananaos gaps must still report it missing.
        b_goal = f'{self.B}/shared-goal.md'
        other_handoff = f'{self.P}/handoff-1.md'
        self.put(b_goal, 'Goal body.', type='objective', status='hypothesis',
                 done_when='all tests pass', next='step 1')
        self.put(other_handoff, 'Other project handoff.', type='handoff',
                 status='hypothesis', objective='[[shared-goal]]')
        self.graph_index('bananaos')
        self.graph_index('peelosophy')

        gaps = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertIn(b_goal, gaps['objectives_without_checkpoint'])


class HubsTests(ExploreCase):
    def test_hubs_ranking_json_text_and_limit(self):
        hub, c, d = (f'{self.B}/{n}.md' for n in ('hub', 'c', 'd'))
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        x, y = f'{self.B}/x.md', f'{self.B}/y.md'
        self.put(a, 'To [[hub]].', status='hypothesis')
        self.put(b, 'To [[hub]].', status='hypothesis')
        self.put(hub, 'Hub to [[c]] and [[d]].', status='hypothesis', title='Hub Page')
        self.put(c, 'Cee body.', status='hypothesis')
        self.put(d, 'Dee body.', status='hypothesis')
        self.put(x, 'To [[y]].', status='hypothesis')
        self.put(y, 'Why body.', status='hypothesis')
        self.graph_index()

        data = self.uni_json('hubs', '--project', 'bananaos', '--json')
        self.assertEqual(data['project'], 'bananaos')
        self.assertEqual(data['total_nodes'], 7)
        hubs = data['hubs']
        # Degree-1 nodes with an incoming edge (c, d, y) outrank source-only
        # ones (a, b, x) under the (-degree, -in_degree, path) ordering.
        self.assertEqual([h['path'] for h in hubs], [hub, c, d, y, a, b, x])
        top = hubs[0]
        self.assertEqual((top['degree'], top['in_degree'], top['out_degree']), (4, 2, 2))
        self.assertEqual(top['title'], 'Hub Page')
        degrees = [h['degree'] for h in hubs]
        self.assertEqual(degrees, sorted(degrees, reverse=True))
        for h in hubs:
            self.assertEqual(h['degree'], h['in_degree'] + h['out_degree'])

        limited = self.uni_json('hubs', '--project', 'bananaos', '--limit', '2', '--json')
        self.assertEqual([h['path'] for h in limited['hubs']], [hub, c])

        text = self.uni_ok('hubs', '--project', 'bananaos').stdout
        self.assertIn('REFERENCE ONLY', text)
        self.assertIn(f'deg=4 (in=2, out=2) {hub}', text)

    def test_hubs_exclude_stale_by_default(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(f'{self.B}/old.md', 'Old to [[a]] and [[b]].', status='stale')
        self.graph_index()

        plain = self.uni_json('hubs', '--project', 'bananaos', '--json')
        self.assertEqual(plain['total_nodes'], 2)
        self.assertNotIn(f'{self.B}/old.md', [h['path'] for h in plain['hubs']])
        # b's degree counts only a (the stale edge is filtered out).
        self.assertEqual({h['path']: h['degree'] for h in plain['hubs']}, {a: 1, b: 1})

        stale = self.uni_json('hubs', '--project', 'bananaos', '--stale', '--json')
        self.assertEqual(stale['total_nodes'], 3)
        by_path = {h['path']: h for h in stale['hubs']}
        self.assertEqual(by_path[f'{self.B}/old.md']['degree'], 2)
        self.assertEqual(by_path[f'{self.B}/old.md']['out_degree'], 2)
        # b now has in-degree 2 (a and old), so it outranks old on the tie-break.
        self.assertEqual(stale['hubs'][0]['path'], b)
        self.assertEqual(by_path[b]['in_degree'], 2)


class IsolationTests(ExploreCase):
    def _fixture(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        s1 = f'{self.S}/shared-note.md'
        p1 = f'{self.P}/peelo-note.md'
        self.put(a, 'To [[b]], [[shared-note]] and [[projects/peelosophy/peelo-note]].',
                 status='hypothesis', title='Banana A')
        self.put(b, 'Bee to [[a]].', status='hypothesis')
        self.put(s1, 'Shared to [[projects/bananaos/a]].', status='hypothesis',
                 title='SharedOnlyTitle')
        self.put(p1, 'Peelo to [[projects/bananaos/a]].', status='hypothesis',
                 title='PeeloOnlyTitle')
        # Index every project: isolation must hold by scope, not by absence.
        self.graph_index('bananaos')
        self.graph_index('peelosophy')
        self.graph_index('shared')
        return a, b, s1, p1

    def test_no_other_project_or_shared_note_leaks_anywhere(self):
        a, b, s1, p1 = self._fixture()
        forbidden = (s1, p1, 'SharedOnlyTitle', 'PeeloOnlyTitle', 'shared-note',
                     'peelo-note')
        outs = []

        for cmd in ('neighbors', 'deps', 'impact'):
            outs.append(self.traverse(cmd, a, '--depth', '3')['nodes'])
            outs.append(self.uni_ok(cmd, a, '--project', 'bananaos',
                                    '--depth', '3').stdout)
        outs.append(json.dumps(self.traverse('neighbors', b, '--depth', '3')))
        outs.append(json.dumps(self.uni_json('hubs', '--project', 'bananaos', '--json')))
        outs.append(json.dumps(self.uni_json('gaps', '--project', 'bananaos', '--json')))
        outs.append(self.uni_ok('hubs', '--project', 'bananaos').stdout)
        outs.append(self.uni_ok('gaps', '--project', 'bananaos').stdout)
        outs.append(json.dumps(self.uni_json('status', '--project', 'bananaos', '--json')))
        outs.append(self.uni_ok('status', '--project', 'bananaos').stdout)
        outs.append(json.dumps(self.uni_json('path', a, b, '--project', 'bananaos',
                                             '--json')))
        blob = '\n'.join(str(o) for o in outs)
        for bad in forbidden:
            self.assertNotIn(bad, blob)

        # Scope positives: banana-only shape of every report.
        neigh = self.traverse('neighbors', a, '--depth', '3')
        self.assertEqual(self.node_ids(neigh), {a, b})
        self.assertEqual(self.triples(neigh), {(a, b, 'references'),
                                               (b, a, 'references')})
        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual((status['indexed_nodes'], status['eligible_notes']), (2, 2))
        gaps = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(gaps['total_nodes'], 2)
        # Cross-project references from a are unresolved *within* bananaos:
        # counted, but their targets' names are never disclosed.
        self.assertEqual(gaps['unresolved_links'],
                         [{'path': a, 'unresolved_count': 2}])
        hubs = self.uni_json('hubs', '--project', 'bananaos', '--json')
        self.assertEqual({h['path'] for h in hubs['hubs']}, {a, b})

        # Pathing to a foreign note is refused outright (no visible node here).
        for target in (s1, p1):
            r = self.uni('path', a, target, '--project', 'bananaos')
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertNotIn(target, r.stderr)
        # And exploring a foreign seed under bananaos is refused too.
        r = self.uni('neighbors', p1, '--project', 'bananaos')
        self.assertEqual(r.returncode, 2, r.stdout)


class SecretTests(ExploreCase):
    def test_secret_note_never_appears_in_any_command(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        secret = f'{self.B}/secret-note.md'
        self.put(a, 'To [[b]] and [[secret-note]].', status='hypothesis')
        self.put(b, 'Bee back [[a]].', status='hypothesis')
        self.put(secret, 'SECRET-BODY-SENTINEL to [[a]]. password: syntheticsecretvalue',
                 status='hypothesis', title='SecretLabelSentinel')
        self.graph_index()
        leaked = (secret, 'secret-note', 'SecretLabelSentinel',
                  'SECRET-BODY-SENTINEL', 'syntheticsecretvalue')
        outs = []

        for cmd in ('neighbors', 'deps', 'impact'):
            outs.append(json.dumps(self.traverse(cmd, a, '--depth', '3')))
            outs.append(self.uni_ok(cmd, a, '--project', 'bananaos', '--depth', '3').stdout)
        outs.append(json.dumps(self.uni_json('path', a, b, '--project', 'bananaos',
                                             '--json')))
        outs.append(json.dumps(self.uni_json('gaps', '--project', 'bananaos', '--json')))
        outs.append(json.dumps(self.uni_json('hubs', '--project', 'bananaos', '--json')))
        outs.append(json.dumps(self.uni_json('status', '--project', 'bananaos', '--json')))
        outs.append(self.uni_ok('gaps', '--project', 'bananaos').stdout)
        outs.append(self.uni_ok('hubs', '--project', 'bananaos').stdout)
        outs.append(self.uni_ok('status', '--project', 'bananaos').stdout)
        blob = '\n'.join(outs)
        for bad in leaked:
            self.assertNotIn(bad, blob)

        # Eligible/indexed counts exclude the secret entirely.
        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual((status['indexed_nodes'], status['eligible_notes']), (2, 2))
        gaps = self.uni_json('gaps', '--project', 'bananaos', '--json')
        self.assertEqual(gaps['total_nodes'], 2)
        # a's link to the hidden note is merely unresolved (count only).
        self.assertEqual(gaps['unresolved_links'],
                         [{'path': a, 'unresolved_count': 1}])
        neigh = self.traverse('neighbors', a, '--depth', '3')
        self.assertEqual(self.node_ids(neigh), {a, b})
        self.assertEqual(self.triples(neigh), {(a, b, 'references'),
                                               (b, a, 'references')})
        # One reverse hop from a reaches only b (the secret's edge is gone);
        # further reverse hops legitimately walk b's incoming edge from a.
        one = self.traverse('impact', a, '--depth', '1')
        self.assertEqual(self.triples(one), {(b, a, 'references')})
        impact = self.traverse('impact', a, '--depth', '3')
        self.assertEqual(self.node_ids(impact), {a, b})
        self.assertEqual(self.triples(impact), {(b, a, 'references'),
                                                (a, b, 'references')})

        # Addressing the secret directly is refused without echoing it back.
        for args in (('neighbors', secret), ('path', a, secret)):
            r = self.uni(*args, '--project', 'bananaos')
            self.assertEqual(r.returncode, 2, (args, r.stdout))
            for bad in leaked:
                self.assertNotIn(bad, r.stderr + r.stdout)


class FreshnessValidationTests(ExploreCase):
    def _seed(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        return a, b

    def test_missing_graph_index_refuses_every_exploration_command(self):
        a, b = self._seed()  # no graph-index at all
        cmds = (('neighbors', a), ('deps', a), ('impact', a),
                ('path', a, b), ('gaps',), ('hubs',))
        for cmd in cmds:
            r = self.uni(*cmd, '--project', 'bananaos')
            self.assertEqual(r.returncode, 2, (cmd, r.stdout))
            self.assertIn('Graph missing or out of date; run graph-index '
                          '--project bananaos', r.stderr)
            self.assertNotIn('Traceback', r.stderr)
        # Status is the exception: it reports the unenrolled/stale state.
        self.assertEqual(self.uni('status', '--project', 'bananaos').returncode, 0)

    def test_stale_graph_after_edit_refused_until_reindex(self):
        a, b = self._seed()
        self.graph_index()
        self.assertEqual(self.traverse('neighbors', a)['graph']['seed'], a)

        p = self.vault / b
        p.write_text(p.read_text() + '\nEdited since index, now [[a]].\n')
        for cmd in (('neighbors', a), ('deps', a), ('impact', a),
                    ('path', a, b), ('gaps',), ('hubs',)):
            r = self.uni(*cmd, '--project', 'bananaos')
            self.assertEqual(r.returncode, 2, (cmd, r.stdout))
            self.assertIn('Graph missing or out of date', r.stderr)

        self.graph_index()
        data = self.traverse('neighbors', a)
        self.assertIn((b, a, 'references'), self.triples(data))

    def test_new_note_also_stales_the_graph(self):
        a, b = self._seed()
        self.graph_index()
        self.put(f'{self.B}/c.md', 'Brand new.', status='hypothesis')
        r = self.uni('neighbors', a, '--project', 'bananaos')
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn('run graph-index --project bananaos', r.stderr)
        self.graph_index()
        self.assertEqual(self.uni('neighbors', a, '--project', 'bananaos').returncode, 0)

    def test_invalid_project_rejected_with_exit_2(self):
        a, b = self._seed()
        self.graph_index()
        bad = ('all', 'index', 'BAD SLUG', 'no/slash')
        for proj in bad:
            for cmd in (('neighbors', a), ('deps', a), ('impact', a),
                        ('path', a, b), ('gaps',), ('hubs',), ('map',)):
                r = self.uni(*cmd, '--project', proj)
                self.assertEqual(r.returncode, 2, (proj, cmd, r.stdout, r.stderr))
                self.assertNotIn('Traceback', r.stderr)
        # status: 'all' is the one valid non-slug; the rest are refused.
        self.assertEqual(self.uni('status', '--project', 'all').returncode, 0)
        for proj in ('index', 'BAD SLUG', 'no/slash'):
            r = self.uni('status', '--project', proj)
            self.assertEqual(r.returncode, 2, (proj, r.stdout))
            self.assertNotIn('Traceback', r.stderr)

    def test_invalid_bounds_rejected_with_exit_2(self):
        a, b = self._seed()
        self.graph_index()
        for args in (('neighbors', a, '--depth', '0'),
                     ('neighbors', a, '--depth', '4'),
                     ('deps', a, '--limit', '101'),
                     ('impact', a, '--budget', '0'),
                     ('path', a, b, '--max-depth', '0'),
                     ('path', a, b, '--max-depth', '5')):
            r = self.uni(*args, '--project', 'bananaos')
            self.assertEqual(r.returncode, 2, (args, r.stdout, r.stderr))
            self.assertNotIn('Traceback', r.stderr)


class MapTests(ExploreCase):
    def test_map_without_publish_indexes_but_publishes_nothing(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')

        out = self.uni_ok('map', '--project', 'bananaos').stdout
        self.assertIn('"project": "bananaos"', out)
        self.assertFalse(self.page_path().exists())
        self.assertFalse((self.uni_dir / 'index.html').exists())
        # ...but the graph was indexed, so exploration works (unenrolled).
        self.assertEqual(self.traverse('neighbors', a)['graph']['seed'], a)
        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status['enrolled']['state'], 'unenrolled')

    def test_map_publish_writes_private_offline_html_and_refreshes(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.put(c, 'Cee to [[a]].', status='hypothesis')

        self.uni_ok('map', '--project', 'bananaos', '--publish')
        html, data = self.page_data()
        self.assertEqual({n['id'] for n in data['nodes']}, {a, b, c})
        self.assertEqual({(l['source'], l['target']) for l in data['links']},
                         {(a, b), (c, a)})
        # Private and fully offline: no group/other access, no external refs.
        self.assertEqual(stat.S_IMODE(self.uni_dir.stat().st_mode) & 0o077, 0)
        for page in (self.page_path(), self.uni_dir / 'index.html'):
            self.assertEqual(stat.S_IMODE(page.stat().st_mode) & 0o077, 0, page)
            text = page.read_text(encoding='utf-8')
            self.assertIsNone(re.search(r'<script\b[^>]*\bsrc\s*=', text), page)
            self.assertIsNone(re.search(r'(?:src|href)\s*=\s*["\']?\s*https?://', text), page)
            self.assertIsNone(re.search(r'@import\b|url\(\s*["\']?\s*https?://', text), page)
        landing = re.search(r'<script id="data" type="application/json">(.*?)</script>',
                            (self.uni_dir / 'index.html').read_text(encoding='utf-8'), re.S)
        self.assertEqual(json.loads(landing.group(1)), {'projects': ['bananaos']})

        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status['enrolled']['unimatrix'], 'published')

        # Re-running map --publish refreshes after an edit (new edge appears).
        p = self.vault / b
        p.write_text(p.read_text() + '\nNow [[c]].\n')
        self.uni_ok('map', '--project', 'bananaos', '--publish')
        _, data = self.page_data()
        self.assertIn((b, c), {(l['source'], l['target']) for l in data['links']})

    def test_map_requires_single_project(self):
        self.put(f'{self.B}/a.md', 'Body.', status='hypothesis')
        for proj in ('all', 'index', 'BAD SLUG'):
            r = self.uni('map', '--project', proj, '--publish')
            self.assertEqual(r.returncode, 2, (proj, r.stdout))
            self.assertNotIn('Traceback', r.stderr)
            self.assertFalse(self.page_path(proj).exists())

    def test_incremental_refresh_flag_updates_stale_graph_and_respects_disable(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        # Without --refresh, unindexed graph fails closed.
        self.assertEqual(self.uni('hubs', '--project', 'bananaos').returncode, 2)
        # With --refresh, graph incrementally indexes without enrolling or publishing HTML.
        hubs = self.uni_json('hubs', '--project', 'bananaos', '--refresh', '--json')
        self.assertTrue(any(h['path'] == a for h in hubs['hubs']))
        self.assertFalse(self.page_path().exists())
        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status['enrolled']['state'], 'unenrolled')
        self.assertEqual(status['enrolled']['stale_notes'], 0)
        # New note stales the graph; --refresh picks up only the delta.
        self.put(c, 'Cee to [[b]].', status='hypothesis')
        self.assertEqual(self.uni('gaps', '--project', 'bananaos').returncode, 2)
        deps = self.uni_json('deps', c, '--project', 'bananaos', '--refresh', '--json')
        self.assertEqual([l['target'] for l in deps['links']], [b])
        # Explicitly disabled project MUST fail closed even with --refresh (never resurrects).
        self.uni_ok('map', '--project', 'bananaos', '--disable')
        r_dis = self.uni('hubs', '--project', 'bananaos', '--refresh')
        self.assertEqual(r_dis.returncode, 2)
        self.assertIn('disabled', r_dis.stderr.lower())
        status_dis = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status_dis['enrolled']['state'], 'disabled')

    def test_map_enroll_keeps_graph_fresh_without_html(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'To [[b]].', status='hypothesis')
        self.put(b, 'Bee body.', status='hypothesis')
        self.uni_ok('map', '--project', 'bananaos', '--enroll')
        self.assertFalse(self.page_path().exists())
        status = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status['enrolled']['state'], 'enrolled')
        self.assertEqual(status['enrolled']['unimatrix'], 'unpublished')
        # Adding a new note + running brain index reconciles graph-only enrollment automatically.
        c = f'{self.B}/c.md'
        self.put(c, 'Cee to [[a]].', status='hypothesis')
        self.ok('index')
        status2 = self.uni_json('status', '--project', 'bananaos', '--json')
        self.assertEqual(status2['enrolled']['stale_notes'], 0)
        # Plain query without --refresh now succeeds because graph stayed fresh automatically.
        deps = self.uni_json('deps', c, '--project', 'bananaos', '--json')
        self.assertEqual([l['target'] for l in deps['links']], [a])
        self.assertFalse(self.page_path().exists())


if __name__ == '__main__':
    unittest.main()
