from pydantic import BaseModel


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    # Seconds until it expires: a client can renew it before that.
    expires_in: int
