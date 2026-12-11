- **`pyrite init`, `pyrite repo add --discover` and `pyrite-admin` now apply
  the plain-name rule to a new KB (#2244, follow-up to #2287).** These paths
  write `config.yaml` through `PyriteConfig.add_kb` instead of
  `KBRegistryService.add_kb`, so a name such as `a/b` or `My Notes` used to
  register anyway. `pyrite init` and `pyrite-admin kb add` refuse it with
  `INVALID_KB_NAME`; `pyrite repo add --discover`, `pyrite-admin kb discover`
  and `pyrite-admin repo add` leave the bad KB unregistered, name it with the
  rule and carry on with the KBs they can register, as `kb discover --add`
  does. `pyrite init --name "a/b"` now fails where it used to create the KB.
  KBs already written by hand in `config.yaml` are untouched; only new
  registrations are checked.
