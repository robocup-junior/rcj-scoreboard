import logging

from uvicorn_worker import UvicornWorker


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
