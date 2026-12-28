"""The marked bullets of each job, which the text states and no model has to list.

A job's bullets are those on its lines. Marked bullets that follow them belong to it too when
another job comes next, or for as long as nothing but bullets and their wrapped lines follows.
A heading ends them, unless another job comes next: "Projects:" can stand inside a job.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

from applywell.schemas.resume_answer import Position
from applywell.schemas.resume_facts import Doubt
from applywell.services.quoting.text_index import BULLETS, no_room_for_the_next_word, wraps
from applywell.services.resume_facts.entries import Claim
from applywell.services.resume_facts.proof import Proof
from applywell.services.resume_text.cleaning import GAP

# A dash or an asterisk marks a bullet only when it stands apart: "-18 degrees" does not.
_MARK = re.compile(r"[\u2022\u2023\u2043\u2219\u25aa\u25cf\u25e6]|[*\u2013-](?:\s|$)")
_SENTENCE_ENDS = (".", "!", "?")
# In a heading, words longer than this start with a capital.
_SHORT_WORD = 3


@dataclass(frozen=True)
class Bullet:
    first: int
    last: int
    below_the_entry: bool


@dataclass(frozen=True)
class JobBullets:
    bullets: tuple[Bullet, ...]
    # Whether the job's own lines mark their bullets; if not, the model's list is what there is.
    marked: bool
    doubts: tuple[Doubt, ...]
    # Marked bullets after this job that could not be given to it or to anything else.
    unattached: tuple[int, ...]


class BulletFinder:
    def __init__(self, proof: Proof, claims: Collection[Claim]) -> None:
        self.proof = proof
        self.claims = tuple(claims)
        self.lines = tuple(
            proof.index.text[span.start : span.end].strip() for span in proof.lines.spans
        )
        self.marked = tuple(map(opens_a_bullet, self.lines))
        self._found: dict[tuple[int, int, int], JobBullets] = {}

    def is_followed_by_a_job(self, claim: Position) -> bool:
        return isinstance(self._following(claim), Position)

    def find(self, claim: Position) -> JobBullets:
        """Of a claim whose lines the resume has."""
        key = claim.first_line, claim.last_line, claim.employer_line
        if key not in self._found:
            self._found[key] = self._find(claim)
        return self._found[key]

    def _find(self, claim: Position) -> JobBullets:
        following = self._following(claim)
        end = claim.last_line
        if following and any(map(self.is_marked, range(claim.first_line, following.first_line))):
            end = min(end, following.first_line - 1)
        limit = self._limit(end, claim, following)
        width = max(len(self._line(number)) for number in range(claim.first_line, limit + 1))
        open_ended = self.is_followed_by_a_job(claim)
        # Past the last job only certain wraps are taken, so that a section cannot slip in.
        guess_up_to = limit if open_ended else end
        bullets: list[Bullet] = []
        unsure = headed = under_a_heading = False
        number = claim.first_line
        while number <= limit:
            line = self._line(number)
            if number > claim.first_line and self.proof.sections[number - 1]:
                if not open_ended:
                    # Another section starts here, even inside the lines claimed for the job.
                    break
                headed = True
            if self.is_marked(number):
                marks = self._lone_marks(number, limit)
                # Marks that a file sets apart from their text each take one of the next lines.
                first = number + marks
                for _ in range(max(marks, 1)):
                    if first > limit or (marks > 1 and not self._is_plain(first)):
                        break
                    last, doubtful = self._end_of_bullet(first, limit, width, guess_up_to)
                    start = number if marks <= 1 else first
                    bullets.append(Bullet(start, last, below_the_entry=number > end))
                    unsure = unsure or doubtful or marks > 1
                    under_a_heading = under_a_heading or headed
                    first = last + 1
                number = first
                continue
            if number > end and line and not open_ended:
                break
            number += 1
        doubts = [Doubt.UNSURE_BULLET_END] if unsure else []
        if any(bullet.below_the_entry for bullet in bullets):
            doubts.append(Doubt.BULLETS_BELOW_ENTRY)
        if under_a_heading:
            doubts.append(Doubt.BULLETS_UNDER_A_HEADING)
        return JobBullets(
            bullets=tuple(bullets),
            marked=any(not bullet.below_the_entry for bullet in bullets),
            doubts=tuple(doubts),
            unattached=tuple(filter(self.is_marked, range(number, limit + 1))),
        )

    def _lone_marks(self, number: int, limit: int) -> int:
        """How many lines from here hold a mark alone, with a line left for their text."""
        count = 0
        while number + count < limit and _MARK.fullmatch(self._line(number + count)):
            count += 1
        return count

    def _is_plain(self, number: int) -> bool:
        line = self._line(number)
        return bool(line) and not self.is_marked(number) and not self.proof.sections[number - 1]

    def is_marked(self, number: int) -> bool:
        return 1 <= number <= len(self.lines) and self.marked[number - 1]

    def _following(self, claim: Position) -> Claim | None:
        later = (other for other in self.claims if other.first_line > claim.first_line)
        return min(later, key=lambda other: other.first_line, default=None)

    def _limit(self, end: int, claim: Position, following: Claim | None) -> int:
        """The last line that can still be this job's."""
        if following is None:
            return len(self.lines)
        start = following.first_line
        if isinstance(following, Position) and claim.last_line < following.employer_line < start:
            start = following.employer_line
        return max(end, start - 1)

    def _end_of_bullet(
        self, first: int, limit: int, width: int, guess_up_to: int
    ) -> tuple[int, bool]:
        """Its last line, and whether the text leaves open that it goes on."""
        last, unsure = first, False
        text = self._line(first)
        while last < limit:
            before, line = self._line(last), self._line(last + 1)
            if not line or self.is_marked(last + 1) or GAP in line or self.proof.sections[last]:
                break
            if not _surely_goes_on(text, before, line):
                if last >= guess_up_to or not may_go_on(before, line, width):
                    break
                unsure = True
                if reads_as_a_heading(line):
                    break
            text = f"{text} {line}"
            last += 1
        return last, unsure

    def _line(self, number: int) -> str:
        return self.lines[number - 1] if 1 <= number <= len(self.lines) else ""


def opens_a_bullet(line: str) -> bool:
    return _MARK.match(line) is not None


def _surely_goes_on(bullet: str, before: str, line: str) -> bool:
    if bullet.count("(") > bullet.count(")"):
        return True
    if before.endswith(_SENTENCE_ENDS):
        return False
    return before.endswith(",") or wraps(before, line)


def may_go_on(before: str, line: str, width: int) -> bool:
    """Whether a full line that ends no sentence may only have wrapped."""
    if before.endswith(_SENTENCE_ENDS) or line.isupper():
        return False
    return no_room_for_the_next_word(before, line, width)


def reads_as_a_heading(line: str) -> bool:
    words = [word for word in line.split() if word[0].isalpha()]
    return len(words) > 1 and all(word[0].isupper() for word in words if len(word) > _SHORT_WORD)


def written_without_mark(value: str) -> str:
    return value.lstrip("".join(BULLETS) + " ")
