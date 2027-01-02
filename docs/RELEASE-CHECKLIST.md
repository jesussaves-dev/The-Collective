# Release checklist: public beta

Feature freeze is in effect: fixes, tests and documentation only. A box is
ticked only with evidence for the exact commit that will be released.

## On the final candidate

Checked on `cb95ede`; only this file changed afterwards.

- [x] Both full suites pass on a clean clone.
- [x] Clean install, check, first note, search, web UI start and uninstall
      work in an empty home directory, standalone and with OMP.
- [x] Both interfaces report the same vault, index and mission store.
- [x] Independent security review by a different model family; every
      confirmed finding fixed and reviewed again.
- [x] Secret and privacy scan of the tree and of every branch and tag that
      will be public, including commit messages and pull request text.
- [x] `NOTICE.md` matches what the code uses.
- [x] README, user guide and `--help` name the same options.

## Owner only

- [x] Frontend prototype removed from 1.0.0-beta.1; no author or licence
      could be established, so no MIT claim is made for it (see
      [PROVENANCE.md](PROVENANCE.md)).
- [x] Old branches stay public; nothing is deleted or rewritten.
- [x] "Private vulnerability reporting" is enabled; SECURITY.md links to it.
- [ ] Set `docs/assets/social-preview.png` as the social preview image.
- [ ] Approve merge, tag and release.

## Not a blocker, stated as a limit

- The approval broker is optional and off by default. It passed a staging run
  in a disposable virtual machine. Live qualification follows
  [ascension/LIVE-QUALIFICATION-PLAN.md](ascension/LIVE-QUALIFICATION-PLAN.md).
- The OpenRC service file has not run under a real `openrc-run`.
