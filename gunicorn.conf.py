"""One metrics directory per Gunicorn master, shared by all its workers."""

import os
import shutil
import tempfile


def on_starting(server):
    # The Prometheus client selects its storage at import time in each worker.
    server.metrics_dir = tempfile.mkdtemp(prefix="rcj-metrics-")
    os.environ["PROMETHEUS_MULTIPROC_DIR"] = server.metrics_dir


def on_exit(server):
    shutil.rmtree(server.metrics_dir)
