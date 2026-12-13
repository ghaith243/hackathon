"""Candidats locaux, favoris et adaptateur géospatial injecté par A."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

from app.protocol import Place

from .normalize import DATA, NormalizedRequest, clean, normalize
from .rrf import Rank, fuse, rank_scores

Source = Literal["local", "favori", "nominatim"]
PlaceId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class CatalogPlace(BaseModel):
    place_id: PlaceId
    label: str
    variants: list[str]
    category: str
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)


class Candidate(CatalogPlace):
    source: Source
    ranks: dict[str, Rank]
    rrf_score: float
    margin: float


def load_places(path: Path = DATA / "places.json") -> list[CatalogPlace]:
    places = TypeAdapter(list[CatalogPlace]).validate_json(path.read_text(encoding="utf-8"))
    if len({place.place_id for place in places}) != len(places):
        raise ValueError("Identifiants de lieu en double")
    return places


def _variants(place: CatalogPlace) -> set[str]:
    variants = set()
    for name in [place.label, *place.variants]:
        text = normalize(name)
        variants.update((clean(name), text.normalized_ar, text.normalized_latin))
    return variants - {""}


def _lexical(query: str, alias: str) -> float:
    words = query.split()
    width = len(alias.split())
    return max(
        (SequenceMatcher(None, alias, " ".join(words[i:i + width]), autojunk=False).ratio()
         for i in range(max(1, len(words) - width + 1))),
        default=0.0,
    )


class DenseIndex:
    """Index exact FAISS des variantes en cosinus, chargé une fois par service."""

    def __init__(self, places: Sequence[CatalogPlace], model: str, *, local_only: bool = True):
        import faiss
        from sentence_transformers import SentenceTransformer

        self.model = model
        self._encoder = SentenceTransformer(model, device="cpu", local_files_only=local_only)
        self._encoder.max_seq_length = min(self._encoder.max_seq_length, 128)
        self._variants = [(place.place_id, variant) for place in places for variant in sorted(_variants(place))]
        self._index = faiss.IndexFlatIP(self._encoder.get_sentence_embedding_dimension())
        if self._variants:
            self._index.add(self._encode([variant for _, variant in self._variants], "passage"))

    def _encode(self, texts: list[str], role: str):
        if self.model.startswith("intfloat/"):
            texts = [f"{role}: {text}" for text in texts]
        return self._encoder.encode(texts, normalize_embeddings=True).astype("float32")

    def search(self, queries: list[str]) -> dict[str, float]:
        if not queries or not self._variants:
            return {}
        scores, indices = self._index.search(self._encode(queries, "query"), len(self._variants))
        results: dict[str, float] = {}
        for distances, matches in zip(scores, indices, strict=True):
            for score, index in zip(distances, matches, strict=True):
                place_id = self._variants[index][0]
                results[place_id] = max(float(score), results.get(place_id, -1.0))
        return results


Favorites = Callable[[str], Awaitable[Sequence[CatalogPlace]]]
Geocode = Callable[[str], Awaitable[Sequence[CatalogPlace]]]


class CandidateSearch:
    def __init__(
        self, places: Sequence[CatalogPlace], *, dense: DenseIndex | None = None,
        favorites: Favorites | None = None, geocode: Geocode | None = None,
        lexical_threshold: float = 0.80, dense_threshold: float = 0.65, rrf_k: int = 60,
    ):
        self._places = {place.place_id: place for place in places}
        self._variants = {place.place_id: _variants(place) for place in places}
        self._dense, self._favorites, self._geocode = dense, favorites, geocode
        self._lexical_threshold, self._dense_threshold, self._rrf_k = lexical_threshold, dense_threshold, rrf_k

    async def get(self, place_id: str) -> Place | None:
        place = self._places.get(place_id)
        if place is None or place.lat is None or place.lon is None:
            return None
        return Place(label=place.label, lat=place.lat, lon=place.lon)

    async def search(self, request: NormalizedRequest, course_id: str) -> list[Candidate]:
        queries = list(dict.fromkeys(filter(None, (clean(request.raw), request.normalized_latin, request.normalized_ar))))
        if not queries:
            return []
        places = dict(self._places)
        sources: dict[str, Source] = dict.fromkeys(places, "local")
        lexical = {}
        for place_id, variants in self._variants.items():
            score = max((_lexical(query, variant) for query in queries for variant in variants), default=0.0)
            if score >= self._lexical_threshold:
                lexical[place_id] = score
        categories = {clean(word) for word in request.place_keywords}
        generic = not lexical and any(clean(place.category) in categories for place in places.values())
        if generic:
            lexical = {pid: self._lexical_threshold for pid, place in places.items() if clean(place.category) in categories}
        rankings = {"lexical": rank_scores(lexical)}
        if self._dense and not generic:
            scores = await asyncio.to_thread(self._dense.search, queries)
            rankings["dense"] = rank_scores({key: score for key, score in scores.items() if score >= self._dense_threshold})
        if self._favorites:
            scores = {}
            for place in await self._favorites(course_id):
                places.setdefault(place.place_id, place)
                sources[place.place_id] = "favori"
                score = max((_lexical(query, alias) for query in queries for alias in _variants(place)), default=0.0)
                if score >= self._lexical_threshold or place.place_id in lexical:
                    scores[place.place_id] = max(score, lexical.get(place.place_id, 0.0))
            rankings["favori"] = rank_scores(scores)
        if not any(rankings.values()) and self._geocode:
            listing = {}
            for rank, place in enumerate(await self._geocode(request.raw), 1):
                places.setdefault(place.place_id, place)
                sources.setdefault(place.place_id, "nominatim")
                listing.setdefault(place.place_id, Rank(rank=rank, score=1 / rank))
            rankings["nominatim"] = listing
        fused = fuse(rankings, self._rrf_k)[:5]
        margin = fused[0][1] - (fused[1][1] if len(fused) > 1 else 0) if fused else 0.0
        return [
            Candidate(**places[pid].model_dump(), source=sources[pid], ranks=ranks, rrf_score=score, margin=margin)
            for pid, score, ranks in fused
        ]
