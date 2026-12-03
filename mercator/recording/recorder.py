"""Record cam01 continuously with FFmpeg on a confirmed external volume."""

import argparse
import json
import logging
import logging.handlers
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from ipaddress import IPv4Address
from urllib.parse import quote

from mercator import PROJECT_ROOT

from .capture_input import RelayUnavailable, camera_input
from .storage import Storage, StorageError, is_reparse_point, prepare_storage, validate_directory
from .windows_process import Instance, InstanceRunning, ProcessJob, request_stop


CONFIG = PROJECT_ROOT / "config.json"
LOG = logging.getLogger("cam01")
GB = 1_000_000_000
STORAGE_INTERVAL = 30
WATCHDOG_SECONDS = 60
STABLE_SECONDS = 120


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def configure_logging(storage=None):
    class LocalFormatter(logging.Formatter):
        def formatTime(self, record, datefmt=None):
            return datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")

    formatter = LocalFormatter("%(asctime)s %(levelname)s cam01 %(message)s")
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    logging.raiseExceptions = False
    if storage:
        output = storage.logs / "recorder.log"
        if output.exists() or output.is_symlink():
            if is_reparse_point(output) or not output.is_file():
                raise StorageError("Arquivo de log local inválido.")
        handler = logging.handlers.RotatingFileHandler(
            output, maxBytes=1_000_000, backupCount=3, encoding="utf-8",
        )
        handler.setFormatter(formatter)
        LOG.addHandler(handler)


def read_config():
    with (PROJECT_ROOT / "config.example.json").open(encoding="utf-8") as stream:
        settings = json.load(stream)
    if CONFIG.exists():
        with CONFIG.open(encoding="utf-8-sig") as stream:
            local = json.load(stream)
        if not isinstance(local, dict) or local.keys() - settings.keys():
            raise ValueError("config.json contém campos desconhecidos.")
        settings.update(local)
    for name in ("camera_frame_rate", "segment_seconds", "min_free_gb", "max_recording_gb"):
        if type(settings[name]) is not int or settings[name] <= 0:
            raise ValueError(f"{name} deve ser um inteiro positivo.")
    for name in ("ffmpeg", "ffprobe"):
        if not isinstance(settings[name], str) or not settings[name]:
            raise ValueError(f"{name} deve ser um executável ou caminho absoluto.")
    if settings["vlc"] is not None and (
        not isinstance(settings["vlc"], str) or not settings["vlc"]
    ):
        raise ValueError("vlc deve ser null ou um executável ou caminho absoluto.")
    return settings


def save_json(path, content):
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            json.dump(content, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def camera_url():
    secret_path = PROJECT_ROOT / ".env"
    settings = {}
    if secret_path.is_file():
        with secret_path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                key, _, value = line.rstrip("\r\n").partition("=")
                if key in ("RTSP_IP", "RTSP_PASSWORD") and value:
                    settings.setdefault(key, value)
    password = settings.get("RTSP_PASSWORD")
    if not password:
        raise ValueError("Preencha RTSP_PASSWORD no arquivo local .env.")
    try:
        address = IPv4Address(settings.get("RTSP_IP", "").strip())
    except ValueError:
        raise ValueError("Preencha RTSP_IP com o endereço IPv4 da câmera no arquivo local .env.") from None
    return f"rtsp://admin:{quote(password, safe='')}@{address}:554/onvif1"


def packet_timestamps(frame_rate):
    # The camera sends I/P frames. Its relay can repeat timestamps for thousands
    # of packets, so build a playback timeline from the received frame order.
    return f"setts=ts=N/({frame_rate}*TB):duration=1/({frame_rate}*TB)"


def recording_options(session, segment_seconds, frame_rate):
    return [
        "-map", "0:v:0", "-an", "-c:v", "copy", "-tag:v", "hvc1",
        "-bsf:v", packet_timestamps(frame_rate), "-f", "segment",
        "-segment_format", "mp4",
        "-segment_format_options", "movflags=+hybrid_fragmented+frag_keyframe",
        "-segment_time", str(segment_seconds), "-segment_atclocktime", "1",
        "-reset_timestamps", "1", "-strftime", "1",
        str(session / "%Y-%m-%d_%H-%M-%S.mp4"),
    ]


def recording_command(ffmpeg, input_args, session, settings):
    return [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
        "-stats_period", "2", "-progress", "pipe:1",
        *input_args,
        *recording_options(session, settings["segment_seconds"], settings["camera_frame_rate"]),
    ]


class Progress:
    def __init__(self):
        self.frame = 0
        self.last_frame = time.monotonic()
        self.error = ""
        self.authentication_failed = False

    def read_output(self, stream):
        for line in stream:
            key, _, value = line.partition("=")
            if key == "frame" and value.strip().isdigit():
                frame = int(value)
                if frame > self.frame:
                    self.frame = frame
                    self.last_frame = time.monotonic()

    def read_errors(self, stream):
        # Persist only fixed summaries. FFmpeg diagnostics can include the input URL.
        for line in stream:
            message = line.lower()
            if "401 unauthorized" in message or "403 forbidden" in message:
                self.authentication_failed = True
                self.error = "acesso RTSP rejeitado. Confira a senha NVR e o acesso na câmera"
            elif "no space left" in message:
                self.error = "espaço insuficiente para escrita"
            elif "timed out" in message:
                self.error = "tempo de resposta do RTSP excedido"
            elif "connection refused" in message or "connection reset" in message:
                self.error = "conexão RTSP recusada ou interrompida"
            elif "nonmatching transport" in message:
                self.error = "a câmera respondeu com um transporte incompatível com o FFmpeg"
            elif "permission denied" in message or "could not write" in message:
                self.error = "falha de permissão ou escrita do arquivo"


def stop_ffmpeg(process):
    if process.poll() is not None:
        return
    try:
        process.stdin.write("q\n")
        process.stdin.flush()
    except OSError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        LOG.warning("FFmpeg excedeu o prazo de parada e será encerrado.")
        process.kill()
        process.wait()


def store_status(storage, status, **information):
    try:
        validate_directory(storage.state)
        save_json(storage.state / "status.json", {
            "time": now(), "camera": "cam01", "status": status, **information,
        })
    except (OSError, StorageError):
        LOG.warning("Estado indisponível no HD externo.")


def check_storage(storage, settings):
    try:
        free, recorded = storage.usage()
    except OSError as error:
        raise StorageError("HD externo indisponível ou inacessível.") from error
    if free <= settings["min_free_gb"] * GB:
        raise StorageError(f"Piso de espaço livre atingido ({free / GB:.2f} GB).")
    if recorded >= settings["max_recording_gb"] * GB:
        raise StorageError(f"Limite de gravações atingido ({recorded / GB:.2f} GB).")
    return {"free_bytes": free, "recorded_bytes": recorded}


def run_session(command, storage, settings, session, instance, deadline, progress):
    recorded_metrics = check_storage(storage, settings)
    with ProcessJob() as job, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process:
        readers = []
        try:
            job.attach(process.pid)
            for stream, reader in ((process.stdout, progress.read_output),
                                   (process.stderr, progress.read_errors)):
                thread = threading.Thread(target=reader, args=(stream,), daemon=True)
                thread.start()
                readers.append(thread)
            store_status(storage, "connecting", session=session.name, **recorded_metrics)
            next_storage_check = time.monotonic() + STORAGE_INTERVAL
            announced = False
            while process.poll() is None:
                current = time.monotonic()
                if current >= deadline or instance.wait(1):
                    return "stopped"
                if progress.frame and not announced:
                    LOG.info("Captura em andamento em %s", session)
                    store_status(storage, "recording", session=session.name, **recorded_metrics)
                    announced = True
                if current >= next_storage_check:
                    validate_directory(session)
                    recorded_metrics = check_storage(storage, settings)
                    store_status(storage, "recording" if announced else "connecting",
                                 session=session.name, frames=progress.frame, **recorded_metrics)
                    next_storage_check = current + STORAGE_INTERVAL
                if current - progress.last_frame >= WATCHDOG_SECONDS:
                    return "nenhum quadro novo no prazo do monitor de captura"
            return f"FFmpeg saiu com código {process.returncode}"
        finally:
            stop_ffmpeg(process)
            for thread in readers:
                thread.join()


def supervise(settings, storage, ffmpeg, url, instance, duration, vlc=None):
    deadline = time.monotonic() + duration if duration else float("inf")
    backoff = 5
    captured = False
    try:
        while time.monotonic() < deadline and not instance.wait(0):
            check_storage(storage, settings)
            started = time.monotonic()
            name = f"{datetime.now():%Y-%m-%d_%H-%M-%S}_{uuid.uuid4().hex[:8]}"
            session = storage.camera / name
            session.mkdir()
            progress = Progress()
            try:
                with camera_input(url, vlc, instance) as input_args:
                    if input_args is None:
                        break
                    command = recording_command(ffmpeg, input_args, session, settings)
                    result = run_session(command, storage, settings, session, instance, deadline, progress)
            except RelayUnavailable as error:
                result = str(error)
            captured = captured or progress.frame > 0
            if result == "stopped":
                break
            if progress.frame and time.monotonic() - started >= STABLE_SECONDS:
                backoff = 5
            delay = 60 if progress.authentication_failed else backoff
            LOG.warning("%s. Nova tentativa em %d s.", progress.error or result, delay)
            store_status(storage, "retrying", retry_seconds=delay, reason=progress.error or result)
            retry_at = min(time.monotonic() + delay, deadline)
            while time.monotonic() < retry_at and not instance.wait(1):
                pass
            backoff = min(backoff * 2, 60)
    except KeyboardInterrupt:
        LOG.info("Parada solicitada no console.")
    store_status(storage, "stopped")
    LOG.info("Gravador encerrado.")
    return 1 if duration and not captured else 0


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stop", help="solicita a parada graciosa do gravador")
    commands.add_parser("check", help="verifica a configuração local sem abrir o RTSP")
    prepare = commands.add_parser("prepare-storage", help="valida e vincula um volume USB")
    prepare.add_argument("drive")
    run = commands.add_parser("run", help="inicia a gravação")
    run.add_argument("--duration", type=int, help="encerra o teste após N segundos")
    args = parser.parse_args()
    if args.command == "run" and args.duration is not None and args.duration <= 0:
        parser.error("--duration deve ser positivo")
    storage = None
    try:
        if args.command == "stop":
            print("Parada solicitada." if request_stop() else "Gravador não está em execução.")
            return 0
        with Instance() as instance:
            settings = read_config()
            if args.command == "prepare-storage":
                settings["storage_volume"] = prepare_storage(args.drive)
                save_json(CONFIG, settings)
                print(f"Volume USB {args.drive} configurado em {CONFIG}.")
                return 0
            storage = Storage(settings["storage_volume"])
            storage.verify()
            executables = {}
            required_tools = ("ffmpeg", "ffprobe", "vlc") if settings["vlc"] else ("ffmpeg", "ffprobe")
            for tool in required_tools:
                executable = shutil.which(settings[tool])
                if not executable:
                    raise ValueError(f"{tool} não encontrado. Confira o PATH ou o config.json.")
                executables[tool] = executable
            url = camera_url()
            if args.command == "check":
                metrics = check_storage(storage, settings)
                print(f"Volume configurado: {storage.root}")
                print(f"Espaço livre: {metrics['free_bytes'] / GB:.2f} GB")
                return 0
            configure_logging(storage)
            if settings["vlc"]:
                LOG.info("Entrada RTSP via VLC no loopback.")
            return supervise(settings, storage, executables["ffmpeg"], url, instance, args.duration,
                             executables.get("vlc"))
    except InstanceRunning:
        print("Já há uma instância do gravador em execução.")
        return 1
    except (OSError, StorageError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Gravador interrompido: {error}", file=sys.stderr)
        if LOG.handlers:
            LOG.error("Gravador interrompido: %s", error)
            store_status(storage, "blocked", reason=str(error))
        return 1


if __name__ == "__main__":
    sys.exit(main())
