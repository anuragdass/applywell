from typing import Literal

from pydantic import BaseModel


class Question(BaseModel):
    ask: Literal["tcp", "udp", "processes", "find", "freeze", "sleep"]
    host: str = ""
    port: int = 0
    marker: str = ""
    seconds: float = 0


class Process(BaseModel):
    name: str
    user: int
    capabilities: int
    no_new_privileges: bool


class Answer(BaseModel):
    # "open", "answered", "timeout" or the name of the system's error.
    outcome: str = ""
    processes: list[Process] = []
    found: list[str] = []
