"""Play local clips in order with a single seek bar."""

import argparse
import shutil
import time
import tkinter as tk
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from tkinter import filedialog, ttk

from mercator.recording.recorder import read_config
from mercator.recording.storage import Storage

from .catalog import Timeline, mounted_folder, scan_folder


BACKGROUND = "#10131a"
SURFACE = "#1a202b"
TEXT = "#f3f5f9"
MUTED = "#aab7ca"
ACCENT = "#77cfff"


@dataclass
class Seek:
    offset: int
    deadline: float
    applied_at: float | None = None


def timestamp(milliseconds):
    seconds = int(milliseconds) // 1000
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class Player:
    def __init__(self, root, vlc, ffprobe, library):
        self.root = root
        self.vlc = vlc
        self.ffprobe = ffprobe
        self.library = library
        self.folder = None
        self.timeline = Timeline()
        self.index = None
        self.position = 0
        self.playing = False
        self.dragging = False
        self.seek = None
        self.loading = None

        root.title("Mercator — Player de gravações")
        root.geometry("1080x700")
        root.minsize(660, 460)
        root.configure(bg=BACKGROUND)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Playback.TButton", background=SURFACE, foreground=TEXT, padding=(12, 7))
        style.map("Playback.TButton", background=[("active", "#30394a")])

        header = tk.Frame(root, bg=BACKGROUND)
        header.pack(fill="x", padx=18, pady=(14, 10))
        self.heading = tk.StringVar(value="Abra uma pasta de gravações")
        tk.Label(header, textvariable=self.heading, bg=BACKGROUND, fg=TEXT,
                 font=("Segoe UI", 12, "bold"), anchor="w").pack(side="left", fill="x", expand=True)
        self.refresh = self.button(header, "Atualizar", self.refresh_folder)
        self.refresh.pack(side="right")
        self.button(header, "Abrir pasta…", self.choose_folder).pack(side="right", padx=(8, 6))

        video = tk.Frame(root, bg="black")
        video.pack(fill="both", expand=True, padx=18)
        video.update_idletasks()
        self.instance = vlc.Instance("--no-video-title-show")
        if self.instance is None:
            raise RuntimeError("O VLC não pôde ser inicializado.")
        self.media = self.instance.media_player_new()
        self.media.set_hwnd(video.winfo_id())
        self.media.video_set_key_input(False)
        self.media.video_set_mouse_input(False)

        controls = tk.Frame(root, bg=BACKGROUND)
        controls.pack(fill="x", padx=18, pady=(8, 14))
        self.bar = tk.Canvas(controls, background=BACKGROUND, height=30, highlightthickness=0)
        self.bar.pack(fill="x")
        self.bar.bind("<Configure>", lambda _: self.draw())
        self.bar.bind("<ButtonPress-1>", self.scrub)
        self.bar.bind("<B1-Motion>", self.scrub)
        self.bar.bind("<ButtonRelease-1>", self.finish_scrub)
        row = tk.Frame(controls, bg=BACKGROUND)
        row.pack(fill="x")
        self.toggle_button = self.button(row, "Reproduzir", self.toggle)
        self.toggle_button.pack(side="left")
        self.button(row, "−10 s", lambda: self.go_to(self.position - 10000)).pack(side="left", padx=6)
        self.button(row, "+10 s", lambda: self.go_to(self.position + 10000)).pack(side="left")
        self.clock = tk.StringVar(value="00:00:00 / 00:00:00")
        tk.Label(row, textvariable=self.clock, bg=BACKGROUND, fg=TEXT,
                 font=("Consolas", 11)).pack(side="right")
        self.detail = tk.StringVar()
        tk.Label(controls, textvariable=self.detail, bg=BACKGROUND, fg=MUTED,
                 font=("Segoe UI", 10), anchor="w").pack(fill="x", pady=(6, 0))
        root.bind("<space>", self.key_toggle)
        root.bind("<Left>", lambda _: self.go_to(self.position - 10000))
        root.bind("<Right>", lambda _: self.go_to(self.position + 10000))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh.configure(state="disabled")
        root.after(125, self.tick)

    @staticmethod
    def button(parent, text, command):
        return ttk.Button(parent, text=text, command=command, style="Playback.TButton", takefocus=False)

    def choose_folder(self):
        folder = filedialog.askdirectory(initialdir=str(self.folder) if self.folder else None)
        if folder:
            self.load_folder(Path(folder))

    def refresh_folder(self):
        if self.folder:
            self.load_folder(self.folder)

    def load_folder(self, folder):
        recovery = None
        if self.library and folder.resolve() == self.library.resolve():
            recovery = self.library.parent.parent / "recovered"
        future = Future()
        self.loading = future
        self.heading.set("Lendo os arquivos da pasta…")
        self.refresh.configure(state="disabled")

        def worker():
            try:
                future.set_result((folder, *scan_folder(folder, self.ffprobe, recovery)))
            except (OSError, ValueError, RuntimeError) as error:
                future.set_exception(error)

        Thread(target=worker, daemon=True).start()

    def finish_loading(self):
        future, self.loading = self.loading, None
        try:
            folder, clips, skipped = future.result()
        except (OSError, ValueError, RuntimeError) as error:
            self.heading.set(str(error))
            if self.folder:
                self.refresh.configure(state="normal")
            return
        previous = self.timeline
        current = None if self.index is None else previous.clips[self.index]
        if folder != self.folder or (current is not None and current not in clips):
            self.media.stop()
            self.index, self.position, self.seek, self.playing = None, 0, None, False
        self.folder = folder
        self.timeline = Timeline(clips)
        if self.index is not None and current is not None:
            offset = self.position - previous.starts[self.index]
            self.index = clips.index(current)
            self.position = self.timeline.starts[self.index] + offset
        if self.index is None:
            self.position = min(self.position, self.timeline.length)
            self.detail.set(
                f"{skipped} arquivo(s) em gravação ou sem leitura." if skipped else str(folder)
            )
        self.heading.set(f"{len(clips)} trecho(s) em sequência" if clips else "Nenhum trecho pronto nessa pasta")
        self.refresh.configure(state="normal")
        self.draw()

    def draw(self):
        width = max(self.bar.winfo_width(), 28)
        span = width - 24
        progress = self.position / self.timeline.length if self.timeline.length else 0
        x = 12 + span * max(0, min(1, progress))
        self.bar.delete("all")
        self.bar.create_line(12, 15, width - 12, 15, fill="#445167", width=5)
        self.bar.create_line(12, 15, x, 15, fill=ACCENT, width=5)
        self.bar.create_oval(x - 6, 9, x + 6, 21, outline="", fill=ACCENT)
        self.clock.set(f"{timestamp(self.position)} / {timestamp(self.timeline.length)}")
        self.toggle_button.configure(text="Pausar" if self.playing else "Reproduzir")

    def scrub(self, event):
        if self.timeline.length:
            self.dragging = True
            span = max(self.bar.winfo_width() - 24, 1)
            ratio = max(0, min(1, (event.x - 12) / span))
            self.position = round(ratio * self.timeline.length)
            self.draw()

    def finish_scrub(self, event):
        if self.dragging:
            self.scrub(event)
            self.dragging = False
            self.go_to(self.position)

    def key_toggle(self, _):
        self.toggle()
        return "break"

    def toggle(self):
        if not self.timeline.length:
            return
        self.playing = not self.playing
        if self.index is None:
            self.go_to(0 if self.position == self.timeline.length else self.position)
        elif self.seek is None:
            self.media.set_pause(int(not self.playing))
        self.draw()

    def go_to(self, position):
        if not self.timeline.length:
            return
        index, offset = self.timeline.locate(position)
        self.position = self.timeline.starts[index] + offset
        if index != self.index:
            self.media.stop()
            self.index = index
            clip = self.timeline.clips[index]
            item = self.instance.media_new_path(str(clip.path))
            self.media.set_media(item)
            item.release()
            self.detail.set(f"{index + 1} de {len(self.timeline.clips)}  ·  {clip.path.name}")
            self.seek = Seek(offset, time.monotonic() + 8)
            self.media.play()
        elif self.seek is not None or not self.playing:
            self.seek = Seek(offset, time.monotonic() + 8)
        else:
            self.media.set_time(offset)
        self.draw()

    def update_seek(self, state):
        target = self.seek
        now = time.monotonic()
        if target.applied_at is not None:
            current = self.media.get_time()
            reached = now >= target.applied_at + 0.4 and current >= max(0, target.offset - 180)
            if reached or now >= target.deadline or state == self.vlc.State.Ended:
                self.media.set_pause(int(not self.playing))
                self.seek = None
        elif state in (self.vlc.State.Playing, self.vlc.State.Paused) and self.media.is_seekable():
            self.media.set_time(target.offset)
            self.media.set_pause(0)
            if self.playing and not target.offset:
                self.seek = None
            else:
                # VLC can report the requested time before decoding from the preceding keyframe.
                target.applied_at = now
                target.deadline = now + 6

    def tick(self):
        if self.loading and self.loading.done():
            self.finish_loading()
        if self.index is not None:
            state = self.media.get_state()
            opening_timed_out = (
                self.seek is not None and self.seek.applied_at is None and time.monotonic() >= self.seek.deadline
            )
            if state == self.vlc.State.Error or opening_timed_out:
                self.detail.set("O VLC não conseguiu abrir este trecho. Escolha outro na linha do tempo.")
                self.media.stop()
                self.index, self.seek, self.playing = None, None, False
            elif self.seek is not None:
                self.update_seek(state)
            elif state == self.vlc.State.Ended and not self.dragging:
                following = self.index + 1
                if following < len(self.timeline.clips) and self.playing:
                    self.go_to(self.timeline.starts[following])
                else:
                    self.index, self.playing = None, False
                    self.position = self.timeline.length
            elif not self.dragging:
                current = self.media.get_time()
                if current >= 0:
                    self.position = self.timeline.starts[self.index] + min(
                        self.timeline.clips[self.index].milliseconds, current,
                    )
            self.draw()
        self.root.after(125, self.tick)

    def close(self):
        self.media.stop()
        self.media.release()
        self.instance.release()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", help="pasta de gravações")
    args = parser.parse_args()
    try:
        import vlc

        settings = read_config()
        ffprobe = shutil.which(settings["ffprobe"])
        if not ffprobe:
            raise ValueError("FFprobe não encontrado.")
        volume = settings["storage_volume"]
        library = mounted_folder(Storage(volume)) if volume else None
        root = tk.Tk()
        player = Player(root, vlc, ffprobe, library)
        if folder := args.folder or library:
            player.load_folder(folder)
        root.mainloop()
    except (ImportError, OSError, RuntimeError, ValueError, tk.TclError) as error:
        parser.exit(1, f"Player indisponível: {error}\n")
