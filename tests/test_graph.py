"""Project graph CLI: incremental extraction from Markdown, one-hop queries,
scope/trust filtering, budgets, and unchanged baseline search. Disposable
vaults, real CLI (harness copied from tests/test_gate.py via its Case)."""
import json
import os
import unittest
from pathlib import Path

from test_gate import Case

NODE_KEYS = {"id", "label", "file_type", "source_file", "status", "source",
             "basis", "revision", "observed", "claim", "value", "origin", "outcome"}
LINK_KEYS = {"source", "target", "relation", "confidence", "source_file",
             "source_location", "status"}


class GraphCase(Case):
    B = 'projects/bananaos'
    P = 'projects/peelosophy'

    def put(self, rel, body='Body text.', **meta):
        meta.setdefault('title', Path(rel).stem.replace('-', ' ').title())
        return self.note(rel, body, **meta)

    def fact_note(self, rel, body, **over):
        meta = dict(status='verified', source='lab log:7', basis='current',
                    revision='rev-1', observed='2026-01-01',
                    claim='firmware.version', value='16k')
        meta.update(over)
        return self.put(rel, body, **meta)

    def index(self, *args, project='bananaos'):
        out = json.loads(self.ok('graph-index', '--project', project, *args).stdout)
        self.assertIsInstance(out.get('changed'), int)
        return out

    def graph_raw(self, rel, *args, project='bananaos'):
        return self.run_cli('graph', rel, '--project', project, *args)

    def graph(self, rel='projects/bananaos/a.md', *args, project='bananaos'):
        r = self.graph_raw(rel, *args, '--json', project=project)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertIn('nodes', data)
        self.assertIn('links', data)
        return data

    def graph_text(self, rel, *args, project='bananaos'):
        r = self.graph_raw(rel, *args, project=project)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def denied(self, rel, *args, project='bananaos'):
        r = self.graph_raw(rel, *args, project=project)
        self.assertNotEqual(r.returncode, 0, (rel, r.stdout))
        self.assertNotIn('Traceback', r.stderr)
        return r

    @staticmethod
    def nodes(data):
        return {n['id']: n for n in data['nodes']}

    @staticmethod
    def triples(data, relation=None):
        return [(l['source'], l['target'], l['relation']) for l in data['links']
                if relation is None or l['relation'] == relation]

    @staticmethod
    def pairs(data, relation):
        return {frozenset((l['source'], l['target'])) for l in data['links']
                if l['relation'] == relation}

    def one_link(self, data, source, target, relation):
        hits = [l for l in data['links'] if l['source'] == source
                and l['target'] == target and l['relation'] == relation]
        self.assertEqual(len(hits), 1, hits)
        return hits[0]

    def assert_shape(self, data):
        for n in data['nodes']:
            self.assertTrue(NODE_KEYS <= set(n), n)
            self.assertTrue(n['id'].endswith('.md'))
            self.assertEqual(n['file_type'], 'document')
            self.assertEqual(n['source_file'], n['id'])
            self.assertTrue(n['label'])
            self.assertTrue(n['status'])
        for l in data['links']:
            self.assertTrue(LINK_KEYS <= set(l), l)
            self.assertIn(l['confidence'], ('EXTRACTED', 'INFERRED'))
            self.assertTrue(l['relation'])
            self.assertEqual(l['source_file'], l['source'])
            self.assertIn(l['source'], self.nodes(data))
            self.assertIn(l['target'], self.nodes(data))


class Indexing(GraphCase):
    def test_requires_current_index_then_counts_only_reextractions(self):
        for name in ('a', 'b', 'c'):
            self.put(f'{self.B}/{name}.md', f'{name} body.', status='hypothesis')
        self.put(f'{self.P}/other.md', 'Other project body.', status='hypothesis')
        a = f'{self.B}/a.md'

        self.denied(a)  # no graph-index yet: refuse rather than guess
        self.assertEqual(self.index()['changed'], 3)  # this project only
        self.assertEqual(self.index()['changed'], 0)

        os.utime(self.vault / a)  # touch without a content change
        self.assertEqual(self.index()['changed'], 0)

        p = self.vault / f'{self.B}/b.md'
        p.write_text(p.read_text() + '\nSee [[projects/bananaos/c]].\n')
        self.denied(a)  # an edit since graph-index makes queries stale
        self.assertEqual(self.index()['changed'], 1)
        self.assertIn((f'{self.B}/b.md', f'{self.B}/c.md', 'references'),
                      self.triples(self.graph(f'{self.B}/b.md')))
        self.assertEqual(self.index()['changed'], 0)

        q = self.vault / f'{self.P}/other.md'  # other-project edit: no re-extraction here
        q.write_text(q.read_text() + 'Changed elsewhere.\n')
        self.assertEqual(self.index()['changed'], 0)
        self.assertEqual(self.index('--full')['changed'], 3)

    def test_change_delete_and_rename_are_reflected_after_reindex(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, 'Links [[projects/bananaos/b]] and [[c]].', status='hypothesis')
        self.put(b, 'Back [[a]].', status='hypothesis')
        self.put(c, 'To a [[a]].', title='Gamma', status='hypothesis')
        self.index()
        self.assertEqual({b, c}, {t for s, t, _ in self.triples(self.graph(a)) if s == a})

        (self.vault / b).unlink()
        self.assertNotIn(b, self.nodes(self.graph(a)))  # immediate index invalidation
        self.index()
        data = self.graph(a)
        self.assertNotIn(b, self.nodes(data))
        self.assertFalse([t for t in self.triples(data) if b in t[:2]])

        c2 = f'{self.B}/c2.md'
        (self.vault / c).rename(self.vault / c2)
        self.denied(a)
        self.assertGreaterEqual(self.index()['changed'], 1)
        data = self.graph(a)
        self.assertNotIn(c, self.nodes(data))  # dangling stem link must not follow the rename
        self.assertNotIn((a, c2, 'references'), self.triples(data))
        self.assertIn((c2, a, 'references'), self.triples(data))
        self.assertEqual(set(self.nodes(self.graph(c2))), {c2, a})  # its own backlink, nothing from a
        self.denied(c)  # old path is gone

        p = self.vault / a
        p.write_text(p.read_text().replace('[[c]]', '[[c2]]'))
        self.index()
        self.assertIn((a, c2, 'references'), self.triples(self.graph(a)))
        self.assertEqual(self.index()['changed'], 0)

    def test_late_resolution_and_secret_transition_without_rewriting_source(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        self.put(a, 'See [[b.md#Heading|alias]].')
        self.index()
        self.assertEqual(self.triples(self.graph(a)), [])
        self.put(b, 'Evidence.')
        self.assertEqual(self.index()['changed'], 1)
        self.assertEqual(self.triples(self.graph(a)), [(a, b, 'references')])
        twin = self.put(f'{self.B}/nested/b.md', 'Another record.')
        self.assertEqual(self.index()['changed'], 1)
        self.assertEqual(self.triples(self.graph(a)), [])
        twin.unlink()
        self.assertEqual(self.triples(self.graph(a)), [(a, b, 'references')])
        self.put(b, 'password: syntheticsecretvalue')
        self.assertEqual(self.triples(self.graph(a, '--stale')), [])
        self.denied(b, '--stale')
        self.put(b, 'Restored clean evidence.')
        self.assertEqual(self.index()['changed'], 1)
        self.ok('index', '--full')
        self.denied(a)
        self.assertEqual(self.index()['changed'], 2)
        self.assertEqual(self.triples(self.graph(a)), [(a, b, 'references')])

    def test_rebuild_from_markdown_after_dropping_the_database(self):
        hub, x, y = (f'{self.B}/{n}.md' for n in ('hub', 'x', 'y'))
        goal, new = f'{self.B}/goal.md', f'{self.B}/new.md'
        t1, t2 = f'{self.B}/twin1.md', f'{self.B}/twin2.md'
        rels = [hub, x, y, goal, new, t1, t2]
        self.put(hub, 'Hub links [[x]] and [[projects/bananaos/y|Why]].', status='hypothesis')
        self.put(x, 'Ex body.', status='hypothesis')
        self.put(y, 'Why body.', status='hypothesis')
        self.put(goal, 'Goal body.', type='objective', status='unresolved')
        self.put(new, 'New body.', status='hypothesis',
                 supersedes='"[[projects/bananaos/x]]"',
                 objective='"[[projects/bananaos/goal]]"')
        self.fact_note(t1, 'Twin one.')
        self.fact_note(t2, 'Twin two.')
        self.assertEqual(self.index('--full')['changed'], len(rels))

        before_hub = self.graph(hub)
        before_twin = self.graph(t1, *('--discover',))
        self.assertEqual(self.graph_raw(hub, *('--json',)).stdout,
                         self.graph_raw(hub, *('--json',)).stdout)  # deterministic bytes

        db = self.root / 'index' / 'brain.db'
        for suffix in ('', '-wal', '-shm'):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        self.denied(hub)
        self.assertEqual(self.index('--full')['changed'], len(rels))

        after_hub = self.graph(hub)
        self.assertEqual(before_hub['nodes'], after_hub['nodes'])
        self.assertEqual(before_hub['links'], after_hub['links'])  # same order, same locations
        self.assertEqual(before_twin['links'], self.graph(t1, *('--discover',))['links'])


class Links(GraphCase):
    def test_one_hop_wikilink_forms_alias_anchor_stem_and_dedupe(self):
        a = f'{self.B}/a.md'
        t = {n: f'{self.B}/{n}.md' for n in ('t1', 't2', 't3', 't4', 'chain')}
        self.put(a, 'See [[projects/bananaos/t1]], [[projects/bananaos/t2#Levels|the levels]], '
                    '[[t3]], [[t3|again]], [[projects/bananaos/t3#Top]], [[t4|fourth]], '
                    'and [[missing-note]].', status='hypothesis', title='Alpha Page')
        for rel in t.values():
            self.put(rel, 'Target body.', status='hypothesis')
        (self.vault / t['t1']).write_text(
            (self.vault / t['t1']).read_text().replace('Target body.', 'Back [[a]] on to [[chain]].'))
        self.index()

        data = self.graph(a)
        self.assert_shape(data)
        self.assertEqual(set(self.nodes(data)), {a, t['t1'], t['t2'], t['t3'], t['t4']})
        for target in (t['t1'], t['t2'], t['t3'], t['t4']):
            link = self.one_link(data, a, target, 'references')  # t3 once despite 3 forms
            self.assertEqual((link['confidence'], link['status']), ('EXTRACTED', 'unverified'))
        self.assertIn((t['t1'], a, 'references'), self.triples(data))
        self.assertNotIn(t['chain'], self.nodes(data))  # two hops away: excluded
        node = self.nodes(data)[a]
        self.assertEqual((node['label'], node['status']), ('Alpha Page', 'hypothesis'))

        data = self.graph(t['t3'])  # one hop the other way: only a, nothing beyond it
        self.assertEqual(set(self.nodes(data)), {a, t['t3']})
        self.assertIn(a, self.graph_text(a))  # text mode names the neighbourhood
        self.assertIn(t['t3'], self.graph_text(a))

    def test_code_and_escaped_examples_are_not_links(self):
        a, b, c = (f'{self.B}/{n}.md' for n in ('a', 'b', 'c'))
        self.put(a, r"""Example `[[b]]` and \[[b]].
```md
[[b]]
```
Real [[c]].""")
        self.put(b)
        self.put(c)
        self.index()
        data = self.graph(a)
        self.assertEqual(self.triples(data), [(a, c, 'references')])
        self.assertEqual(data['links'][0]['source_location'], 'L9')

    def test_frontmatter_supersedes_and_objective_are_extracted_unverified(self):
        old, goal, new, stem = (f'{self.B}/{n}.md' for n in ('old', 'goal', 'new', 'stem-note'))
        self.put(old, 'Old body.', status='hypothesis')
        self.put(goal, 'Goal body.', type='objective', status='unresolved')
        self.put(new, 'New body without wikilinks.', status='hypothesis',
                 supersedes='"[[projects/bananaos/old]]"',
                 objective='"[[projects/bananaos/goal]]"')
        self.put(stem, 'Stem body.', status='hypothesis', supersedes='"[[old]]"')
        self.index()

        data = self.graph(new)
        self.assert_shape(data)
        for target, relation in ((old, 'supersedes'), (goal, 'objective')):
            link = self.one_link(data, new, target, relation)
            self.assertEqual((link['confidence'], link['status']), ('EXTRACTED', 'unverified'))
        self.assertFalse([l for l in data['links'] if l['relation'] == 'references'])
        self.assertIn((new, old, 'supersedes'), self.triples(self.graph(old)))
        self.assertIn((stem, old, 'supersedes'), self.triples(self.graph(stem)))  # bare stem form

    def test_ambiguous_stems_never_resolve_but_paths_do(self):
        a, b, c, d = (f'{self.B}/{n}.md' for n in ('linker-a', 'linker-b', 'linker-c', 'linker-d'))
        over_b = f'{self.B}/overview.md'
        self.put(over_b, 'Banana overview.', status='hypothesis', title='Banana Overview')
        self.put(f'{self.P}/overview.md', 'Peelo overview.', status='hypothesis', title='Peelo Overview')
        g1, g2 = f'{self.B}/deep-one/guide.md', f'{self.B}/deep-two/guide.md'
        self.put(g1, 'Guide one.', status='hypothesis', title='Guide One')
        self.put(g2, 'Guide two.', status='hypothesis', title='Guide Two')
        self.put(a, 'Bare [[overview]] link.', status='hypothesis')
        self.put(b, 'Path [[projects/bananaos/overview|Banana]] link.', status='hypothesis')
        self.put(c, 'Cross [[projects/peelosophy/overview]] link.', status='hypothesis')
        self.put(d, 'Bare [[guide]] and [[deep-one/guide]].', status='hypothesis')
        self.index()

        self.assertEqual(set(self.nodes(self.graph(a))), {a, over_b})  # unique within this scope
        self.assertEqual(self.triples(self.graph(b)), [(b, over_b, 'references')])
        self.assertEqual(set(self.nodes(self.graph(c))), {c})  # other project: out of scope
        self.assertEqual(self.triples(self.graph(d)), [(d, g1, 'references')])  # in-project ambiguity

    def test_discover_adds_only_shared_nonempty_evidence_claims(self):
        d = {n: f'{self.B}/{n}.md' for n in
             ('d1', 'd2', 'd3', 'd4', 'd5', 'd6', 'd7', 'd8')}
        self.fact_note(d['d1'], 'One.', claim='pump.pressure', value='80')
        self.fact_note(d['d2'], 'Two.', claim='pump.pressure', value='81')
        self.fact_note(d['d3'], 'Three.', claim='pump.pressure', value='82',
                       basis='historical', revision='rev-0')
        self.fact_note(d['d4'], 'Four.', claim='pump.speed', value='80')
        self.put(d['d5'], 'Five, no claim at all.', status='hypothesis')
        self.put(d['d6'], 'Six, claim only, incomplete evidence.', status='hypothesis',
                 claim='pump.pressure')
        self.fact_note(d['d7'], 'Seven, stale.', claim='pump.pressure', value='80',
                       status='stale')
        self.fact_note(d['d8'], 'Eight. password: syntheticsecretvalue',
                       claim='pump.pressure', value='80')
        self.put(f'{self.P}/twin.md', 'Elsewhere.', status='hypothesis',
                 basis='current', revision='rev-1', observed='2026-01-01',
                 claim='pump.pressure', value='80', source='lab log:7')
        self.index()

        mine = {d['d1'], d['d2'], d['d3']}
        plain = self.graph(d['d1'])
        self.assertFalse(self.pairs(plain, 'same_claim'))  # discovery is opt-in
        found = self.graph(d['d1'], *('--discover',))
        self.assert_shape(found)
        found_pairs = self.pairs(found, 'same_claim')
        self.assertTrue({frozenset((d['d1'], d['d2'])), frozenset((d['d1'], d['d3']))} <= found_pairs)
        self.assertTrue(all(pair <= mine for pair in found_pairs))
        self.assertEqual(set(self.nodes(found)), mine)  # no d4/d5/d6, stale d7, secret d8, other project
        for l in found['links']:
            self.assertEqual((l['confidence'], l['status']), ('INFERRED', 'hypothesis'))

        with_stale = self.graph(d['d1'], *('--discover', '--stale'))
        self.assertIn(d['d7'], self.nodes(with_stale))
        self.assertNotIn(d['d8'], self.nodes(with_stale))  # secrets stay out even then
        self.assertNotIn('syntheticsecretvalue', json.dumps(with_stale))
        self.assertEqual(self.pairs(self.graph(d['d4'], *('--discover',)), 'same_claim'), set())


class ScopeTrust(GraphCase):
    def test_strict_single_project_never_shared_or_other(self):
        a, b = f'{self.B}/a.md', f'{self.B}/b.md'
        shared, p = 'shared/shared-note.md', f'{self.P}/p.md'
        self.put(a, 'In [[b]], plus [[shared-note]] and [[projects/peelosophy/p]].',
                 status='hypothesis')
        self.put(b, 'Bee.', status='hypothesis')
        self.put(shared, 'Shared backlink [[projects/bananaos/a]].', status='hypothesis')
        self.put('shared/foreign.md', 'Outside [[a]].', project='bananaos')
        self.put(p, 'Peelo backlink [[projects/bananaos/a]].', status='hypothesis')

        self.assertEqual(self.index()['changed'], 2)  # banana notes only
        data = self.graph(a)
        self.assert_shape(data)
        self.assertEqual(set(self.nodes(data)), {a, b})
        self.assertEqual(self.triples(data), [(a, b, 'references')])
        self.denied(shared)  # right note, wrong project scope
        self.denied(a, project='peelosophy')
        self.denied(f'{self.B}/missing.md')

    def test_stale_excluded_unless_asked_and_secrets_always(self):
        a, live, stale, secret = (f'{self.B}/{n}.md' for n in ('a', 'live', 'stale', 'secret'))
        self.put(a, 'To [[live]], [[stale]] and [[secret]].', status='hypothesis')
        self.put(live, 'Live body.', status='hypothesis')
        self.put(stale, 'Stale body linking [[a]].', status='stale')
        self.put(secret, 'Secret [[a]] password: syntheticsecretvalue.', status='hypothesis')
        self.index()

        data = self.graph(a)
        self.assertEqual(set(self.nodes(data)), {a, live})
        wide = self.graph(a, *('--stale',))
        self.assertEqual(set(self.nodes(wide)), {a, live, stale})
        self.assertEqual(self.nodes(wide)[stale]['status'], 'stale')
        for rel in (live, stale):
            self.assertIn((a, rel, 'references'), self.triples(wide))
        self.assertIn((stale, a, 'references'), self.triples(wide))
        for out in (json.dumps(wide), self.graph_text(a, *('--stale',))):
            self.assertNotIn(secret, out)
            self.assertNotIn('syntheticsecretvalue', out)

    def test_provenance_effective_status_and_no_promotion(self):
        hub = f'{self.B}/hub.md'
        v1, v2, ext, inc, plain = (f'{self.B}/{n}.md' for n in ('v1', 'v2', 'ext', 'inc', 'plain'))
        c1, c2 = f'{self.B}/conf1.md', f'{self.B}/conf2.md'
        self.put(hub, 'hubword links [[v1]], [[ext]], [[inc]], [[plain]], [[conf1]], [[conf2]].',
                 status='hypothesis')
        self.fact_note(v1, 'Verified one.', origin='observed', outcome='supported')
        self.fact_note(v2, 'Verified twin.', origin='observed')
        self.fact_note(ext, 'External claim.', origin='external', source='https://example.org/t/9',
                       claim='radio.mode', value='auto')
        self.put(inc, 'Incomplete provenance.', status='verified', source='lab log:7',
                 basis='current')
        self.put(plain, 'Plain hypothesis.', status='hypothesis')
        self.fact_note(c1, 'Conflict one.', claim='clock.rate', value='20', origin='observed')
        self.fact_note(c2, 'Conflict two.', claim='clock.rate', value='21', origin='observed')

        def statuses():
            return {p['path']: p['status'] for p in self.search('hubword', '--project', 'bananaos')}

        before_status = statuses()
        before_bytes = {r: (self.vault / r).read_bytes() for r in (v1, ext)}
        self.index()
        data = self.graph(hub)
        self.assert_shape(data)
        nodes = self.nodes(data)
        self.assertEqual(nodes[v1]['status'], 'verified')
        for key, want in (('source', 'lab log:7'), ('basis', 'current'), ('revision', 'rev-1'),
                          ('observed', '2026-01-01'), ('claim', 'firmware.version'),
                          ('value', '16k'), ('origin', 'observed'), ('outcome', 'supported')):
            self.assertEqual(nodes[v1][key], want, key)
        self.assertEqual((nodes[ext]['status'], nodes[ext]['origin']), ('hypothesis', 'external'))
        self.assertEqual((nodes[inc]['basis'], nodes[inc]['claim'], nodes[inc]['status']),
                         ('incomplete', '', 'unresolved'))
        self.assertEqual((nodes[plain]['basis'], nodes[plain]['claim'], nodes[plain]['status']),
                         ('', '', 'hypothesis'))
        self.assertEqual((nodes[c1]['status'], nodes[c1]['value']), ('conflict', '20'))
        self.assertEqual((nodes[c2]['status'], nodes[c2]['value']), ('conflict', '21'))

        link = self.one_link(data, hub, ext, 'references')  # explicit links never verify anyone
        self.assertEqual((link['confidence'], link['status']), ('EXTRACTED', 'unverified'))
        twins = self.graph(v1, *('--discover',))  # discovered links stay hypothesis too
        twin_link = [l for l in twins['links'] if l['relation'] == 'same_claim'][0]
        self.assertEqual((twin_link['confidence'], twin_link['status']), ('INFERRED', 'hypothesis'))
        self.assertEqual(self.nodes(twins)[v1]['status'], 'verified')

        self.assertEqual({r: (self.vault / r).read_bytes() for r in before_bytes}, before_bytes)
        self.assertEqual(statuses(), before_status)  # graph work rewrote no statuses


class Budgets(GraphCase):
    def neighbours(self):
        hub = f'{self.B}/hub.md'
        outs = [f'{self.B}/edge{n:02d}.md' for n in range(1, 7)]
        ins = [f'{self.B}/in{n:02d}.md' for n in (1, 2)]
        self.put(hub, ' '.join(f'[[{Path(r).stem}]]' for r in outs), status='hypothesis')
        for rel in outs:
            self.put(rel, 'Out neighbour.', status='hypothesis')
        for rel in ins:
            self.put(rel, f'In neighbour [[{hub}]].', status='hypothesis')
        self.index()
        return hub, outs + ins

    def test_limit_counts_edges_and_json_ignores_budget(self):
        hub, neigh = self.neighbours()
        self.assertEqual(len(self.graph(hub)['links']), 8)
        limited = self.graph(hub, *('--limit', '3'))
        self.assertEqual(len(limited['links']), 3)
        self.assertIn(hub, self.nodes(limited))
        self.assertEqual([l['source'] + '>' + l['target'] for l in limited['links']],
                         [l['source'] + '>' + l['target'] for l in
                          self.graph(hub, *('--limit', '3'))['links']])
        zero = self.graph(hub, *('--limit', '0'))
        self.assertEqual(zero['links'], [])
        self.assertIn(hub, self.nodes(zero))
        self.assertEqual(len(self.graph(hub, *('--budget', '1'))['links']), 8)  # machine export exempt
        self.assertEqual(len(self.graph(hub, *('--budget', '1', '--limit', '2'))['links']), 2)

        text = self.graph_text(hub, *('--limit', '3'))
        self.assertLessEqual(sum(r in text for r in neigh), 3)

    def test_progressive_budgets_cap_whole_text_and_grow(self):
        hub, neigh = self.neighbours()
        outs = []
        for budget in (10, 25, 60, 150, 600, 5000):
            out = self.graph_text(hub, *('--budget', str(budget)))
            self.assertLessEqual(len(out), 4 * budget + 4, budget)  # estimated chars/4, whole text
            outs.append(out)
        self.assertEqual([len(o) for o in outs], sorted(len(o) for o in outs))
        self.assertLess(sum(r in outs[0] for r in neigh), len(neigh))
        self.assertTrue(all(r in outs[-1] for r in neigh))


    def test_invalid_limits_and_project(self):
        hub, _ = self.neighbours()
        for args in (('--limit', '-1'), ('--limit', '101'), ('--budget', '0'), ('--validate',)):
            self.denied(hub, *args)
        self.denied(hub, project='all')
        self.assertNotEqual(self.run_cli('graph-index', '--project', 'all').returncode, 0)


class Baseline(GraphCase):
    def test_search_and_expand_unchanged_by_graph_and_discovery(self):
        a, b, g = (f'{self.B}/{n}.md' for n in ('alpha', 'beta', 'gamma'))
        self.put(a, 'Alpha body zalphaunique.', status='hypothesis')
        self.fact_note(b, 'Beta body zbetaunique links [[projects/bananaos/alpha]].',
                       claim='screen.mode', value='off', origin='observed')
        self.fact_note(g, 'Gamma body zgammmaunique.', claim='screen.mode', value='on',
                       origin='observed')

        def snapshot():
            return [(p['path'], p['status'], p['text'])
                    for p in self.search('zalphaunique', '--project', 'bananaos')]

        before = snapshot()
        self.assertEqual([r[0] for r in before], [a])
        self.index()
        self.graph(a, *('--discover',))
        self.graph(b)
        self.assertEqual(snapshot(), before)

        expanded = {p['path'] for p in self.search('zalphaunique', '--expand', '--project', 'bananaos')}
        self.assertIn(b, expanded)      # real wikilink backlink still expands
        self.assertNotIn(g, expanded)   # a discovered same-claim link was not persisted as one

        p = self.vault / a  # graph goes stale on edit; baseline search catches up by itself
        p.write_text(p.read_text() + '\nNow zgammadelta with [[projects/bananaos/gamma]].\n')
        self.denied(a)
        self.assertEqual([h['path'] for h in self.search('zgammadelta', '--project', 'bananaos')], [a])
        self.index()
        self.assertIn((a, g, 'references'), self.triples(self.graph(a)))


if __name__ == '__main__':
    unittest.main()
