import unicodedata


def folded_place_name(name: str) -> str:
    """Equal for the spellings of one name with and without accents and capitals."""
    decomposed = unicodedata.normalize("NFKD", name.strip().casefold())
    return "".join(one for one in decomposed if not unicodedata.combining(one))
