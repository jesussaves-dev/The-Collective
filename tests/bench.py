#!/usr/bin/env python3
"""Benchmark brain (FTS5/BM25) vs ripgrep baseline on a synthetic corpus.
Deterministic: 300 notes, 30 queries, each with one gold note."""
import io, random, resource, shutil, subprocess, sys, tempfile, time
from contextlib import redirect_stdout
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "brain"))
import brain as B

TOPICS = ["rgds power idle drain", "drm panel backlight pwm", "buildroot kernel config",
          "input touchscreen calibration", "suspend resume wakelock", "audio alsa route",
          "wifi firmware blob", "storage emmc f2fs", "thermal throttling governor",
          "bootloader dtb overlay", "battery fuel gauge i2c", "usb gadget ether"]
WORDS = "alpha beta gamma delta kernel driver probe irq clock regulator gpio i2c spi dma cache buffer".split()

def gen(tmp):
    rng = random.Random(42)
    gold = {}
    for i in range(300):
        topic = TOPICS[i % len(TOPICS)]
        marker = f"marker{i:03d}z"
        body = (f"## {topic}\n\n{topic} notes {marker}. " +
                " ".join(rng.choice(WORDS) for _ in range(140)) + f" end {marker}.")
        proj = "bananaos" if i % 3 else "peelosophy"
        rel = f"projects/{proj}/note-{i:03d}.md"
        p = tmp / rel; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\ntitle: Note {i} {topic}\nproject: {proj}\ntype: fact\nstatus: verified\n"
                     f"tags: []\ncreated: 2026-12-01\nupdated: 2026-12-01\nsource: bench\n---\n\n{body}\n")
        if i % 10 == 0:
            gold[marker] = rel
    return gold

def main():
    tmp = Path(tempfile.mkdtemp(prefix="brain-bench-"))
    B.VAULT = tmp / "vault"; B.DB = tmp / "index" / "brain.db"; B.LOCK = tmp / "vault/.brain/write.lock"
    B.VAULT.mkdir(parents=True)
    try:
        gold = gen(B.VAULT)
        total_chars = sum(p.stat().st_size for p in B.VAULT.rglob("*.md"))
        t0 = time.perf_counter(); B.do_index(); t_index = time.perf_counter() - t0
        db_mb = B.DB.stat().st_size / 1e6

        hits, lat, toks = 0, [], []
        for marker, rel in gold.items():
            t0 = time.perf_counter()
            with redirect_stdout(io.StringIO()):
                r = B.search(marker, project="all", budget=1500)
            lat.append(time.perf_counter() - t0); toks.append(r["tokens"])
            top5 = [p["path"] for p in r["passages"][:5]]
            if rel in top5: hits += 1
        # ripgrep baseline: rank files by match count desc
        rg_hits = 0
        for marker, rel in gold.items():
            out = subprocess.run(["rg", "-i", "-c", marker, str(B.VAULT)],
                                 capture_output=True, text=True).stdout
            ranked = [l.rsplit(":", 1)[0] for l in out.splitlines()]
            ranked = [str(Path(x).relative_to(B.VAULT)) for x in ranked]
            if rel in ranked[:5]: rg_hits += 1
        n = len(gold)
        print(f"corpus: 300 notes, {total_chars/1e3:.0f} KB raw (~{total_chars//4} tokens if dumped whole)")
        print(f"index: {t_index:.2f}s full, db {db_mb:.2f} MB, peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024:.0f} MB")
        print(f"brain FTS5/BM25: recall@5 {hits}/{n} = {hits/n:.2f}, mean latency {sum(lat)/n*1000:.1f} ms, "
              f"mean tokens/query {sum(toks)/n:.0f} (savings vs full dump: {1 - (sum(toks)/n)/(total_chars//4):.1%})")
        print(f"ripgrep baseline: recall@5 {rg_hits}/{n} = {rg_hits/n:.2f} (no ranking, no budget)")
        assert hits == n, "brain recall@5 must be 1.0 on marker queries"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

if __name__ == "__main__":
    main()
