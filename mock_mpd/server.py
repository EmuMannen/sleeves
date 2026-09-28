"""A minimal MPD-protocol server for developing/testing Sleeves without a
real `mpd` install or music library.

Implements just enough of the protocol (status/currentsong/playlistinfo,
listallinfo, queue control, idle, and albumart/readpicture binary transfer)
to exercise the whole app. Playback runs on a simulated clock sped up by
`--speed` so tracks finish in seconds instead of minutes during manual
testing.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field

from . import library
from .covers import make_cover

ARG_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')

# Albums with this title never get cover art, to exercise the "missing art"
# fallback path in the frontend.
NO_ART_ALBUMS = {"Found Tapes"}


class CommandErrorLocal(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def parse_command(line: str) -> tuple[str, list[str]]:
    line = line.strip()
    if not line:
        raise ValueError("empty command")
    parts = line.split(None, 1)
    cmd = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    args = [
        m.group(1).replace('\\"', '"').replace("\\\\", "\\")
        for m in ARG_RE.finditer(rest)
    ]
    return cmd, args


@dataclass
class QueueEntry:
    id: int
    track: "library.Track"


@dataclass
class State:
    albums: list = field(default_factory=list)
    tracks_by_file: dict = field(default_factory=dict)
    covers: dict = field(default_factory=dict)  # album title -> png bytes or None
    queue: list[QueueEntry] = field(default_factory=list)
    current_pos: int | None = None
    playback_state: str = "stop"  # stop | play | pause
    volume: int = 70
    elapsed_base: float = 0.0
    play_started_at: float | None = None
    playlist_version: int = 1
    next_song_id: int = 1
    speed: float = 8.0
    # One mailbox per connected client, alive for the connection's whole
    # lifetime (not just while it happens to be inside `idle`), so changes
    # that occur between idle calls (e.g. during a clear+add+add+play burst)
    # aren't lost -- they're delivered on the client's *next* idle call,
    # matching real MPD's per-client pending-changes semantics.
    mailboxes: list = field(default_factory=list)

    def bump_playlist(self) -> None:
        self.playlist_version += 1

    def notify(self, subsystem: str) -> None:
        for mailbox in list(self.mailboxes):
            mailbox.put_nowait(subsystem)

    def current_entry(self) -> QueueEntry | None:
        if self.current_pos is None or not (0 <= self.current_pos < len(self.queue)):
            return None
        return self.queue[self.current_pos]

    def compute_elapsed(self) -> float:
        if self.playback_state == "play" and self.play_started_at is not None:
            return self.elapsed_base + (time.monotonic() - self.play_started_at) * self.speed
        return self.elapsed_base

    def _freeze_elapsed(self) -> None:
        self.elapsed_base = self.compute_elapsed()
        self.play_started_at = None


def load_state(speed: float) -> State:
    state = State(speed=speed)
    state.albums = library.build_albums()
    for track in library.all_tracks(state.albums):
        state.tracks_by_file[track.file] = track
    for album in state.albums:
        if album.album in NO_ART_ALBUMS:
            state.covers[album.album] = None
        else:
            state.covers[album.album] = make_cover(album.album, album.albumartist)
    return state


def track_tags(track: "library.Track", pos: int | None = None, id_: int | None = None) -> list[str]:
    lines = [f"file: {track.file}"]
    lines.append("Last-Modified: 2024-01-01T00:00:00Z")
    lines.append("Format: 44100:16:2")
    lines.append(f"Artist: {track.artist}")
    lines.append(f"AlbumArtist: {track.albumartist}")
    lines.append(f"Album: {track.album}")
    lines.append(f"Title: {track.title}")
    lines.append(f"Track: {track.track}")
    if track.date:
        lines.append(f"Date: {track.date}")
    if track.genre:
        lines.append(f"Genre: {track.genre}")
    lines.append(f"Time: {track.duration}")
    lines.append(f"duration: {track.duration:.3f}")
    if pos is not None:
        lines.append(f"Pos: {pos}")
    if id_ is not None:
        lines.append(f"Id: {id_}")
    return lines


def status_lines(state: State) -> list[str]:
    lines = [
        f"volume: {state.volume}",
        "repeat: 0",
        "random: 0",
        "single: 0",
        "consume: 0",
        "partition: default",
        f"playlist: {state.playlist_version}",
        f"playlistlength: {len(state.queue)}",
        "mixrampdb: 0.000000",
        f"state: {state.playback_state}",
    ]
    entry = state.current_entry()
    if entry is not None:
        elapsed = state.compute_elapsed()
        duration = entry.track.duration
        lines += [
            f"song: {state.current_pos}",
            f"songid: {entry.id}",
            f"time: {int(elapsed)}:{int(duration)}",
            f"elapsed: {elapsed:.3f}",
            f"duration: {duration:.3f}",
            "bitrate: 320",
            "audio: 44100:16:2",
        ]
        if state.current_pos + 1 < len(state.queue):
            nxt = state.queue[state.current_pos + 1]
            lines += [f"nextsong: {state.current_pos + 1}", f"nextsongid: {nxt.id}"]
    return lines


def _parse_range(raw: str, queue_len: int) -> tuple[int, int]:
    """Parse an MPD "START:END" range arg (end exclusive) or a bare index."""
    if ":" in raw:
        start_s, end_s = raw.split(":", 1)
        return int(start_s), (int(end_s) if end_s else queue_len)
    start = int(raw)
    return start, start + 1


def advance_track(state: State, direction: int = 1) -> None:
    if not state.queue:
        raise CommandErrorLocal(50, "No such song")
    pos = 0 if state.current_pos is None else state.current_pos + direction
    if pos < 0:
        pos = 0
    if pos >= len(state.queue):
        state.current_pos = None
        state.playback_state = "stop"
        state.elapsed_base = 0.0
        state.play_started_at = None
        state.notify("player")
        return
    state.current_pos = pos
    state.elapsed_base = 0.0
    if state.playback_state == "play":
        state.play_started_at = time.monotonic()
    state.notify("player")


def dispatch(cmd: str, args: list[str], state: State) -> list[str]:
    if cmd == "ping":
        return []

    if cmd == "status":
        return status_lines(state)

    if cmd == "currentsong":
        entry = state.current_entry()
        if entry is None:
            return []
        return track_tags(entry.track, state.current_pos, entry.id)

    if cmd == "playlistinfo":
        lines: list[str] = []
        for pos, entry in enumerate(state.queue):
            lines += track_tags(entry.track, pos, entry.id)
        return lines

    if cmd == "listallinfo":
        lines = []
        for track in library.all_tracks(state.albums):
            lines += track_tags(track)
        return lines

    if cmd == "add":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        track = state.tracks_by_file.get(args[0])
        if track is None:
            raise CommandErrorLocal(50, "No such song")
        state.queue.append(QueueEntry(id=state.next_song_id, track=track))
        state.next_song_id += 1
        state.bump_playlist()
        state.notify("playlist")
        return []

    if cmd == "addid":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        track = state.tracks_by_file.get(args[0])
        if track is None:
            raise CommandErrorLocal(50, "No such song")
        new_id = state.next_song_id
        state.queue.append(QueueEntry(id=new_id, track=track))
        state.next_song_id += 1
        state.bump_playlist()
        state.notify("playlist")
        return [f"Id: {new_id}"]

    if cmd == "delete":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        start, end = _parse_range(args[0], len(state.queue))
        if not (0 <= start < end <= len(state.queue)):
            raise CommandErrorLocal(2, "Bad range")
        contains_current = (
            state.current_pos is not None and start <= state.current_pos < end
        )
        del state.queue[start:end]
        if contains_current:
            state.current_pos = None
            state.playback_state = "stop"
            state.elapsed_base = 0.0
            state.play_started_at = None
        elif state.current_pos is not None and start < state.current_pos:
            state.current_pos -= (end - start)
        state.bump_playlist()
        state.notify("playlist")
        if contains_current:
            state.notify("player")
        return []

    if cmd == "deleteid":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        target = int(args[0])
        pos = next((i for i, e in enumerate(state.queue) if e.id == target), None)
        if pos is None:
            raise CommandErrorLocal(50, "No such song")
        is_current = state.current_pos == pos
        del state.queue[pos]
        if is_current:
            state.current_pos = None
            state.playback_state = "stop"
            state.elapsed_base = 0.0
            state.play_started_at = None
        elif state.current_pos is not None and pos < state.current_pos:
            state.current_pos -= 1
        state.bump_playlist()
        state.notify("playlist")
        if is_current:
            state.notify("player")
        return []

    if cmd == "clear":
        state.queue = []
        state.current_pos = None
        was_active = state.playback_state != "stop"
        state.playback_state = "stop"
        state.elapsed_base = 0.0
        state.play_started_at = None
        state.bump_playlist()
        state.notify("playlist")
        if was_active:
            state.notify("player")
        return []

    if cmd in ("play", "playid"):
        if not state.queue:
            raise CommandErrorLocal(50, "No such song")
        if args:
            target = int(args[0])
            if cmd == "playid":
                match = next((i for i, e in enumerate(state.queue) if e.id == target), None)
                if match is None:
                    raise CommandErrorLocal(50, "No such song")
                state.current_pos = match
            else:
                if not (0 <= target < len(state.queue)):
                    raise CommandErrorLocal(50, "No such song")
                state.current_pos = target
            state.elapsed_base = 0.0
        elif state.current_pos is None:
            state.current_pos = 0
            state.elapsed_base = 0.0
        state.playback_state = "play"
        state.play_started_at = time.monotonic()
        state.notify("player")
        return []

    if cmd == "pause":
        if state.playback_state == "stop":
            return []
        if args:
            want_pause = args[0] == "1"
        else:
            want_pause = state.playback_state == "play"
        if want_pause and state.playback_state == "play":
            state._freeze_elapsed()
            state.playback_state = "pause"
            state.notify("player")
        elif not want_pause and state.playback_state == "pause":
            state.playback_state = "play"
            state.play_started_at = time.monotonic()
            state.notify("player")
        return []

    if cmd == "stop":
        state.playback_state = "stop"
        state.elapsed_base = 0.0
        state.play_started_at = None
        state.notify("player")
        return []

    if cmd == "next":
        advance_track(state, +1)
        return []

    if cmd == "previous":
        advance_track(state, -1)
        return []

    if cmd == "seekcur":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        entry = state.current_entry()
        if entry is None:
            raise CommandErrorLocal(50, "No current song")
        raw = args[0]
        current = state.compute_elapsed()
        if raw.startswith("+") or raw.startswith("-"):
            new_val = current + float(raw)
        else:
            new_val = float(raw)
        new_val = max(0.0, min(new_val, float(entry.track.duration)))
        state.elapsed_base = new_val
        state.play_started_at = time.monotonic() if state.playback_state == "play" else None
        state.notify("player")
        return []

    if cmd == "setvol":
        if not args:
            raise CommandErrorLocal(2, "Not enough arguments")
        state.volume = max(0, min(100, int(args[0])))
        state.notify("mixer")
        return []

    raise CommandErrorLocal(5, f"unknown command {cmd!r}")


async def handle_binary(writer: asyncio.StreamWriter, cmd: str, args: list[str], state: State) -> None:
    if len(args) < 1:
        writer.write(f"ACK [2@0] {{{cmd}}} Not enough arguments\n".encode())
        await writer.drain()
        return
    uri = args[0]
    offset = int(args[1]) if len(args) > 1 else 0

    track = state.tracks_by_file.get(uri)
    if track is None:
        writer.write(f"ACK [50@0] {{{cmd}}} No such song\n".encode())
        await writer.drain()
        return

    data = state.covers.get(track.album)
    if not data:
        writer.write(f"ACK [50@0] {{{cmd}}} No file exists\n".encode())
        await writer.drain()
        return

    chunk_size = 8192
    chunk = data[offset:offset + chunk_size]
    writer.write(f"size: {len(data)}\n".encode())
    writer.write(f"binary: {len(chunk)}\n".encode())
    writer.write(chunk)
    writer.write(b"\n")
    writer.write(b"OK\n")
    await writer.drain()


def _drain(mailbox: "asyncio.Queue[str]") -> set[str]:
    out: set[str] = set()
    while not mailbox.empty():
        out.add(mailbox.get_nowait())
    return out


async def handle_idle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, args: list[str], mailbox: "asyncio.Queue[str]") -> None:
    subsystems = set(args) if args else None

    def split(pending: set[str]) -> tuple[set[str], set[str]]:
        if subsystems is None:
            return pending, set()
        return {s for s in pending if s in subsystems}, {s for s in pending if s not in subsystems}

    matched, unmatched = split(_drain(mailbox))
    for s in unmatched:
        mailbox.put_nowait(s)

    if not matched:
        read_task = asyncio.create_task(reader.readline())
        change_task = asyncio.create_task(mailbox.get())
        done, _pending = await asyncio.wait({read_task, change_task}, return_when=asyncio.FIRST_COMPLETED)

        if change_task in done:
            read_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await read_task
            pending = {change_task.result()} | _drain(mailbox)
            matched, unmatched = split(pending)
            for s in unmatched:
                mailbox.put_nowait(s)
        else:
            change_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await change_task
            # Whatever arrived (expected: "noidle") just ends the idle with no changes.

    for name in matched:
        writer.write(f"changed: {name}\n".encode())
    writer.write(b"OK\n")
    await writer.drain()


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: State) -> None:
    writer.write(b"OK MPD 0.23.5\n")
    await writer.drain()
    mailbox: "asyncio.Queue[str]" = asyncio.Queue()
    state.mailboxes.append(mailbox)
    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            try:
                cmd, args = parse_command(line)
            except ValueError:
                writer.write(b"ACK [2@0] {} Unable to parse command\n")
                await writer.drain()
                continue

            if cmd == "close":
                break
            if cmd == "idle":
                await handle_idle(reader, writer, args, mailbox)
                continue
            if cmd == "noidle":
                # A stray noidle with no outstanding idle to cancel (e.g. the
                # client's last idle already completed naturally via changes,
                # which doesn't clear its "am I idling" flag) gets no response
                # at all -- same as real MPD. The client never tracks noidle
                # as its own request/response pair; it only ever expects
                # noidle to hurry along the still-pending idle response. If
                # we reply here, that reply gets misread as the response to
                # whatever command comes next, permanently shifting every
                # later response on this connection by one.
                continue
            if cmd in ("albumart", "readpicture"):
                await handle_binary(writer, cmd, args, state)
                continue

            try:
                lines = dispatch(cmd, args, state)
            except CommandErrorLocal as exc:
                writer.write(f"ACK [{exc.code}@0] {{{cmd}}} {exc.message}\n".encode())
                await writer.drain()
                continue

            for out_line in lines:
                writer.write((out_line + "\n").encode())
            writer.write(b"OK\n")
            await writer.drain()
    except (ConnectionResetError, asyncio.IncompleteReadError):
        pass
    finally:
        if mailbox in state.mailboxes:
            state.mailboxes.remove(mailbox)
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def ticker(state: State) -> None:
    while True:
        await asyncio.sleep(0.5)
        entry = state.current_entry()
        if state.playback_state == "play" and entry is not None:
            if state.compute_elapsed() >= entry.track.duration:
                advance_track(state, +1)


async def run_server(host: str, port: int, speed: float) -> None:
    state = load_state(speed)
    server = await asyncio.start_server(lambda r, w: handle_client(r, w, state), host, port)
    asyncio.create_task(ticker(state))
    addr = server.sockets[0].getsockname()
    print(f"mock-mpd listening on {addr[0]}:{addr[1]} (speed={speed}x)")
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=6601)
    parser.add_argument("--speed", type=float, default=8.0, help="playback speed multiplier")
    args = parser.parse_args()
    asyncio.run(run_server(args.host, args.port, args.speed))


if __name__ == "__main__":
    main()
