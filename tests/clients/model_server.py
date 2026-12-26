import json
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket
from typing import Literal, override

from pydantic import BaseModel, Field, TypeAdapter

NORMAL_FINISH = "normal"
DRIP_INTERVAL_SECONDS = 0.1


class SentRequest(BaseModel):
    path: str
    credentials: dict[str, str]
    response_format: object = None
    temperature: float | None = None
    body: dict[str, object] = Field(default_factory=dict)


@dataclass
class ModelServer:
    answer: str = '{"title": "Baker"}'
    finish: str | None = NORMAL_FINISH
    refusal: str | None = None
    tool_name: str = "Job"
    # The answer to a resume's second question, about the items of its lists.
    items: str | None = None
    status: int = 200
    later_statuses: list[int] = field(default_factory=list)
    error: dict[str, object] = field(default_factory=lambda: {"message": "broken"})
    headers: list[tuple[str, str]] = field(default_factory=list)
    behaviour: Literal["reply", "drip", "hang_up"] = "reply"
    body: object = None
    delay_seconds: float = 0
    requests: list[SentRequest] = field(default_factory=list)
    client_left: threading.Event = field(default_factory=threading.Event)
    url: str = ""

    def reply(self, path: str, offers_tools: bool) -> object:
        if self.status != 200:
            return {"error": {"code": self.status, "type": "server", **self.error}}
        if path.endswith("/v1/messages"):
            return self._anthropic(offers_tools)
        if path.endswith(":generateContent"):
            return self._google(offers_tools)
        if path.endswith("/api/chat"):
            return self._ollama(offers_tools)
        if path.endswith("/responses"):
            return self._openai_responses(offers_tools)
        return self._openai(offers_tools)

    def _finish(self, normal: str) -> str | None:
        return normal if self.finish == NORMAL_FINISH else self.finish

    def _arguments(self) -> object:
        # These APIs send the arguments already parsed, so a cut-off answer is a shorter value.
        try:
            return json.loads(self.answer)
        except json.JSONDecodeError:
            return {"title": self.answer.rsplit('"', 1)[-1]}

    def _openai(self, offers_tools: bool) -> object:
        message: dict[str, object] = {"role": "assistant", "content": self.answer}
        if self.refusal:
            message = {"role": "assistant", "content": None, "refusal": self.refusal}
            offers_tools = False
        elif offers_tools:
            call = {"name": self.tool_name, "arguments": self.answer}
            tool_calls = [{"id": "t", "type": "function", "function": call}]
            message = {"role": "assistant", "content": None, "tool_calls": tool_calls}
        finish = self._finish("tool_calls" if offers_tools else "stop")
        return {
            "id": "c",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
            "system_fingerprint": "f",
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    def _openai_responses(self, offers_tools: bool) -> object:
        status = self._finish("completed")
        item: dict[str, object] = {
            "type": "message",
            "id": "msg",
            "status": status,
            "role": "assistant",
            "content": [{"type": "output_text", "text": self.answer, "annotations": []}],
        }
        if self.refusal:
            item["content"] = [{"type": "refusal", "refusal": self.refusal}]
        elif offers_tools:
            item = {"type": "function_call", "id": "fc", "call_id": "t", "status": status}
            item |= {"name": self.tool_name, "arguments": self.answer}
        incomplete = {"reason": "max_output_tokens"} if status == "incomplete" else None
        return {
            "incomplete_details": incomplete,
            "id": "r",
            "object": "response",
            "created_at": 1,
            "model": "m",
            "status": status,
            "output": [item],
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
        }

    def _anthropic(self, offers_tools: bool) -> object:
        block: dict[str, object] = {"type": "text", "text": self.answer}
        if offers_tools:
            block = {"type": "tool_use", "id": "t", "input": self._arguments()}
            block["name"] = self.tool_name
        return {
            "id": "m",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "stop_reason": self._finish("tool_use" if offers_tools else "end_turn"),
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [block],
        }

    def _google(self, offers_tools: bool) -> object:
        part: dict[str, object] = {"text": self.answer}
        if offers_tools:
            part = {"functionCall": {"name": self.tool_name, "args": self._arguments()}}
        candidate: dict[str, object] = {"content": {"role": "model", "parts": [part]}}
        if finish := self._finish("STOP"):
            candidate["finishReason"] = finish
        return {"candidates": [candidate]}

    def _ollama(self, offers_tools: bool) -> object:
        message: dict[str, object] = {"role": "assistant", "content": self.answer}
        if offers_tools:
            call = {"function": {"name": self.tool_name, "arguments": self._arguments()}}
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        reply = {"model": "m", "message": message, "done": True}
        if finish := self._finish("stop"):
            reply["done_reason"] = finish
        return reply


class QuietServer(ThreadingHTTPServer):
    @override
    def handle_error(self, request: socket | tuple[bytes, socket], client_address: object) -> None:
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


def _temperature(body: dict[str, object]) -> float | None:
    # Gemini and Ollama nest their parameters.
    for source in (body, body.get("generationConfig"), body.get("options")):
        match source:
            case {"temperature": float() | int() as temperature}:
                return float(temperature)
    return None


BODY = TypeAdapter(dict[str, object])
CREDENTIAL_HEADERS = ("authorization", "x-api-key", "x-goog-api-key")


@contextmanager
def model_server() -> Generator[ModelServer]:
    server = ModelServer()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = BODY.validate_json(self.rfile.read(int(self.headers["content-length"])))
            credentials = {
                name: self.headers[name] for name in CREDENTIAL_HEADERS if name in self.headers
            }
            server.requests.append(
                SentRequest(
                    path=self.path,
                    credentials=credentials,
                    response_format=body.get("response_format"),
                    temperature=_temperature(body),
                    body=body,
                )
            )
            time.sleep(server.delay_seconds)
            if server.behaviour == "hang_up":
                self.close_connection = True
                return
            reply = server.body
            if reply is None:
                asked = server
                if server.items is not None and "</lines-" in json.dumps(body):
                    asked = replace(server, answer=server.items, tool_name="ResumeItems")
                reply = asked.reply(self.path, bool(body.get("tools")))
            data = json.dumps(reply).encode()
            self.send_response(server.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            for name, value in server.headers:
                self.send_header(name, value)
            self.end_headers()
            if server.later_statuses:
                server.status = server.later_statuses.pop(0)
            if server.behaviour == "drip":
                self.drip(data)
            else:
                self.wfile.write(data)

        def drip(self, data: bytes) -> None:
            try:
                for position in range(len(data)):
                    self.wfile.write(data[position : position + 1])
                    time.sleep(DRIP_INTERVAL_SECONDS)
            except ConnectionError:
                server.client_left.set()

        def log_message(self, format: str, *args: object) -> None:
            pass

    http = QuietServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, args=(0.05,), daemon=True).start()
    server.url = f"http://127.0.0.1:{http.server_port}"
    try:
        yield server
    finally:
        http.shutdown()
        http.server_close()
