# Changelog

## 1.0.0-beta.1 (2027-01-01)

Everything below is new compared with the earlier `main` snapshot.

### Added

- **Unimatrix standalone harness**: `unimatrix chat`, a local web UI
  (`unimatrix web`), provider setup, token and cost reporting. It uses the
  same vault, index and missions as `brain` and the OMP extension.
- **Missions in every interface**: one shared mission store, global limits,
  recovery after an interruption, and a sandbox for drone shells
  (`bwrap` or `unshare`).
- **Development mode** (`brain dev`, `unimatrix dev`): a contract, an
  inexpensive implementer, sandboxed checks, an independent reviewer, bounded
  corrections and a human decision. Nothing is merged or pushed for you.
- **Optional approval broker** for hosts where the agent's shell must not be
  able to approve its own actions. Off by default.
- `install.sh` with `--check`, `--dry-run` and `--uninstall`.
- User guide, troubleshooting, contributor guide and security policy.

### Changed

- An approval is single-use and bound to the exact command that was shown.
  Approvals recorded by older versions no longer count; approve again.
- Interrupted missions wait for a person instead of restarting on their own.

### Removed

- Removed `frontend/prototype/test.html`: it came from Google AI Studio
  with no author or licence recorded, so no MIT claim is made for it in
  this release. See [docs/PROVENANCE.md](docs/PROVENANCE.md).

### Fixed

- Security: a drone can no longer plant `.git/config.worktree` for git on the
  host to read later; trusted git commands no longer come from the caller's
  `PATH`; `git checkout -B`, `git checkout <commit> <file>`, `git branch -f`,
  `git tag -f`, `git reset --merge` and joined or shortened options of these
  commands now need approval.
- A vault, index or root that is reached through a symbolic link now leads the
  OMP extension to the same mission store as `brain` and `unimatrix`.

### Known limits

- The privileged approval broker is experimental, off by default and not
  installed by `install.sh`. Its live qualification (gates G2 to G5) is
  deferred to a future milestone.
- Qualified on Linux only.
- The clean install with OMP was tested without a live model, so drones did
  no real work in that test.
- The OpenRC service file has not run under a real `openrc-run`.

See "Security model and honest limits" in the [README](README.md) and
[SECURITY.md](SECURITY.md).
