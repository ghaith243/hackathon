"""Fusion de classements et conservation des scores d'origine."""

from pydantic import BaseModel


class Rank(BaseModel):
    rank: int
    score: float


def rank_scores(scores: dict[str, float]) -> dict[str, Rank]:
    """Les ex æquo gardent le même rang, y compris pour la marge de décision."""
    result = {}
    previous = None
    for index, (place_id, score) in enumerate(sorted(scores.items(), key=lambda pair: (-pair[1], pair[0])), 1):
        if score != previous:
            rank = index
        result[place_id] = Rank(rank=rank, score=score)
        previous = score
    return result


def fuse(rankings: dict[str, dict[str, Rank]], k: int = 60) -> list[tuple[str, float, dict[str, Rank]]]:
    if k < 0:
        raise ValueError("k doit être positif ou nul")
    by_place: dict[str, dict[str, Rank]] = {}
    for source, listing in rankings.items():
        for place_id, entry in listing.items():
            by_place.setdefault(place_id, {})[source] = entry
    fused = [
        (place_id, sum(1 / (k + entry.rank) for entry in entries.values()), entries)
        for place_id, entries in by_place.items()
    ]
    return sorted(fused, key=lambda row: (-row[1], row[0]))
