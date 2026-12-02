---
id: adr-0053
title: Pyrite is a family of tools; the knowledge base ships as Pyrite Wiki (pyrite-wiki) and the research client as Pyrite Proviso (pyrite-proviso)
type: adr
tags:
- architecture
- naming
- packaging
- positioning
importance: 5
adr_number: 53
status: proposed
deciders:
- markramm
date: "2026-12-02"
---

# ADR-0053: Pyrite is a family of tools; the knowledge base ships as Pyrite Wiki (pyrite-wiki) and the research client as Pyrite Proviso (pyrite-proviso)

## Context

Pyrite has grown into more than one tool. The knowledge-base engine in this repository is one. Proviso (pyrite-wiki/proviso), the federated primary-record research client renamed from evidence-search in 0.1.0a2, is another. They share a purpose: knowledge an AI agent can write *and check*. The engine stores typed claims as Markdown files in git, with schemas enforced in code. Proviso fetches the primary records behind claims, with typed outcomes (`Hit`, `VerifiedAbsence`, `AccessBlocker`, `RateLimited`, `AwaitingHuman`, `Held`), so an agent can say "the record shows" or "the record does not show" and be held to it.

Three facts force a naming decision before the 0.27 alpha announcement:

1. **The `pyrite` distribution name on PyPI is unavailable to the project.** It belongs to an account that predates PyPI's two-factor requirement and is locked. No wheel can be published under it. As checked on 2026-12-02, `pyrite-wiki` and `pyrite-proviso` are free, and plain `proviso` is taken.
2. **The project already lives under the name "Pyrite Wiki":** the GitHub organisation `pyrite-wiki` and the domain `pyrite.wiki`.
3. **A product review (2026-12-02) found the project's differentiator is trust,** and that it shows in no current name. Neighbouring tools (agent memory layers, Markdown MCP servers) store text, but cannot say whether what they store is true or where it came from.

Renaming costs almost nothing today. Neither tool has PyPI users, Proviso is at 0.1.0a2, and the alpha has not been announced. It will never be cheaper.

## Decision

1. **Pyrite is the name of a family of tools,** not of one package. Its mission line: *knowledge infrastructure AI agents can check: typed claims, primary records, and honest absence.* ("Truth-functional" is the idea behind it; the plain line is what readers see.)
2. **The products and their distribution names:**

   | Product | PyPI distribution | Import package | Command | Repository |
   |---|---|---|---|---|
   | Pyrite Wiki (this repository) | `pyrite-wiki` | `pyrite` (unchanged) | `pyrite` (unchanged) | pyrite-wiki/pyrite |
   | Pyrite Proviso | `pyrite-proviso` | `proviso` (unchanged) | `proviso` (unchanged) | pyrite-wiki/proviso |

   Future tools take the form "Pyrite <Name>", with distribution `pyrite-<name>`.
3. **Only names that have no users yet change:** the product names in prose, the PyPI distribution names, and the docs and website copy. Import packages, CLI commands, MCP server names, config paths (`~/.pyrite`), environment variables (`PYRITE_*`), the `kb.yaml` format and every JSON contract keep their names. So this decision removes or renames no public option, and needs no deprecation release.
4. **Publishing uses PyPI Trusted Publishing from GitHub Actions,** with no password or long-lived token, so a lost account cannot lock the project out again.
5. **The bare `pyrite` name on PyPI stays a recovery goal, not a dependency.** If the old account is recovered, `pyrite` may be published as a thin package that depends on `pyrite-wiki`. Nothing waits for that.
6. **The alpha announcement leads with one product.** The 0.27 announcement is Pyrite Wiki, for one user segment. Proviso appears as the second act: how your agents check what they write. The family line is the organisation's mission, not the announcement's headline.

## Consequences

- **`pip install pyrite-wiki` becomes the install line.** `import pyrite` and the `pyrite` command are unchanged, so no existing script, config or agent instruction breaks.
- **Proviso's distribution changes from `proviso` (never published) to `pyrite-proviso`.** Its command stays `proviso`.
- **Every place the names are described must change together:**
  - the README and docs/getting-started.md (install line and product name);
  - `pyproject.toml` `name` here and in Proviso;
  - `publish.yml` (Trusted Publishing, the new name);
  - the pyrite.wiki website (pyrite-wiki/pyrite-website);
  - the Transparency Cascade open-source page;
  - Proviso's README and its usage skill;
  - the `pyrite-dev` skill and CONTRIBUTING where they name the install;
  - the CHANGELOG entry for the release that first publishes.
- **The name "Pyrite" (fool's gold) becomes part of the pitch:** infrastructure for telling true from false.
- **Risk: a family name can dilute focus** while the binding constraint is getting users. Decision 6 is the guard. Each announcement names one product and one job.

## Alternatives considered

- **Keep "Pyrite" and publish as `pyrite-kb`:** fixes PyPI, but leaves the org, the domain and the package telling three different names, and gives Proviso no home.
- **Wait for account recovery:** blocks the alpha on a support queue of unknown length.
- **A new name altogether:** throws away the org, the domain and the contributors' recognition, for no gain.
