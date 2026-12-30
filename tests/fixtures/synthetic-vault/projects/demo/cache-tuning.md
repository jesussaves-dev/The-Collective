---
id: demo-cache-tun01
title: "Cache tuning for the demo indexer"
project: demo
type: discovery
status: verified
tags: [demo, cache]
created: 2026-01-01
updated: 2026-01-01
source: "synthetic fixture (tests/fixtures/synthetic-vault)"
---

# Cache tuning

The demo indexer caches parsed notes keyed by content hash. See
[[projects/demo/index-baseline#Measurements]] for the baseline timings and
[[projects/demo/release-checklist]] for the rollout gate.

## Measurements

Synthetic figures only: 30 notes indexed in 12 ms in the fixture lab.
