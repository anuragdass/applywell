from pydantic import (
    BaseModel,
    ConfigDict,
    SecretBytes,
    SecretStr,
)


class AccountModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class SessionToken(AccountModel):
    token: SecretStr
    token_hash: SecretBytes
