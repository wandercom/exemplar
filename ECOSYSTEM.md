# Take the ideas, keep your architecture

Exemplar shows a set of engineering principles in one small, working program. You can adopt any one of them alone, in any language, with the tools you already run. Nothing here needs a particular framework, vendor or package.

This repository is one answer, written in Python with Pydantic. Yours can look different and still meet the same principle.

## The principles

| Principle | How this repository shows it | Ways you may already meet it | When to skip it |
|---|---|---|---|
| **Settle the contract before the code.** Say what a boundary accepts, returns and refuses. | `contracts/` and its tests | An OpenAPI, protobuf or JSON Schema file that generates your types | A private helper with one caller |
| **Check data where it enters.** Types that vanish at runtime don't protect a boundary. | `src/config`, `src/intake` | Zod, Effect Schema, Pydantic, or generated validators | Data your own code just built |
| **Give each fact one owner.** Everyone else reads it or derives it. | The report owns the decision, and every format is drawn from it | A service that owns its tables, and a written rule on who may write | Never, though a copy marked as a copy is fine |
| **Give each worker only the access it needs.** | Each reviewer sees only the files and data classes its policy allows | Scoped tokens, database roles, network policy | Never for anything that writes or leaves your system |
| **Put a limit on every wait.** | `src/circuit` stage timeouts | Deadlines in your HTTP client and database pool, or a service mesh | Never for a call that leaves the process |
| **Decide what each failure means.** See below. | A failed stage turns a pass into a warning | Typed errors, sagas, a workflow engine, scheduled cleanup | Never |
| **Say what you did not check.** An incomplete result must never read as a clean one. | `coverage` and `limitations` in every report | "Skipped" as a visible state in CI and dashboards | Never |
| **Leave evidence someone else can check.** | The event log and the report's checksum | OpenTelemetry traces, audit tables, build provenance | Work that is cheap to repeat |
| **Let someone other than the author test it.** | `tests/*/goodhart`, written against the contract | A second reviewer, property tests, tests on recorded real traffic | Small changes with an obvious outcome |
| **Write down the lines you won't cross before you start.** | Red lines in `AGENTS.md` | Branch protection, required checks, agent permissions | Never for steps that can't be undone |

## Decide what each failure means

Ignoring a failure is safe only when the failed work was optional. Sort every call you make into one of three kinds.

1. **Optional.** Telemetry and hints. Carry on, and make the loss visible somewhere.
2. **Needed and safe to repeat.** Report the failure, then retry the same operation with the same identity.
3. **Needed and unsafe to repeat.** Stop, record that it stopped, and clean up. Don't retry blindly, because the first attempt may have worked.

In this repository only event delivery is optional. A review that can't finish says so.

## What this repository does not prove

- **The checksum is not a signature.** `verify_seal` detects a report that changed by accident. Anyone can edit a report and compute a new checksum, so it says nothing about who wrote or approved it. Use a signature from a key you control when that matters.
- **A trust weight is a setting.** `exemplar trust` prints the weights in your configuration. No command learns or changes them.
- **Passing tests can hide a broken program.** This project once had about two thousand passing tests while no command worked, because the tests replaced the parts they were meant to join. Keep at least one test that installs and runs the real thing. Here that is `tests/standalone`.

## Starting in an existing system

1. Pick the last failure that hurt, and find the principle that would have caught it.
2. Look for where your system already meets that principle elsewhere, and copy that pattern first.
3. Add the smallest check that fails when the principle is broken, and run it on every change.
4. Stop there until the next one earns its place.

## Names you will see in the code

Component names such as Pact, Baton, Ledger, Arbiter, Chronicler, Tessera and Kindex are separate open-source projects whose ideas this repository borrows. The code here is self-contained. It doesn't call them, and you don't need them.
