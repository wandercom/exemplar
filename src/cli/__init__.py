"""CLI Entry Point for Exemplar.

Argparse-based CLI providing four subcommands (review, trust, history, adopt)
as a thin transport layer over shared core modules. Manages async event loop
lifecycle, maps pipeline results to process exit codes, emits Chronicler events
at stage boundaries, and embeds PACT keys for Sentinel attribution.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Mapping
from enum import IntEnum, Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from pydantic import BaseModel, ConfigDict, field_validator

from .. import learner as _learner
from . import pipeline
from .pipeline import ReviewError, run_local_review

class _ComponentAdapter(SimpleNamespace):
    """Adapt the review calls while retaining the component's other entry points."""

    def __init__(self, component, **operations):
        super().__init__(**operations)
        self._component = component

    def __getattr__(self, name):
        return getattr(self._component, name)


config = _ComponentAdapter(pipeline.config, load_config=pipeline.load_config)
chronicle = pipeline.chronicle
intake = _ComponentAdapter(pipeline.intake, parse_diff=pipeline.parse_diff)
circuit = _ComponentAdapter(pipeline.circuit, route_stages=pipeline.route_stages)
assessor = _ComponentAdapter(
    pipeline.assessor, assess=pipeline.assess, get_trust_scores=pipeline.get_trust_scores,
)
learner = _ComponentAdapter(
    _learner, query_history=pipeline.query_history, scan_linter_configs=pipeline.scan_linter_configs,
)
reporter = _ComponentAdapter(pipeline.reporter, format_report=pipeline.format_report)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class CliExitCode(IntEnum):
    """CLI process exit codes mapping to review outcomes."""
    PASS = 0
    WARN = 1
    BLOCK = 2
    ERROR = 3


class SubcommandName(str, Enum):
    """Valid CLI subcommand identifiers used as dispatch keys."""
    review = "review"
    trust = "trust"
    history = "history"
    adopt = "adopt"


class OutputFormat(str, Enum):
    """Supported report output formats."""
    json = "json"
    md = "md"
    github = "github"


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------
class FilePath(BaseModel):
    """A validated filesystem path string."""
    model_config = ConfigDict(frozen=True)
    value: str

    @field_validator("value")
    @classmethod
    def validate_value(cls, v: str) -> str:
        if not v:
            raise ValueError("FilePath must be non-empty")
        if "\x00" in v:
            raise ValueError("FilePath must not contain null bytes")
        if len(v) > 4096:
            raise ValueError("FilePath must not exceed 4096 characters")
        return v


class PactKey(BaseModel):
    """PACT attribution key for Sentinel tracing."""
    model_config = ConfigDict(frozen=True)
    namespace: str
    function_key: str

    @field_validator("namespace")
    @classmethod
    def validate_namespace(cls, v: str) -> str:
        if v != "EXEMPLAR.CLI":
            raise ValueError(f"PactKey namespace must be 'EXEMPLAR.CLI', got '{v}'")
        return v

    @field_validator("function_key")
    @classmethod
    def validate_function_key(cls, v: str) -> str:
        if not re.match(r"^EXEMPLAR\.CLI\.[a-z_]+$", v):
            raise ValueError(
                f"PactKey function_key must match ^EXEMPLAR\\.CLI\\.[a-z_]+$, got '{v}'"
            )
        return v


class CliArgs(BaseModel):
    """Parsed and validated CLI arguments. Frozen Pydantic model."""
    model_config = ConfigDict(frozen=True)
    subcommand: SubcommandName
    diff_file: Optional[FilePath] = None
    config_path: Optional[FilePath] = None
    output_format: OutputFormat = OutputFormat.json
    query: Optional[str] = None
    debug: bool = False


class CliResult(BaseModel):
    """Internal result from a subcommand handler before exit code mapping."""
    model_config = ConfigDict(frozen=True)
    exit_code: CliExitCode
    stdout_output: str
    stderr_output: Optional[str] = None


class SubcommandDispatchTable(BaseModel):
    """Maps SubcommandName to its async handler function."""
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    handlers: dict


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    """Constructs the argparse.ArgumentParser with all four subcommands."""
    parser = argparse.ArgumentParser(prog="exemplar")
    parser.add_argument("--debug", action="store_true", default=False,
                        help="Enable verbose diagnostic output to stderr")
    subparsers = parser.add_subparsers(dest="subcommand")

    review_parser = subparsers.add_parser("review")
    review_parser.add_argument("diff_file")
    review_parser.add_argument("--config", dest="config", default=None)
    review_parser.add_argument("--format", dest="format", default="json",
                               choices=["json", "md", "github"])

    subparsers.add_parser("trust")

    history_parser = subparsers.add_parser("history")
    history_parser.add_argument("--query", default=None)

    subparsers.add_parser("adopt")

    return parser


def parse_and_validate_args(parser: argparse.ArgumentParser, argv: list) -> CliArgs:
    """Parses raw argv and converts to validated CliArgs struct."""
    args = parser.parse_args(argv)

    if not args.subcommand:
        parser.print_usage(sys.stderr)
        raise SystemExit(2)

    subcommand = SubcommandName(args.subcommand)

    diff_file = None
    config_path = None
    output_format = OutputFormat.json
    query = None
    debug = getattr(args, "debug", False)

    if subcommand == SubcommandName.review:
        diff_val = getattr(args, "diff_file", None)
        if not diff_val:
            raise SystemExit(2)
        diff_file = FilePath(value=diff_val)
        config_val = getattr(args, "config", None)
        if config_val:
            config_path = FilePath(value=config_val)
        fmt = getattr(args, "format", "json")
        output_format = OutputFormat(fmt)

    if subcommand == SubcommandName.history:
        query = getattr(args, "query", None)

    return CliArgs(
        subcommand=subcommand,
        diff_file=diff_file,
        config_path=config_path,
        output_format=output_format,
        query=query,
        debug=debug,
    )


# ---------------------------------------------------------------------------
# Decision -> Exit Code
# ---------------------------------------------------------------------------
_DECISION_MAP = {
    "pass": CliExitCode.PASS,
    "warn": CliExitCode.WARN,
    "block": CliExitCode.BLOCK,
    "error": CliExitCode.ERROR,
}


def map_decision_to_exit_code(decision: str) -> CliExitCode:
    """Pure mapping from ReviewDecision string to CliExitCode."""
    if decision not in _DECISION_MAP:
        raise ValueError(f"Unknown ReviewDecision: {decision}")
    return _DECISION_MAP[decision]


# ---------------------------------------------------------------------------
# Async Handlers
# ---------------------------------------------------------------------------
async def handle_review(args: CliArgs) -> CliResult:
    """Async handler for the 'review' subcommand. PACT: EXEMPLAR.CLI.handle_review"""
    if args.diff_file is None:
        return CliResult(exit_code=CliExitCode.ERROR, stdout_output="", stderr_output="Missing diff file")
    try:
        cfg = config.load_config(args.config_path.value if args.config_path else None)
        with pipeline.review_options(cfg, args.output_format.value):
            try:
                raw = Path(args.diff_file.value).read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                await pipeline.emit_review_started(None, chronicle.emit_event)
                raise
            report = await pipeline.assess_diff(
                raw, emit_event=chronicle.emit_event, parse_diff=intake.parse_diff,
                route_stages=circuit.route_stages, assess=assessor.assess,
            )
            output = await reporter.format_report(report)
        decision = report["decision"] if isinstance(report, Mapping) else getattr(report, "decision", report)
        if isinstance(decision, Enum):
            decision = decision.value
        debug = ""
        if args.debug:
            coverage = getattr(report, "coverage", None)
            debug = "[debug] Review complete" if coverage is None else f"[debug] Reviewed {len(coverage)} file(s)"
        return CliResult(
            exit_code=map_decision_to_exit_code(decision),
            stdout_output=output,
            stderr_output=debug,
        )
    except ReviewError as exc:
        message = str(exc)
    except pipeline.config.ConfigError as exc:
        message = f"Failed to load review configuration ({type(exc).__name__})"
    except (OSError, UnicodeError) as exc:
        message = f"Failed to read local input ({type(exc).__name__})"
    except Exception as exc:
        message = f"Review pipeline failed ({type(exc).__name__})"
    return CliResult(exit_code=CliExitCode.ERROR, stdout_output="", stderr_output=message)


async def handle_trust(args: CliArgs) -> CliResult:
    """Async handler for the 'trust' subcommand. PACT: EXEMPLAR.CLI.handle_trust"""
    try:
        cfg_path = args.config_path.value if args.config_path else None
        cfg = config.load_config(cfg_path)
        with pipeline.review_options(cfg, args.output_format.value):
            scores = await assessor.get_trust_scores()

        lines = ["Reviewer Trust Scores (set in configuration)", "=" * 40]
        for entry in scores:
            if isinstance(entry, dict):
                lines.append(f"  {entry.get('reviewer', 'unknown')}: {entry.get('score', 0.0):.2f}")
            else:
                lines.append(f"  {entry}")
        if not scores:
            lines.append("  No trust scores available.")

        return CliResult(
            exit_code=CliExitCode.PASS,
            stdout_output="\n".join(lines),
            stderr_output="",
        )
    except Exception as e:
        return CliResult(
            exit_code=CliExitCode.ERROR, stdout_output="",
            stderr_output=f"Failed to load trust scores: {e}",
        )


async def handle_history(args: CliArgs) -> CliResult:
    """Async handler for the 'history' subcommand. PACT: EXEMPLAR.CLI.handle_history"""
    try:
        cfg_path = args.config_path.value if args.config_path else None
        cfg = config.load_config(cfg_path)
        with pipeline.review_options(cfg, args.output_format.value):
            results = await learner.query_history(args.query)

        if not results:
            output = "No review history found."
        else:
            lines = ["Review History", "=" * 40]
            for entry in results:
                if isinstance(entry, dict):
                    lines.append(f"  {json.dumps(entry)}")
                else:
                    lines.append(f"  {entry}")
            output = "\n".join(lines)

        return CliResult(
            exit_code=CliExitCode.PASS, stdout_output=output, stderr_output="",
        )
    except Exception as e:
        return CliResult(
            exit_code=CliExitCode.ERROR, stdout_output="",
            stderr_output=f"Failed to read the local review history: {e}",
        )


async def handle_adopt(args: CliArgs) -> CliResult:
    """Async handler for the 'adopt' subcommand. PACT: EXEMPLAR.CLI.handle_adopt"""
    try:
        cfg_path = args.config_path.value if args.config_path else None
        cfg = config.load_config(cfg_path)
        with pipeline.review_options(cfg, args.output_format.value):
            findings = await learner.scan_linter_configs()

        if not findings:
            output = "No known linter settings found in the current directory."
        else:
            lines = ["Linter Config Scan Results", "=" * 40]
            for entry in findings:
                if isinstance(entry, dict):
                    lines.append(f"  {json.dumps(entry)}")
                else:
                    lines.append(f"  {entry}")
            output = "\n".join(lines)

        return CliResult(
            exit_code=CliExitCode.PASS, stdout_output=output, stderr_output="",
        )
    except Exception as e:
        return CliResult(
            exit_code=CliExitCode.ERROR, stdout_output="",
            stderr_output=f"Failed during linter config scan: {e}",
        )


# ---------------------------------------------------------------------------
# Dispatch Table
# ---------------------------------------------------------------------------
def build_dispatch_table() -> SubcommandDispatchTable:
    """Constructs the SubcommandDispatchTable."""
    return SubcommandDispatchTable(handlers={
        SubcommandName.review: handle_review,
        SubcommandName.trust: handle_trust,
        SubcommandName.history: handle_history,
        SubcommandName.adopt: handle_adopt,
    })


# ---------------------------------------------------------------------------
# Main Entry Point
# ---------------------------------------------------------------------------
def main(argv: list | None = None) -> int:
    """Synchronous entry point for the CLI. PACT: EXEMPLAR.CLI.main"""
    try:
        if argv is None:
            argv = sys.argv[1:]

        parser = build_parser()
        args = parse_and_validate_args(parser, argv)
        table = build_dispatch_table()
        handler = table.handlers[args.subcommand]
        result = asyncio.run(handler(args))

        if result.stdout_output:
            sys.stdout.write(result.stdout_output)
            if not result.stdout_output.endswith("\n"):
                sys.stdout.write("\n")

        if result.stderr_output:
            sys.stderr.write(result.stderr_output)
            if not result.stderr_output.endswith("\n"):
                sys.stderr.write("\n")

        exit_code = result.exit_code
        return exit_code.value if hasattr(exit_code, 'value') else int(exit_code)

    except KeyboardInterrupt:
        try:
            sys.stderr.write("Interrupted by user\n")
        except Exception:
            pass
        return CliExitCode.ERROR.value

    except SystemExit as exc:
        return CliExitCode.PASS.value if exc.code == 0 else CliExitCode.ERROR.value

    except Exception as e:
        try:
            sys.stderr.write(f"Error: {e}\n")
        except Exception:
            pass
        return CliExitCode.ERROR.value


if __name__ == "__main__":
    sys.exit(main())
