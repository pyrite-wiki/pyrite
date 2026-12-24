---
id: map-validation-qa-and-pinning-tests
title: "What test fails if code goes around this rule? Topic map: validation, QA and the tests that pin the design"
type: note
tags:
- map
- design
- qa
- validation
- testing
- invariants
- structural-tests
- evaluation
- rubric
---

# What test fails if code goes around this rule?

Answers "how is this rule enforced and what test fails if code goes around it?",
"what do QA and gates check?", "how should a test for a design rule be built?".
Layer 2 under [[design]] (P8, P9). Each other map lists its own pinning tests;
this one collects the method.

## The design today

1. A write is validated against the type's schema (required, type, options);
   plugin validators add domain rules; an enum is checked by one function on
   every path. **decided** [[adr-0008]].
2. Types, KBs and gates carry rubrics; a gate criterion is a named `checker`
   (auto-evaluated), `judgment` or `agent_responsibility` (always pass).
   **decided** [[adr-0021]]; plugins add checkers through `get_rubric_checkers`
   ([[adr-0002]]).
3. A rule is enforced at one point, with a test that fails when new code goes
   around it: the authorization guard walks every REST operation and MCP tool,
   and its allowlist only shrinks. **decided** [[adr-0037]] section 5.
4. Characterization goldens are written before a migration; a migration PR may
   not change one. **decided** [[adr-0037]] migration.
5. A state-machine test drives the real storage with a property-based harness:
   one strict expected failure per known violation, failing with an
   `AssertionError` that names the invariant; a pinned seed; mutation checks that
   turn it red; an unexpected pass fails the suite. **decided** [[adr-0038]]
   (the harness landed; accepted 2026-10-03).
6. Plugins run a conformance kit on themselves: structure, signatures, scoping
   through the real dispatcher, writes make files, no imports beyond the façade.
   **accepted, not built** [[adr-0040]] section 6.
7. Tests are layered by cost: commit hooks (seconds), pre-push affected tests, a
   PR check on top of current `dev`, a push-to-`dev` smoke job of the assembled
   artifact, then release checks. **decided** [[adr-0032]] sections 3 and 3a.
8. Docs that teach a command run as that command's test; the passage is written
   first and its examples are the test, over files Pyrite did not write.
   **decided** ADR-0041 to ADR-0045 acceptance sections; [[design]] P9.
9. A benchmark with a pass criterion decides a backend question. **decided**
   [[adr-0016]].
10. QA reports what Pyrite no longer repairs on save: files with no `id:`,
    aliases, schema-behind files, links to retired derived ids. **decided**
    ADR-0042 decisions 7 and 8.
11. A ratchet list only shrinks on a pull request; slack is tightened by a weekly
    job (`@pytest.mark.ratchet_slack`, `scripts/tighten_ratchets.py`). **decided**
    [[adr-0054]] (file status `accepted`; its status note still says proposed).

## Invariants a test could check

- A new REST route or MCP tool without a declared action fails CI; a handler
  that compares roles fails the grep ratchet ([[adr-0037]] section 5).
- Required CI check names are pinned by a test, so a renamed job cannot silently
  unprotect a branch ([[adr-0032]] migration step 5).
- `fix:` commits must touch `tests/` ([[adr-0032]]'s hooks); once built, a
  change to the plugin API snapshot needs a `plugin-api` changelog fragment
  ([[adr-0040]] section 4).
- Each xfail in the invariant harness is tied to one issue and fails with its
  invariant id; removing a fix without removing its xfail fails ([[adr-0038]]).
- `docs/*.yaml`, templates and presets satisfy their own enum rules
  ([[adr-0008]] point 6).

## ADRs in reading order

[[adr-0032]] (layers), [[adr-0037]] (guards), [[adr-0038]] (the harness method),
[[adr-0008]] (validation), [[adr-0021]] (gates), [[adr-0016]] (benchmarks),
[[adr-0040]] (the kit). Standard `testing-standards`.

## Where the code starts

Components [[qa-service]], [[rubric-checkers]], [[llm-rubric-evaluator]],
[[schema-validation]]. Paths: `pyrite/services/qa_service.py`,
`pyrite/services/rubric_checkers.py`, `pyrite/schema/enum_check.py`,
`scripts/test-affected`, `.pre-commit-config.yaml`, `scripts/run_tutorial.sh`.

## Tests that pin it

- Structural guards, invariants, and contracts:
  `tests/test_every_entry_point_passes_the_policy.py`,
  `tests/test_read_scoping_is_structural.py`,
  `tests/test_kb_write_guard_is_structural.py`, `tests/test_layer_boundaries.py`,
  `tests/test_storage_invariants.py` and `tests/test_task_claim_machine.py` (state
  machines over CLI, REST and MCP; a deeper weekly run in
  `.github/workflows/state-machines-weekly.yml`), `tests/test_plugin_contract.py`,
  `tests/test_dev_process_config.py`, `tests/test_enum_enforcement.py`,
  `tests/characterization/`, `tests/e2e/`, `tests/test_gates.py`.
- Surface-map registries governing CI pins and test selection (and their
  companion tests): `tests/pins_surface.py` (`tests/test_pins_surface.py`),
  `tests/wide_surface.py` (`tests/test_wide_surface.py`),
  `tests/tooling_surface.py` (`tests/test_tooling_surface.py`), and
  `tests/experimental_surface.py` (`tests/test_experimental_surface.py`).
- Doc-as-test and skill/doc contract suite (`tests/test_doc_*.py`, 11 modules):
  `tests/test_doc_agent_contracts.py`,
  `tests/test_doc_agentic_development_tutorial.py`,
  `tests/test_doc_agentic_teammate_clone.py`,
  `tests/test_doc_contributor_claims.py`,
  `tests/test_doc_developer_skills.py`,
  `tests/test_doc_kb_lifecycle_skill.py`,
  `tests/test_doc_pinning_entry_ids.py`,
  `tests/test_doc_research_skills.py`,
  `tests/test_doc_white_labeling.py`,
  `tests/test_doc_wiki_in_20_minutes_tutorial.py`, and
  `tests/test_doc_write_as_patch.py` (ADR-0042; shared by [[adr-0041]]).
- Executable tutorials in CI's `smoke` job (`.github/workflows/ci.yml`, via
  `scripts/run_tutorial.sh`): `docs/getting-started.md`,
  `docs/tutorials/pyrite-in-20-minutes.md`,
  `docs/tutorials/agentic-development.md`, and
  `docs/tutorials/a-wiki-in-20-minutes.md`.

## Known gaps

- Doc-as-test coverage is partial across the architecture ADRs: eleven
  `tests/test_doc_*.py` contract modules exist and `scripts/run_tutorial.sh`
  runs four tutorials in the `smoke` job (`docs/getting-started.md`,
  `docs/tutorials/pyrite-in-20-minutes.md`,
  `docs/tutorials/agentic-development.md`, and
  `docs/tutorials/a-wiki-in-20-minutes.md`; [[adr-0032]]). [[adr-0041]] shares
  ADR-0042's existing runner (`tests/test_doc_write_as_patch.py`), though
  acceptance coverage over ADR-0041/ADR-0042 remains incomplete (remaining
  `KNOWN_DIVERGENCES` xfail and broader hand-authored/other-tool corpus
  criteria). The separate doc-as-test runners proposed in ADR-0043
  (`tests/test_doc_who_can_do_what.py`), ADR-0044
  (`tests/test_doc_internal_pull_requests.py`), and ADR-0045
  (`tests/test_doc_adding_a_type.py`) are unwritten.
- [[adr-0037]] themes 3b to 5 have not landed, so its allowlist is not empty and
  the four older structural tests have not folded in.
- `judgment` criteria cannot fail by design ([[adr-0021]]).
- No QA command checks a claim against its source. The factual-verification
  backlog items are marked done, but nothing was built. The CLI's
  `qa assess --tier 2` records `pass` without calling a model. Proposed:
  [[claim-verification-in-qa]] and ADR-0047.
- [[adr-0032]] section 3b is `proposed` inside an accepted ADR and
  `scripts/release.py` does the opposite; the merge method is stated two ways
  ([[adr-audit-2026-10]]); the live repository settings were not verified.
- Not decided: whether a wrong declaration (right presence, wrong action) is
  caught outside the generated matrix ([[adr-0037]] costs).
