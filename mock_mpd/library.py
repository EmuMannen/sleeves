"""Seed data for the mock MPD server: a small fake record collection."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Track:
    file: str
    title: str
    track: int
    duration: int  # seconds
    artist: str
    albumartist: str
    album: str
    date: str
    genre: str


@dataclass
class Album:
    albumartist: str
    album: str
    date: str
    genre: str
    tracks: list[Track] = field(default_factory=list)


_RAW = [
    ("Nova Tide", "Fathom Lines", "2019", "Electronic", [
        (1, "Undertow", 214), (2, "Fathom Lines", 261), (3, "Static Coast", 198),
        (4, "Glass Pier", 233), (5, "Afterglow", 305),
    ]),
    ("Nova Tide", "Low Orbit", "2022", "Electronic", [
        (1, "Low Orbit", 240), (2, "Drift", 187), (3, "Signal Loss", 276),
        (4, "Perigee", 221),
    ]),
    ("Marguerite Holt", "Six Rooms", "2016", "Folk", [
        (1, "The Kitchen", 176), (2, "Hallway Light", 203), (3, "Attic", 289),
        (4, "Six Rooms", 244), (5, "Cellar Door", 198), (6, "Porch", 165),
    ]),
    ("The Quiet Machines", "Ferrous", "2021", "Post-Rock", [
        (1, "Rust Belt", 312), (2, "Ferrous", 402), (3, "Turnstile", 267),
    ]),
    ("The Quiet Machines", "Ferrous", "2021", "Post-Rock", []),  # placeholder unused
    ("Odalys Reyes", "Cielo Roto", "2018", "Latin Jazz", [
        (1, "Cielo Roto", 231), (2, "Malecón", 254), (3, "Sombra Azul", 219),
        (4, "Ultimo Tren", 288),
    ]),
    ("Bramwell", "Salt & Iron", "2013", "Rock", [
        (1, "Salt & Iron", 198), (2, "Copperhead", 224), (3, "Ledger", 251),
        (4, "Wildfire Season", 276), (5, "Salt & Iron (Reprise)", 112),
    ]),
    ("Bramwell", "Wildfire Season", "2015", "Rock", [
        (1, "Kindling", 205), (2, "Wildfire Season", 259), (3, "Ash", 190),
    ]),
    ("Kestrel Ensemble", "Migratory Patterns", "2020", "Classical", [
        (1, "I. Departure", 342), (2, "II. Wind Shear", 298),
        (3, "III. Roost", 411), (4, "IV. Return", 356),
    ]),
    ("DJ Halcyon", "Afterhours Vol. 3", "2023", "House", [
        (1, "Warmup", 301), (2, "Afterhours", 356), (3, "3AM", 289),
        (4, "Comedown", 244), (5, "Sunrise Set", 398),
    ]),
    ("Marguerite Holt", "Paper Weather", "2020", "Folk", [
        (1, "Paper Weather", 187), (2, "Barometer", 213), (3, "Static", 176),
    ]),
    ("Unknown Artist", "Found Tapes", "", "", [
        (1, "Untitled 1", 143), (2, "Untitled 2", 98), (3, "Untitled 3", 211),
    ]),
]


def build_albums() -> list[Album]:
    albums: list[Album] = []
    for albumartist, album, date, genre, tracks in _RAW:
        if not tracks:
            continue
        alb = Album(albumartist=albumartist, album=album, date=date, genre=genre)
        for track_no, title, duration in tracks:
            path = f"{albumartist}/{album}/{track_no:02d} - {title}.flac"
            alb.tracks.append(Track(
                file=path, title=title, track=track_no, duration=duration,
                artist=albumartist, albumartist=albumartist, album=album,
                date=date, genre=genre,
            ))
        albums.append(alb)
    return albums


def all_tracks(albums: list[Album]) -> list[Track]:
    return [t for a in albums for t in a.tracks]
