# Exemplar

Exemplar reviews a local unified diff and reports findings against added lines. The installed CLI calls intake, the configured stage circuit, policy-scoped built-in reviewers, the trust-weighted assessor and the report formatter.

## Quick start

Install the checkout in a Python 3.12+ virtual environment.

```bash
python -m pip install .
exemplar review my_changes.diff
exemplar review my_changes.diff --format md
exemplar review my_changes.diff --format github --config review.yaml
```

The default format is JSON. Markdown and GitHub formats also go to standard output. Exit codes are 0 for pass, 1 for warn, 2 for block and 3 for an input, configuration or runtime error. “Block” is the assessor's local decision. The command has no publishing or merge action.

## Review coverage

| Changed file | Available checks on added lines |
| --- | --- |
| TypeScript (including TSX), PHP, Ruby, Rust, Go, C# | Text-based style checks for lines above 120 characters, trailing whitespace and mixed indentation |
| Python | Style checks plus Python naming, correctness rules on added text and parseable Python fragments, and import checks across permitted hunks |
| Other text files | The same language-neutral style rules, with the detected language or `unknown` in coverage |

Each JSON finding includes `file_path`, the new-file `line_number`, `rule_id` and `stage`. The `coverage` list names each parsed file and its language. It records how many hunks were submitted to each reviewer after filtering, and which stages returned incomplete results for that file. The `limitations` list explains scope and omissions. A policy exclusion, failed stage, unparseable Python fragment or partially parsed diff raises a pass to warn. A diff without reviewable text hunks exits 3.

Review is offline and advisory. The command reads the diff and configuration. It does not load the working tree, execute changed code, invoke compilers, resolve dependencies, or run the security reviewer. Python correctness uses only the added lines of each hunk. A fragment can be incomplete in isolation even when its enclosing file is valid. A pass means the enabled local checks ran within their stated scope.

## Configuration

`--config` accepts a partial YAML override. The config loader also checks `EXEMPLAR_CONFIG` and then `.exemplar/config.yaml` in the current directory before using built-in defaults. For example, this runs the style stage and excludes generated files.

```yaml
circuit:
  stages: [style]
reviewers:
  style:
    denied_file_patterns: ["generated/*", "*/generated/*"]
```

The circuit follows configured stage order, parallel groups and timeouts. Reviewer enablement, allowed and denied filename patterns, allowed classifications and severity ceilings constrain each stage. Patterns use Python `fnmatch` semantics. A deny match always wins. The local command reviews only hunks classified as public. Intake applies Ledger rules to added lines and uses the configured default label when no rule matches. File paths appear in coverage even when policy excludes the contents.

The assessor uses the configured trust weights and score thresholds. With defaults, one high-confidence low-severity style finding scores 3 and meets the block threshold. A stage's own decision and the final merged decision can therefore differ.

## Reports and seals

The JSON report includes an individual SHA-256 seal over the report, including coverage and limitations. Each invocation starts its own seal with a null previous hash. Review start and circuit stage events go to the local `chronicle_log_path` (default `.exemplar/chronicle.jsonl`) on a best-effort basis. The CLI writes no seal chain, review history or trust updates. Snapshots use a fixed Unix epoch and omit measured stage durations so the same diff and configuration produce reproducible output. The epoch fields carry no wall-clock audit time.

A saved JSON report can be verified with the installed package.

```python
from pathlib import Path
from exemplar.reporter import LocalReviewReport, verify_seal

report = LocalReviewReport.model_validate_json(Path("review.json").read_bytes())
print(verify_seal(report).valid)
```

## Reference components

The repository also contains the governance, learning and MCP component interfaces. Their presence describes the reference design. The runnable path documented above is `exemplar review`. See [ECOSYSTEM.md](ECOSYSTEM.md) for the wider stack.

| # | Component | What It Does |
|---|-----------|-------------|
| 1 | **schemas** | Frozen Pydantic v2 models, StrEnums, field classifications |
| 2 | **config** | YAML config with fail-fast validation |
| 3 | **intake** | Diff parsing, hunk classification |
| 4 | **circuit** | Baton-style stage routing, circuit breakers |
| 5 | **reviewers** | Security, Correctness, Style, Architecture — each policy-scoped |
| 6 | **assessor** | Trust-weighted merge of conflicting assessments |
| 7 | **reporter** | JSON/Markdown/GitHub output with Tessera hash-chain seal |
| 8 | **chronicle** | Structured events at every stage boundary |
| 9 | **learner** | Shadow-mode comparison against human ground truth |
| 10 | **governance** | Signet-Eval preflight: red lines and plan Bs before implementation |
| 11 | **cli** | Entry point, Kindex history, Cartographer adoption scanning |
| 12 | **mcp_server** | MCP tools: exemplar_review, exemplar_trust, exemplar_history |

## What You'll See

Each source file demonstrates a specific governance pattern.

| File | Pattern | What to Look For |
|------|---------|-----------------|
| `schemas.py` | Pact + Ledger | Frozen models, field classifications, StrEnums |
| `config.py` | Constrain | YAML validation, fail-fast, constraint boundaries |
| `intake.py` | Ledger | Diff parsing, field-level classification |
| `circuit.py` | Baton | Stage routing, circuit breaker, parallel execution |
| `reviewers.py` | Agent-Safe + Signet | Policy-scoped analysis, credentials |
| `assessor.py` | Arbiter | Trust-weighted merge, conflict resolution |
| `reporter.py` | Tessera | Deterministic output, hash-chain seal |
| `governance.py` | Signet-Eval | Preflight red lines, plan Bs, Kindex lessons |
| `learner.py` | Apprentice + Stigmergy | Shadow comparison, pattern recording |
| `cli.py` | Pact + Kindex + Cartographer | PACT keys, history, adoption |

## The Stack

| Project | What It Does |
|---------|-------------|
| **Constrain** | Interviews you about boundaries, produces constraint artifacts before code exists |
| **Pact** | Contract-first decomposition, typed interfaces, visible + hidden tests |
| **Signet-Eval** | Preflight red lines and contingency plans, established before goal pressure |
| **Baton** | Circuit orchestration — stage routing, circuit breakers, taint analysis |
| **Sentinel** | Production monitoring, error attribution via PACT keys, contract tightening |
| **Ledger** | Schema registry with field-level data classification (PII, SECRET, INTERNAL, PUBLIC) |
| **Arbiter** | Trust scoring — six-factor model, conflict resolution by weighted merge |
| **Chronicler** | Event collection, story assembly from correlated events |
| **Stigmergy** | Organizational pattern discovery via ART neural networks |
| **Apprentice** | Adaptive model distillation — shadow, canary, primary, autonomous |
| **Kindex** | Persistent knowledge graph across sessions |
| **Cartographer** | Stack adoption scanning for existing codebases |
| **Agent-Safe** | Authorization policy language — SPL in ~2 microseconds, Ed25519 signing |
| **Signet** | Sovereign agent identity — encrypted vault, ZK selective disclosure |
| **Tessera** | Self-validating documents — SHA-256 hash chain, Ed25519 signatures |
| **BlindDB** | Client-side encryption — server stores opaque blobs |
| **HermesP2P** | Decentralized agent messaging — ephemeral, Ed25519 signed |

See [ECOSYSTEM.md](ECOSYSTEM.md) for the full guide — how they compose, integration contracts, invariants, and how to build your own.

## License

MIT
