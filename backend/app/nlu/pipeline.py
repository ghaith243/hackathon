"""Compréhension de la demande et adaptateur de l'outil déjà enregistré par B."""

from time import perf_counter

from app.agents.concierge_tools import Candidate as ConciergeCandidate
from app.agents.concierge_tools import Understanding
from app.agents.llm.base import LLMError

from .candidates import Candidate, CandidateSearch
from .decision import Decision, decide
from .extract import Extraction, StructuredGateway, extract
from .normalize import NormalizedRequest, normalize


class PipelineResult(Decision):
    normalized: NormalizedRequest
    candidates: list[Candidate]
    extractions: tuple[Extraction | None, ...]
    degraded: bool
    latency_ms: float


class DarijaPipeline:
    def __init__(self, search: CandidateSearch, gateway: StructuredGateway | None, *, margin_threshold: float = 0.0003):
        self.search = search
        self.gateway = gateway
        self.margin_threshold = margin_threshold

    async def run(self, course_id: str, text: str, *, rules_only: bool = False) -> PipelineResult:
        started = perf_counter()
        normalized = normalize(text)
        candidates = await self.search.search(normalized, course_id)
        draws = ()
        degraded = False
        if not rules_only:
            if self.gateway is None:
                degraded = True
            else:
                try:
                    draws = await extract(self.gateway, normalized, candidates)
                except LLMError:
                    degraded = True
        decision = decide(normalized, candidates, draws,
                          margin_threshold=self.margin_threshold, degraded=degraded, rules_only=rules_only)
        return PipelineResult(
            **decision.model_dump(), normalized=normalized, candidates=candidates,
            extractions=draws, degraded=degraded, latency_ms=(perf_counter() - started) * 1000,
        )

    async def understand(self, course_id: str, text: str) -> Understanding:
        result = await self.run(course_id, text)
        choices = set(result.options)
        return Understanding(
            decision=result.decision, intention=result.intention, destination_id=result.destination_id,
            candidates=tuple(ConciergeCandidate(c.place_id, c.label, c.source, c.rrf_score)
                             for c in result.candidates if c.place_id in choices),
            agreement=result.agreement, margin=result.margin, reason=result.reason, degraded=result.degraded,
            extractions=tuple(draw.model_dump() if draw is not None else None for draw in result.extractions),
            latency_ms=result.latency_ms,
        )
