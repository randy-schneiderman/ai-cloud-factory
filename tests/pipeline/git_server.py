"""A git server over TLS on 127.0.0.1, which keeps what it was asked and with which credentials."""
import os
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


def _backend():
    found = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True)
    path = Path(found.stdout.strip()) / "git-http-backend"
    return path if path.exists() else None


class GitServer:
    def __init__(self, folder):
        self.root, self.asked, self.redirects = folder / "served", [], {}
        self.root.mkdir()
        self.cert, key = folder / "cert.pem", folder / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", self.cert], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), self._handler(_backend()))
        self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.http.server_port}/"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def serve(self, name, source):
        """Serve a bare copy of the repository `source` as `name`. Anyone may push to it."""
        subprocess.run(["git", "clone", "--quiet", "--bare", source, self.root / name],
                       check=True, capture_output=True)
        subprocess.run(["git", "-C", self.root / name, "config", "http.receivepack", "true"],
                       check=True)
        return self.root / name

    def credentials(self, name):
        """The Authorization headers that came with each request for `name`, each a list."""
        return [sent for path, sent in self.asked if path.startswith(f"/{name}/")]

    def _handler(self, backend):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                server.asked.append((self.path, self.headers.get_all("Authorization", [])))
                path, _, query = self.path.partition("?")
                for old, new in server.redirects.items():
                    if path.startswith(f"/{old}/"):
                        self.send_response(301)
                        self.send_header("Location", self.path.replace(old, new, 1))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Transfer-Encoding") == "chunked":
                    while size := int(self.rfile.readline(), 16):
                        body += self.rfile.read(size)
                        self.rfile.readline()
                done = subprocess.run([backend], input=body, capture_output=True, env={
                    "PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": str(server.root),
                    "GIT_HTTP_EXPORT_ALL": "1", "PATH_INFO": path, "QUERY_STRING": query,
                    "REQUEST_METHOD": self.command, "REMOTE_USER": "x",
                    "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                    "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                    "CONTENT_TYPE": self.headers.get("Content-Type", "")})
                head, _, content = done.stdout.partition(b"\r\n\r\n")
                fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if line)
                self.send_response(int(fields.pop("Status", "200").split()[0]))
                for name, value in fields.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = _answer

            def log_message(self, *_):
                pass
        return Handler


@pytest.fixture
def git_server(tmp_path, monkeypatch):
    if not (shutil.which("openssl") and _backend()):
        pytest.skip("needs openssl and git http-backend")
    folder = tmp_path / "git-server"
    folder.mkdir()
    server = GitServer(folder)
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_SSL_CAINFO", str(server.cert))
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1")
    yield server
    server.http.shutdown()
    server.http.server_close()
