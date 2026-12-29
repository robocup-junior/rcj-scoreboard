"""Gunicorn's options, for scripts/start-web.sh and the image's own command (both run in /app),
and one metrics directory per Gunicorn master, shared by all its workers."""

import os
import shutil
import tempfile

bind = ":8000"
workers = int(os.environ.get("GUNICORN_WORKERS") or 2)
# Seconds a sync worker may spend on one request. MAIL_BATCH_SECONDS + EMAIL_TIMEOUT stay below it.
timeout = 120
# The socket's default path under /app is not writable by `app`.
control_socket_disable = True


def on_starting(server):
    # The Prometheus client selects its storage at import time in each worker.
    server.metrics_dir = tempfile.mkdtemp(prefix="rcj-metrics-")
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = server.metrics_dir


def on_exit(server):
    shutil.rmtree(server.metrics_dir)
