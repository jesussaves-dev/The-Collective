"""Phases 1.2-1.5 + 2.1-2.6 CLI behaviour on disposable vaults, real CLI."""
import json, os, shutil, unittest
from pathlib import Path

from test_gate import Case
from test_unimatrix import UniCase


def est(s): return max(1, (len(s) + 3) // 4)


class Checkpoint(Case):
    def objective(self):
        out = self.save('Ship quiet fans', 'Fans stay silent.', '--type', 'objective',
                        '--done-when', 'Idle noise under 20 dB', '--next', 'Measure idle RPM').stdout
        return out.split(': ', 1)[1].strip()

    def test_checkpoint_links_and_dedupes(self):
        goal = self.objective()
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertIn(goal, health['checkpoints']['missing'])
        r = self.ok('checkpoint', goal, '--summary', 'Measured 18 dB at idle on the bench rig today.')
        self.assertEqual(r.returncode, 0)
        files = sorted(self.vault.rglob('*.md'))
        handoffs = [p for p in files if 'checkpoint' in p.name]
        self.assertEqual(len(handoffs), 1)
        again = self.ok('checkpoint', goal, '--summary', 'Measured 18 dB at idle on the bench rig today.')
        self.assertIn('exists', again.stdout)
        self.assertEqual(len([p for p in self.vault.rglob('*.md') if 'checkpoint' in p.name]), 1)
        resume = self.ok('resume').stdout
        self.assertIn('Measure idle RPM', resume)
        self.assertIn('18 dB', resume)
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertNotIn(goal, health['checkpoints']['missing'])
        self.assertEqual(health['objectives']['open'], 1)

    def test_checkpoint_rejects_non_objective_and_secret(self):
        self.save('Plain note', 'Some sufficiently long body text for a plain note here.')
        plain = next(p for p in self.vault.rglob('*.md') if p.name.startswith('plain'))
        rel = str(plain.relative_to(self.vault))
        self.assertEqual(self.run_cli('checkpoint', rel, '--summary', 'progress text here ok').returncode, 2)
        goal = self.objective()
        self.assertEqual(self.run_cli('checkpoint', goal, '--summary', 'password: hunter2hunter2').returncode, 2)

    def test_checkpoint_scope_and_bound_priority(self):
        goal = self.objective()
        foreign = 'projects/peelosophy/goal.md'
        self.note(foreign, title='Ship quiet fans', type='objective')
        for cwd in (self.mapped, self.unmapped):
            self.assertEqual(self.run_cli('checkpoint', foreign, '--summary', 'wrong scope', cwd=cwd).returncode, 2)
            self.assertEqual(self.run_cli('show', foreign, '--open-objective', cwd=cwd).returncode, 2)
        self.ok('checkpoint', goal, '--summary', 'Wait for approval before release')
        self.note('projects/bananaos/other.md', 'other ' * 150, type='objective', updated='2099-01-01')
        out = self.ok('resume', '--budget', '275', '--objective', goal).stdout
        self.assertIn('Measure idle RPM', out)
        self.assertIn('Wait for approval', out)
        self.assertNotIn('wrong scope', out)
        self.ok('update', goal, '--status', 'verified', '--source', 'bench:passed')
        self.assertEqual(self.run_cli('checkpoint', goal, '--summary', 'already done').returncode, 2)

    def test_nested_objective_and_long_done_when_keep_next_step(self):
        nested = 'projects/bananaos/sub/nested.md'
        self.note(nested, 'Body.', title='Nested ' * 30, project='bananaos', type='objective', status='unresolved',
                  done_when='D' * 300, next='Measure the nested rail')
        self.ok('checkpoint', nested, '--summary', 'Nested progress was recorded here')
        self.note('projects/bananaos/other.md', 'other ' * 150, type='objective', updated='2099-01-01')
        out = self.ok('resume', '--budget', '275', '--objective', nested).stdout
        self.assertIn('Measure the nested rail', out)
        self.note('projects/peelosophy/sub/x.md', type='objective')
        self.note('projects/bananaos/.archive/x.md', type='objective')
        for path in ('projects/bananaos/../peelosophy/sub/x.md', 'projects/peelosophy/sub/x.md',
                     'projects/bananaos/.archive/x.md'):
            self.assertEqual(self.run_cli('checkpoint', path, '--summary', 'wrong scope').returncode, 2)
            self.assertEqual(self.run_cli('remember', '--type', 'handoff', '--title', 'T', '--body', 'wrong scope',
                                          '--objective', path).returncode, 2)

    def test_outdated_checkpoint_reported(self):
        self.note('projects/bananaos/goal.md', 'Goal body.', title='Goal', type='objective',
                  status='unresolved', project='bananaos', updated='2026-01-01')
        self.note('projects/bananaos/cp.md', 'Checkpoint body long enough here now.', title='Cp',
                  type='handoff', status='hypothesis', project='bananaos', updated='2026-01-02',
                  objective='[[projects/bananaos/goal]]')
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertNotIn('projects/bananaos/goal.md', health['checkpoints']['outdated'])
        self.ok('update', 'projects/bananaos/goal.md', '--next', 'Next step after checkpoint')
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertIn('projects/bananaos/goal.md', health['checkpoints']['outdated'])

    def test_repeated_checkpoints_update_in_place_without_conflicts_and_keep_history(self):
        import subprocess
        goal = self.objective()
        r1 = self.ok('checkpoint', goal, '--summary', 'Step 1: baseline measurement 22 dB.')
        self.assertIn('remembered:', r1.stdout)
        r2 = self.ok('checkpoint', goal, '--summary', 'Step 2: tuned fan curve down to 19 dB.',
                     '--source', 'bench:run-2')
        self.assertIn('updated checkpoint:', r2.stdout)
        r3 = self.ok('checkpoint', goal, '--summary', 'Step 3: verified 18 dB after soak.',
                     '--source', 'bench:run-3')
        self.assertIn('updated checkpoint:', r3.stdout)
        # Single canonical checkpoint file, zero conflict siblings or unresolved supersedes.
        cps = [p for p in self.vault.rglob('*.md') if 'checkpoint' in p.name]
        self.assertEqual(len(cps), 1, cps)
        text = cps[0].read_text(encoding='utf-8')
        self.assertIn('Step 3: verified 18 dB after soak.', text)
        self.assertIn('status: verified', text)
        self.assertNotIn('supersedes:', text)
        # Exact dedup still returns exists without rewriting.
        r4 = self.ok('checkpoint', goal, '--summary', 'Step 3: verified 18 dB after soak.',
                     '--source', 'bench:run-3')
        self.assertIn('exists', r4.stdout)
        # Secret in source is refused without touching the canonical checkpoint.
        bad = self.run_cli('checkpoint', goal, '--summary', 'Step 4 clean', '--source', 'token=' + 'ghp_' + '1234567890abcdef' * 2)
        self.assertEqual(bad.returncode, 2)
        self.assertIn('Step 3: verified 18 dB after soak.', cps[0].read_text(encoding='utf-8'))
        # Prior snapshots remain recoverable in private vault history.
        hgit = self.vault / '.brain/history.git'
        log = subprocess.check_output(['git', '--git-dir', str(hgit), 'log', '-p', '--', str(cps[0].relative_to(self.vault))], text=True)
        self.assertIn('Step 1: baseline measurement 22 dB.', log)
        self.assertIn('Step 2: tuned fan curve down to 19 dB.', log)
        self.assertIn('Step 3: verified 18 dB after soak.', log)
        # Distinct checkpoint title stays a separate handoff note (does not clobber canonical).
        r_other = self.ok('checkpoint', goal, '--title', 'Thermal Checkpoint', '--summary', 'Thermal soak passed.')
        self.assertIn('remembered:', r_other.stdout)
        self.assertEqual(len([p for p in self.vault.rglob('*.md') if 'checkpoint' in p.name]), 2)
        # Legacy duplicate checkpoints self-heal by marking older duplicate stale.
        dup = self.vault / 'projects/bananaos/checkpoint-ship-quiet-fans-legacy.md'
        dup.write_text(text.replace('Step 3: verified 18 dB after soak.', 'Old legacy sibling'), encoding='utf-8')
        r5 = self.ok('checkpoint', goal, '--summary', 'Step 5: healed legacy duplicate.', '--source', 'bench:run-5')
        self.assertIn('updated checkpoint:', r5.stdout)
        self.assertIn('status: stale', dup.read_text(encoding='utf-8'))
        self.assertIn('Step 5: healed legacy duplicate.', cps[0].read_text(encoding='utf-8'))
        # Hand-written handoff (no checkpoint: true marker) with same title/objective is NEVER overwritten (Finding 7).
        hand = self.vault / 'projects/bananaos/manual-handoff.md'
        hand.write_text(
            f'---\nid: manual1\ntitle: Manual Handoff\nobjective: "[[{goal[:-3]}]]"\n'
            'project: bananaos\ntype: handoff\nstatus: unresolved\ncreated: 2026-12-29\nupdated: 2026-12-29\n---\n\n'
            'Human authored notes must stay untouched.\n',
            encoding='utf-8',
        )
        r_hand = self.ok('checkpoint', goal, '--title', 'Manual Handoff', '--summary', 'Automated checkpoint sibling.')
        self.assertIn('remembered:', r_hand.stdout)
        self.assertIn('Human authored notes must stay untouched.', hand.read_text(encoding='utf-8'))
        # Unsourced update strips stale verified provenance (Finding 9).
        r_unsourced = self.ok('checkpoint', goal, '--summary', 'Step 6: unsourced hypothesis update.')
        self.assertIn('updated checkpoint:', r_unsourced.stdout)
        self.assertIn('status: hypothesis', cps[0].read_text(encoding='utf-8'))
        # Dotfile .md inside project directory is ignored by checkpoint lookup (Finding 9).
        dot = self.vault / 'projects/bananaos/.hidden-checkpoint.md'
        dot.write_text(cps[0].read_text(encoding='utf-8'), encoding='utf-8')
        r_dot = self.ok('checkpoint', goal, '--summary', 'Step 7: dotfile ignored.', '--source', 'bench:run-7')
        self.assertIn('updated checkpoint:', r_dot.stdout)
        self.assertIn('Step 6: unsourced hypothesis update.', dot.read_text(encoding='utf-8'))


class Capture(Case):
    LONG = ('Enabling the new scheduler tweak reduced frame time variance substantially '
            'across the whole benchmark suite on this device configuration today.')

    def test_save_new_then_duplicate_once(self):
        r = self.ok('capture', '--title', 'Scheduler tweak result', '--body', self.LONG,
                    '--type', 'experiment', '--source', 'bench:run-9')
        before = sorted(self.vault.rglob('*.md'))
        r2 = self.ok('capture', '--title', 'Scheduler tweak result', '--body', self.LONG,
                     '--type', 'experiment', '--source', 'bench:run-9')
        self.assertIn('duplicate', r2.stdout)
        self.assertEqual(sorted(self.vault.rglob('*.md')), before)

    def test_concurrent_submissions_save_once(self):
        from concurrent.futures import ThreadPoolExecutor
        def submit(_):
            return self.ok('capture', '--title', 'Scheduler test', '--body', self.LONG,
                           '--type', 'experiment', '--source', 'bench:run-9').stdout
        with ThreadPoolExecutor(max_workers=3) as pool:
            replies = list(pool.map(submit, range(3)))
        self.assertEqual(sum('duplicate' in s for s in replies), 2)
        self.assertEqual(len(list(self.vault.rglob('*.md'))), 1)

    def test_low_value_and_secret_refused_without_writes(self):
        self.assertEqual(self.run_cli('capture', '--title', 'tiny', '--body', 'ok').returncode, 2)
        self.assertEqual(self.run_cli('capture', '--title', 'Waiting', '--body',
                         'I am waiting for operator approval to proceed and have nothing else to report at this time.').returncode, 2)
        self.assertEqual(self.run_cli('capture', '--title', 'Waiting', '--source', 'fixture:approval',
                         '--body', 'Still waiting for user approval before proceeding, no work was performed '
                         'and there are no new results to report.').returncode, 2)
        self.assertEqual(self.run_cli('capture', '--title', 'Leak',
                                      '--body', 'password: hunter2hunter2 ' + self.LONG).returncode, 2)
        self.assertEqual(self.run_cli('capture', '--title', 'Tagged leak', '--body', self.LONG,
                                      '--tags', 'password:hunter2hunter2').returncode, 2)
        self.assertEqual(list(self.vault.rglob('*.md')), [])
        # Refusals emit capture outcome counters only, never a triage telemetry event.
        mp = self.root / 'index/metrics.jsonl'
        events = [json.loads(l) for l in mp.read_text().splitlines() if l.strip()] if mp.exists() else []
        self.assertFalse(any(e.get('kind') == 'triage' for e in events), events)
        outcomes = {e.get('outcome') for e in events if e.get('kind') == 'capture'}
        self.assertIn('refused-low-value', outcomes)
        self.assertIn('refused-secret', outcomes)

    def test_waiting_reports_are_refused_in_common_wordings(self):
        for body in (
            'We are still waiting for operator approval to proceed and have nothing else to report at this time.',
            'Waiting for approval from the maintainer to proceed, and there is nothing new to report at this time.',
            'Awaiting approval — no progress to report from the bench session conducted earlier today at all.',
            'I am waiting for user approval to proceed and I have nothing new to report from this session at this time.',
            'Still waiting for user approval before proceeding. No updates to report from todays session at all.'):
            r = self.run_cli('capture', '--title', 'Waiting', '--source', 'fixture:approval', '--body', body)
            self.assertEqual(r.returncode, 2, body)
        for i, body in enumerate((
            'Waiting for user approval before proceeding, no changes to report except the crash is caused by the DMA driver.',
            'Awaiting approval from the maintainer. No progress to report from run 7, which still takes 40 ms per frame.',
            'Awaiting approval from the maintainer. No results to report from bench run showing the driver hangs under load.',
            'Waiting for user approval before proceeding. No progress to report at this time the fan stalls on startup.')):
            r = self.run_cli('capture', '--title', f'Finding {i}', '--source', 'fixture:run', '--body', body)
            self.assertEqual(r.returncode, 0, body + r.stdout + r.stderr)

    def test_approval_does_not_hide_a_result(self):
        self.ok('capture', '--title', 'Measurement', '--source', 'fixture:result',
                '--body', 'Waiting for user approval before proceeding. The measured startup time '
                'fell from 600 ms to 410 ms across twenty trials.')
        self.assertIn('410 ms', (self.vault / 'projects/bananaos/measurement.md').read_text())

    def test_conflict_saved_unresolved_not_overwritten(self):
        base = ('Latency measured 40ms consistently on the test rig under sustained load '
                'for the full hour of repeated trials and analysis across all runs.')
        changed = base.replace('40ms', '90ms')
        self.save('Latency report', base, '--type', 'discovery')
        r = self.ok('capture', '--title', 'Latency updated report', '--body', changed,
                    '--type', 'discovery', '--source', 'bench:run-10')
        texts = [p.read_text() for p in self.vault.rglob('*.md')]
        self.assertTrue(any('40ms' in t for t in texts), 'original overwritten')
        self.assertIn('pending-review', r.stdout)
        self.assertTrue(any('90ms' in t and 'status: unresolved' in t for t in texts),
                        'conflicting capture not preserved as unresolved')


class MetricsSeparation(Case):
    def test_outcomes_and_legacy_unknown(self):
        self.save('Alpha note', 'alphaword content here for searching purposes ok.')
        self.ok('search', 'alphaword')
        self.ok('search', 'zzznomatchword')
        self.ok('resume')
        mp = self.root / 'index/metrics.jsonl'
        mp.parent.mkdir(parents=True, exist_ok=True)
        with mp.open('a') as f:
            f.write(json.dumps({"ts": "2026-12-29", "kind": "resume", "tokens": 900, "notes": 3}) + '\n')
        rep = json.loads(self.ok('metrics', '--json').stdout)
        self.assertGreaterEqual(rep['search_outcomes']['agent_hit'], 1)
        self.assertGreaterEqual(rep['search_outcomes']['empty'], 1)
        self.assertGreaterEqual(rep['resume_outcomes'].get('generated', 0), 1)
        self.assertGreaterEqual(rep['resume_outcomes'].get('legacy-unknown', 0), 1)
        self.assertIsNotNone(rep['resume_tokens_median_generated'])

    def test_unchanged_recall_is_not_counted_as_injected(self):
        import hashlib
        self.save('Alpha note', 'alphaword ' * 400)
        idle = self.ok('resume', '--budget', '275', '--source', 'extension').stdout
        held = '275:' + hashlib.sha256(idle.strip().encode()).hexdigest()
        again = ('resume', '--budget', '450', '--source', 'extension', '--held')
        self.assertEqual(self.ok(*again, held).stdout, idle)
        rep = json.loads(self.ok('metrics', '--json').stdout)
        self.assertEqual(rep['resume_outcomes'], {'generated': 1, 'unchanged': 1})
        self.assertEqual(rep['extension_recall']['new_blocks'], 1)
        self.save('Beta note', 'betaword ' * 400)
        self.assertGreater(len(self.ok(*again, held).stdout), len(idle))
        self.assertEqual(self.ok(*again, 'not-a-digest').returncode, 0)
        rep = json.loads(self.ok('metrics', '--json').stdout)
        self.assertEqual(rep['resume_outcomes'], {'generated': 3, 'unchanged': 1})


class AdaptiveBudget(Case):
    def test_idle_budget_cuts_tokens_without_losing_recovery(self):
        self.save('Ship quiet fans', 'Fans stay silent at idle on hardware.', '--type', 'objective',
                  '--done-when', 'Idle noise under 20 dB on hardware', '--next', 'Measure idle RPM')
        goal = next(p for p in self.vault.rglob('*.md') if p.name.startswith('ship'))
        self.ok('checkpoint', str(goal.relative_to(self.vault)),
                '--summary', 'Bench checkpoint: fan curve updated, next measurement queued.')
        for i in range(24):  # filler so the 900-token baseline actually fills its budget
            self.save(f'Filler note {i}', f'fillerword {i} ' + 'padding text follows here. ' * 30)
        baseline = self.ok('resume', '--budget', '900').stdout
        idle = self.ok('resume', '--budget', '275').stdout
        self.assertLessEqual(est(idle), 0.6 * est(baseline))
        for needle in ('Measure idle RPM', 'fan curve'):
            self.assertIn(needle, idle)


class FastPath(Case):
    def test_preserved_mtime_equal_size_edit_is_caught(self):
        self.save('Gauge', 'alphaalpha content for the gauge note body here.')
        self.ok('index')
        self.assertTrue((self.root / 'index/.index-stamp.json').exists())
        p = next(self.vault.rglob('gauge.md'))
        before = p.read_bytes(); st = p.stat()
        changed = before.replace(b'alphaalpha', b'betaabetaa')  # same size
        self.assertEqual(len(changed), len(before))
        p.write_bytes(changed)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # preserved mtime; ctime still moves
        hits = self.search('betaabetaa', '--project', 'bananaos')
        self.assertTrue(hits, 'preserved-mtime edit missed by fast path')
        self.assertFalse(self.search('alphaalpha', '--project', 'bananaos'))


class GraphEnrollment(UniCase):
    B = 'projects/bananaos'

    def seeded(self):
        self.put(f'{self.B}/a.md', 'Alpha body. See [[projects/bananaos/b]].', title='Alpha')
        self.put(f'{self.B}/b.md', 'Beta body here.', title='Beta')

    def html(self):
        return self.root / 'index/unimatrix/bananaos.html'

    def test_enrollment_incremental_and_noop_mtime(self):
        self.seeded()
        out = self.publish()
        self.assertEqual(out['changed'], 2)
        mtime = self.html().stat().st_mtime_ns
        self.search('Alpha')  # unchanged: no republish
        self.assertEqual(self.html().stat().st_mtime_ns, mtime)
        # External edit -> freshness check reconciles enrolled scope only.
        (self.vault / f'{self.B}/b.md').write_text(
            '---\ntitle: Beta\nproject: bananaos\ntype: fact\nstatus: hypothesis\n---\n\nBeta edited body.\n')
        self.search('edited')
        self.assertEqual(self.publish()['changed'], 0)
        self.assertNotEqual(self.html().stat().st_mtime_ns, mtime)
        self.assertEqual(self.nodes(self.page_data()[1])[f'{self.B}/b.md']['status'], 'hypothesis')
        mtime = self.html().stat().st_mtime_ns
        p = self.vault / f'{self.B}/b.md'
        p.write_text(p.read_text() + 'No change to labels or links.\n')
        self.search('labels')
        self.assertEqual(self.html().stat().st_mtime_ns, mtime)
        # Extraction (not the HTML body, which carries titles only) now matches the edited file.
        import hashlib, sqlite3
        raw = (self.vault / f'{self.B}/b.md').read_bytes()
        db = sqlite3.connect(self.root / 'index/brain.db')
        row = db.execute("SELECT hash FROM graph_notes WHERE path=?", (f'{self.B}/b.md',)).fetchone()
        self.assertEqual(row[0], hashlib.sha256(raw).hexdigest())

    def test_stray_html_is_not_permission_and_empty_scope_rebuilds(self):
        self.seeded(); self.publish()
        stray = self.uni_dir / 'unknown.html'
        stray.write_text('not an export')
        for p in (self.vault / self.B).glob('*.md'):
            p.unlink()
        self.ok('resume')
        self.assertEqual(self.page_data()[1]['nodes'], [])
        self.assertEqual(self.directory()['projects'], ['bananaos'])
        self.html().unlink()
        self.ok('index', '--full')
        self.assertEqual(self.page_data()[1]['nodes'], [])
        self.assertEqual(stray.read_text(), 'not an export')

    def test_failed_publication_withdraws_and_retries_without_new_edit(self):
        self.seeded(); self.publish()
        template = self.root / 'brain/unimatrix.html'
        moved = template.rename(template.with_suffix('.off'))
        (self.vault / f'{self.B}/b.md').unlink()
        self.assertEqual(json.loads(self.ok('doctor').stdout)['health']['graphs']['bananaos']['unimatrix'], 'failed')
        self.assertFalse(self.html().exists())
        moved.rename(template)
        self.ok('resume')
        self.assertEqual(set(self.nodes(self.page_data()[1])), {f'{self.B}/a.md'})
        self.assertEqual(self.directory()['projects'], ['bananaos'])

    def test_pages_from_an_older_or_rebuilt_database_are_reconciled(self):
        import sqlite3
        self.seeded(); self.publish()
        # Older database: a deletion was missed and no retry was recorded.
        page = self.html().read_text()
        (self.vault / f'{self.B}/b.md').unlink()
        self.ok('resume')
        self.html().write_text(page)
        db = sqlite3.connect(self.root / 'index/brain.db')
        db.execute('PRAGMA user_version=0')  # the parent version already had an empty retry table
        db.close()
        self.ok('resume'); self.ok('resume')
        self.assertEqual(set(self.nodes(self.page_data()[1])), {f'{self.B}/a.md'})
        # Rebuilt database: enrollment is gone, so its page is withdrawn, not left to go stale.
        for p in (self.root / 'index').glob('brain.db*'):
            p.unlink()
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            # chmod cannot deny root, so the permission-failure half of this
            # test is meaningless as root (CI containers). Ordinary users run it.
            self.skipTest('permission-denial path untestable as root')
        self.html().parent.chmod(0o500)
        try: self.assertIn('pending', self.ok('index').stderr)
        finally: self.html().parent.chmod(0o700)
        blocked = [self.html().with_name(f'{name}.html') for name in ('aaa', 'zzz')]
        for path in blocked:
            path.write_text('unreadable'); path.chmod(0)
        self.assertIn('pending', self.ok('resume').stderr)  # retried without any vault change
        self.assertFalse(self.html().exists())
        for path in blocked: path.unlink()
        self.assertNotIn('pending', self.ok('resume').stderr)
        self.assertEqual(self.directory()['projects'], [])
        self.publish()
        self.assertTrue(self.html().exists())

    def test_unpublish_without_enrollment_does_not_disable(self):
        self.seeded()
        self.ok('graph-index', '--project', 'bananaos', '--unpublish')
        self.assertEqual(json.loads(self.ok('graph-index', '--project', 'bananaos').stdout)['changed'], 2)

    def test_unpublish_disable_and_delete_prune(self):
        self.seeded(); self.publish()
        self.ok('graph-index', '--project', 'bananaos', '--unpublish')
        self.assertFalse(self.html().exists())
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['graphs']['bananaos']['unimatrix'], 'unpublished')
        self.assertEqual(self.directory()['projects'], [])
        self.assertEqual(health['graphs']['bananaos']['state'], 'enrolled')
        self.publish()
        (self.vault / f'{self.B}/b.md').unlink()
        self.search('Alpha')
        self.assertEqual(set(self.nodes(self.page_data()[1])), {f'{self.B}/a.md'})
        self.ok('graph-index', '--project', 'bananaos', '--disable')
        self.assertFalse(self.html().exists())
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['graphs']['bananaos']['state'], 'disabled')
        r = self.run_cli('graph', f'{self.B}/a.md', '--project', 'bananaos')
        self.assertNotEqual(r.returncode, 0)
        # Disabled must not resurrect on plain or --full extraction (Gate 1 finding 1).
        self.ok('graph-index', '--project', 'bananaos', '--unpublish')
        self.ok('index', '--full')
        for extra in ((), ('--full',)):
            out = json.loads(self.ok('graph-index', '--project', 'bananaos', *extra).stdout)
            self.assertEqual(out.get('disabled'), True)
            self.assertEqual(out.get('changed'), 0)
            self.assertFalse(self.html().exists())
        self.assertNotEqual(self.run_cli('graph', f'{self.B}/a.md', '--project', 'bananaos').returncode, 0)
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['graphs']['bananaos']['state'], 'disabled')
        # Explicit --unimatrix is the only re-opt-in path.
        self.publish()
        self.assertTrue(self.html().exists())

    def test_secret_transition_pruned_from_graph(self):
        self.seeded(); self.publish()
        (self.vault / f'{self.B}/b.md').write_text(
            '---\ntitle: Beta\nproject: bananaos\ntype: fact\nstatus: hypothesis\n---\n\npassword: hunter2hunter2\n')
        self.search('Alpha')
        html = self.html().read_text()
        self.assertNotIn('bananaos/b.md', html)
        self.assertNotIn('hunter2', html)


class HumanSummary(Case):
    def test_same_day_milestone_then_manual_correction(self):
        from datetime import date
        page = self.note('projects/bananaos/overview.md', updated=date.today().isoformat())
        self.save('Release result', 'Release test passed.', '--type', 'experiment', '--source', 'lab:1')
        def state():
            return json.loads(self.ok('doctor').stdout)['human_layer']['summary_status']['bananaos']['state']
        self.assertEqual(state(), 'outdated')
        page.write_text(page.read_text() + 'Release test passed.\n')
        self.assertEqual(state(), 'current')

    def test_summary_status_missing_then_outdated(self):
        self.save('Some fact', 'summaryword body content sufficiently long here.')
        report = json.loads(self.ok('doctor').stdout)['human_layer']
        self.assertEqual(report['summary_status']['bananaos']['state'], 'missing')
        self.note('projects/bananaos/overview.md', '# Overview\nOld summary.',
                  title='Overview', type='fact', status='hypothesis', project='bananaos',
                  updated='2020-01-01')
        report = json.loads(self.ok('doctor').stdout)['human_layer']
        self.assertEqual(report['summary_status']['bananaos']['state'], 'outdated')
        self.assertIn('bananaos', report['stale_overviews'])


class BackupStatus(Case):
    def test_unknown_labonly_failed(self):
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['backup']['state'], 'unknown')
        p = self.root / 'index/backup-status.json'
        p.write_text(json.dumps({"state": "lab-only", "kind": "gpg",
                                 "last_success": "2026-12-29", "last_verified_restore": "2026-12-29"}))
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['backup']['state'], 'lab-only')
        p.write_text('{broken')
        health = json.loads(self.ok('doctor').stdout)['health']
        self.assertEqual(health['backup']['state'], 'failed')


if __name__ == '__main__':
    unittest.main()
