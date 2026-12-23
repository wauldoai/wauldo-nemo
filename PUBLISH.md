# Releasing

Releases are built and published by `.github/workflows/publish.yml` through PyPI
Trusted Publishing. Do not upload by hand: a manual upload has no provenance
attestation.

1. Set the same version in `pyproject.toml` and `src/wauldo_nemo/__init__.py`
   (a test compares them) and date its `CHANGELOG.md` section.
2. Merge to `main` and wait for CI.
3. With a key, run `python examples/run_example.py` and
   `python benchmarks/verdicts.py` against the live API.
4. Tag the merge commit:

   ```bash
   git tag -a vX.Y.Z -m "wauldo-nemo X.Y.Z"
   git push origin vX.Y.Z
   ```

The workflow checks that the tag matches the version, publishes to PyPI, then
creates the GitHub Release.

## One-time repository setup

- Settings > Environments > `pypi`: add yourself as required reviewer, so that a
  pushed tag cannot publish on its own. On PyPI, set the trusted publisher's
  environment to `pypi`.
- Settings > Rules: protect `main` and tags matching `v*`.
- Settings > Advanced Security: enable secret scanning, push protection and
  private vulnerability reporting.
