"""Makes the resume for one job that the person asked for, as far as it can be made."""

from applywell.config import Settings
from applywell.schemas.applications import ApplicationBasis
from applywell.schemas.fitted_resumes import FittedResume, FittingState
from applywell.schemas.tailoring import Tailoring
from applywell.services.fitted_resume import fitted_document, source_key, tailored
from applywell.services.resume_document import NoNameError
from applywell.services.resume_pdf import ResumeNotWritableError, prove_resume_pdf
from applywell.services.tailoring import tailor


def has_to_be_made(basis: ApplicationBasis) -> bool:
    return basis.fitted is not None and basis.fitted.made_from != source_key(
        basis.email, basis.facts
    )


async def make_fitted_resume(
    basis: ApplicationBasis, *, may_ask_the_model: bool, settings: Settings
) -> FittedResume:
    made_from = source_key(basis.email, basis.facts)

    def without(state: FittingState) -> FittedResume:
        return FittedResume(state=state, made_from=made_from)

    if basis.asked is None or not may_ask_the_model:
        return without("not_made")
    # Tried before the model is asked, which would have been in vain.
    if not await _can_be_written(basis, Tailoring()):
        return without("not_writable")
    tailoring = await tailor(basis.title, basis.asked, basis.facts, settings=settings)
    if tailored(basis.facts, tailoring) == basis.facts:
        return without("nothing_to_change")
    if not await _can_be_written(basis, tailoring):
        return without("not_writable")
    return FittedResume(state="to_check", made_from=made_from, tailoring=tailoring)


async def _can_be_written(basis: ApplicationBasis, tailoring: Tailoring) -> bool:
    try:
        await prove_resume_pdf(fitted_document(basis.email, basis.facts, tailoring))
    except NoNameError, ResumeNotWritableError:
        return False
    return True
