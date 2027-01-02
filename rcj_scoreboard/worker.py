import logging
import sys

from gunicorn.arbiter import Arbiter
from uvicorn.server import Server
from uvicorn_worker import UvicornWorker


class LiveServer(Server):
    async def shutdown(self, sockets=None):
        """Ends the live scores' connections first: Uvicorn waits for an open answer, and a stream
        would hold up every restart until the timeout."""
        from soccer.services import live_socket  # Django is set up by now

        live_socket.hub.stop()
        await super().shutdown(sockets)


class Worker(UvicornWorker):
    CONFIG_KWARGS = {
        "loop": "asyncio",
        "http": "auto",
        "ws": "websockets-sansio",
        "lifespan": "off",
        # core.ratelimit reads the forwarded addresses itself (TRUSTED_PROXY_HOPS).
        "proxy_headers": False,
        "server_header": False,
        "access_log": False,
        # A phone's batch is at most 512 KB; pages send only their pass.
        "ws_max_size": 1024 * 1024,
        "ws_per_message_deflate": False,
        "timeout_graceful_shutdown": 20,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # At INFO it writes two lines for every page that connects.
        logging.getLogger("uvicorn.error").setLevel(logging.WARNING)

    async def _serve(self):
        """The base class's, with ``LiveServer``."""
        self.config.app = self.wsgi
        server = LiveServer(config=self.config)
        self._install_sigquit_handler()
        await server.serve(sockets=self.sockets)
        if not server.started:
            sys.exit(Arbiter.WORKER_BOOT_ERROR)
