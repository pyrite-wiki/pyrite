---
id: adr-0059
title: "The caller crosses the engine line as data: a bound session carries reach, acting identity and a verb set per KB"
type: adr
tags:
- architecture
- security
- authorization
- storage
importance: 5
adr_number: 59
status: proposed
date: "2026-12-23"
---

# ADR-0059: The caller crosses the engine line as data: a bound session carries reach, acting identity and a verb set per KB

## Status note

Proposed 2026-12-23. The maintainer agreed the idea and asked to see the
design; this is that design, with the counter-case and the open questions.
Nothing here is built. No code moves until it is accepted. It was written
from a reading of the code and the ADRs; no server was run. The spike on
#2718 (one read and one write, end to end, with the ADR-0052 canary run
before and after) is the evidence still missing, and its report is added
here before acceptance.

If accepted it amends, at the engine line only:

- **ADR-0037 decision 3** ("Services take a principal: later. This is
  revisited once the security review reports."). The policy still decides
  once, at the surface's entry point. What it decided now travels as a value
  instead of in the background. **The condition that decision set has not
  been met:** the security review (#586) is open and has not reported; its
  last groom (2026-11-16) says its first task had not started. Accepting
  this ADR would revisit decision 3 ahead of the review. That ordering is
  question 9.
- **ADR-0052 decision 1** (`acting.is_local_process()` is the reach). Below
  the services, reach becomes a field of that value.

It depends on ADR-0058 (the engine interface, proposed).

## Maintainer answers (2026-12-23)

The maintainer answered every question below on 2026-12-23 (recorded on #2718). The ADR stays `proposed`: per question 9 it is accepted or rejected after the security review (#586) reports, with the #2718 spike as an input.

| # | Answer |
|---|---|
| 1 | Yes: ADR-0037 decision 3 is amended at the engine line (option B). |
| 2 | A verb set on the interface, populated from the role ladder. |
| 3 | The holder rule stays the task service's for now; the engine only carries `acting`. |
| 4 | The writer's `read_only` check stays as the floor; the policy may also strip `write` early. |
| 5 | Out of scope for this ADR; spiked separately in #2746. |
| 6 | Plugins declare the verbs they need, shown to the operator at install; enforced by narrowing. |
| 7 | Anonymous readers get a normal session: reach `network`, `read` on public KBs only. Private KBs, a common case, give an anonymous caller nothing: not readable, and answered the same as a KB that does not exist. |
| 8 | Yes: grants stay database rows until ADR-0039's registry file lands; only the handle split (#2719) happens now. |
| 9 | Run the #2718 spike, give this ADR to the security review as an input, and decide after the review reports. The ADR-0057 slices and the `KBService` split do not wait. |

## In short

Pyrite decides who a caller is and what they hold: users, roles, grants,
tiers and sessions stay Pyrite's. The engine is told the result, as data, on
every call: where the call comes from, who is recorded as acting, which
verbs it may use on which KBs, and where a write lands. The engine enforces
that mechanically, from one table that says which verb each operation
needs. It never knows what a user or a role is. A plugin gets the same
session, narrowed, and never the database.

## Context

Where each authorization question is answered today:

| Question | Answered by | How it reaches the code that reads files |
|---|---|---|
| Who is this? | The surface builds a `Principal` (`services/access_policy.py`) | It does not |
| May they do this to this KB? | `AccessPolicy.authorize` / `.require`, asked at the entry point | It does not: "Services do not take a principal" |
| Which KBs may a read span? | `AccessPolicy.read_scope`; surfaces pass a set of KB names to index reads | **As data** |
| Who is recorded as acting? | `acting.acting_for`, bound once per call | Ambient (a context variable) |
| Is this the operator's own process? | `acting.is_local_process`, bound by the CLI root and stdio MCP; read by `utils/kb_files.py`, `git_hardening.py`, `egress.py`, `yaml.py` | Ambient |
| May this caller see text quoting a KB's bytes? | `acting.may_read_kb`; read by `exceptions.kb_owned` | Ambient |
| Where does the write land? | `write_target.write_target`; the plugin context swaps `config` and `db` while one is bound | Ambient, by substituting the handle |
| Is the KB read-only? | `KBConfig.refuse_writes`; each writer asks | Per call site |
| Which tools exist for this caller? | The MCP tier | It does not |
| What may a plugin do? | Nothing limits it (ADR-0040 section 5: no sandbox) | n/a |

Three things follow.

1. **Read scope already crosses as data.** That is the pattern to finish,
   not a new idea. The standard
   `scope-parameters-are-required-forgetting-one-fails-closed` says a scope
   argument has no default; the index protocol's signatures predate it, and
   the port brings them in line.
2. **Everything else crosses ambiently or not at all.** The reach rules of
   ADR-0052 are enforced inside the file reader, beneath the engine line,
   from a context variable set two layers up. It works in one process. It is
   invisible in the interface, so an interface drawn over storage could not
   state the rule it depends on.
3. **A plugin is outside the model.** ADR-0043 decision 7: a plugin has no
   principal; the dispatcher injects identity into arguments. A plugin
   holding the index handle is limited by convention and by the dispatcher's
   test on each registered tool. That is ADR-0040's stated trust model, and
   #1315 is one visible consequence. A scoped handle replaces it.

## Options

| | A. The engine trusts its caller | B. The caller crosses as resolved data | C. The engine owns the policy |
|---|---|---|---|
| What crosses | Nothing about identity; scope sets where they exist today | A `Caller`: reach, acting key, verbs per KB, landing | A principal; the engine looks up grants |
| Who resolves roles and grants | Pyrite | Pyrite (`AccessPolicy`), once per call | The engine |
| Who enforces | Each surface and service | The engine, mechanically, on every call; services still ask the policy for a decision and an error shape | The engine |
| ADRs touched | none | Amends ADR-0037 decision 3 and ADR-0052 decision 1 at the engine line | Reverses ADR-0037 section 1 and ADR-0043 decision 5 |
| A second implementation of the interface | Enforces nothing; correct only if every client is Pyrite | Enforces the same rules from the same data; conformance vectors test it (ADR-0061) | Must re-implement the role ladder, default roles, the anonymous tier and grant storage |
| A plugin | Gets the raw handle, or a Pyrite-side wrapper that is a second enforcement point | Gets a session opened with the caller's value, narrowed; it cannot widen it | Would need its own principal, which ADR-0043 decision 7 rules out |
| Cost | none now; the ambient crossing stays | One bound session on every port; about 30 ambient reads move; scope defaults go | Largest: users, sessions and grants move under the line |

## Decision

**B, as a bound session.**

**1. The `Caller` value.** Built only by the access policy. Immutable.
Serialisable. Four fields:

| Field | Values | Note |
|---|---|---|
| `reach` | `local` or `network` | A field, not a context variable. Never derived from a role (ADR-0043 P14, ADR-0052 decision 1) |
| `acting` | an account key, the operator, or nobody | "Nobody" is never the operator (`acting.py`'s rule, kept) |
| `grants` | per KB, a set of verbs; or all | A set, not a rung on a ladder |
| `landing` | canonical, or a named change set | ADR-0044 |

**2. The session.** `engine.session(caller)` returns the ports of ADR-0058.
No port is reachable without one. A session cannot be widened; it can be
narrowed (decision 6). "Forgot the caller" cannot be written, where a
`caller=` argument with a default could be. No port method has a default
for a scope.

**3. Verbs, and one table.** The starting verb set is `read`, `write`,
`claim`, `meta-append` and `admin`. Today's role ladder maps onto it:
`read` gives {read}; `write` gives {read, write, claim, meta-append}; the
operator holds all. ADR-0043 decision 6 already names capabilities as the
direction, so a set costs nothing now and spares the interface a change when
they arrive.

Each engine operation names the verb it requires in **one
operation-to-capability table**, which is data. The session checks every
call against it at one point. The table is what the authorization
conformance level reads (ADR-0061, O4), so the rule and its test share one
source.

**4. Which decisions are whose.**

| The engine enforces (mechanical; must hold whoever calls) | Pyrite decides (needs users, config or a transport) |
|---|---|
| A read or write names a KB inside the caller's grants, or the answer is the same as for a missing KB | Who the principal is: sessions, API keys, OAuth, the operator credential |
| A cross-KB read (search, backlinks, counts, graph) includes only rows from KBs in the caller's read set, at every hop (ADR-0043 decision 4) | The role ladder, `default_role`, the anonymous tier, grant storage and resolution |
| The operation's verb is in the caller's set for that KB (the table) | Which KBs exist and their policy fields (the registry, ADR-0039) |
| Network reach: bytes only from files inside a KB root; no outside text in an answer (ADR-0052 N1, N3, N4) | Whether a call is network or local (the surface's root binds it), and the environment for subprocesses (N2: git is a service above the line) |
| A write lands where the caller's `landing` says, never canonical by fallback (ADR-0044) | Computing the landing; creating and merging change sets |
| Compare-before-replace; only a loaded entry is written (ADR-0042 decision 10, ADR-0057) | MCP tiers and which tools are listed; rate limits; the live-update socket's lifetime |
| The acting key is recorded on a meta record as given; the engine never invents one | Person arguments and the acting identity injected into tool calls |
| | Which capabilities a plugin is granted, and the operator's `plugins` list |
| | The error envelope and HTTP status for a refusal |

The line between the columns: **the engine never knows what a user or a
role is.** It sees "this call may use these verbs on these KBs, comes from
this reach, acts as this key, lands here".

**5. The fence.** No module under the engine reads a context variable for
identity or reach; a test fails when one does. The constructor for the
operator's own local caller is used only at composition roots and is
counted, as unscoped reads are counted today.

**6. What a plugin gets.** `ctx.kb` is
`engine.session(caller.narrowed_to(plugin))`: the intersection of the
caller's grants and the verbs the plugin declared. A read-only plugin cannot
write even for the operator. Reads see what the caller may read, including
the caller's change set (which fixes #1315 by construction). There is no
`ctx.db` and no raw connection in the contract (ADR-0060).

**This is not a sandbox.** ADR-0040 section 5 stands: a plugin is installed
Python and can import anything. The handle makes the right thing the only
documented thing, and the plugin test kit's import check makes the wrong
thing fail the plugin's own CI. The docs say so plainly.

## The counter-case

Option A is what ADR-0037 decided on purpose: "the policy is asked at each
surface's entry point". That was three months ago and it has held. Option B
changes the most security-sensitive code in the project, at every place
that opens the database or builds a service from it, during a stretch whose
promise is fewer failures. (`tests/test_layer_boundaries.py` pins those
places: `COMPOSITION_ROOTS` has 33 rows, counted as
`len(COMPOSITION_ROOTS) == COMPOSITION_ROOTS_SIZE`. A row is a (function,
rule) pair, so the 33 rows are 20 scopes, 16 functions and 4 module-level
scopes, in 4 modules.) If no
second implementation of the interface and no less-trusted plugin is
intended within a year, A plus a Pyrite-side scoped wrapper for plugins is
cheaper and touches less.

The case for B anyway: the code beneath the services *already* decides by
reach. ADR-0052 put that there. B does not add a decision to the engine; it
makes visible one that is made today from state the interface cannot show.
Without it, the plugin handle is a second enforcement point beside the
first, and "many users" is enforced by every surface remembering, which is
the shape principle 8 calls "not yet a rule".

## Consequences

- One parameter becomes one session on every port. About 30 ambient reads
  beneath the services move to a field.
- `read_only` gets one enforcement point inside the engine (question 4).
- The ADR-0052 canary (`tests/test_network_calls_borrow_nothing.py`) and the
  four N-ratchets must be green and unchanged before and after every step.
  Each pull request under #2718 names those runs.
- Many users (#586, #587, #1486, #1840) is designed against this value. The
  authorization matrix (#587 phase 1) can be written now, as data, whichever
  option is chosen.
- Risk: a wide change to authorization code. The maintainer reviews every
  pull request under #2718.

## This ADR is wrong if

Reach cannot move off context variables without changing an answer the
ADR-0052 tests pin. If the spike's canary run differs before and after, B is
more expensive than stated here, and A with a Pyrite-side plugin wrapper is
the fallback.

## Questions for the maintainer

| # | Question | Recommendation |
|---|---|---|
| 1 | Is ADR-0037 decision 3 amended at the engine line (option B)? | Yes |
| 2 | A role ladder or a verb set on the interface? And is the starting set (`read`, `write`, `claim`, `meta-append`, `admin`) right? | A verb set, populated from the ladder |
| 3 | Is the holder rule (only the holder of a held entry changes its assignee) the engine's or the task service's? It needs `acting`. | The task service's for now; the engine only carries `acting` (ADR-0058 question 4) |
| 4 | Is `read_only` a property of the KB that the writer checks (today: `KBConfig.refuse_writes`, asked by each writer whoever calls), or a missing `write` verb in every caller's grants? | **Keep the writer's check as the floor.** Moving the rule into grants gives one mechanism, but it fails open: today a write to a read-only KB is refused where the bytes are written, whatever the caller holds; under grants alone, any caller value built with `write` by mistake (a policy bug, the operator's local constructor, a job given "all") writes to a KB marked read-only. The policy may also strip `write` so the refusal comes early, but the check beneath stays. One point for it inside the engine, in place of the 10 modules that call `refuse_writes()` today (9 in `pyrite/`, 1 in software-kb; counted as non-test files containing the call), is the gain worth taking |
| 5 | If the engine is ever reached across a process boundary, does it trust the `Caller` it is handed? | Out of scope now. Record that the value is designed so it can be signed, and that today's transport is a function call |
| 6 | Does a plugin declare the verbs it needs, shown to the operator at install? | Yes, as data on the plugin class beside `capabilities`; enforced by narrowing |
| 7 | Does the anonymous principal get an engine session, or only a pre-rendered public read? | A session with reach `network` and `read` on the public KBs: the same path as everyone |
| 8 | Do grants stay database rows until ADR-0039's file lands, with only the handle split now (#2719)? | Yes |
| 9 | ADR-0037 decision 3 says the question of services taking a principal is revisited once the security review (#586) reports. It has not. Is this ADR decided before the review, after it, or is the review's threat model re-run against this design first? | Run the spike on #2718 and let the review read this ADR as an input; accept or reject after the review reports. The ADR-0057 slices and the `KBService` split do not wait on it |
