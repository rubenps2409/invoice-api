from pydantic import BaseModel


class Message(BaseModel):
    """The answer of a request that only has something to say to the caller."""

    detail: str
