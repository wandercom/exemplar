"""The local reads behind `exemplar trust`, `history` and `adopt`."""
from __future__ import annotations

import json
import tomllib
from datetime import datetime
from pathlib import Path

from .. import config

# Where a familiar tool's rules would sit if they ran as an Exemplar stage.
_LINTER_STAGES = {
    ".eslintrc*": "style", "eslint.config.*": "style", ".oxlintrc.json": "style",
    "biome.json*": "style", ".prettierrc*": "style", ".rubocop.yml": "style",
    ".flake8": "style", ".golangci.y*ml": "correctness", ".pylintrc": "correctness",
    "ruff.toml": "correctness", ".ruff.toml": "correctness", "clippy.toml": "correctness",
    "phpstan.neon*": "correctness", "mypy.ini": "correctness", ".importlinter": "architecture",
    ".dependency-cruiser.*": "architecture",
}
_PYPROJECT_STAGES = {
    "ruff": "correctness", "pylint": "correctness", "mypy": "correctness",
    "black": "style", "importlinter": "architecture",
}


def trust_scores(cfg: config.ExemplarConfig) -> list[dict]:
    """The configured weight of each reviewer. No command changes these weights."""
    return [
        {"reviewer": name, "score": cfg.reviewers[name].default_trust_weight}
        for name in sorted(cfg.reviewers)
    ]


def review_history(cfg: config.ExemplarConfig, query: str | None) -> list[dict]:
    """Completed reviews from the local event log, newest first.

    A line that cannot be read is counted in the result, never dropped silently.
    """
    path = Path(cfg.chronicle_log_path)
    if not path.exists():
        return []
    dated, unreadable = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if event["event_type"] != "review.complete":
                continue
            entry = {
                "reviewed_at": event["timestamp"],
                "review_request_id": event["review_request_id"],
                **event["payload"],
            }
            reviewed_at = datetime.fromisoformat(entry["reviewed_at"]).timestamp()
        except (ValueError, KeyError, TypeError):
            unreadable += 1
            continue
        if not query or query.lower() in json.dumps(entry, ensure_ascii=False).lower():
            dated.append((reviewed_at, entry))
    dated.sort(key=lambda item: item[0], reverse=True)
    reviews = [entry for _, entry in dated]
    if unreadable:
        reviews.append({"unreadable_log_lines": unreadable})
    return reviews


def linter_configs(root: Path) -> list[dict]:
    """Linter settings in one directory, each with the stage that covers similar ground."""
    found = {
        path.name: stage
        for pattern, stage in _LINTER_STAGES.items()
        for path in root.glob(pattern) if path.is_file()
    }
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        tools = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {})
        found.update({
            f"pyproject.toml [tool.{tool}]": stage
            for tool, stage in _PYPROJECT_STAGES.items() if tool in tools
        })
    return [
        {"file": name, "closest_stage": stage,
         "suggestion": "Keep this tool. Exemplar's stage is a small built-in check, not a replacement."}
        for name, stage in sorted(found.items())
    ]
