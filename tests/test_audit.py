"""Exercise the actual CLI in disposable vaults, including separate writers."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


class Audit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cli = self.root / 'brain/brain.py'
        self.cli.parent.mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / 'brain/brain.py', self.cli)
        self.notes = self.root / 'vault/projects/bananaos'
        self.notes.mkdir(parents=True)
        self.cwd = self.root / 'demo-linux/ui/src'
        self.cwd.mkdir(parents=True)

    def call(self, *args):
        env = os.environ.copy()
        env.pop('BRAIN_PROJECT', None)
        return subprocess.check_output([sys.executable, self.cli, *args], cwd=self.cwd,
                                       env=env, text=True, timeout=10)

    def save(self, title, body, *args):
        return self.call('remember', '--project', 'bananaos', '--title', title, '--body', body,
                         '--status', 'verified', '--source', 'fixture', *args)

    def search(self, query, *args):
        return json.loads(self.call('search', query, '--project', 'bananaos', '--json', *args))['passages']

    def record(self, title, basis, rev, value, project='bananaos'):
        return self.save(title, 'Readout from the gauge.', '--project', project,
                         '--basis', basis, '--revision', rev, '--claim', 'intake.pressure',
                         '--value', value, '--source', 'lab log:7', '--observed', '2025-01-02')

    def test_cross_title_disagreement_survives_rebuild(self):
        self.record('North report', 'current', 'r1', '80 kPa')
        self.record('Independent review', 'current', 'r2', '93 kPa')
        self.record('Elsewhere', 'current', 'r2', '101 kPa', 'tools')
        self.call('index', '--full')
        # The other report need not match the query to invalidate certainty.
        self.assertEqual(self.search('North')[0]['status'], 'conflict')
        self.assertIn('conflict', self.call('resume'))
        self.assertIn('Effective status: conflict', self.call('show', 'north-report.md'))
        self.assertEqual(self.call('list', '--status', 'conflict').count('conflict'), 2)
        self.assertEqual(len(json.loads(self.call('doctor'))['conflicts']), 2)
        self.call('update', 'north-report.md', '--status', 'stale')
        self.assertEqual(self.search('intake.pressure')[0]['status'], 'verified')
        self.assertEqual(self.search('North', '--stale')[0]['observed'], '2025-01-02')
        self.assertIn('80 kPa', self.call('show', 'north-report.md'))

    def test_same_words_distinct_revision_scopes(self):
        for basis, rev, reading in [('checkout', 'r1', 'A'), ('checkout', 'r2', 'B'),
                                    ('historical', 'r1', 'C'), ('remote-release', 'r1', 'D')]:
            self.record('Gauge', basis, rev, reading)
        self.record('Gauge', 'checkout', 'r1', 'A')
        hits = self.search('intake.pressure')
        self.assertEqual(sorted(p['value'] for p in hits), list('ABCD'))
        self.assertTrue(all(p['status'] == 'verified' for p in hits))
        self.assertIn('remote-release@r1 as of 2025-01-02', self.call('search', 'Gauge'))
        self.record('Other meter', 'checkout', 'r1', 'E')
        hits = self.search('intake.pressure', '--expand')
        self.assertEqual(sorted(p['value'] for p in hits if p['status'] == 'conflict'), ['A', 'E'])

    def test_distinct_source_preserved_and_boundary_evidence(self):
        for source in ('report:1', 'report:2', 'report:2'):
            self.save('Meter', 'prefix needle ' + 'x' * 700, '--basis', 'checkout',
                      '--revision', 'r1', '--claim', 'meter.reading', '--value', '12',
                      '--source', source)
        notes = list(self.notes.glob('*.md'))
        self.assertEqual(len(notes), 2)
        self.assertTrue(any('report:2' in p.read_text() for p in notes))
        # A match followed by a long unbroken token must survive word trimming.
        self.save('Boundary', 'prefix needlepoint.' + 'x' * 700)
        self.assertIn('needlepoint', self.search('needlepoint', '--budget', '90')[0]['text'])

    def test_incomplete_provenance_is_not_verified(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.save('No source', 'test', '--basis', 'current', '--source', '')
        self.assertFalse(list(self.notes.glob('*.md')))
        self.record('Gauge', 'current', 'r1', 'A')
        p = self.notes / 'gauge.md'
        p.write_text(p.read_text().replace('2025-01-02', '9999-01-01'))
        self.assertEqual(self.search('Gauge')[0]['status'], 'unresolved')
        self.assertIn('incomplete provenance', self.call('resume'))
        self.assertEqual(json.loads(self.call('doctor'))['incomplete_provenance'],
                         ['projects/bananaos/gauge.md'])

    def test_nested_context_and_heading(self):
        (self.notes / 'overview.md').write_text('---\nproject: bananaos\n---\n# Overview\n\n## Winter roadmap\nShip skis first.\n')
        self.assertIn('Ship skis first', self.call('search', 'Winter roadmap'))
        self.assertEqual(self.search('???'), [])

    def test_nested_checkout_cold_readers(self):
        self.cwd = self.root / 'collective/demo-linux/ui'
        self.cwd.mkdir(parents=True)
        (self.notes / 'state.md').write_text('---\ntype: handoff\n---\nleafprojectfact\n')
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            outputs = list(pool.map(lambda _: self.call('resume'), range(6)))
        for out in outputs:
            self.assertIn('leafprojectfact', out)
            self.assertIn('project=bananaos', out)

    def test_restore_same_timestamp_and_snapshot(self):
        self.save('State', 'firstword')
        p = self.notes / 'state.md'
        before = p.stat()
        p.write_text(p.read_text().replace('firstword', 'laterword').replace('verified', 'stale'))
        os.utime(p, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertNotIn('laterword', self.call('resume', '--project', 'bananaos', '--no-reindex'))
        self.assertFalse(self.search('firstword', '--no-reindex'))
        self.assertFalse(self.search('firstword'))
        self.assertEqual(self.search('laterword', '--stale')[0]['status'], 'stale')

    def test_concurrent_versions_explicit_disagreement(self):
        bodies = [f'policy choice{i}' for i in range(6)]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda text: self.save('Policy', text), bodies + bodies))
        self.assertEqual(len(list(self.notes.glob('*.md'))), 6)
        self.call('index', '--full')
        hits = self.search('policy', '--expand')
        self.assertEqual({p['text'] for p in hits}, set(bodies))
        self.assertEqual({p['status'] for p in hits}, {'conflict'})
        self.assertIn('conflict', self.call('resume', '--project', 'bananaos'))
        self.assertIn('Effective status: conflict', self.call('show', 'projects/bananaos/policy.md'))
        self.assertEqual(self.call('list', '--status', 'conflict').count(' | conflict | '), 6)
        for p in sorted(self.notes.glob('*.md'))[1:]:
            self.call('update', str(p), '--status', 'stale')
        self.assertEqual([p['status'] for p in self.search('policy')], ['verified'])
        self.assertEqual(len(self.search('policy', '--stale')), 6)

    def test_preserve_editor_metadata_and_code_case(self):
        self.save('Build: recipe', 'make Foo')
        self.save('Build: recipe', 'make foo')
        self.assertEqual(len(list(self.notes.glob('*.md'))), 2)
        p = self.notes / 'build-recipe.md'
        original = p.read_text().replace('---\n', '---\naliases:\n  - My alias\n', 1)
        p.write_text(original)
        self.call('update', str(p), '--status', 'stale')
        self.assertIn('aliases:\n  - My alias\n', p.read_text())
        self.assertIn('title: "Build: recipe"', p.read_text())

    def test_resume_priorities(self):
        for i in range(9):
            self.save(f'Milestone {i}', f'report{i} ' + 'word ' * 220, '--type', 'handoff')
        self.save('Next', 'unblock qualification', '--type', 'task', '--status', 'unresolved')
        out = self.call('resume', '--project', 'bananaos', '--budget', '900')
        self.assertIn('report8', out)
        self.assertIn('unblock qualification', out)
        self.assertNotIn('report7', out)

    def test_editor_status_comment(self):
        self.save('Release', 'retiredversion')
        p = self.notes / 'release.md'
        p.write_text(p.read_text().replace('status: verified', 'status: "stale" # replaced'))
        self.assertFalse(self.search('retiredversion'))
        self.assertEqual(self.search('retiredversion', '--stale')[0]['status'], 'stale')

    def test_reserved_human_title_and_late_evidence(self):
        self.save('Overview', 'prefix ' * 180 + 'needlefact lives at the tail')
        hits = self.search('needlefact', '--budget', '120')
        self.assertIn('needlefact', hits[0]['text'])
        self.assertNotEqual(hits[0]['via'], 'human-fallback')

    def test_manual_exclusion(self):
        (self.notes / 'manual.md').write_text('---\nproject: bananaos\n---\npassword: syntheticfixture\n')
        self.assertFalse(self.search('syntheticfixture'))
        db = sqlite3.connect(self.root / 'index/brain.db')
        self.addCleanup(db.close)
        self.assertEqual(db.execute('SELECT count(*) FROM chunks').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
