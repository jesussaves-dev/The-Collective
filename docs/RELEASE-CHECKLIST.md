# Release checklist: public beta

Feature freeze is in effect: fixes, tests and documentation only. A box is
ticked only with evidence for the exact commit that will be released.

## On the final candidate

- [ ] Both full suites pass on a clean clone.
- [ ] Clean install, check, first note, search, web UI start and uninstall
      work in an empty home directory, standalone and with OMP.
- [ ] Both interfaces report the same vault, index and mission store.
- [ ] Independent security review by a different model family; every
      confirmed finding fixed and reviewed again.
- [ ] Secret and privacy scan of the tree and of every branch and tag that
      will be public, including commit messages and pull request text.
- [ ] `NOTICE.md` matches what the code uses.
- [ ] README, user guide and `--help` name the same options.

## Owner only

- [ ] Confirm authorship of `frontend/prototype/test.html` under MIT.
- [ ] Decide which old branches stay public.
- [ ] Enable "Private vulnerability reporting" in the repository settings;
      SECURITY.md links to it.
- [ ] Set `docs/assets/social-preview.png` as the social preview image.
- [ ] Approve merge, tag and release.

## Not a blocker, stated as a limit

- The approval broker is optional and off by default. It passed a staging run
  in a disposable virtual machine. Live qualification follows
  [ascension/LIVE-QUALIFICATION-PLAN.md](ascension/LIVE-QUALIFICATION-PLAN.md).
- The OpenRC service file has not run under a real `openrc-run`.
