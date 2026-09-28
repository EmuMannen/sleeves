"""Sleeves: an album-cover-first web frontend for MPD.

FastAPI app exposing a small REST API over the MPD connection plus a
WebSocket that pushes live player-state updates, and serving the static
frontend.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .mpd_client import Album, MPDConnection, QueueBlock

MPD_HOST = os.environ.get("SLEEVES_MPD_HOST", "127.0.0.1")
MPD_PORT = int(os.environ.get("SLEEVES_MPD_PORT", "6600"))

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="Sleeves")
mpd = MPDConnection(MPD_HOST, MPD_PORT)
_art_cache: dict[str, tuple[bytes, str] | None] = {}


@app.middleware("http")
async def no_cache_frontend(request, call_next):
    """The frontend (HTML/CSS/JS) is small and served locally -- always
    revalidate rather than risk a browser silently running a stale copy
    after an update."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and request.url.path != "/ws":
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.on_event("startup")
async def startup() -> None:
    await mpd.start()


@app.on_event("shutdown")
async def shutdown() -> None:
    await mpd.stop()


def _album_summary(album: Album) -> dict:
    return {
        "id": album.id,
        "album": album.album,
        "albumartist": album.albumartist,
        "year": album.year,
        "genre": album.genre,
        "track_count": len(album.tracks),
        "duration": sum(t.duration for t in album.tracks),
    }


def _track_detail(track) -> dict:
    return {
        "file": track.file,
        "title": track.title,
        "artist": track.artist,
        "track": track.track,
        "duration": track.duration,
    }


def _block_summary(block: QueueBlock, is_current: bool) -> dict:
    return {
        "id": block.id,
        "album_id": block.album_id,
        "albumartist": block.albumartist,
        "album": block.album,
        "year": block.year,
        "count": block.count,
        "is_current": is_current,
    }


def _visible_queue_blocks() -> list[dict]:
    """Blocks at or after the current position -- current + upcoming only.
    Already-played blocks are left in MPD's own queue (see plan) but are
    never surfaced here."""
    current = mpd.current_block
    blocks = mpd.blocks
    if current is not None:
        blocks = [b for b in blocks if b.start >= current.start]
    return [_block_summary(b, current is not None and b.id == current.id) for b in blocks]


def _snapshot() -> dict:
    status = mpd.status
    song = mpd.currentsong
    block = mpd.current_block
    return {
        "state": status.get("state", "stop"),
        "volume": int(status.get("volume", 0)),
        "elapsed": float(status.get("elapsed", 0.0)),
        "duration": float(status.get("duration", 0.0)),
        "song": {
            "file": song.get("file"),
            "title": song.get("title"),
            "artist": song.get("artist"),
            "album": song.get("album"),
            "albumartist": song.get("albumartist"),
        } if song else None,
        "current_block_id": block.id if block else None,
        "current_album_id": block.album_id if block else None,
        "track_index": (int(status["song"]) - block.start) if block and "song" in status else None,
        "queue": {"blocks": _visible_queue_blocks()},
    }


@app.get("/api/albums")
async def list_albums():
    albums = sorted(mpd.albums, key=lambda a: (a.albumartist.lower(), a.year, a.album.lower()))
    return [_album_summary(a) for a in albums]


@app.get("/api/albums/{album_id}")
async def get_album(album_id: str):
    album = mpd.album(album_id)
    if album is None:
        raise HTTPException(404, "Album not found")
    return {**_album_summary(album), "tracks": [_track_detail(t) for t in album.tracks]}


@app.get("/api/albums/{album_id}/art")
async def get_album_art(album_id: str):
    album = mpd.album(album_id)
    if album is None:
        raise HTTPException(404, "Album not found")
    if album_id not in _art_cache:
        first_track = album.tracks[0] if album.tracks else None
        _art_cache[album_id] = await mpd.album_art(first_track.file) if first_track else None
    cached = _art_cache[album_id]
    if cached is None:
        raise HTTPException(404, "No artwork")
    data, mime_type = cached
    return Response(content=data, media_type=mime_type)


@app.get("/api/queue")
async def get_queue():
    return {"blocks": _visible_queue_blocks()}


@app.post("/api/queue/albums/{album_id}")
async def add_album_to_queue(album_id: str):
    try:
        block_id = await mpd.add_album_to_queue(album_id)
    except KeyError:
        raise HTTPException(404, "Album not found")
    return {"ok": True, "block_id": block_id}


@app.delete("/api/queue/blocks/{block_id}")
async def remove_queue_block(block_id: str):
    try:
        await mpd.remove_block(block_id)
    except KeyError:
        raise HTTPException(404, "Queue block not found")
    return {"ok": True}


@app.get("/api/status")
async def get_status():
    return _snapshot()


@app.post("/api/player/toggle")
async def toggle():
    await mpd.toggle_play_pause()
    return {"ok": True}


@app.post("/api/player/next")
async def next_track():
    await mpd.next()
    return {"ok": True}


@app.post("/api/player/previous")
async def previous_track():
    await mpd.previous()
    return {"ok": True}


class SeekRequest(BaseModel):
    seconds: float


@app.post("/api/player/seek")
async def seek(body: SeekRequest):
    await mpd.seek(body.seconds)
    return {"ok": True}


class VolumeRequest(BaseModel):
    volume: int


@app.post("/api/player/volume")
async def set_volume(body: VolumeRequest):
    await mpd.set_volume(body.volume)
    return {"ok": True}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    queue = mpd.subscribe()
    try:
        await ws.send_json({"type": "status", "data": _snapshot()})
        while True:
            event = await queue.get()
            if event["type"] in ("changed", "connected", "heartbeat"):
                await ws.send_json({"type": "status", "data": _snapshot()})
    except WebSocketDisconnect:
        pass
    finally:
        mpd.unsubscribe(queue)


app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
