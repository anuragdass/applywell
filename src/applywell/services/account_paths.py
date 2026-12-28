from applywell.schemas.account_emails import LinkPurpose

LOGIN_PATH = "/login"
SETTINGS_PATH = "/settings"
FORGOTTEN_PATH = "/forgot-password"
LINK_PATHS: dict[LinkPurpose, str] = {
    "confirm_address": "/confirm-email",
    "reset_password": "/reset-password",
    "change_address": "/confirm-new-email",
}
