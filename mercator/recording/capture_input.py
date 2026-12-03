"""Provide a direct RTSP input or a loopback VLC relay for incompatible cameras."""

import socket
import subprocess
from contextlib import contextmanager

from .windows_process import ProcessJob


class RelayUnavailable(Exception):
    pass


@contextmanager
def camera_input(url, vlc, instance):
    if not vlc:
        yield ["-rtsp_transport", "tcp", "-allowed_media_types", "video",
               "-timeout", "15000000", "-i", url]
        return

    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        port = endpoint.getsockname()[1]
    destination = f"127.0.0.1:{port}/padaria.ts"
    command = [
        vlc, "--ignore-config", "--no-one-instance", "-I", "dummy", "--dummy-quiet",
        "--no-audio", "--no-sout-audio", "--rtsp-tcp", "--http-host=127.0.0.1",
        "--play-and-exit", "--sout",
        f"#standard{{access=http,mux=ts,dst={destination}}}", url,
    ]
    with ProcessJob() as job, subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
    ) as relay:
        try:
            job.attach(relay.pid)
            for _ in range(30):
                if relay.poll() is not None:
                    raise RelayUnavailable("VLC encerrou antes de abrir o vídeo RTSP")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        pass
                except OSError:
                    if instance.wait(0.25):
                        yield None
                        return
                else:
                    yield ["-rw_timeout", "15000000", "-i", f"http://{destination}"]
                    return
            raise RelayUnavailable("VLC não abriu a entrada de vídeo no prazo")
        finally:
            if relay.poll() is None:
                relay.terminate()
