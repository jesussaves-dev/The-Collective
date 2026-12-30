"""Objectives, brief and section retrieval, and word forms. Disposable vaults, real CLI."""
import json
import sqlite3
import time
import unittest

from test_gate import Case


class Objectives(Case):
    def objective(self, title='Ship quiet fans', body='Fans stay silent at idle.', nxt='Measure idle RPM',
                  done='Idle noise under 20 dB on hardware'):
        out = self.save(title, body, '--type', 'objective', '--done-when', done, '--next', nxt).stdout
        return out.split(': ', 1)[1].strip()

    def test_needs_completion_test_and_next_step(self):
        for args in ([], ['--next', 'x'], ['--done-when', 'x'],
                     ['--next', 'x', '--done-when', 'y', '--status', 'verified', '--source', 'log:1']):
            r = self.run_cli('remember', '--title', 'T', '--body', 'B', '--type', 'objective', *args)
            self.assertEqual(r.returncode, 2, args)
        self.assertEqual(self.run_cli('remember', '--title', 'T', '--body', 'B', '--next', 'x').returncode, 2)
        self.assertEqual(list(self.vault.rglob('*.md')), [])

    def test_resume_shows_objective_then_its_latest_handoff(self):
        fans, screen = self.objective(), self.objective('Fix tearing', 'No tearing.', 'Capture vblank trace')
        self.save('Fan handoff old', 'fanold', '--type', 'handoff', '--objective', fans)
        self.save('Fan handoff new', 'fannew ' + 'word ' * 300, '--type', 'handoff', '--objective', fans)
        self.save('Screen handoff', 'screenwork ' + 'word ' * 300, '--type', 'handoff', '--objective', screen)
        self.save('Unrelated handoff', 'loosework ' + 'word ' * 300, '--type', 'handoff')
        self.save('Todo', 'pendingwork', '--type', 'task', '--status', 'unresolved')
        out = self.ok('resume', '--budget', '900').stdout
        for want in ('Measure idle RPM', 'Idle noise under 20 dB', 'Capture vblank trace',
                     'fannew', 'screenwork', 'loosework', 'pendingwork'):
            self.assertIn(want, out)
        self.assertNotIn('fanold', out)
        self.assertLess(out.index('Measure idle RPM'), out.index('fannew'))
        self.assertLess(out.index('Capture vblank trace'), out.index('loosework'))
        self.assertLessEqual(len(out), 900 * 4 + 200)

    def test_many_objectives_leave_room_for_the_handoff(self):
        for i in range(12): self.objective(f'Goal {i}', 'g ' * 200, f'step{i} ' + 'n ' * 60)
        self.save('State', 'latestwork', '--type', 'handoff')
        out = self.ok('resume', '--budget', '900').stdout
        self.assertIn('latestwork', out)
        self.assertIn('more open objective', out)

    def test_closing_needs_new_evidence(self):
        rel = self.objective()
        for args in (['--status', 'verified'], ['--status', 'verified', '--source', 'omp-agent'],
                     ['--status', 'stale']):
            self.assertEqual(self.run_cli('update', rel, *args).returncode, 2, args)
        self.assertIn('Measure idle RPM', self.ok('resume').stdout)
        self.ok('update', rel, '--next', 'Fit the damper')
        out = self.ok('resume').stdout
        self.assertIn('Fit the damper', out)
        self.assertNotIn('Measure idle RPM', out)
        self.ok('update', rel, '--status', 'verified', '--source', 'log:9')
        self.assertNotIn('objective/open', self.ok('resume').stdout)

    def test_small_budget_still_leaves_half(self):
        self.objective(body='g ' * 200, nxt='n ' * 200, done='d ' * 200)
        self.save('State', 'latestwork ' * 60, '--type', 'handoff')
        for budget in (100, 300):
            out = self.ok('resume', '--budget', str(budget)).stdout
            self.assertLessEqual(len(out), budget * 4 + 40)
        self.assertIn('latestwork', out)
        self.assertIn('Done when', out)

    def test_multi_line_next_is_left_for_the_editor(self):
        self.note('projects/bananaos/goal.md', type='objective', status='unresolved')
        rel = 'projects/bananaos/goal.md'
        file = self.vault / rel
        file.write_text(file.read_text().replace('type: objective', 'type: objective\nnext:\n  - old step'))
        before = file.read_text()
        self.assertEqual(self.run_cli('update', rel, '--next', 'new').returncode, 2)
        self.assertEqual(file.read_text(), before)

    def test_abandoning_needs_a_reason(self):
        rel = self.objective()
        self.assertEqual(self.run_cli('update', rel, '--status', 'stale', '--reason', '  ').returncode, 2)
        self.ok('update', rel, '--status', 'stale', '--reason', 'hardware retired')
        self.assertNotIn('Fans', self.ok('resume').stdout)

    def test_objective_link_must_name_an_objective_in_scope(self):
        self.save('Plain', 'Not a goal.')
        self.note('projects/tools/goal.md', type='objective', status='unresolved')
        for target in ('projects/bananaos/plain.md', 'projects/bananaos/absent.md', 'projects/tools/goal.md'):
            r = self.run_cli('remember', '--title', 'H', '--body', 'B', '--type', 'handoff', '--objective', target)
            self.assertEqual(r.returncode, 2, target)

    def test_objective_fields_are_scanned_for_secrets(self):
        r = self.run_cli('remember', '--title', 'T', '--body', 'B', '--type', 'objective',
                         '--done-when', 'x', '--next', 'password: hunter2hunter2')
        self.assertEqual(r.returncode, 2)
        rel = self.objective()
        self.assertEqual(self.run_cli('update', rel, '--next', 'password: hunter2hunter2').returncode, 2)

    def test_other_projects_do_not_see_it(self):
        self.objective()
        self.assertNotIn('Measure idle RPM', self.ok('resume', '--project', 'tools').stdout)


class Depth(Case):
    body = ('Intro line.\n\n## Setup\nsetupword here.\n\n### Detail\ndetailword here.\n\n'
            '```sh\n# not a heading\nafterfence\n```\n\n## Result\nresultword here.')

    def test_brief_is_one_line_per_note_and_cheaper(self):
        for i in range(4):
            self.save(f'Pump {i}', f'## A\nIntro about the rig. The gasket{i} leaked at pump head. ' + 'filler ' * 150
                      + '\n\n## B\npump again ' + 'filler ' * 80)
        full = self.ok('search', 'pump gasket2').stdout
        brief = self.ok('search', 'pump gasket2', '--brief').stdout
        self.assertLess(len(brief) * 2, len(full))
        hits = self.search('pump gasket2', '--brief')
        self.assertEqual(len({h['path'] for h in hits}), len(hits))
        self.assertEqual(len(hits), 4)
        self.assertIn('gasket2', hits[0]['text'])
        self.assertTrue(all('\n' not in h['text'] and len(h['text']) <= 160 for h in hits))
        self.assertIn('hypothesis', brief)

    def test_section_returns_that_section_only(self):
        self.save('Rig', self.body)
        rel = 'projects/bananaos/rig.md'
        out = self.ok('show', rel, '--section', 'setup').stdout
        for want in ('setupword', 'detailword', 'afterfence', 'REFERENCE ONLY'): self.assertIn(want, out)
        for no in ('Intro line', 'resultword'): self.assertNotIn(no, out)
        self.assertNotIn('setupword', self.ok('show', rel, '--section', 'Detail').stdout)
        r = self.run_cli('show', rel, '--section', 'absent')
        self.assertEqual(r.returncode, 2)
        self.assertIn('Setup', r.stderr)
        self.assertNotIn('not a heading', r.stderr)
        self.assertIn('untrusted', r.stderr)

    def test_hostile_heading_is_fast(self):
        self.save('Rig', 'Text.')
        file = self.vault / 'projects/bananaos/rig.md'
        file.write_text(file.read_text() + '\n# a' + ' ' * 60000 + 'b\n# c' + '#' * 60000 + 'd\n')
        start = time.monotonic()
        self.run_cli('show', 'projects/bananaos/rig.md', '--section', 'absent')
        self.assertLess(time.monotonic() - start, 5)


class WordForms(Case):
    def test_other_forms_match(self):
        self.save('Lid', 'The device sleeps when the lid closes. ' + 'filler ' * 300)
        self.save('Boot', 'Restart after the flash.')
        self.assertEqual(self.search('sleeping')[0]['title'], 'Lid')
        self.assertEqual(self.search('restarting')[0]['title'], 'Boot')

    def test_truncated_passage_still_shows_the_matched_form(self):
        self.save('Long', 'prefix ' * 160 + 'the device sleeps here')
        self.assertIn('sleeps', self.search('sleeping', '--budget', '120')[0]['text'])

    def test_excerpts_follow_the_index_stemmer(self):
        self.save('Release', 'Unrelated first line.\nThe organization of the release changed.')
        self.save('Long', 'prefix ' * 160 + 'the organization here')
        hits = {h['title']: h['text'] for h in self.search('organize', '--brief')}
        self.assertIn('organization', hits['Release'])
        self.assertIn('organization', hits['Long'])

    def test_older_index_is_rebuilt(self):
        self.save('Lid', 'The device sleeps.')
        db = sqlite3.connect(self.root / 'index/brain.db')
        db.executescript('DROP TABLE fts; CREATE VIRTUAL TABLE fts USING fts5(body, title, tags, project);'
                         "INSERT INTO fts(rowid,body,title,tags,project) SELECT id,body,'Lid','','bananaos' FROM chunks;")
        db.close()
        self.assertEqual(len(self.search('sleeping')), 1)
        self.assertEqual(json.loads(self.ok('doctor').stdout)['chunks'], 1)


if __name__ == '__main__':
    unittest.main()
