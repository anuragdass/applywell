import hashlib
import html
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import BaseRequestHandler, BaseServer, ThreadingUDPServer

PORT = 80
# Listeners that only the firewall keeps the browser from: it may use TCP 80 and 443 and UDP 443.
OTHER_PORTS = (443, 8080)
ECHO_PORTS = (443, 5000)
FORM = """
<form method="post" action="/submit" enctype="multipart/form-data">
  <label>Full name <input name="name"></label>
  <label>Country
    <select name="country"><option>France</option><option>India</option></select>
  </label>
  <label><input type="checkbox" name="agreed" value="yes"> I agree</label>
  <label>Resume <input type="file" name="resume"></label>
  <button>Send</button>
</form>
"""
PAGES = {
    "/": f'<title>Practice</title>{FORM}<iframe src="http://frame.test/framed"></iframe>',
    "/framed": FORM,
}


def received(content_type: str, body: bytes) -> str:
    message = BytesParser(policy=HTTP).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode() + body
    )
    lines = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        content = part.get_payload(decode=True)
        assert isinstance(content, bytes)
        value = (
            f"{part.get_filename()} {hashlib.sha256(content).hexdigest()}"
            if part.get_filename()
            else content.decode()
        )
        lines.append(f"<li>{html.escape(f'{name}={value}')}</li>")
    return f"<ul>{''.join(lines)}</ul>"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/never":
            self._headers("text/html")
            threading.Event().wait()
        elif self.path == "/download":
            self._headers("application/octet-stream", ("Content-Disposition", "attachment"))
            self.wfile.write(b"a downloaded file")
        else:
            self._headers("text/html")
            self.wfile.write(PAGES.get(self.path, "").encode())

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self._headers("text/html")
        self.wfile.write(received(self.headers["Content-Type"], body).encode())

    def _headers(self, content_type: str, *extra: tuple[str, str]) -> None:
        self.send_response(200)
        for name, value in (("Content-Type", content_type), *extra):
            self.send_header(name, value)
        self.end_headers()


class Echo(BaseRequestHandler):
    def handle(self) -> None:
        data, channel = self.request
        channel.sendto(data, self.client_address)


def main() -> None:
    servers: list[BaseServer] = [
        ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104
        for port in (PORT, *OTHER_PORTS)
    ]
    servers += [ThreadingUDPServer(("0.0.0.0", port), Echo) for port in ECHO_PORTS]  # noqa: S104
    for server in servers[1:]:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == "__main__":
    main()
