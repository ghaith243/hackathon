import asyncio

from app.nlu.candidates import CandidateSearch, load_places
from app.nlu.normalize import normalize


def test_specific_typo_generic_and_favorite():
    async def run():
        places = load_places()
        search = CandidateSearch(places)
        for text in ("clinique pasteur", "klinik pastuer"):
            matches = await search.search(normalize(text), "test")
            assert matches[0].place_id == "pasteur"
            assert matches[0].margin > 0.0003
        matches = await search.search(normalize("el 3iyada"), "test")
        assert {match.place_id for match in matches[:2]} == {"pasteur", "taoufik"}
        assert matches[0].margin == 0

        async def favorites(_course_id):
            return [next(place for place in places if place.place_id == "taoufik")]

        favored = await CandidateSearch(places, favorites=favorites).search(normalize("el 3iyada"), "test")
        assert favored[0].place_id == "taoufik"
        assert favored[0].source == "favori"
        assert set(favored[0].ranks) == {"lexical", "favori"}

    asyncio.run(run())


def test_geocode_only_for_unmatched_request():
    async def run():
        places = load_places()
        queries = []

        async def lookup(query):
            queries.append(query)
            return [places[0]]

        search = CandidateSearch(places, geocode=lookup)
        await search.search(normalize("clinique pasteur"), "test")
        assert not queries
        matches = await search.search(normalize("vers xyzabc"), "test")
        assert matches[0].ranks["nominatim"].rank == 1
        assert queries == ["vers xyzabc"]

    asyncio.run(run())
