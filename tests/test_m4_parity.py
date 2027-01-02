"""M4 parity harness (G4.1/G4.2): standalone `brain` vs qualified baseline
binary on identical disposable fixture copies.

Both binaries are exercised as subprocesses against tmp roots containing a
copy of their own `brain/` tree (baseline: `brain/` of the last commit before
the Final Ascension cutover, or UNIMATRIX_BASELINE_BRAIN; standalone: this repo's brain/). Identical fixture notes
and identical command sequences; JSON compared exactly (list order is
contractual) after canonicalization (tmp-root path replacement, enrollment
timestamp normalization). No code or vault under ~/collective is
written: the baseline copy derives its ROOT from its own location.
"""
import atexit
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASELINE_COMMIT = 'ce1404eb0b5b14ea52a96813909cde8b5e087984'


def baseline_brain():
    """The baseline tree. The install in ~/collective is no longer it: since the
    cutover that is this code, and comparing the code with itself shows nothing."""
    named = os.environ.get('UNIMATRIX_BASELINE_BRAIN')
    if named:
        return Path(named)
    if not (os.environ.get('COLLECTIVE_ROOT')
            or os.environ.get('UNIMATRIX_REQUIRE_PARITY') == '1'):
        # Opt-in only: without an explicit baseline pointer (or an explicit
        # COLLECTIVE_ROOT opt-in) do not extract or compare against any
        # tree at import time. Return a path that does not exist so
        # ParityTests skips instead of depending on ambient checkout or
        # production state (e.g. ~/collective, which is no longer the
        # qualified baseline and whose live vault/index evolve underfoot).
        return Path(tempfile.gettempdir()) / 'parity-baseline-not-opted-in' / 'brain'
    tmp = tempfile.mkdtemp(prefix='parity-baseline-')
    atexit.register(shutil.rmtree, tmp, ignore_errors=True)
    tar = subprocess.run(['git', '-C', str(REPO), 'archive', BASELINE_COMMIT, 'brain'], capture_output=True)
    if tar.returncode == 0:
        subprocess.run(['tar', '-x', '-C', tmp], input=tar.stdout, check=True)
    return Path(tmp) / 'brain'


BASELINE_BRAIN = baseline_brain()
if os.environ.get('UNIMATRIX_REQUIRE_PARITY') == '1' \
        and not BASELINE_BRAIN.is_dir():
    raise RuntimeError('qualified baseline brain/ tree not present')
SENTINEL = 'parity-sentinel-7f3a'
VOLATILE_KEYS = {'enrolled_updated'}


def canonical(value, root):
    # Exact structural equality after root-path replacement and the one
    # wall-clock field: list order is part of the contract (hub ranking,
    # path steps), so lists are NOT sorted away.
    if isinstance(value, dict):
        return {k: ('<ts>' if k in VOLATILE_KEYS else canonical(v, root))
                for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [canonical(v, root) for v in value]
    if isinstance(value, str):
        return value.replace(str(root), '<ROOT>')
    return value


def write_note(vault, rel, body, **meta):
    meta.setdefault('title', Path(rel).stem.replace('-', ' ').title())
    meta.setdefault('updated', '2026-01-01')
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('---\n' + ''.join(f'{k}: {v}\n' for k, v in meta.items())
                 + '---\n\n' + body + '\n', encoding='utf-8')
    return p


def fact(vault, rel, body, **over):
    meta = dict(status='verified', source='lab log:7', basis='current',
                revision='rev-1', observed='2026-01-01',
                claim='firmware.version', value='16k')
    meta.update(over)
    return write_note(vault, rel, body, **meta)


def build_fixture(root):
    """Deterministic rich fixture: 2 projects + shared, cycle, unresolved,
    stale, secret-bearing, conflicting, and ambiguous-homonym notes."""
    v = root / 'vault'
    a, b = 'projects/alpha', 'projects/beta'
    fact(v, f'{a}/a.md', 'Links to [[b]].', claim='alpha.a', value='1')
    write_note(v, f'{a}/b.md', 'Links to [[c]].', status='hypothesis')
    write_note(v, f'{a}/c.md', 'Cycle back to [[a]] and [[missing-note]].',
               status='hypothesis')
    write_note(v, f'{a}/stale-note.md', 'Stale links [[a]].', status='stale')
    write_note(v, f'{a}/secret-note.md',
               f'password: {SENTINEL}\nLinks to [[a]].', status='hypothesis')
    fact(v, f'{a}/conflict-one.md', 'Conflict one.', claim='alpha.a',
         value='2')
    write_note(v, f'{a}/x.md', 'Ambiguous [[dup]].', status='hypothesis')
    write_note(v, f'{a}/dup.md', 'Dup top.', status='hypothesis')
    write_note(v, f'{a}/inner/dup.md', 'Dup inner.', status='hypothesis')
    write_note(v, f'{b}/a.md', 'Beta a links [[b]].', status='hypothesis')
    write_note(v, f'{b}/b.md', 'Beta b.', status='hypothesis')
    write_note(v, f'{b}/beta-only.md', 'Beta only.', status='hypothesis')
    write_note(v, 'shared/shared-note.md', 'Shared links [[a]].',
               status='hypothesis')


class Side:
    """One binary under test at a tmp root."""

    def __init__(self, brain_src, label):
        self.label = label
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        shutil.copytree(brain_src, self.root / 'brain',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (self.root / 'vault').mkdir()
        build_fixture(self.root)

    def close(self):
        self.tmp.cleanup()

    def run(self, *args):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(('BRAIN_', 'COLLECTIVE_', 'GIT_', 'UNIMATRIX_'))}
        env['BRAIN_NO_METRICS'] = '1'
        return subprocess.run(
            [sys.executable, str(self.root / 'brain/brain.py'), *args],
            cwd=self.root, env=env, text=True, capture_output=True,
            timeout=30)

    def ok_json(self, *args):
        r = self.run(*args)
        assert r.returncode == 0, (self.label, args, r.stderr)
        return json.loads(r.stdout)

    def edit_b(self):
        """The single G4.2 edit: b stops linking c, links stale-note."""
        p = self.root / 'vault/projects/alpha/b.md'
        text = p.read_text(encoding='utf-8')
        p.write_text(text.replace('[[c]]', '[[stale-note]]'),
                     encoding='utf-8')

    @property
    def uni_dir(self):
        return self.root / 'index' / 'unimatrix'

    def page_data(self, project):
        page = self.uni_dir / f'{project}.html'
        html = page.read_text(encoding='utf-8')
        m = re.search(r'<script id="data" type="application/json">(.*?)</script>',
                      html, re.S)
        assert m is not None, page
        return html, json.loads(m.group(1))


@unittest.skipUnless(BASELINE_BRAIN.is_dir(),
                     'opt-in only: set UNIMATRIX_BASELINE_BRAIN (or '
                     'COLLECTIVE_ROOT) to run M4 parity; qualified baseline '
                     'brain/ tree not selected or not present')
class ParityTests(unittest.TestCase):
    def setUp(self):
        self.base = Side(BASELINE_BRAIN, 'baseline')
        self.stand = Side(REPO / 'brain', 'standalone')
        self.addCleanup(self.base.close)
        self.addCleanup(self.stand.close)

    def both(self, *args):
        """Run one command on both sides; assert exit-code parity and
        canonical JSON equality. Returns (baseline, standalone) payloads."""
        rb, rs = self.base.run(*args), self.stand.run(*args)
        self.assertEqual(rb.returncode, rs.returncode,
                         (args, rb.stderr, rs.stderr))
        if rb.returncode != 0:
            return rb, rs
        jb, js = json.loads(rb.stdout), json.loads(rs.stdout)
        self.assertEqual(canonical(jb, self.base.root),
                         canonical(js, self.stand.root), args)
        return jb, js

    def test_full_sequence_parity(self):
        self.both('index')
        self.both('graph-index', '--project', 'alpha')
        for args in [
                ('unimatrix', 'status', '--project', 'alpha', '--json'),
                ('unimatrix', 'status', '--project', 'beta', '--json'),
                ('unimatrix', 'status', '--json'),
                ('graph', '--json', 'projects/alpha/a.md',
                 '--project', 'alpha'),
                ('unimatrix', 'neighbors', 'projects/alpha/a.md',
                 '--project', 'alpha', '--depth', '2', '--json'),
                ('unimatrix', 'deps', 'projects/alpha/a.md',
                 '--project', 'alpha', '--depth', '2', '--json'),
                ('unimatrix', 'impact', 'projects/alpha/a.md',
                 '--project', 'alpha', '--depth', '2', '--json'),
                ('unimatrix', 'path', 'projects/alpha/a.md',
                 'projects/alpha/c.md', '--project', 'alpha', '--json'),
                ('unimatrix', 'gaps', '--project', 'alpha', '--json'),
                ('unimatrix', 'hubs', '--project', 'alpha', '--json'),
                ('unimatrix', 'gaps', '--project', 'beta', '--json'),
                ('unimatrix', 'hubs', '--project', 'beta', '--json'),
                ('graph', '--json', 'projects/alpha/a.md', '--project',
                 'alpha', '--discover'),
                ('graph', '--json', 'projects/alpha/a.md', '--project',
                 'alpha', '--stale'),
                ('unimatrix', 'neighbors', 'projects/alpha/a.md',
                 '--project', 'alpha', '--depth', '2', '--discover',
                 '--stale', '--json'),
                ('unimatrix', 'gaps', '--project', 'alpha', '--stale',
                 '--json'),
                ('unimatrix', 'hubs', '--project', 'alpha', '--stale',
                 '--json'),
                ('unimatrix', 'gaps', '--project', 'alpha', '--refresh',
                 '--json'),
                ('unimatrix', 'path', 'projects/alpha/a.md',
                 'projects/alpha/c.md', '--project', 'alpha', '--stale',
                 '--json'),
        ]:
            if '--discover' in args and os.environ.get('UNIMATRIX_PARITY_INCLUDE_DISCOVER') != '1':
                # Intentional OP02 divergence: --discover adds same-claim
                # (CLAIM_EXACT, INFERRED) discovery edges the 1.0 baseline
                # lacks. Recorded in docs/ASCENSION-REPORT.md; opt back in
                # with UNIMATRIX_PARITY_INCLUDE_DISCOVER=1.
                continue
            self.both(*args)
        # --full, direct --enroll (beta), direct --disable flag parity.
        self.both('graph-index', '--project', 'alpha', '--full')
        self.both('graph-index', '--project', 'beta', '--enroll')
        self.assertFalse((self.stand.uni_dir / 'beta.html').exists())
        self.both('graph-index', '--project', 'alpha', '--unimatrix')
        self.both('unimatrix', 'status', '--project', 'alpha', '--json')

    def test_publication_lifecycle_parity(self):
        self.both('index')
        self.both('graph-index', '--project', 'alpha')
        # G4.3: no HTML by default / after incremental-only updates.
        for side in (self.base, self.stand):
            self.assertFalse((side.uni_dir / 'alpha.html').exists())
        self.both('graph-index', '--project', 'alpha', '--unimatrix')
        for side in (self.base, self.stand):
            self.assertEqual(
                stat.S_IMODE(os.stat(side.uni_dir).st_mode), 0o700)
            html, data = side.page_data('alpha')
            self.assertIsNone(re.search(
                r"""src=["']http|href=["']http|href=["']//|@import|url\(http|fetch\(""",
                html))
            blob = json.dumps(data)
            self.assertNotIn(SENTINEL, blob)
            self.assertNotIn('secret-note', blob)
            self.assertNotIn('projects/beta', blob)
            self.assertNotIn('beta-only', blob)
            self.assertNotIn('shared-note', blob)
            self.assertNotIn('INFERRED', blob)
        _, db = self.base.page_data('alpha')
        _, ds = self.stand.page_data('alpha')
        self.assertEqual(canonical(db, self.base.root),
                         canonical(ds, self.stand.root))
        # --unpublish withdraws HTML, keeps enrollment; a later incremental
        # index must not resurrect it.
        self.both('graph-index', '--project', 'alpha', '--unpublish')
        self.both('graph-index', '--project', 'alpha')
        for side in (self.base, self.stand):
            self.assertFalse((side.uni_dir / 'alpha.html').exists())
        self.both('unimatrix', 'status', '--project', 'alpha', '--json')
        # G4.3's named command: `unimatrix map --publish` is the publish
        # path; map --disable must remove live HTML.
        self.both('unimatrix', 'map', '--project', 'beta', '--publish')
        for side in (self.base, self.stand):
            self.assertTrue((side.uni_dir / 'beta.html').is_file())
        self.both('unimatrix', 'map', '--project', 'beta', '--disable')
        for side in (self.base, self.stand):
            self.assertFalse((side.uni_dir / 'beta.html').exists())
        # Direct --disable is idempotent; plain graph-index on a disabled
        # project is the fail-closed no-op on both binaries.
        self.both('graph-index', '--project', 'beta', '--disable')
        self.both('graph-index', '--project', 'beta')
        rb, rs = self.both('unimatrix', 'neighbors', 'projects/beta/a.md',
                           '--project', 'beta', '--json')
        for r in (rb, rs):
            self.assertNotEqual(r.returncode, 0)
            self.assertTrue('disabled' in r.stderr.lower()
                            or 'out of date' in r.stderr.lower(), r.stderr)
        self.both('unimatrix', 'status', '--project', 'beta', '--json')

    def test_incremental_edit_and_full_convergence(self):
        # G4.2 on both binaries: same one-note edit, incremental refresh,
        # then --full must converge to the identical graph JSON.
        for side in (self.base, self.stand):
            side.run('index')
            side.ok_json('graph-index', '--project', 'alpha')
            before = side.ok_json('unimatrix', 'neighbors',
                                  'projects/alpha/a.md', '--project',
                                  'alpha', '--depth', '2', '--json')
            side.edit_b()
            side.ok_json('graph-index', '--project', 'alpha')
            after_inc = side.ok_json('unimatrix', 'neighbors',
                                     'projects/alpha/a.md', '--project',
                                     'alpha', '--depth', '2', '--json')
            side.ok_json('graph-index', '--project', 'alpha', '--full')
            after_full = side.ok_json('unimatrix', 'neighbors',
                                      'projects/alpha/a.md', '--project',
                                      'alpha', '--depth', '2', '--json')
            self.assertNotEqual(canonical(before, side.root),
                                canonical(after_inc, side.root))
            self.assertEqual(canonical(after_inc, side.root),
                             canonical(after_full, side.root),
                             side.label)
            hubs_inc = side.ok_json('unimatrix', 'hubs', '--project',
                                    'alpha', '--json')
            side.ok_json('index', '--full')
            # alpha is unenrolled: `index --full` does not maintain its
            # projection (hubs refuses, identically on both binaries);
            # a fresh graph-index must converge to the same hubs.
            stale = side.run('unimatrix', 'hubs', '--project', 'alpha',
                             '--json')
            self.assertNotEqual(stale.returncode, 0)
            side.ok_json('graph-index', '--project', 'alpha')
            hubs_full = side.ok_json('unimatrix', 'hubs', '--project',
                                     'alpha', '--json')
            self.assertEqual(canonical(hubs_inc, side.root),
                             canonical(hubs_full, side.root), side.label)
        # Cross-binary: incremental-after-edit states also match.
        self.both('unimatrix', 'neighbors', 'projects/alpha/a.md',
                  '--project', 'alpha', '--depth', '2', '--json')

    def test_sentinel_and_isolation_scan(self):
        # G4.4: sentinel + secret path + cross-project designations appear
        # in NO alpha-scoped JSON output from either binary; beta-scoped
        # outputs carry no alpha designations either.
        self.both('index')
        self.both('graph-index', '--project', 'alpha', '--unimatrix')
        self.both('graph-index', '--project', 'beta', '--enroll')
        alpha_cmds = [
            ('unimatrix', 'status', '--project', 'alpha', '--json'),
            ('graph', '--json', 'projects/alpha/a.md', '--project', 'alpha'),
            ('unimatrix', 'neighbors', 'projects/alpha/a.md', '--project',
             'alpha', '--depth', '3', '--json'),
            ('unimatrix', 'deps', 'projects/alpha/a.md', '--project',
             'alpha', '--depth', '3', '--json'),
            ('unimatrix', 'impact', 'projects/alpha/c.md', '--project',
             'alpha', '--depth', '3', '--json'),
            ('unimatrix', 'path', 'projects/alpha/a.md',
             'projects/alpha/c.md', '--project', 'alpha', '--json'),
            ('unimatrix', 'gaps', '--project', 'alpha', '--json'),
            ('unimatrix', 'hubs', '--project', 'alpha', '--json'),
            ('graph', 'projects/alpha/a.md', '--project', 'alpha'),
            ('unimatrix', 'neighbors', 'projects/alpha/a.md', '--project',
             'alpha', '--depth', '3'),
        ]
        for side in (self.base, self.stand):
            for args in alpha_cmds:
                r = side.run(*args)
                self.assertEqual(r.returncode, 0, (side.label, args, r.stderr))
                self.assertNotIn(SENTINEL, r.stdout)
                self.assertNotIn('secret-note', r.stdout)
                self.assertNotIn('projects/beta', r.stdout)
                self.assertNotIn('beta-only', r.stdout)
                self.assertNotIn('shared-note', r.stdout)
                self.assertNotIn('projects/shared', r.stdout)
            r = side.run('unimatrix', 'neighbors', 'projects/beta/a.md',
                         '--project', 'beta', '--depth', '2', '--json')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn('projects/alpha', r.stdout)
            self.assertNotIn('conflict-one', r.stdout)
            self.assertNotIn('shared-note', r.stdout)
            landing = (side.uni_dir / 'index.html').read_text(
                encoding='utf-8')
            self.assertNotIn(SENTINEL, landing)
            self.assertNotIn('secret-note', landing)
            self.assertNotIn('shared-note', landing)


if __name__ == '__main__':
    unittest.main()
