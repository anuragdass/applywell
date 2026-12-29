"""What every page behind a link from an email can say."""

from pydantic import BaseModel, ConfigDict, SecretStr
from starlette.requests import Request
from starlette.responses import Response

from applywell.schemas.account_emails import LinkPurpose
from applywell.services.account_paths import FORGOTTEN_PATH
from applywell.web.access_forms import Notice
from applywell.web.middleware.access import NEW_CONFIRMATION_PATH
from applywell.web.settings_answers import EMAIL_PATH
from applywell.web.templating import templates

OLD_PAGE = Notice("That page was too old to use. Try again.")
_NEW_LINK_PATHS: dict[LinkPurpose, str] = {
    "confirm_address": NEW_CONFIRMATION_PATH,
    "reset_password": FORGOTTEN_PATH,
    "change_address": EMAIL_PATH,
}


class PasswordForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    password: SecretStr = SecretStr("")


def ended_link_page(request: Request, purpose: LinkPurpose, status_code: int = 200) -> Response:
    return templates.TemplateResponse(
        request,
        "link_ended.html",
        {"again_path": _NEW_LINK_PATHS[purpose]},
        status_code=status_code,
    )
