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

Three more commands read local state and change nothing. They use the configuration found through `EXEMPLAR_CONFIG` or `.exemplar/config.yaml`.

| Command | What it shows |
| --- | --- |
| `exemplar history [--query TEXT]` | Completed reviews in the local event log, newest first, with the decision, finding count and file paths. It also counts any log line it could not read |
| `exemplar trust` | The weight your configuration gives each reviewer |
| `exemplar adopt` | Linter settings in the current directory, and the Exemplar stage that covers similar ground |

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

The JSON report includes an individual SHA-256 seal over the report, including coverage and limitations. Each invocation starts its own seal with a null previous hash. The seal is a checksum and not a signature, so it shows accidental changes and says nothing about who approved the report. Review start, stage and completion events go to the local `chronicle_log_path` (default `.exemplar/chronicle.jsonl`) on a best-effort basis. The completion event holds the decision, the finding count and the file paths, never code. The CLI writes no seal chain or trust updates. Snapshots use a fixed Unix epoch and omit measured stage durations so the same diff and configuration produce reproducible output. The epoch fields carry no wall-clock audit time.

A saved JSON report can be verified with the installed package.

```python
from pathlib import Path
from exemplar.reporter import LocalReviewReport, verify_seal

report = LocalReviewReport.model_validate_json(Path("review.json").read_bytes())
print(verify_seal(report).valid)
```

## Use the ideas without the tool

[ECOSYSTEM.md](ECOSYSTEM.md) lists the principles this repository demonstrates, ways to meet each one with tools you already have, and when to skip it. None of them needs Exemplar or a particular architecture.

## Reference components

`governance`, `learner` and `mcp_server` are working examples of their component contracts, with tests, but no command runs `learner` or `mcp_server`. The MCP module has tool handlers and no transport, so it can't be started as a server. `contracts/root` describes a component that was never built.

| Component | What to look at |
| --- | --- |
| `schemas`, `config` | Frozen models that refuse unknown fields, and configuration that fails at load time |
| `intake` | Diff parsing, and labels on lines that hold secrets or personal data |
| `circuit` | Stage order, parallel groups, timeouts and circuit breakers |
| `reviewers` | Checks that each see only what their policy allows |
| `assessor` | Merging assessments that disagree |
| `reporter` | Reproducible output with coverage, limitations and a checksum |
| `governance` | Event log, policy filter, credentials and checksums |
| `learner` | Comparing automated findings with human decisions |

## Contributing

Read [AGENTS.md](AGENTS.md), which is written for people and coding agents alike.

## License

MIT
