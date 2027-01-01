"""What may enter the vault, and what can be recovered after an edit. Disposable vaults, real CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.mapped = self.root / 'demo-linux/ui'
        self.unmapped = self.root / 'fresh-idea'
        for d in (self.mapped, self.unmapped, self.root / 'brain'): d.mkdir(parents=True)
        shutil.copy(Path(__file__).resolve().parents[1] / 'brain/brain.py', self.root / 'brain/brain.py')

    def run_cli(self, *args, cwd=None, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith(('BRAIN_', 'GIT_'))}
        return subprocess.run([sys.executable, self.root / 'brain/brain.py', *args], cwd=cwd or self.mapped,
                              env={**base, **env}, text=True, capture_output=True, timeout=20)

    def ok(self, *args, **kw):
        r = self.run_cli(*args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def save(self, title, body, *args, **kw):
        return self.ok('remember', '--title', title, '--body', body, *args, **kw)

    def search(self, query, *args, **kw):
        return json.loads(self.ok('search', query, '--json', *args, **kw).stdout)['passages']

    def note(self, rel, body='Body text.', **meta):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('---\n' + ''.join(f'{k}: {v}\n' for k, v in meta.items()) + '---\n\n' + body + '\n')
        return p


class History(Case):
    rel = 'projects/bananaos/gauge.md'

    def git(self, *args):
        return subprocess.run(['git', '--git-dir', self.vault / '.brain/history.git', *args],
                              capture_output=True, timeout=10)

    def versions(self, rel):
        revs = self.git('log', '--format=%H', '--', rel).stdout.decode().split()
        return [r.stdout for r in (self.git('show', f'{v}:{rel}') for v in revs) if r.returncode == 0]

    def test_every_edit_recoverable_with_reason(self):
        self.save('Gauge', 'Reads 80 kPa.')
        first = (self.vault / self.rel).read_bytes()
        self.ok('update', self.rel, '--status', 'stale', '--reason', 'replaced by lab log 9')
        self.assertEqual(self.versions(self.rel), [(self.vault / self.rel).read_bytes(), first])
        self.assertIn(b'replaced by lab log 9', self.git('log', '-1', '--format=%B').stdout)

    def test_external_edits_and_deletions_captured_byte_for_byte(self):
        self.save('Gauge', 'Reads 80 kPa.')
        p = self.vault / self.rel
        edited = p.read_bytes().replace(b'\n', b'\r\n') + b'Edited in Obsidian. \r\n'
        p.write_bytes(edited)
        (self.vault / '.gitattributes').write_text('* text eol=lf\n')
        odd = self.note('projects/bananaos/caf\u00e9 "a" b.md')
        self.ok('update', self.rel, '--status', 'stale')
        self.assertIn(edited, self.versions(self.rel))
        self.assertEqual(self.versions(str(odd.relative_to(self.vault))), [odd.read_bytes()])
        p.unlink()
        self.save('Other', 'Something else.')
        self.assertNotIn(self.rel.encode(), self.git('ls-tree', '-r', '--name-only', 'main').stdout)
        self.assertIn(edited, self.versions(self.rel))

    def test_secret_never_enters_history(self):
        self.save('Gauge', 'Reads 80 kPa.')
        clean = (self.vault / self.rel).read_bytes()
        with (self.vault / self.rel).open('a') as f: f.write('password: syntheticfixture\n')
        self.note('projects/bananaos/leak.md', 'token: syntheticfixture')
        r = self.save('Other', 'Something else.')
        self.assertIn('2 note(s)', r.stderr)
        objects = self.git('cat-file', '--batch-all-objects', '--batch').stdout
        self.assertNotIn(b'syntheticfixture', objects)
        self.assertEqual(self.versions(self.rel), [clean])
        self.assertEqual(self.git('show', f'main:{self.rel}').stdout, clean)
        r = self.run_cli('update', self.rel, '--status', 'stale', '--reason', 'password: syntheticfixture')
        self.assertEqual(r.returncode, 2)

    def test_caller_git_environment_is_ignored(self):
        other = self.root / 'other.git'
        subprocess.run(['git', 'init', '-q', '--bare', other], check=True)
        self.save('Gauge', 'Reads 80 kPa.', GIT_DIR=str(other), GIT_WORK_TREE=str(self.root))
        self.assertEqual(len(self.versions(self.rel)), 1)
        self.assertEqual(list((other / 'refs/heads').iterdir()), [])

    def test_update_refused_when_old_version_cannot_be_kept(self):
        self.save('Gauge', 'Reads 80 kPa.')
        p = self.vault / self.rel
        p.write_text(p.read_text() + 'Unsaved evidence.\n')
        before = p.read_bytes()
        (self.root / 'bin').mkdir()
        r = self.run_cli('update', self.rel, '--status', 'stale', PATH=str(self.root / 'bin'))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(p.read_bytes(), before)
        r = self.save('Other', 'Adds a file, loses nothing.', PATH=str(self.root / 'bin'))
        self.assertIn('history', r.stderr)
        self.assertEqual(json.loads(self.ok('doctor').stdout)['history']['pending'],
                         [self.rel, 'projects/bananaos/other.md'])

    def test_concurrent_writers_all_recorded(self):
        procs = [subprocess.Popen([sys.executable, self.root / 'brain/brain.py', 'remember', '--title', f'N{i}',
                                   '--body', f'body {i}'], cwd=self.mapped, stdout=subprocess.DEVNULL) for i in range(6)]
        self.assertEqual([p.wait(30) for p in procs], [0] * 6)
        self.assertEqual(len(self.git('ls-tree', '-r', '--name-only', 'main').stdout.split()), 6)
        self.assertEqual(json.loads(self.ok('doctor').stdout)['history']['pending'], [])


class Evidence(Case):
    def test_unsourced_verified_becomes_hypothesis(self):
        for i, src in enumerate(([], ['--source', '  '], ['--source', 'omp-agent'])):
            r = self.save(f'Claim {i}', f'Pump {i} is quiet.', '--status', 'verified', *src)
            self.assertIn('hypothesis', r.stderr)
            self.assertEqual(self.search(f'Claim {i}')[0]['status'], 'hypothesis')
        r = self.save('Sourced', 'Valve is brass.', '--status', 'verified', '--source', 'lab log:7')
        self.assertEqual(r.stderr, '')
        self.assertEqual(self.search('Valve brass')[0]['status'], 'verified')

    def test_update_cannot_bypass_the_gate(self):
        self.save('Claim', 'Pump is quiet.')
        rel = 'projects/bananaos/claim.md'
        before = (self.vault / rel).read_bytes()
        self.assertEqual(self.run_cli('update', rel, '--status', 'verified').returncode, 2)
        self.assertEqual((self.vault / rel).read_bytes(), before)
        self.assertEqual(self.run_cli('update', rel, '--source', 'token: syntheticfixture').returncode, 2)
        self.ok('update', rel, '--status', 'verified', '--source', 'lab log:7')
        self.assertEqual(self.search('Pump')[0]['status'], 'verified')
        self.assertIn('source: "lab log:7"', (self.vault / rel).read_text())

    def test_existing_notes_listed_not_reclassified(self):
        p = self.note('projects/bananaos/old.md', 'Legacy pump.', title='Old', status='verified', source='omp-agent')
        before = p.read_bytes()
        self.assertEqual(json.loads(self.ok('doctor').stdout)['unsourced_verified'], ['projects/bananaos/old.md'])
        self.assertEqual(self.search('Legacy pump')[0]['status'], 'verified')
        self.assertEqual(p.read_bytes(), before)
        self.ok('update', 'projects/bananaos/old.md', '--title', 'Older')


class Traits(Case):
    def test_failed_experiment_is_verified_and_labelled(self):
        self.save('Zinc plating', 'Plating flaked.', '--type', 'experiment', '--status', 'verified',
                  '--source', 'log:3', '--outcome', 'refuted', '--origin', 'observed')
        p = self.search('plating')[0]
        self.assertEqual((p['status'], p['outcome'], p['origin']), ('verified', 'refuted', 'observed'))
        for out in (self.ok('search', 'plating'), self.ok('resume'), self.ok('list')):
            self.assertIn('outcome: refuted', out.stdout)
        self.assertEqual(self.run_cli('remember', '--title', 'X', '--body', 'y', '--type', 'decision',
                                      '--outcome', 'refuted').returncode, 2)

    def test_external_claim_needs_checking_first(self):
        r = self.save('Forum tip', 'Copper cures hum.', '--status', 'verified', '--origin', 'external',
                      '--source', 'https://example.org/t/1')
        self.assertIn('hypothesis', r.stderr)
        rel = 'projects/bananaos/forum-tip.md'
        self.assertEqual(self.run_cli('update', rel, '--status', 'verified').returncode, 2)
        self.ok('update', rel, '--status', 'verified', '--origin', 'observed', '--source', 'log:4')
        self.assertEqual(self.search('Copper')[0]['status'], 'verified')
        self.assertEqual(self.run_cli('update', rel, '--origin', 'external').returncode, 2)

    def test_hand_edited_external_never_reads_as_verified(self):
        self.note('projects/bananaos/web.md', 'Copper cures hum.', title='Web', status='verified',
                  origin='external  # forum', source='x')
        self.assertEqual(self.search('Copper')[0]['status'], 'hypothesis')

    def test_external_ranks_below_own_hypothesis(self):
        for name, origin in (('a', 'external'), ('b', 'observed')):
            self.note(f'projects/bananaos/{name}.md', 'Copper cures hum.', title='Tip ' + name,
                      status='hypothesis', origin=origin, updated='2026-01-01')
        self.assertEqual([p['origin'] for p in self.search('Copper')], ['observed', 'external'])

    def test_missing_or_invalid_reads_unknown_and_differing_outcome_is_kept(self):
        self.note('projects/bananaos/odd.md', 'Copper hum.', title='Odd', outcome='great')
        self.assertNotIn('outcome', self.search('Copper')[0])
        for outcome in ('supported', 'refuted', 'refuted'):
            self.save('Trial', 'Ran the pump.', '--type', 'experiment', '--outcome', outcome)
        hits = self.search('pump')
        self.assertEqual(sorted(p['outcome'] for p in hits), ['refuted', 'supported'])
        self.assertEqual({p['status'] for p in hits}, {'conflict'})

    def test_index_from_previous_version_upgrades(self):
        self.note('projects/bananaos/x.md', 'Copper hum.', title='X', type='experiment', outcome='refuted')
        self.ok('index')
        import sqlite3
        db = sqlite3.connect(self.root / 'index/brain.db')
        db.execute('DROP TABLE traits'); db.commit(); db.close()
        self.assertEqual(self.search('Copper')[0]['outcome'], 'refuted')


class Triage(Case):
    base = ('Enabling zram swap on the RG DS reduced emulator stutter in the DraStic benchmark, '
            'and the improvement of 30 ms reproduced across three separate measured runs.')

    def setUp(self):
        super().setUp()
        self.save('Zram swap', self.base, '--type', 'experiment', '--outcome', 'supported')

    def triage(self, body, *args, title='Zram swap'):
        out = json.loads(self.ok('triage', '--title', title, '--body', body, *args).stdout)
        return out['verdict'].split(':')[0], out

    def test_only_identical_text_is_a_duplicate(self):
        self.assertEqual(self.triage(self.base.replace(', ', ',\n  '))[0], 'skip-duplicate')
        self.assertEqual(self.triage(self.base, title='Another heading')[0], 'skip-duplicate')
        self.assertEqual(self.triage(self.base.replace('separate', 'distinct'))[0], 'update-existing')
        self.assertEqual(self.triage(self.base.replace('DraStic', 'drastic'))[0], 'update-existing')

    def test_contradictions_go_to_review_with_both_texts(self):
        for new in (self.base.replace('reduced', 'has not reduced'),
                    self.base.replace('reduced', "didn't reduce"),
                    self.base.replace('reduced', 'failed to reduce'),
                    self.base.replace('reproduced', 'never reproduced'),
                    self.base.replace('30 ms', '90 ms'),
                    'zram swap on the RG DS never reduced emulator stutter'):
            verdict, out = self.triage(new)
            self.assertEqual(verdict, 'review-conflict', new)
            self.assertIn('30 ms', out['conflict']['existing'])
            self.assertEqual(out['conflict']['candidate'], new)
            self.assertTrue(out['conflict']['differs'])

    def test_outcome_and_title_can_contradict_identical_text(self):
        self.assertEqual(self.triage(self.base, '--outcome', 'refuted')[0], 'review-conflict')
        self.assertEqual(self.triage(self.base, '--outcome', 'supported')[0], 'skip-duplicate')
        self.assertEqual(self.triage(self.base, title='No zram swap')[0], 'review-conflict')

    def test_added_detail_is_not_a_contradiction(self):
        self.assertEqual(self.triage(self.base + ' Battery use rose 4 percent.')[0], 'update-existing')
        self.assertEqual(self.triage('The onboarding screen lost its saved profile picture whenever the user '
                                     'rotated a tablet during sign-in.', title='Profile picture')[0], 'save-new')


class Quarantine(Case):
    def test_unmapped_note_stays_out_of_other_projects(self):
        r = self.save('Frobnicator lesson', 'Needs quux before baz.', cwd=self.unmapped)
        self.assertTrue((self.vault / '00-inbox/frobnicator-lesson.md').is_file())
        self.assertIn('--project', r.stderr)
        self.assertEqual(self.search('quux'), [])
        self.assertNotIn('quux', self.ok('resume').stdout)
        other = self.root / 'second-idea'; other.mkdir()
        self.assertEqual(self.search('quux', cwd=other), [])
        self.assertEqual(self.search('quux', '--project', 'inbox')[0]['project'], 'inbox')

    def test_an_unregistered_repository_is_its_own_project(self):
        sub, tree, other = self.unmapped / 'src', self.root / 'wt', self.root / 'second-idea'
        for d in (self.unmapped / '.git', sub, tree, other / '.git'): d.mkdir(parents=True)
        (tree / '.git').write_text(f'gitdir: {self.unmapped}/.git/worktrees/wt\n')
        self.assertEqual(self.save('Frobnicator lesson', 'Needs quux before baz.', cwd=sub).stderr, '')
        self.assertTrue((self.vault / 'projects/fresh-idea/frobnicator-lesson.md').is_file())
        for cwd in (self.unmapped, tree):
            self.assertEqual(len(self.search('quux', cwd=cwd)), 1)
            self.assertIn('quux', self.ok('resume', cwd=cwd).stdout)
        for cwd in (self.mapped, other):
            self.assertEqual(self.search('quux', cwd=cwd), [])
        reserved = self.root / 'shared'; (reserved / '.git').mkdir(parents=True)
        self.save('Odd name', 'Label cables.', cwd=reserved)
        self.assertTrue((self.vault / '00-inbox/odd-name.md').is_file())

    def test_waiting_notes_are_announced(self):
        self.save('Frobnicator lesson', 'Needs quux before baz.', cwd=self.unmapped)
        self.assertEqual(json.loads(self.ok('doctor').stdout)['inbox'], ['00-inbox/frobnicator-lesson.md'])
        for cmd in (('resume',), ('search', 'quux')):
            self.assertIn('--project inbox', self.ok(*cmd, cwd=self.unmapped).stdout)
            self.assertNotIn('--project inbox', self.ok(*cmd).stdout)

    def test_hand_made_inbox_note_is_quarantined_and_moving_releases_it(self):
        p = self.note('00-inbox/idea.md', 'Needs quux.', title='Idea', project='shared')
        self.assertEqual(self.search('quux'), [])
        dest = self.vault / 'projects/bananaos/idea.md'
        dest.parent.mkdir(parents=True); p.rename(dest)
        self.assertEqual(len(self.search('quux')), 1)

    def test_shared_is_an_explicit_choice(self):
        for i, kw in enumerate(({'BRAIN_PROJECT': 'shared'}, {})):
            args = [] if kw else ['--project', 'shared']
            r = self.save(f'Rule {i}', f'Label cables {i}.', *args, cwd=self.unmapped, **kw)
            self.assertEqual(r.stderr, '')
            self.assertTrue((self.vault / f'shared/rule-{i}.md').is_file())
        self.assertEqual(len(self.search('cables')), 2)
        self.save('Mapped', 'Goes to its project.')
        self.assertTrue((self.vault / 'projects/bananaos/mapped.md').is_file())

    def test_triage_compares_where_the_note_would_go(self):
        body = 'The frobnicator needs quux applied before baz on every single run, otherwise it stalls badly.'
        self.save('Frob', body, cwd=self.unmapped)
        out = json.loads(self.ok('triage', '--title', 'Frob', '--body', body, cwd=self.unmapped).stdout)
        self.assertTrue(out['verdict'].startswith('skip-duplicate'))


class Review(Case):
    """Defects found in review of the first version of these rules."""
    rel = 'projects/bananaos/n.md'

    def refused(self, *args):
        before = (self.vault / args[1]).read_bytes()
        self.assertEqual(self.run_cli(*args).returncode, 2)
        self.assertEqual((self.vault / args[1]).read_bytes(), before)

    def test_gate_reads_crlf_notes(self):
        p = self.note(self.rel, title='N', type='experiment', origin='external', status='hypothesis', source='x')
        p.write_bytes(p.read_bytes().replace(b'\n', b'\r\n'))
        self.refused('update', self.rel, '--status', 'verified')
        self.ok('update', self.rel, '--outcome', 'refuted')

    def test_verified_source_cannot_be_blanked(self):
        self.note(self.rel, title='N', status='verified', source='log:1')
        self.refused('update', self.rel, '--source', 'omp-agent')
        self.ok('update', self.rel, '--source', 'log:2')

    def test_update_refuses_what_history_will_not_keep(self):
        self.note(self.rel, 'The sudo password: prompt appears twice.', title='N')
        self.refused('update', self.rel, '--status', 'stale')
        self.note('.trash/old.md', title='Old')
        self.refused('update', '.trash/old.md', '--status', 'stale')

    def test_ordinary_title_is_not_a_secret_filename(self):
        r = self.save('SK Hynix eMMC firmware', 'Page size is 16K.')
        self.assertEqual(r.stderr, '')
        self.note('projects/bananaos/ghp_' + 'aB3' * 9 + '.md')
        self.assertIn('1 note(s)', self.save('Other', 'Something.').stderr)

    def test_unicode_line_separator_cannot_inject_fields(self):
        sep = '\u2028'
        self.save('Tagged', 'Copper hum.', '--tags', f'a{sep}status: verified #')
        self.assertEqual(self.search('Copper')[0]['status'], 'hypothesis')
        self.ok('update', 'projects/bananaos/tagged.md', '--title', f'T{sep}status: verified #')
        self.ok('update', 'projects/bananaos/tagged.md', '--origin', 'observed')
        self.assertEqual(self.search('Copper')[0]['status'], 'hypothesis')

    def test_file_replaced_by_folder_is_recorded(self):
        p = self.note('projects/bananaos/plan.md')
        self.save('One', 'First.')
        p.unlink(); self.note('projects/bananaos/plan.md/a.md')
        self.save('Two', 'Second.')
        self.assertEqual(json.loads(self.ok('doctor').stdout)['history']['pending'], [])



if __name__ == '__main__':
    unittest.main()
