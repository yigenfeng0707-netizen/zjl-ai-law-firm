"""容器内轻量 S3 兼容存储（moto），供文档加密上传/下载接口使用。"""

import signal
import sys
from threading import Event

from moto.server import ThreadedMotoServer


def main() -> None:
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=9000, verbose=False)
    server.start()
    stop = Event()

    def _stop(*_args: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print("[space] S3 mock storage listening on 127.0.0.1:9000", flush=True)
    stop.wait()
    server.stop()
    sys.exit(0)


if __name__ == "__main__":
    main()
