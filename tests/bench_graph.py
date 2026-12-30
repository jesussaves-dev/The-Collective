"""Compare complete text retrieval paths on a disposable 30-note vault."""
import importlib.util
import io
import json
import os
import shutil
import statistics
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


PROJECT = 'bananaos'
SCOPE = ['--project', PROJECT]
REPEATS = 3


def corpus(root):
    folder = root / 'vault/projects' / PROJECT
    folder.mkdir(parents=True)
    cases = []
    for i in range(6):
        query = f'quasar{i}'
        seed, target = f'seed-{i}', f'target-{i}'
        kind = ('outgoing', 'backlink', 'claim')[i % 3]
        claim = (f'basis: checkout\nrevision: r1\nobserved: 2020-01-01\nclaim: bench.{i}\nvalue: yes\n'
                 if kind == 'claim' else '')
        for name, body in [(seed, query + (f' [[{target}]]' if kind == 'outgoing' else '')),
                           (target, 'Harbour timetable' + (f' [[{seed}]]' if kind == 'backlink' else ''))]:
            (folder / f'{name}.md').write_text(
                f'---\ntitle: {name}\nstatus: verified\nsource: bench:1\n{claim}---\n\n{body}\n')
        cases.append((query, f'projects/{PROJECT}/{seed}.md', f'projects/{PROJECT}/{target}.md'))
    for i in range(18):
        (folder / f'filler-{i}.md').write_text(f'Office rota {i}.')
    return cases, folder / 'filler-0.md'


def benchmark(root):
    script = root / 'brain/brain.py'
    script.parent.mkdir()
    shutil.copy(Path(__file__).resolve().parents[1] / 'brain/brain.py', script)
    spec = importlib.util.spec_from_file_location('bench_brain', script)
    brain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(brain)
    cases, edit = corpus(root)

    def call(*args):
        out = io.StringIO()
        start = time.perf_counter()
        with redirect_stdout(out):
            rc = brain.main(list(args))
        elapsed = (time.perf_counter() - start) * 1000
        if rc: raise RuntimeError((args, rc))
        return out.getvalue(), elapsed

    def index(*args):
        out, ms = call(*args)
        print(f'{args[0]}: {ms:.2f} ms, changed={json.loads(out)["changed"]}')

    index('index')
    index('graph-index', *SCOPE)
    index('graph-index', *SCOPE)
    edit.write_text('See [[filler-1]].')
    index('graph-index', *SCOPE)
    print('30 notes; 2 outgoing, 2 backlink, 2 claim-only; 3 repeats per query')
    for mode in ('brief', 'expand', 'brief+graph', 'brief+graph+discover'):
        timings, tokens, hits = [], [], 0
        for query, seed, target in cases:
            for rep in range(REPEATS):
                text, ms = call('search', query, *SCOPE, '--budget', '500',
                                '--expand' if mode == 'expand' else '--brief')
                paths = [line.split(' — ')[0][2:] for line in text.splitlines() if line.startswith('@ ')]
                assert paths[0] == seed
                if 'graph' in mode:
                    extra = ['--discover'] if 'discover' in mode else []
                    graph, cost = call('graph', paths[0], *SCOPE, '--budget', '200', *extra)
                    paths.extend(line.split(' [')[0].split()[-1] for line in graph.splitlines()
                                 if line.startswith(('->', '<-')))
                    ms += cost
                    text += graph
                if not rep: hits += target in paths
                timings.append(ms)
                tokens.append(brain.est_tokens(text))
        print(f'{mode}: {hits}/{len(cases)} related paths; median {statistics.median(timings):.2f} ms; '
              f'mean {statistics.mean(tokens):.0f} estimated tokens')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, BRAIN_NO_METRICS='1'):
        benchmark(Path(temp))
