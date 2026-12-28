from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.services.email_content import closing_note


def test_the_end_says_where_the_address_was_found_and_how_to_say_no() -> None:
    no = "If you would rather not hear from me again, a short reply is enough."

    posted = RecruiterContact(address="jobs@orchard.example", source="post")
    typed = RecruiterContact(address="jobs@orchard.example", source="person")
    listed = RecruiterContact(address="jobs@orchard.example", source="lookup")

    assert closing_note(posted) == f"Your address is in the job post. {no}"
    assert closing_note(listed) == f"Your address is on a public web page. {no}"
    assert closing_note(typed) == no
