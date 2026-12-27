"""Whether the person said they may work where the posting asks for it."""

from applywell.schemas.open_jobs import WordSet
from applywell.schemas.profile import Market, work_eligibility_kind
from applywell.services.requirement_fit.person import NOT_FOUND, UNCLEAR, Finding, Person
from applywell.services.requirement_fit.words import Table, holds_any


def find_permission(words: WordSet, evidence: WordSet, person: Person, table: Table) -> Finding:
    """`evidence` is the sentence of the posting, which can say more than the name does."""
    asked = table.work_permission
    if not holds_any(words, asked.asks) or holds_any(evidence, asked.more_than_permission):
        return UNCLEAR
    market = _only_market(words, table) or _only_market(evidence, table)
    if market is None:
        return UNCLEAR
    answered = person.permissions.get(work_eligibility_kind(market))
    if answered is None:
        return NOT_FOUND
    fact_id, permission = answered
    if not permission.authorized:
        return Finding("short", (fact_id,))
    if permission.needs_sponsorship and holds_any(evidence, asked.sponsor):
        refused = holds_any(evidence, asked.refusing)
        return Finding("short" if refused else "unclear", (fact_id,))
    return Finding("met", (fact_id,))


def _only_market(words: WordSet, table: Table) -> Market | None:
    us = holds_any(words, table.work_permission.us)
    india = holds_any(words, table.work_permission.india)
    if us == india:
        return None
    return "us" if us else "india"
