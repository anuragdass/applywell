import pytest
from pydantic import ValidationError

from applywell.schemas.job_places import PlaceNames


def test_a_usual_country_has_to_be_one_the_name_is_shared_by() -> None:
    shared = {"Elsewhere": {"countries": ["GB"], "usual": "US", "is_city": True}}
    data = {"cities": {}, "regions": {}, "codes": {}, "abbreviations": {}, "shared": shared}

    with pytest.raises(ValidationError):
        PlaceNames.model_validate(data)
