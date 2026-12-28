import pytest

from applywell.services.quoting.denials import turns_a_denial_round


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Worked with supervision", "Worked without supervision"),
        ("Worked with supervision", "Worked with little supervision"),
        ("Closed cases with errors", "Closed cases without errors"),
        ("Closed cases without errors", "Closed cases with errors"),
        ("Missed a deadline", "Never missed a deadline"),
        ("Incidents recorded", "No incidents recorded"),
        ("Incidents in 3 years", "No major incidents in 3 years"),
        ("40 patients fell", "None of 40 patients fell"),
        ("Of 40 clients, lost some", "Of 40 clients, lost none"),
        ("Ran 3 sites with incidents", "Ran 3 sites free of incidents"),
        ("Handled calls with complaints", "Handled calls with hardly any complaints"),
        ("I did sell cars", "Did not sell cars"),
    ],
)
def test_what_was_denied_is_never_stated(text: str, source: str) -> None:
    assert turns_a_denial_round(text, source)


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("Closed 40 cases", "Closed 40 cases without errors"),
        ("Closed 40 cases with zero errors", "Closed 40 cases without errors"),
        ("Moved 40 services", "Migrated 40 services without service downtime"),
        ("Cut releases from 3 hours", "Made releases take 20 minutes, not 3 hours"),
        ("Trained nurses and doctors", "Trained not only nurses, but doctors"),
        ("Moved with no losses", "Moved with no losses, unlike others"),
    ],
)
def test_a_denial_can_be_left_out_or_said_in_other_words(text: str, source: str) -> None:
    assert not turns_a_denial_round(text, source)
