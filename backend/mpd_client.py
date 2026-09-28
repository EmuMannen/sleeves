"""Wraps python-mpd2's asyncio client with a persistent connection, automatic
reconnect, and album-level aggregation on top of MPD's flat track database.

MPD itself only knows about individual files/tags; "albums" are our own
grouping of tracks by (albumartist, album, date) built from `listallinfo`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from dataclasses import dataclass, field

from mpd.asyncio import MPDClient

logger = logging.getLogger("sleeves.mpd")

RECONNECT_DELAY_SECONDS = 2
HEARTBEAT_SECONDS = 5


def _sniff_image_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


@dataclass
class Track:
    file: str
    title: str
    artist: str
    albumartist: str
    album: str
    track: int
    disc: int
    date: str
    genre: str
    duration: float


@dataclass
class Album:
    id: str  # stable synthetic key derived from albumartist/album/date
    albumartist: str
    album: str
    date: str
    genre: str
    tracks: list[Track] = field(default_factory=list)

    @property
    def year(self) -> str:
        return self.date[:4] if self.date else ""


def album_id(albumartist: str, album: str, date: str) -> str:
    """A URL-safe, stable id for an (albumartist, album, date) grouping."""
    raw = f"{albumartist}\x1f{album}\x1f{date}".encode()
    return hashlib.sha1(raw).hexdigest()[:16]


def _to_track(tags: dict) -> Track:
    def first(value):
        return value[0] if isinstance(value, list) else value

    def leading_int(raw, default: int) -> int:
        # MPD reports "track"/"disc" as either "N" or "N/total" (e.g. "3/12").
        try:
            return int(str(first(raw)).split("/")[0] or default)
        except ValueError:
            return default

    track_no = leading_int(tags.get("track", "0"), 0)
    disc_no = leading_int(tags.get("disc", "1"), 1)
    try:
        duration = float(tags.get("duration", tags.get("time", 0)) or 0)
    except ValueError:
        duration = 0.0

    artist = str(first(tags.get("artist", "Unknown Artist")))
    return Track(
        file=tags["file"],
        title=str(first(tags.get("title", tags["file"]))),
        artist=artist,
        albumartist=str(first(tags.get("albumartist", artist))),
        album=str(first(tags.get("album", "Unknown Album"))),
        track=track_no,
        disc=disc_no,
        date=str(first(tags.get("date", ""))),
        genre=str(first(tags.get("genre", ""))),
        duration=duration,
    )


def group_into_albums(all_tags: list[dict]) -> dict[str, Album]:
    albums: dict[str, Album] = {}
    for tags in all_tags:
        if "file" not in tags:
            continue  # directory/playlist entries
        track = _to_track(tags)
        key = album_id(track.albumartist, track.album, track.date)
        album = albums.get(key)
        if album is None:
            album = Album(
                id=key, albumartist=track.albumartist, album=track.album,
                date=track.date, genre=track.genre,
            )
            albums[key] = album
        album.tracks.append(track)
    for album in albums.values():
        album.tracks.sort(key=lambda t: (t.disc, t.track))
    return albums


@dataclass
class QueueBlock:
    """A run of contiguous MPD queue entries that make up one queued album.

    MPD itself has no notion of "album" in its queue -- this is derived by
    grouping consecutive queue rows that share the same album key, which
    holds as long as albums are only ever added as whole, uninterrupted
    blocks (never interleaved with other albums or single tracks).
    """

    id: str  # f"q{first_track_song_id}" -- stable across reorders/deletes elsewhere
    album_id: str
    albumartist: str
    album: str
    year: str
    start: int  # 0-based queue position of the block's first track
    count: int
    track_ids: list[int] = field(default_factory=list)


def derive_blocks(queue_rows: list[dict]) -> list[QueueBlock]:
    """Group `playlistinfo()` rows (each with pos/id/tags) into album blocks."""
    blocks: list[QueueBlock] = []
    current: QueueBlock | None = None
    for row in queue_rows:
        track = _to_track(row)
        key = album_id(track.albumartist, track.album, track.date)
        song_id = int(row["id"])
        if current is not None and current.album_id == key:
            current.count += 1
            current.track_ids.append(song_id)
        else:
            current = QueueBlock(
                id=f"q{song_id}", album_id=key,
                albumartist=track.albumartist, album=track.album,
                year=track.date[:4] if track.date else "",
                start=int(row["pos"]), count=1, track_ids=[song_id],
            )
            blocks.append(current)
    return blocks


class MPDConnection:
    """Owns a single persistent connection to MPD, an in-memory album index
    rebuilt from `listallinfo`, and a background idle loop that keeps a
    live `status`/`currentsong` snapshot plus notifies subscribers on change.
    """

    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._client: MPDClient | None = None
        self._albums: dict[str, Album] = {}
        self._status: dict = {}
        self._currentsong: dict = {}
        self._blocks: list[QueueBlock] = []
        self._lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue] = set()
        self._ready = asyncio.Event()
        self._task: asyncio.Task | None = None

    @property
    def albums(self) -> list[Album]:
        return list(self._albums.values())

    def album(self, album_id: str) -> Album | None:
        return self._albums.get(album_id)

    @property
    def status(self) -> dict:
        return dict(self._status)

    @property
    def currentsong(self) -> dict:
        return dict(self._currentsong)

    @property
    def blocks(self) -> list[QueueBlock]:
        return list(self._blocks)

    @property
    def current_block(self) -> QueueBlock | None:
        songid = self._status.get("songid")
        if songid is None:
            return None
        songid = int(songid)
        return next((b for b in self._blocks if songid in b.track_ids), None)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _publish(self, event: dict) -> None:
        for q in list(self._subscribers):
            q.put_nowait(event)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())
        await self._ready.wait()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self._client is not None:
            self._client.disconnect()

    async def _connect(self) -> MPDClient:
        client = MPDClient()
        await client.connect(self._host, self._port)
        return client

    async def _refresh_library(self, client: MPDClient) -> None:
        all_tags = await client.listallinfo()
        self._albums = group_into_albums(all_tags)

    async def _refresh_status(self, client: MPDClient) -> None:
        self._status = await client.status()
        self._currentsong = await client.currentsong()

    async def _refresh_queue(self, client: MPDClient) -> None:
        rows = await client.playlistinfo()
        self._blocks = derive_blocks(rows)

    async def _reap_finished_queue(self, client: MPDClient) -> None:
        """MPD leaves a finished album's tracks sitting in the queue when
        there's nothing after them to auto-advance to -- without this, the
        last-played album would never be filtered out of
        `_visible_queue_blocks` and would linger as a queue pill forever.
        The only ways MPD's state can be "stop" while tracked blocks remain
        are (a) that natural end-of-queue, or (b) `remove_block` explicitly
        stopping after deleting the current block itself -- which already
        leaves nothing to reap. So "stop" alone (regardless of whether MPD
        still reports a stale "song" pointer -- this varies by version) is
        a reliable enough signal, and deleting by song id (not position)
        means a concurrent add can't lose tracks to this."""
        if self._status.get("state") != "stop":
            return
        stale_ids = [song_id for block in self._blocks for song_id in block.track_ids]
        if not stale_ids:
            return
        async with self._lock:
            status = await client.status()
            if status.get("state") != "stop":
                return  # playback resumed/changed since the check above
            for song_id in stale_ids:
                try:
                    await client.deleteid(song_id)
                except Exception:
                    logger.exception("failed to reap finished queue track id %s", song_id)
            await self._refresh_queue(client)

    async def _heartbeat(self, client: MPDClient) -> None:
        """Belt-and-suspenders resync: even if an idle notification is ever
        missed or the idle loop stalls, the UI won't stay stale for more
        than a few seconds."""
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self._refresh_status(client)
            await self._refresh_queue(client)
            await self._reap_finished_queue(client)
            self._publish({"type": "heartbeat"})

    async def _run(self) -> None:
        while True:
            heartbeat_task: asyncio.Task | None = None
            try:
                client = await self._connect()
                self._client = client
                await self._refresh_library(client)
                await self._refresh_status(client)
                await self._refresh_queue(client)
                await self._reap_finished_queue(client)
                self._ready.set()
                self._publish({"type": "connected"})
                logger.info("connected to MPD at %s:%s", self._host, self._port)

                heartbeat_task = asyncio.create_task(self._heartbeat(client))

                async for changed in client.idle():
                    if "database" in changed:
                        await self._refresh_library(client)
                    if "playlist" in changed:
                        await self._refresh_queue(client)
                    await self._refresh_status(client)
                    await self._reap_finished_queue(client)
                    self._publish({"type": "changed", "subsystems": changed})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("MPD connection lost (%s); retrying in %ss", exc, RECONNECT_DELAY_SECONDS)
                self._client = None
                self._publish({"type": "disconnected"})
                await asyncio.sleep(RECONNECT_DELAY_SECONDS)
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await heartbeat_task

    async def _with_client(self):
        if self._client is None:
            raise RuntimeError("Not connected to MPD")
        return self._client

    async def add_album_to_queue(self, album_id: str) -> str:
        album = self._albums.get(album_id)
        if album is None:
            raise KeyError(album_id)
        client = await self._with_client()
        async with self._lock:
            pre_status = await client.status()
            should_autoplay = (
                pre_status.get("state") == "stop"
                and int(pre_status.get("playlistlength", 0)) == 0
            )
            first_id: int | None = None
            for track in album.tracks:
                new_id = int(await client.addid(track.file))
                if first_id is None:
                    first_id = new_id
            if should_autoplay and first_id is not None:
                await client.playid(first_id)
        return f"q{first_id}"

    async def remove_block(self, block_id: str) -> None:
        client = await self._with_client()
        async with self._lock:
            rows = await client.playlistinfo()
            blocks = derive_blocks(rows)
            block = next((b for b in blocks if b.id == block_id), None)
            if block is None:
                raise KeyError(block_id)

            status = await client.status()
            current_songid = int(status["songid"]) if "songid" in status else None
            is_current = current_songid is not None and current_songid in block.track_ids
            was_paused = status.get("state") == "pause"

            await client.delete((block.start, block.start + block.count))

            if is_current:
                new_rows = await client.playlistinfo()
                if block.start < len(new_rows):
                    next_id = int(new_rows[block.start]["id"])
                    await client.playid(next_id)
                    if was_paused:
                        await client.pause(1)
                else:
                    await client.stop()

    async def toggle_play_pause(self) -> None:
        client = await self._with_client()
        state = self._status.get("state")
        async with self._lock:
            if state == "play":
                await client.pause(1)
            elif state == "pause":
                await client.pause(0)
            else:
                await client.play()

    async def next(self) -> None:
        client = await self._with_client()
        async with self._lock:
            await client.next()

    async def previous(self) -> None:
        client = await self._with_client()
        async with self._lock:
            await client.previous()

    async def seek(self, seconds: float) -> None:
        client = await self._with_client()
        async with self._lock:
            await client.seekcur(str(seconds))

    async def set_volume(self, volume: int) -> None:
        client = await self._with_client()
        async with self._lock:
            await client.setvol(max(0, min(100, volume)))

    async def album_art(self, file: str) -> tuple[bytes, str] | None:
        """Try a folder-level cover file first (`albumart`), then fall back
        to art embedded in the track's own tags (`readpicture`) -- real
        libraries commonly use only one or the other. Returns (data,
        mime_type); `albumart` doesn't report a type, so that case is
        sniffed from the bytes' own magic number."""
        client = await self._with_client()
        try:
            result = await client.albumart(file)
            if result.get("binary"):
                return result["binary"], _sniff_image_type(result["binary"])
        except Exception:
            pass
        try:
            result = await client.readpicture(file)
        except Exception:
            return None
        if not result.get("binary"):
            return None
        return result["binary"], result.get("type") or _sniff_image_type(result["binary"])
