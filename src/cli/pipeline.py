"""Adapt the installed components to a single, local advisory review."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from exemplar import assessor, circuit, config, intake, reporter, reviewers, schemas


# A reproducible snapshot has no wall-clock timestamp or measured durations.
_SNAPSHOT_EPOCH = "1970-01-01T00:00:00Z"
_PIPELINE_STEPS = {"intake", "assess", "report"}
_LOCAL_STAGES = {"correctness", "style", "architecture"}


class ReviewError(ValueError):
    """A diagnostic safe to print without echoing configuration or diff content."""


@dataclass(frozen=True)
class _DiffText:
    text: str
    kind = intake.DiffSourceKind.file

    async def read(self) -> str:
        return self.text


def _patterns(patterns: list[str]) -> list[str]:
    # A leading recursive directory glob also spans zero directories.
    # Apply the same expansion to both halves of the deny-wins filter.
    return list(dict.fromkeys([
        *patterns, *(p[3:] for p in patterns if p.startswith("**/")),
    ]))


class _ReviewerStage:
    """Implement the circuit's request-based protocol for one scoped reviewer."""

    def __init__(self, settings: config.ReviewerConfig, line_numbers: dict[str, list[int]]):
        self.reviewer = reviewers.get_reviewer_by_stage(reviewers.ReviewStage(settings.stage))
        self.line_numbers = line_numbers
        self.policy = reviewers.PolicyToken(
            token_id=f"local-{settings.stage}", reviewer_id=self.reviewer.reviewer_id,
            issued_at=_SNAPSHOT_EPOCH, max_severity=settings.max_severity.value,
            allowed_file_patterns=_patterns(settings.allowed_file_patterns),
            denied_file_patterns=_patterns(settings.denied_file_patterns),
            allowed_classifications=[
                label.value for label in settings.allowed_classifications
                if label == config.ClassificationLabel.public
            ],
        )
        self.submitted: Counter[str] = Counter()
        self.denied: Counter[str] = Counter()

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
            reviewers.DiffHunk.model_validate(hunk, from_attributes=True)
            for hunk in request.hunks if hunk.added_lines
            and (stage == reviewers.ReviewStage.style or hunk.language == "python")
        ]
        allowed = reviewers.filter_hunks_by_policy(candidates, self.policy, stage).permitted
        self.submitted.update(h.file_path for h in allowed)
        self.denied = Counter(h.file_path for h in candidates) - self.submitted

        assessment = await self.reviewer.review(
            allowed, self.policy, reviewers.ReviewRequestId(value=request.id)
        )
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


def _routing(cfg: config.ExemplarConfig, line_numbers: dict[str, list[int]], has_python: bool):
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


def _coverage(request, adapters, assessments, incomplete):
    counts = Counter(h.file_path for h in request.hunks)
    language = {h.file_path: h.language for h in request.hunks}
    partial = {a.stage.value for a in assessments if a.is_partial}
    for name in sorted(partial):
        incomplete.append(f"The {name} reviewer returned a partial assessment.")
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
            partial_stages=[name for name in submitted if name in partial],
        ))
    return rows


async def run_local_review(raw: str, cfg: config.ExemplarConfig) -> reporter.LocalReviewReport:
    """Run the local pipeline. PACT:exemplar:cli:run_local_review"""
    ledger = intake.LedgerConfig.model_validate(cfg.ledger.model_dump(exclude_none=True))
    result = await intake.run_intake(_DiffText(raw), ledger)
    if not result.hunk_count:
        raise ReviewError("Intake found no reviewable text hunks in the unified diff")
    if any(e.phase != intake.IntakePhase.parse for e in result.errors):
        raise ReviewError("Intake could not read or classify the diff")
    incomplete = [f"Partial diff parse: {e.message}" for e in result.errors]
    if result.warnings:
        incomplete.append("Intake reported a processing warning.")

    request_data = result.review_request.model_dump()
    # Intake represents no matching rule with an empty label list. Apply the
    # configured default before the reviewer policy sees the hunk.
    for hunk in request_data["hunks"]:
        if not hunk["classifications"]:
            hunk["classifications"] = [cfg.ledger.default_label.value]
    digest = sha256(raw.encode("utf-8")).hexdigest()
    request_data["id"] = str(uuid5(NAMESPACE_URL, f"exemplar:diff:{digest}"))
    request = circuit.ReviewRequest.model_validate(request_data)
    line_numbers = {h.id: h.metadata.added_line_numbers for h in result.review_request.hunks}
    plan, adapters = _routing(cfg, line_numbers, any(h.language == "python" for h in request.hunks))
    routed = await circuit.BatonCircuitRouter(plan, adapters).run(request) if adapters else []

    assessments = []
    for a in routed:
        data = a.model_dump()
        data.update(id=f"{request.id}/{a.stage.value}", created_at=_SNAPSHOT_EPOCH)
        if a.is_partial:
            data["error_message"] = f"{a.stage.value} analysis incomplete"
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
        "Local static review of added lines. Style uses text rules; correctness and import analysis apply only to Python.",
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
    report = reporter.LocalReviewReport.model_validate(data)
    return await reporter.seal_report(report, None, "exemplar-local", _SNAPSHOT_EPOCH)
