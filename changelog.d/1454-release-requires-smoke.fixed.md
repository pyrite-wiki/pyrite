- `scripts/release.py` now requires a green `smoke` run on the release commit
  as well as `gate`. `smoke` runs only after the merge to `dev`, so a commit it
  failed on could be tagged, as 0.26.2 was. Wait for the push to `dev` to
  finish, or pass a longer `--wait-ci`. An explicit `--require-check` still
  replaces the default (#1454).
