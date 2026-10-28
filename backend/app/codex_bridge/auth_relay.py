"""Forward only the local browser sign-in callback into the isolated sidecar.

The host publishes this listener on 127.0.0.1:1455 only. No credentials are logged.
"""

from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class CallbackHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        host = self.headers.get("Host", "").split(":")[0]
        if (
            host not in {"localhost", "127.0.0.1"}
            or len(self.path) > 16384
            or url.scheme
            or url.netloc
            or url.path not in {"/auth/callback", "/success"}
        ):
            self.send_error(404)
            return
        connection = HTTPConnection("127.0.0.1", self.server.callback_port, timeout=10)
        try:
            connection.request("GET", self.path, headers={"Host": "localhost:1455"})
            response = connection.getresponse()
            body = response.read(1_000_001)
            if len(body) > 1_000_000:
                raise ValueError("callback too large")
            self.send_response(response.status)
            for name in ["Content-Type", "Location"]:
                value = response.getheader(name)
                if value:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (OSError, ValueError):
            self.send_error(503, "Sign-in callback is not ready. Return to GuLuNote and retry.")
        finally:
            connection.close()


def server(bind=("0.0.0.0", 1456), callback_port=1455):
    relay = ThreadingHTTPServer(bind, CallbackHandler)
    relay.daemon_threads = True
    relay.callback_port = callback_port
    return relay
