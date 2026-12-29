"""Adapt the installed components to a single, local advisory review."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict

from .. import assessor, circuit, config, governance, intake, reporter, reviewers, schemas
from . import local


# A reproducible snapshot has no wall-clock timestamp or measured durations.
_SNAPSHOT_EPOCH = "1970-01-01T00:00:00Z"
_PIPELINE_STEPS = {"intake", "assess", "report"}
_LOCAL_STAGES = {"correctness", "style", "architecture"}


class ReviewError(ValueError):
    """A diagnostic safe to print without echoing configuration or diff content."""


@dataclass(frozen=True)
class _ReviewOptions:
    config: config.ExemplarConfig
    output_format: str


# Keep the one-argument CLI ports independent across simultaneous async reviews.
_options: ContextVar[_ReviewOptions] = ContextVar("local_review_options")


@contextmanager
def review_options(cfg: config.ExemplarConfig, output_format: str):
    token = _options.set(_ReviewOptions(cfg, output_format))
    try:
        yield
    finally:
        _options.reset(token)


def load_config(path: str | None) -> config.ExemplarConfig:
    return config.load_config(Path(path) if path is not None else None)


def _request_id(raw: str) -> str:
    digest = sha256(raw.encode("utf-8")).hexdigest()
    return str(uuid5(NAMESPACE_URL, f"exemplar:diff:{digest}"))


class LocalChronicle:
    """Adapt CLI dictionaries and circuit stage events to the offline Chronicler."""

    async def emit_event(self, event: dict) -> None:
        await self.emit(governance.ChroniclerEvent.model_validate(event))

    async def emit(self, event: governance.ChroniclerEvent | circuit.ChroniclerEvent) -> None:
        path = Path(_options.get().config.chronicle_log_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            await governance.Chronicler(str(path)).emit(event)
        except OSError:
            pass  # A local event sink is best effort.


chronicle = LocalChronicle()


class _DiffText(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    text: str
    kind: intake.DiffSourceKind = intake.DiffSourceKind.file

    async def read(self) -> str:
        return self.text


class _ReviewerStage:
    """Implement the circuit's request-based protocol for one scoped reviewer."""

    def __init__(self, settings: config.ReviewerConfig, line_numbers: dict[str, list[int]]):
        self.reviewer = reviewers.get_reviewer_by_stage(reviewers.ReviewStage(settings.stage))
        self.line_numbers = line_numbers
        self.policy = reviewers.PolicyToken(
            token_id=f"local-{settings.stage}", reviewer_id=self.reviewer.reviewer_id,
            issued_at=_SNAPSHOT_EPOCH, max_severity=settings.max_severity.value,
            allowed_file_patterns=settings.allowed_file_patterns,
            denied_file_patterns=settings.denied_file_patterns,
            allowed_classifications=[
                label.value for label in settings.allowed_classifications
                if label == config.ClassificationLabel.public
            ],
        )
        self.scope = governance.PolicyToken.model_validate(self.policy.model_dump(mode="json"))
        self.submitted: Counter[str] = Counter()
        self.denied: Counter[str] = Counter()
        self.partial_files: set[str] | None = None

    async def review(self, request: circuit.ReviewRequest) -> circuit.Assessment:
        # The router logs exception messages. Only source-free diagnostics cross
        # that boundary, even when a component raises a model validation error.
        try:
            return await self._review(request)
        except Exception as exc:
            raise ReviewError(f"Local reviewer failed ({type(exc).__name__})") from None

    async def _review(self, request: circuit.ReviewRequest) -> circuit.Assessment:
        stage = self.reviewer.stage
        candidates = [
            governance.DiffHunk.model_validate(hunk.model_dump(
                mode="json", exclude={"context_before", "context_after", "removed_lines", "raw_header"},
            ))
            for hunk in request.hunks if hunk.added_lines
            and (stage == reviewers.ReviewStage.style or hunk.language == "python")
        ]
        permitted = governance.filter_hunks(candidates, self.scope).allowed_hunks
        allowed = [reviewers.DiffHunk.model_validate(h.model_dump(mode="json")) for h in permitted]
        self.submitted.update(h.file_path for h in allowed)
        self.denied = Counter(h.file_path for h in candidates) - self.submitted

        assessment = await self.reviewer.review(
            allowed, self.policy, reviewers.ReviewRequestId(value=request.id)
        )
        if assessment.partial_files is not None:
            self.partial_files = set(assessment.partial_files)
        starts = {h.id: h.start_line_new for h in allowed}
        findings = []
        ceiling = schemas.Severity(self.policy.max_severity)
        for finding in assessment.findings:
            line = finding.line_number
            if line is not None:
                line = self.line_numbers[finding.hunk_id][line - starts[finding.hunk_id]]
            severity = schemas.Severity(finding.severity)
            if schemas.severity_rank(severity) > schemas.severity_rank(ceiling):
                severity = ceiling
            findings.append(finding.model_copy(update={
                "line_number": line, "severity": reviewers.Severity(severity),
            }))

        data = assessment.model_dump(exclude={"findings", "decision"})
        return circuit.Assessment(
            **data, findings=[f.model_dump() for f in findings],
            decision=reviewers.derive_decision(findings).decision.value,
        )


def _routing(
    cfg: config.ExemplarConfig, line_numbers: dict[str, list[int]], has_python: bool,
) -> tuple[circuit.CircuitConfig, dict[str, _ReviewerStage]]:
    adapters = {}
    for name in cfg.circuit.stages:
        if name in _PIPELINE_STEPS or name == "security":
            continue
        if name not in _LOCAL_STAGES or name in adapters:
            raise ReviewError("Unrecognized or duplicate review stage in circuit configuration")
        settings = cfg.reviewers.get(name)
        if settings is None or settings.stage.value != name:
            raise ReviewError(f"Missing or mismatched reviewer configuration for {name}")
        if settings.enabled and (name == "style" or has_python):
            adapters[name] = _ReviewerStage(settings, line_numbers)

    groups = [[s for s in group if s in adapters] for group in cfg.circuit.parallel_stages]
    plan = circuit.CircuitConfig(
        **cfg.circuit.model_dump(exclude={"stages", "parallel_stages"}),
        stages=list(adapters), parallel_stages=[group for group in groups if len(group) > 1],
    )
    return plan, adapters


def _coverage(
    request: circuit.ReviewRequest, adapters: dict[str, _ReviewerStage],
    assessments: list[assessor.Assessment], incomplete: list[str],
) -> list[reporter.FileCoverage]:
    counts = Counter(h.file_path for h in request.hunks)
    language = {h.file_path: h.language for h in request.hunks}
    partial = {a.stage.value for a in assessments if a.is_partial}
    for assessment in assessments:
        if assessment.is_partial:
            incomplete.append(f"Partial {assessment.stage.value} assessment: {assessment.error_message}.")
    for name, stage in adapters.items():
        for path, denied in sorted(stage.denied.items()):
            incomplete.append(f"{path}: policy excluded {denied} hunk(s) from {name} review.")
    for hunk in request.hunks:
        if not hunk.added_lines:
            incomplete.append(f"{hunk.file_path}: hunk has no added lines to review.")
    rows = []
    for path, count in sorted(counts.items()):
        submitted = {name: stage.submitted[path] for name, stage in adapters.items()
                     if stage.submitted[path]}
        if not submitted:
            incomplete.append(f"{path}: no applicable reviewer analyzed this file.")
        rows.append(reporter.FileCoverage(
            file_path=path, language=language[path], hunks=count,
            stages=list(submitted), submitted_hunks=submitted,
            partial_stages=[
                name for name in submitted if name in partial
                and (adapters[name].partial_files is None or path in adapters[name].partial_files)
            ],
        ))
    return rows


@dataclass
class ParsedReview:
    request: circuit.ReviewRequest
    line_numbers: dict[str, list[int]]
    incomplete: list[str]


@dataclass
class RoutedReview:
    parsed: ParsedReview
    adapters: dict[str, _ReviewerStage]
    assessments: list[circuit.Assessment]


async def parse_diff(raw: str) -> ParsedReview:
    cfg = _options.get().config
    ledger = intake.LedgerConfig.model_validate(cfg.ledger.model_dump(exclude_none=True))
    result = await intake.run_intake(_DiffText(text=raw), ledger)
    if any(e.phase != intake.IntakePhase.parse for e in result.errors):
        raise ReviewError("Intake could not read or classify the diff")
    incomplete = [
        f"Partial diff parse at line {e.line_number}: {e.message}" if e.line_number
        else f"Partial diff parse: {e.message}"
        for e in result.errors
    ]
    if not result.hunk_count:
        detail = " ".join(dict.fromkeys(incomplete)) or "No text hunks found."
        raise ReviewError(f"Intake could not review this diff. {detail}")
    if result.warnings:
        incomplete.append("Intake reported a processing warning.")

    request_data = result.review_request.model_dump()
    # Intake represents no matching rule with an empty label list. Apply the
    # configured default before the reviewer policy sees the hunk.
    for hunk in request_data["hunks"]:
        if not hunk["classifications"]:
            hunk["classifications"] = [cfg.ledger.default_label.value]
    request_data["id"] = _request_id(raw)
    request = circuit.ReviewRequest.model_validate(request_data)
    line_numbers = {h.id: h.metadata.added_line_numbers for h in result.review_request.hunks}
    return ParsedReview(request, line_numbers, incomplete)


async def route_stages(parsed: ParsedReview) -> RoutedReview:
    request = parsed.request
    plan, adapters = _routing(
        _options.get().config, parsed.line_numbers, any(h.language == "python" for h in request.hunks),
    )
    routed = []
    if adapters:
        routed = await circuit.BatonCircuitRouter(plan, adapters, chronicler=chronicle).run(request)
    return RoutedReview(parsed, adapters, routed)


async def assess(routed: RoutedReview) -> reporter.LocalReviewReport:
    cfg = _options.get().config
    request = routed.parsed.request
    adapters = routed.adapters
    incomplete = list(routed.parsed.incomplete)
    assessments = []
    for a in routed.assessments:
        data = a.model_dump()
        data.update(id=f"{request.id}/{a.stage.value}", created_at=_SNAPSHOT_EPOCH)
        assessments.append(assessor.Assessment.model_validate(data))
    trust = [
        assessor.TrustScore(reviewer_id=name, stage=name, updated_at=_SNAPSHOT_EPOCH,
                            weight=cfg.reviewers[name].default_trust_weight)
        for name in adapters
    ]
    merged = await assessor.merge_assessments(
        assessments, trust, request.id,
        assessor.MergeContext(
            default_trust_weight=assessor.TrustWeight(value=assessor.DEFAULT_TRUST_WEIGHT),
            warn_threshold=cfg.circuit.warn_threshold, block_threshold=cfg.circuit.block_threshold,
            stage_priority=assessor.STAGE_PRIORITY, security_block_overrides=False,
        ),
        clock=lambda: _SNAPSHOT_EPOCH,
    )
    rows = _coverage(request, adapters, assessments, incomplete)
    limits = [
        "Static review only. Changed code and tests are not executed.",
        "Style checks use added text. Correctness and import checks are available only for Python.",
        "Security review is outside this advisory run. The individual report seal has no persisted history.",
        *dict.fromkeys(incomplete),
    ]
    data = merged.model_dump(exclude={"pact"})
    data.update(id=f"rpt-{request.id}", coverage=rows, limitations=limits)
    if incomplete:
        if merged.decision == assessor.ReviewDecision.pass_:
            data["decision"] = "warn"
        data["confidence"] = "low"
        data["summary"] = f"Incomplete review with {len(merged.findings)} finding(s)."
    report = await reporter.seal_report(
        reporter.LocalReviewReport.model_validate(data), None, "exemplar-local", _SNAPSHOT_EPOCH,
    )
    # `exemplar history` reads this event. Findings and code stay out of the log.
    await chronicle.emit_event({
        "event_type": "review.complete",
        "event_id": str(uuid4()),
        "review_request_id": request.id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "payload": {
            "decision": report.decision.value,
            "findings": len(report.findings),
            "files": [row.file_path for row in rows],
        },
    })
    return report


async def format_report(assessment: reporter.LocalReviewReport) -> str:
    fmt = reporter.OutputFormat(_options.get().output_format)
    return reporter.format_report(assessment, fmt, assessment.created_at).content


async def emit_review_started(raw: str | None, emit_event) -> None:
    try:
        await emit_event({
            "event_type": "review.started",
            "event_id": str(uuid4()),
            "review_request_id": _request_id(raw) if raw is not None else str(uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
    except Exception:
        pass  # Event delivery cannot change the result of review.


async def get_trust_scores() -> list[dict]:
    return local.trust_scores(_options.get().config)


async def query_history(query: str | None) -> list[dict]:
    return local.review_history(_options.get().config, query)


async def scan_linter_configs() -> list[dict]:
    return local.linter_configs(Path.cwd())


async def assess_diff(raw, *, emit_event, parse_diff, route_stages, assess):
    await emit_review_started(raw, emit_event)
    if raw == "":
        raise ReviewError("Diff file is empty")
    parsed = await parse_diff(raw)
    routed = await route_stages(parsed)
    return await assess(routed)


async def run_local_review(raw: str, cfg: config.ExemplarConfig) -> reporter.LocalReviewReport:
    """Run the local pipeline. PACT:exemplar:cli:run_local_review"""
    with review_options(cfg, "json"):
        return await assess_diff(
            raw, emit_event=chronicle.emit_event, parse_diff=parse_diff,
            route_stages=route_stages, assess=assess,
        )
