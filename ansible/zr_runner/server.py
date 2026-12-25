"""HTTP service: GET /health and POST /runs on port 8890."""
import hmac
import ipaddress
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .config import Config, load_config
from .runner import cleanup_stale, execute_run
from .validation import ValidationError, parse_request

TOKEN_HEADER = "X-ZR-Ansible-Token"
MAX_BODY = 1024 * 1024


def _normalize_ip(value: str) -> Optional[str]:
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def caller_allowed(cfg: Config, client_ip: str) -> bool:
    """True when the caller is one of the addresses ANSIBLE_BACKEND_HOST resolves to."""
    caller = _normalize_ip(client_ip)
    if caller is None:
        return False
    allowed = {_normalize_ip(a) for a in cfg.resolver(cfg.backend_host)}
    return caller in allowed


def token_ok(cfg: Config, supplied: Optional[str]) -> bool:
    if not cfg.token:
        return False
    return hmac.compare_digest((supplied or "").encode("utf-8"), cfg.token.encode("utf-8"))


class Service:
    """Holds the config and the one-run-at-a-time lock (shared by all requests)."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()


# A backend older than the host key check (#389) posts to /runs and gets 404.
RUNS_PATH = "/v2/runs"


def make_handler(service: Service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "zr-runner"
        sys_version = ""

        def _send(self, code: int, body: Dict[str, Any]) -> None:
            payload = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):  # noqa: A002 - request line only, never bodies
            sys.stderr.write("%s %s\n" % (self.address_string(), format % args))

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {"detail": "not found"})

        def do_POST(self):
            if self.path != RUNS_PATH:
                self._send(404, {"detail": "not found"})
                return
            cfg = service.cfg
            if not caller_allowed(cfg, self.client_address[0]):
                self._send(403, {"detail": "forbidden"})
                return
            if not token_ok(cfg, self.headers.get(TOKEN_HEADER)):
                self._send(401, {"detail": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY:
                self._send(422, {"detail": "invalid body size"})
                return
            body = self.rfile.read(length)
            try:
                req = parse_request(body)
            except ValidationError as exc:
                self._send(422, {"detail": exc.detail})
                return
            if not service.lock.acquire(blocking=False):
                self._send(409, {"detail": "busy"})
                return
            try:
                result = execute_run(req, cfg)
            finally:
                service.lock.release()
            self._send(200, result)

    return Handler


def main() -> None:
    cfg = load_config()
    cleanup_stale(cfg.run_base)
    if not cfg.token:
        sys.stderr.write("ANSIBLE_API_TOKEN is not set: every run request will be refused\n")
    server = ThreadingHTTPServer((cfg.bind, cfg.port), make_handler(Service(cfg)))
    server.daemon_threads = True
    server.serve_forever()
