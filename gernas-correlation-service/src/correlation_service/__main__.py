"""Run the service locally: python -m correlation_service [--port 8080] (in-memory store, sign-in off by default)."""
import argparse
import logging
import os
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIServer, make_server

from .app import build


class ThreadingServer(ThreadingMixIn, WSGIServer):
    """Serves requests concurrently, as the Function App does."""
    daemon_threads = True


def main():
    """Run the service on this machine (python -m correlation_service [--port 8080]).

    Uses the settings from the environment (README, Settings); serves the API, /docs (Swagger UI) and /openapi.json until stopped.
    """
    parser = argparse.ArgumentParser(description="GERNAS Correlation API")
    parser.add_argument("--port", type=int, default=int(os.environ.get("CS_PORT", "8080")))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with make_server("0.0.0.0", args.port, build(), server_class=ThreadingServer) as server:
        print(f"Correlation Service on http://localhost:{args.port}  (Swagger UI: /docs)")
        server.serve_forever()


if __name__ == "__main__":
    main()
