# AGENTS.md

Exemplar is a small Python program that reviews a local diff, and a worked example of the principles in [ECOSYSTEM.md](ECOSYSTEM.md). [README.md](README.md) says what the commands do.

## Run it

```bash
python -m pip install '.[test]'   # Python 3.12+
python -m pytest -n auto          # everything, including the installed commands
exemplar review my_changes.diff
```

Exit codes: 0 pass, 1 warn, 2 block, 3 error.

Tests under `tests/standalone` run the installed package, so install again after you change `src/`. Three permission tests fail when run as root.

## How it fits together

`diff → intake → circuit → reviewers → assessor → reporter`

- Each component is `src/<name>/<name>.py` and imports as `exemplar.<name>`.
- `src/cli/pipeline.py` is the only place that joins the components. Start there.
- `src/cli/local.py` holds the reads behind `trust`, `history` and `adopt`.
- `src/mcp_server` defines tool handlers only. It has no transport, so it can't be started as a server.
- Each component defines its own copy of the shared types. This is a known cost, and `decomposition/type_registry.json` is the reference when two copies disagree.
- `contracts/root` and `tests/root` describe a component that was never built. `conftest.py` leaves those tests out of the run.

## Rules

- Prove a change by running the real command. A test that replaces the part it is about proves the stand-in.
- Never let an incomplete review read as a clean one. Add what was skipped to `limitations`.
- Only event delivery may fail quietly. Every other failure reaches the caller.
- Models are frozen and refuse unknown fields.
- Output is the same for the same diff and configuration. Put no clock time in a report.
- Keep company, vendor and framework specifics out. They belong in configuration.

## Red lines

- Don't change `contracts/`, `constraints.yaml`, `trust_policy.yaml`, `component_map.yaml`, `schema_hints.yaml`, `prompt.md`, `decomposition/type_registry.json` or `decomposition/tree.json`. They are the agreed inputs.
- Don't delete anything under `tests/`.
- Don't use `eval()`, `exec()` or `__import__()`.
- Don't catch `ImportError` and carry on.
- `docs/` is a public website that publishes from `main`. Change it only when its owner has agreed.
