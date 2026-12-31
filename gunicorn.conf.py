"""Gunicorn's options, for scripts/start-web.sh and the image's own command (both run in /app),
and one metrics directory per Gunicorn master, shared by all its workers."""

import os
import shutil
import tempfile

bind = ":8000"
workers = int(os.environ.get("GUNICORN_WORKERS") or 2)
# WebSockets for the live scores; Django itself stays on threads (rcj_scoreboard/asgi.py).
worker_class = "rcj_scoreboard.worker.Worker"
# Seconds until a worker that hangs is replaced. A slow request does not count: it has a thread.
timeout = 120
# Longer than a proxy keeps its idle connections (Caddy 120 s, Traefik 90 s, nginx 60 s): if the
# server closes first, a request now and then gets a 502.
keepalive = 130
# The socket's default path under /app is not writable by `app`.
control_socket_disable = True


def on_starting(server):
    # The Prometheus client selects its storage at import time in each worker.
    server.metrics_dir = tempfile.mkdtemp(prefix="rcj-metrics-")
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = server.metrics_dir


def on_exit(server):
    shutil.rmtree(server.metrics_dir)
