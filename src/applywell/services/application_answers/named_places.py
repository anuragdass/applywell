"""Which country the words of a place mean, for places that several countries have."""

from applywell.services.place_names import gazetteer


def usual_country_of(words: str) -> str | None:
    """The one that is meant, as by "London". None when that is not clear."""
    countries = countries_of(words) or frozenset()
    if len(countries) == 1:
        return next(iter(countries))
    named = gazetteer().names.get(tuple(words.split()))
    return named.usual if named else None


def countries_of(words: str) -> frozenset[str] | None:
    """Where the place may be. None unless the words are names of places alone."""
    names, codes, left = gazetteer().names, gazetteer().codes, tuple(words.split())
    if left not in names and left[-1] == "area":
        left = left[:-1]
    countries: frozenset[str] | None = None
    while left:
        longest = next((end for end in range(len(left), 0, -1) if left[:end] in names), 0)
        if longest:
            found = names[left[:longest]].countries
        elif countries is not None and left[0] in codes:
            longest, found = 1, codes[left[0]].countries
        else:
            return None
        countries = found if countries is None else countries & found
        left = left[longest:]
    return countries
