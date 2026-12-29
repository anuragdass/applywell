from collections.abc import Sequence
from datetime import date, datetime
from uuid import UUID
from zlib import crc32

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    case,
    column,
    false,
    func,
    literal_column,
    or_,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from applywell.db.base import Base
from applywell.db.search_words import company_key, search_words, title_words
from applywell.schemas.account_emails import ACCOUNT_EMAIL_KINDS, LINK_PURPOSES
from applywell.schemas.accounts import EMAIL_MAX_LENGTH
from applywell.schemas.applications import APPLICATION_STATES
from applywell.schemas.experience import (
    EVIDENCE_LENGTH,
    EXPERIENCE_STATES,
    MOST_YEARS,
    NOT_READ,
)
from applywell.schemas.fitted_resumes import FITTING_STATES
from applywell.schemas.interviews import INTERVIEW_STATES
from applywell.schemas.jobs import WORKPLACES
from applywell.schemas.profile import (
    LEVELS,
    MARKETS,
    SINGLE_VALUE_KINDS,
    SKIPPABLE_KINDS,
    USER_ONLY_KINDS,
)
from applywell.schemas.recruiter_emails import (
    EMAIL_PROBLEMS,
    EMAIL_STATES,
    LEFT_STATES,
    WRITTEN_STATES,
)
from applywell.schemas.requirements import POSTING_READING_FAILURES
from applywell.schemas.scans import RECIPIENT_MAX_LENGTH
from applywell.schemas.skill_demand import PLANNED_NAME_MAX_LENGTH
from applywell.schemas.stored_resumes import FILE_NAME_MAX_LENGTH, RESUME_FAILURES
from applywell.schemas.submission_states import SENT_OUT_STATES, SUBMISSION_STATES


def _known(name: str, known: Sequence[str]) -> CheckConstraint:
    # Autogenerate compares names only, so the name has to change when the known values do.
    return CheckConstraint(
        column(name).in_(known),
        name=f"known_{name}_{crc32(' '.join(sorted(known)).encode()):08x}",
    )


class AccountRecord(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("email = lower(email) AND email <> ''", name="email_normalised"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LENGTH), unique=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PasswordCredentialRecord(Base):
    __tablename__ = "password_credentials"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    password_hash: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AccountSessionRecord(Base):
    __tablename__ = "account_sessions"
    __table_args__ = (CheckConstraint("octet_length(token_hash) = 32", name="token_hash_sha256"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AccountLinkRecord(Base):
    """A link from an email. Whoever opens it reads the mail of the account's address."""

    __tablename__ = "account_links"
    __table_args__ = (
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_sha256"),
        _known("purpose", LINK_PURPOSES),
        CheckConstraint(
            "(new_email IS NOT NULL) = (purpose = 'change_address')", name="new_email_to_change_to"
        ),
        Index(None, "account_id", "purpose"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(ForeignKey(AccountRecord.id, ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(Text)
    new_email: Mapped[str | None] = mapped_column(String(EMAIL_MAX_LENGTH))
    """The address the account gets when the link is used."""
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AccountEmailRecord(Base):
    """An email that is still to be sent, or could not be. One that went out is deleted."""

    __tablename__ = "account_emails"
    __table_args__ = (
        _known("kind", ACCOUNT_EMAIL_KINDS),
        CheckConstraint("attempts >= 0", name="attempts_counted"),
        CheckConstraint("due_at IS NOT NULL OR failed_at IS NOT NULL", name="due_or_failed"),
        CheckConstraint(
            "(recipient IS NOT NULL) = (kind IN ('change_address', 'address_changed'))",
            name="recipient_that_is_not_the_account",
        ),
        UniqueConstraint("account_id", "kind", "recipient", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(ForeignKey(AccountRecord.id, ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)
    recipient: Mapped[str | None] = mapped_column(String(EMAIL_MAX_LENGTH))
    """Nothing when it goes to the address of the account."""
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    """Nothing once it is given up."""
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentStateRecord(Base):
    __tablename__ = "account_agent_states"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    paused: Mapped[bool] = mapped_column(server_default=false())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AutopilotRecord(Base):
    __tablename__ = "autopilots"
    __table_args__ = (
        CheckConstraint("per_day >= 1", name="some_a_day"),
        CheckConstraint("may_miss >= 0", name="missing_counted"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    turned_on: Mapped[bool]
    per_day: Mapped[int]
    may_miss: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScanPermissionRecord(Base):
    """A person's yes to pictures of their scanned resume going to one named recipient."""

    __tablename__ = "scan_permissions"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    recipient: Mapped[str] = mapped_column(String(RECIPIENT_MAX_LENGTH))
    allowed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EventRecord(Base):
    __tablename__ = "account_events"
    __table_args__ = (Index(None, "account_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey(AccountRecord.id, ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    payload: Mapped[dict[str, bool]] = mapped_column(JSONB)


class ProfileFactRecord(Base):
    __tablename__ = "profile_facts"
    __table_args__ = (
        CheckConstraint("source IN ('user', 'resume')", name="known_source"),
        CheckConstraint(
            "(source = 'resume') = (evidence IS NOT NULL)", name="evidence_only_resume"
        ),
        CheckConstraint("source = 'resume' OR confirmed_at IS NOT NULL", name="user_confirmed"),
        CheckConstraint("jsonb_typeof(value) = 'object'", name="value_object"),
        CheckConstraint(
            "source = 'user' OR former_values = '[]'", name="former_values_only_from_user"
        ),
        CheckConstraint("jsonb_typeof(former_values) = 'array'", name="former_values_array"),
        CheckConstraint(
            "confirmed_at IS NULL OR cardinality(doubts) = 0", name="confirmed_without_doubts"
        ),
        # One constraint and one index per kind: autogenerate compares their names only.
        *(
            CheckConstraint(
                or_(column("kind") != kind, column("source") == "user"), name=f"{kind}_from_user"
            )
            for kind in USER_ONLY_KINDS
        ),
        *(
            Index(
                f"uq_profile_facts_one_{kind}",
                "account_id",
                unique=True,
                postgresql_where=column("kind") == kind,
            )
            for kind in SINGLE_VALUE_KINDS
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    value: Mapped[dict[str, object]] = mapped_column(JSONB)
    former_values: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, server_default=text("'[]'")
    )
    source: Mapped[str] = mapped_column(String(8))
    evidence: Mapped[str | None] = mapped_column(Text)
    doubts: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkippedQuestionRecord(Base):
    __tablename__ = "skipped_questions"
    __table_args__ = (_known("kind", SKIPPABLE_KINDS),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    skipped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ResumeRecord(Base):
    __tablename__ = "resumes"
    __table_args__ = (
        CheckConstraint("format IN ('pdf', 'docx')", name="known_format"),
        CheckConstraint("file_name <> ''", name="named"),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes = octet_length(content)", name="size_of_content"
        ),
        CheckConstraint("octet_length(sha256) = 32", name="sha256_length"),
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("read_at IS NULL OR failure IS NULL", name="one_outcome"),
        CheckConstraint(
            "(next_reading_at IS NULL) = (read_at IS NOT NULL OR failure IS NOT NULL)",
            name="due_until_final",
        ),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_reading_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint(
            "(read_at IS NULL) = (extracted_text IS NULL) AND (read_at IS NULL) = (facts IS NULL)",
            name="whole_result",
        ),
        CheckConstraint("jsonb_typeof(facts) = 'object'", name="facts_object"),
        _known("failure", [failure.value for failure in RESUME_FAILURES]),
        Index(None, "next_reading_at", postgresql_where=text("next_reading_at IS NOT NULL")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), unique=True
    )
    file_name: Mapped[str] = mapped_column(String(FILE_NAME_MAX_LENGTH))
    format: Mapped[str] = mapped_column(String(4))
    size_bytes: Mapped[int]
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True, deferred_raiseload=True)
    sha256: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    next_reading_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(32))
    extracted_text: Mapped[str | None] = mapped_column(Text, deferred=True, deferred_raiseload=True)
    facts: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True, deferred_raiseload=True
    )


class JobBoardRecord(Base):
    __tablename__ = "job_boards"
    __table_args__ = (
        UniqueConstraint("platform", "region", "name", postgresql_nulls_not_distinct=True),
        CheckConstraint(
            "platform IN ('greenhouse', 'ashby', 'lever', 'workday')", name="supported_platform"
        ),
        CheckConstraint(
            """CASE platform
                WHEN 'lever' THEN region IS NOT NULL AND region IN ('global', 'eu')
                WHEN 'workday' THEN region IS NOT NULL AND region ~ '^wd[0-9]{1,3}$'
                ELSE region IS NULL
            END""",
            name="region_of_the_platform",
        ),
        CheckConstraint("company <> ''", name="company_named"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    platform: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(100))
    region: Mapped[str | None] = mapped_column(String(8))
    company: Mapped[str | None] = mapped_column(String(100))
    company_key: Mapped[str | None] = mapped_column(
        Text, Computed(company_key(column("company", Text)), persisted=True)
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failure: Mapped[str | None] = mapped_column(String(32))
    next_refresh_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    watched: Mapped[bool] = mapped_column(server_default=true())


class AddedCompanyRecord(Base):
    """A company that a person asked for. Its board is read once for everybody."""

    __tablename__ = "added_companies"
    __table_args__ = (Index(None, "board_id"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    board_id: Mapped[UUID] = mapped_column(
        ForeignKey(JobBoardRecord.id, ondelete="CASCADE"), primary_key=True
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# A moment later than the last sight of the job is not believed. No clock: the order is stored.
_PUBLICATION_BELIEVED = column("source_published_at") <= column("last_seen_at")
_STORED_EXPERIENCE_STATES = (NOT_READ, *EXPERIENCE_STATES)


def _only_known(name: str, known: Sequence[str]) -> CheckConstraint:
    # Autogenerate compares names only, so the name has to change when the known values do.
    return CheckConstraint(
        column(name, ARRAY(Text)).contained_by(list(known)),
        name=f"known_{name}_{crc32(' '.join(sorted(known)).encode()):08x}",
    )


class JobPostingRecord(Base):
    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint("board_id", "external_id"),
        _only_known("markets", MARKETS),
        _only_known("stated_levels", LEVELS),
        _only_known("stated_workplaces", WORKPLACES),
        _known("experience_state", _STORED_EXPERIENCE_STATES),
        CheckConstraint(
            "(experience_state = 'decided') = (experience_minimum_years IS NOT NULL)",
            name="experience_years_when_decided",
        ),
        CheckConstraint(
            "(experience_state = 'decided') = (experience_evidence IS NOT NULL)",
            name="experience_evidence_when_decided",
        ),
        CheckConstraint(
            column("experience_minimum_years").between(0, MOST_YEARS),
            name=f"experience_years_from_0_to_{MOST_YEARS}",
        ),
        Index(
            "ix_job_postings_open_listed_at_id",
            "listed_at",
            "id",
            postgresql_where=column("closed_at").is_(None),
        ),
        Index(
            None,
            "title_words",
            postgresql_using="gin",
            postgresql_where=column("closed_at").is_(None),
        ),
        Index(
            None,
            "search_vector",
            postgresql_using="gin",
            postgresql_where=column("closed_at").is_(None),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    board_id: Mapped[UUID] = mapped_column(ForeignKey(JobBoardRecord.id))
    external_id: Mapped[str] = mapped_column(String(200))
    company: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    title_words: Mapped[list[str]] = mapped_column(
        ARRAY(Text), Computed(title_words(column("title", Text)), persisted=True)
    )
    company_key: Mapped[str | None] = mapped_column(
        Text, Computed(company_key(column("company", Text)), persisted=True)
    )
    locations: Mapped[list[str]] = mapped_column(ARRAY(Text))
    markets: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    has_unplaced_text: Mapped[bool] = mapped_column(server_default=true())
    workplace: Mapped[str | None] = mapped_column(String(8))
    description: Mapped[str] = mapped_column(Text)
    text_key: Mapped[str] = mapped_column(
        String(32),
        Computed(
            func.md5(column("title", Text) + "\n" + column("description", Text)), persisted=True
        ),
        index=True,
    )
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            func.to_tsvector(
                literal_column("'simple'::regconfig"),
                search_words(column("title", Text) + "\n\n" + column("description", Text)),
            ),
            persisted=True,
        ),
        deferred=True,
    )
    experience_state: Mapped[str] = mapped_column(String(11), server_default=NOT_READ)
    experience_minimum_years: Mapped[float | None]
    experience_evidence: Mapped[str | None] = mapped_column(String(EVIDENCE_LENGTH))
    stated_levels: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    stated_workplaces: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    stated_cities: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    url: Mapped[str] = mapped_column(Text)
    same_job_id: Mapped[UUID] = mapped_column(server_default=func.uuidv7(), index=True)
    source_published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    listed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        Computed(
            case(
                (_PUBLICATION_BELIEVED, column("source_published_at")),
                else_=column("first_seen_at"),
            ),
            persisted=True,
        ),
    )


JOB_PUBLISHED_AT = case((_PUBLICATION_BELIEVED, JobPostingRecord.source_published_at))


class PostingReadingRecord(Base):
    """What the AI read in one text of a posting, for every posting that has this text."""

    __tablename__ = "posting_readings"
    __table_args__ = (
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("read_at IS NULL OR failure IS NULL", name="one_outcome"),
        CheckConstraint(
            "(next_reading_at IS NULL) = (read_at IS NOT NULL OR failure IS NOT NULL)",
            name="due_until_final",
        ),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_reading_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint(
            "NOT waits_for_ai OR (next_reading_at IS NOT NULL AND leased_until IS NULL)",
            name="waits_unclaimed",
        ),
        CheckConstraint("(read_at IS NULL) = (requirements IS NULL)", name="whole_result"),
        CheckConstraint("jsonb_typeof(requirements) = 'object'", name="requirements_object"),
        _known("failure", [failure.value for failure in POSTING_READING_FAILURES]),
        Index(None, "started_at"),
    )

    text_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_reading_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    waits_for_ai: Mapped[bool] = mapped_column(server_default=false())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(32))
    requirements: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class PostingVerdictRecord(Base):
    """Whether what one text requires is clearly beyond the confirmed facts of an account."""

    __tablename__ = "posting_verdicts"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    text_key: Mapped[str] = mapped_column(
        ForeignKey(PostingReadingRecord.text_key, ondelete="CASCADE"), primary_key=True
    )
    ruled_out: Mapped[bool]
    profile_key: Mapped[str] = mapped_column(String(32))
    """Another one than that of the present facts means that the verdict is out of date."""


class JobDecisionRecord(Base):
    __tablename__ = "job_decisions"
    __table_args__ = (CheckConstraint("decision IN ('apply', 'skip')", name="known_decision"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    posting_id: Mapped[UUID] = mapped_column(ForeignKey(JobPostingRecord.id), primary_key=True)
    decision: Mapped[str] = mapped_column(String(5))
    by_agent: Mapped[bool] = mapped_column(server_default=false())
    """Whether autopilot chose the job."""
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApplicationFormRecord(Base):
    """What the form of a posting asks. The same for everybody, so it holds nothing personal."""

    __tablename__ = "application_forms"
    __table_args__ = (
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("(read_at IS NULL) = (form IS NULL)", name="whole_result"),
        CheckConstraint("(next_reading_at IS NULL) = (read_at IS NOT NULL)", name="due_until_read"),
        CheckConstraint("read_at IS NULL OR failure IS NULL", name="one_outcome"),
        CheckConstraint("jsonb_typeof(form) = 'object'", name="form_object"),
    )

    posting_id: Mapped[UUID] = mapped_column(ForeignKey(JobPostingRecord.id), primary_key=True)
    next_reading_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(32))
    form: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class ApplicationRecord(Base):
    """From "Apply for me" to a form that can be sent. It goes when the yes is taken back."""

    __tablename__ = "applications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "posting_id"],
            [JobDecisionRecord.account_id, JobDecisionRecord.posting_id],
            ondelete="CASCADE",
        ),
        UniqueConstraint("account_id", "posting_id"),
        _known("state", APPLICATION_STATES),
        CheckConstraint(
            "(next_step_at IS NOT NULL) = (state = 'preparing')", name="due_while_preparing"
        ),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_step_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        Index(None, "next_step_at", postgresql_where=text("next_step_at IS NOT NULL")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID]
    posting_id: Mapped[UUID] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(String(16))
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    basis_key: Mapped[str | None] = mapped_column(String(32))
    """Another one than that of the present profile means that the answers are out of date."""
    held_back: Mapped[bool] = mapped_column(server_default=false())
    """Whether it waits for the person also while autopilot is on."""
    approval_ended: Mapped[bool] = mapped_column(server_default=false())
    """Whether the person had approved it, before its answers were looked at again."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    news_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When an alert was last planned for it."""


class FittedResumeRecord(Base):
    """A resume fitted to the job of one application, once the person asked for it."""

    __tablename__ = "fitted_resumes"
    __table_args__ = (
        _known("state", FITTING_STATES),
        CheckConstraint("(made_from IS NULL) = (state = 'asked')", name="made_from_something"),
        CheckConstraint(
            "(tailoring IS NOT NULL) = (state IN ('to_check', 'in_use'))", name="shown_whole"
        ),
        CheckConstraint("jsonb_typeof(tailoring) = 'object'", name="tailoring_object"),
    )

    application_id: Mapped[UUID] = mapped_column(
        ForeignKey(ApplicationRecord.id, ondelete="CASCADE"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(20))
    made_from: Mapped[str | None] = mapped_column(String(64))
    tailoring: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class InterviewRecord(Base):
    """The preparation for the interview of one job, once the person asked for it."""

    __tablename__ = "interviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "posting_id"],
            [JobDecisionRecord.account_id, JobDecisionRecord.posting_id],
            ondelete="CASCADE",
        ),
        _known("state", INTERVIEW_STATES),
        CheckConstraint("(next_step_at IS NOT NULL) = (state = 'asked')", name="due_while_asked"),
        CheckConstraint("(questions IS NOT NULL) = (state = 'ready')", name="ready_whole"),
        CheckConstraint("jsonb_typeof(questions) = 'array'", name="questions_array"),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_step_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        Index(None, "next_step_at", postgresql_where=text("next_step_at IS NOT NULL")),
    )

    account_id: Mapped[UUID] = mapped_column(primary_key=True)
    posting_id: Mapped[UUID] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(16))
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    questions: Mapped[list[dict[str, object]] | None] = mapped_column(JSONB(none_as_null=True))


class ApplicationAnswerRecord(Base):
    """What became of one question of an application."""

    __tablename__ = "application_answers"
    __table_args__ = (CheckConstraint("jsonb_typeof(outcome) = 'object'", name="outcome_object"),)

    application_id: Mapped[UUID] = mapped_column(
        ForeignKey(ApplicationRecord.id, ondelete="CASCADE"), primary_key=True
    )
    question_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    outcome: Mapped[dict[str, object]] = mapped_column(JSONB)
    facts_key: Mapped[str] = mapped_column(String(64))
    """Another one than that of the same facts today means that they were corrected since."""
    counts_until: Mapped[date | None]
    """Of an answer of the person that can change by itself."""


class SubmissionRecord(Base):
    """One per account and job, so that nothing is ever sent twice. It outlives the application."""

    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("account_id", "posting_id"),
        _known("state", SUBMISSION_STATES),
        CheckConstraint("(next_step_at IS NOT NULL) = (state = 'approved')", name="due_until_sent"),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_step_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("(stop IS NOT NULL) = (state = 'stopped')", name="stopped_for_a_reason"),
        CheckConstraint(
            or_(
                column("state").not_in(SENT_OUT_STATES),
                column("begun_at").is_not(None) & column("sent").is_not(None),
            ),
            name="begun_with_what_was_sent",
        ),
        CheckConstraint("jsonb_typeof(stop) = 'object'", name="stop_object"),
        CheckConstraint("jsonb_typeof(sent) = 'object'", name="sent_object"),
        Index(None, "next_step_at", postgresql_where=text("next_step_at IS NOT NULL")),
        Index(None, "begun_at", postgresql_where=text("state = 'sending'")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(ForeignKey(AccountRecord.id, ondelete="CASCADE"))
    posting_id: Mapped[UUID] = mapped_column(ForeignKey(JobPostingRecord.id), index=True)
    state: Mapped[str] = mapped_column(String(16))
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    stop: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    attended: Mapped[bool] = mapped_column(server_default=false())
    """Whether the person finishes it on the page of the employer."""
    by_agent: Mapped[bool] = mapped_column(server_default=false())
    """Whether autopilot approved it."""
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    begun_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When the form was last about to be sent."""
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class GivenAnswerRecord(Base):
    """What the person answered once and wants to be used wherever the same is asked again."""

    __tablename__ = "kept_answers"
    __table_args__ = (CheckConstraint("jsonb_typeof(value) = 'object'", name="value_object"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    question_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(Text)
    value: Mapped[dict[str, object]] = mapped_column(JSONB)
    rests_on: Mapped[str] = mapped_column(Text)
    """The part of the profile that the answer goes with."""
    about: Mapped[str | None] = mapped_column(Text)
    facts_key: Mapped[str] = mapped_column(String(64))
    counts_until: Mapped[date]
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkillPlanRecord(Base):
    """What the person said about a skill that jobs ask for and the profile does not show."""

    __tablename__ = "skill_plans"
    __table_args__ = (
        CheckConstraint("name <> ''", name="named"),
        CheckConstraint("kind IN ('skill', 'certificate', 'language')", name="known_kind"),
        CheckConstraint("plan IN ('learn', 'not_for_me')", name="known_plan"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(PLANNED_NAME_MAX_LENGTH), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    plan: Mapped[str] = mapped_column(String(16))
    planned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SkillMatchStateRecord(Base):
    __tablename__ = "skill_match_states"
    __table_args__ = (
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("leased_until IS NULL OR unfinished_claims > 0", name="lease_of_a_claim"),
        CheckConstraint("left_out >= 0", name="left_out_counted"),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    next_matching_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    left_out: Mapped[int] = mapped_column(server_default=text("0"))


class SkillMatchSkillRecord(Base):
    __tablename__ = "skill_match_skills"
    __table_args__ = (CheckConstraint("cardinality(fact_ids) > 0", name="from_facts"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    fact_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    open_count: Mapped[int | None]


class SkillMatchRecord(Base):
    __tablename__ = "skill_matches"
    __table_args__ = (CheckConstraint("cardinality(positions) > 0", name="names_a_skill"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    posting_id: Mapped[UUID] = mapped_column(
        ForeignKey(JobPostingRecord.id, ondelete="CASCADE"), primary_key=True
    )
    positions: Mapped[list[int]] = mapped_column(ARRAY(Integer))


class PushSubscriptionRecord(Base):
    __tablename__ = "push_subscriptions"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), index=True
    )
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(Text)
    auth: Mapped[str] = mapped_column(Text)
    server_key: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When this browser was last told that questions wait."""


class WaitingAlertRecord(Base):
    """What is still to be said to one browser. It is worded only when it is sent."""

    __tablename__ = "waiting_alerts"
    __table_args__ = (
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("leased_until IS NULL OR unfinished_claims > 0", name="lease_of_a_claim"),
    )

    # A browser that turns alerts on again keeps its row and gets another id.
    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey(PushSubscriptionRecord.id, ondelete="CASCADE", onupdate="CASCADE"),
        primary_key=True,
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))


class AlertMailboxRecord(Base):
    """An account that wants to hear by email, too, that applications wait."""

    __tablename__ = "alert_mailboxes"

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    """When it was last told by email."""


class ConnectedMailboxRecord(Base):
    """The person's own mailbox, which emails to recruiters are sent from."""

    __tablename__ = "connected_mailboxes"
    __table_args__ = (CheckConstraint("port IN (465, 587)", name="encrypted_port"),)

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    address: Mapped[str] = mapped_column(Text)
    host: Mapped[str] = mapped_column(String(253))
    port: Mapped[int]
    sealed_password: Mapped[bytes] = mapped_column(LargeBinary)
    """Readable only with one of the encryption keys, and only for this account."""
    sends_automatically: Mapped[bool] = mapped_column(server_default=false())
    """Whether the person lets the agent approve the emails it writes from now on."""
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RecruiterEmailRecord(Base):
    """One per account and job, so that nobody is written to twice about the same job."""

    __tablename__ = "recruiter_emails"
    __table_args__ = (
        _known("state", EMAIL_STATES),
        _known("problem", EMAIL_PROBLEMS),
        CheckConstraint(
            "(next_step_at IS NOT NULL) = (state IN ('preparing', 'approved'))",
            name="due_for_a_step",
        ),
        CheckConstraint(
            "leased_until IS NULL OR "
            "(leased_until IS NOT DISTINCT FROM next_step_at AND unfinished_claims > 0)",
            name="lease_of_a_claim",
        ),
        CheckConstraint("unfinished_claims >= 0", name="claims_counted"),
        CheckConstraint("(subject IS NULL) = (body IS NULL)", name="text_whole"),
        CheckConstraint(
            or_(
                column("state").not_in(WRITTEN_STATES),
                column("contact").is_not(None) & column("body").is_not(None),
            ),
            name="written_to_somebody",
        ),
        CheckConstraint("(approved_key IS NOT NULL) = (state = 'approved')", name="approved_text"),
        CheckConstraint(
            or_(column("state").not_in(LEFT_STATES), column("begun_at").is_not(None)),
            name="begun_before_it_left",
        ),
        CheckConstraint(
            "(problem IS NOT NULL) = (state IN ('not_written', 'not_sent'))",
            name="failed_for_a_reason",
        ),
        CheckConstraint("jsonb_typeof(contact) = 'object'", name="contact_object"),
        Index(None, "next_step_at", postgresql_where=text("next_step_at IS NOT NULL")),
        Index(None, "begun_at", postgresql_where=text("state = 'sending'")),
    )

    account_id: Mapped[UUID] = mapped_column(
        ForeignKey(AccountRecord.id, ondelete="CASCADE"), primary_key=True
    )
    posting_id: Mapped[UUID] = mapped_column(
        ForeignKey(JobPostingRecord.id), primary_key=True, index=True
    )
    state: Mapped[str] = mapped_column(String(16))
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    leased_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unfinished_claims: Mapped[int] = mapped_column(server_default=text("0"))
    contact: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    by_agent: Mapped[bool] = mapped_column(server_default=false())
    """Whether it was approved because the person lets the agent send by itself."""
    approved_key: Mapped[str | None] = mapped_column(String(64))
    """Of all that the approval was for. With another one it waits for the person again."""
    problem: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    begun_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ContactLookupRecord(Base):
    """What the lookup service said of an employer, so that it is not asked for every job."""

    __tablename__ = "contact_lookups"
    __table_args__ = (CheckConstraint("jsonb_typeof(contact) = 'object'", name="contact_object"),)

    company_key: Mapped[str] = mapped_column(Text, primary_key=True)
    contact: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))
    """None when it knows of nobody who hires there."""
    looked_up_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class PushKeyRecord(Base):
    """The key pair that local mode makes for itself."""

    __tablename__ = "push_keys"
    __table_args__ = (CheckConstraint("id = 1", name="only_one"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    private_key: Mapped[str] = mapped_column(Text)
