"""Validate the Windows volume used for all recorder output."""

import ctypes
import os
import re
import shutil
import stat
import subprocess
from ctypes import wintypes
from pathlib import Path


VOLUME_PATTERN = re.compile(r"\\\\\?\\Volume\{[0-9a-f-]{36}\}\\", re.IGNORECASE)
KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
KERNEL.GetVolumeNameForVolumeMountPointW.argtypes = (
    wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
)


class StorageError(Exception):
    pass


def validate_directory(path, *, create=False):
    if create:
        path.mkdir(exist_ok=True)
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or (
        metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise StorageError(f"Pasta inválida ou redirecionada: {path}")


def prepare_storage(drive):
    drive = drive.upper().rstrip(":\\")
    if not re.fullmatch("[A-Z]", drive):
        raise StorageError("Informe a letra do HD externo, por exemplo F:.")
    command = (
        f"$partition = Get-Partition -DriveLetter '{drive}' -ErrorAction Stop; "
        "$disk = $partition | Get-Disk -ErrorAction Stop; "
        "if (-not $disk -or $disk.IsBoot -or $disk.IsSystem "
        "-or $disk.BusType -ne 'USB') { exit 1 }"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, timeout=20, check=False,
    )
    if result.returncode != 0:
        raise StorageError(f"{drive}: não foi confirmado como disco USB externo.")

    volume = ctypes.create_unicode_buffer(64)
    if not KERNEL.GetVolumeNameForVolumeMountPointW(f"{drive}:\\", volume, len(volume)):
        raise StorageError(f"Não foi possível identificar o volume de {drive}:.")
    storage = Storage(volume.value)
    storage.initialize()
    return volume.value


class Storage:
    def __init__(self, volume):
        if not isinstance(volume, str) or not VOLUME_PATTERN.fullmatch(volume):
            raise StorageError("Volume USB não configurado. Execute prepare-storage F: com a letra correta.")
        self.volume = Path(volume)
        self.root = self.volume / "PadariaAnalytics"
        self.recordings = self.root / "recordings"
        self.camera = self.recordings / "cam01"
        self.logs = self.root / "logs"
        self.state = self.root / "state"
        self.marker = self.root / ".padaria-volume"
        self.directories = (self.root, self.recordings, self.camera, self.logs, self.state)

    def initialize(self):
        shutil.disk_usage(self.volume)
        for folder in self.directories:
            validate_directory(folder, create=True)
        try:
            with self.marker.open("x", encoding="ascii") as marker:
                marker.write(str(self.volume))
        except FileExistsError:
            self.verify()

    def verify(self):
        for folder in self.directories:
            validate_directory(folder)
        try:
            valid = (
                not is_reparse_point(self.marker)
                and self.marker.is_file()
                and self.marker.read_text(encoding="ascii") == str(self.volume)
            )
        except FileNotFoundError:
            valid = False
        if not valid:
            raise StorageError("Identificação do HD externo inválida. Confira o volume com prepare-storage.")

    def usage(self):
        self.verify()

        def raise_walk_error(error):
            raise error

        recorded = 0
        for folder, directories, files in os.walk(self.recordings, onerror=raise_walk_error):
            directories[:] = [
                name for name in directories
                if not is_reparse_point(Path(folder) / name)
            ]
            for name in files:
                if name.lower().endswith((".mp4", ".mkv")):
                    metadata = (Path(folder) / name).lstat()
                    if not metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        recorded += metadata.st_size
        return shutil.disk_usage(self.volume).free, recorded


def is_reparse_point(path):
    return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
