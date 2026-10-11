// Copyright (C) 2026 Robert Palmqvist
// SPDX-License-Identifier: GPL-3.0-or-later

// Sleeves frontend, talking to a spindle instance's REST + WebSocket API
// (see spindle/DESIGN.md's "Remote control API"). Sleeves itself has no
// backend anymore -- this is a static file, and SPINDLE_API_BASE (set in
// config.js) is the only thing that needs editing to point it at a
// different spindle instance.

const API = window.SPINDLE_API_BASE ?? "";

function formatTime(seconds) {
  seconds = Math.max(0, Math.floor(seconds || 0));
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function artUrl(albumId) {
  return albumId != null ? `${API}/albums/${albumId}/art` : "";
}

async function getJson(path) {
  const res = await fetch(`${API}${path}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function sendCommand(path, method, body) {
  await fetch(`${API}${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
}

// -- spindle wire shapes -> Sleeves' existing internal shapes --------
//
// Sleeves' HTML/CSS were designed around MPD tag names (album/
// albumartist) and a 0-based track index; spindle uses its own schema
// (title/album_artist, 1-based track_no, disc_no for multi-disc). These
// adapters are the one place that translation happens, so the rest of
// the app -- and the whole DOM -- didn't need to change.

function normalizeAlbum(a) {
  return { id: a.id, album: a.title, albumartist: a.album_artist, year: a.year, genre: a.genre };
}

function normalizeTrack(t) {
  return { id: t.id, file: t.id, title: t.title, artist: t.artist, track: t.track_no, duration: t.duration_ms / 1000 };
}

const TRANSPORT_STATE_TO_SLEEVES = { stopped: "stop", playing: "play", paused: "pause" };

document.addEventListener("alpine:init", () => {
  Alpine.store("ui", {
    tab: "library",
    modalAlbumId: null,
    openModal(albumId) { this.modalAlbumId = albumId; },
    closeModal() { this.modalAlbumId = null; },
    showNowPlaying() { this.tab = "nowplaying"; },
  });

  Alpine.store("player", {
    state: "stop",
    volume: 0,
    volumeEnabled: true,
    elapsed: 0,
    duration: 0,
    currentBlockId: null,
    currentAlbumId: null,
    trackIndex: null,
    currentAlbumTracks: [],
    now: performance.now(),
    _statusAt: performance.now(),
    _ws: null,
    _wsRetryMs: 1000,

    async init() {
      try {
        this.apply(await getJson("/status"));
      } catch (err) { /* WebSocket will retry the connection regardless */ }
      this._connectWebSocket();
      setInterval(() => { this.now = performance.now(); }, 250);
    },

    apply(data) {
      const albumChanged = data.current_album !== this.currentAlbumId;
      this.state = TRANSPORT_STATE_TO_SLEEVES[data.transport_state] || "stop";
      // When volume_enabled is false, spindle's stored volume_percent
      // is irrelevant -- passthrough means the signal isn't attenuated
      // at all, i.e. unity gain, which the slider should show as full
      // (100%) rather than whatever stale percent happens to be
      // stored, or 0% (which would wrongly read as silence).
      this.volume = data.volume_enabled ? data.volume_percent : 100;
      this.volumeEnabled = data.volume_enabled;
      this.elapsed = (data.position_ms ?? 0) / 1000;
      this.duration = (data.duration_ms ?? 0) / 1000;
      this.currentBlockId = data.current_album != null ? "current" : null;
      this.currentAlbumId = data.current_album;
      this.trackIndex = null; // resolved below, once currentAlbumTracks matches this album
      this._statusAt = performance.now();
      Alpine.store("queue").apply(data);
      if (albumChanged) this._loadCurrentAlbumTracks();
      else this._resolveTrackIndex(data.current_track);
    },

    async _loadCurrentAlbumTracks() {
      if (!this.currentAlbumId) { this.currentAlbumTracks = []; return; }
      try {
        const detail = await getJson(`/albums/${this.currentAlbumId}`);
        this.currentAlbumTracks = detail.tracks.map(normalizeTrack);
      } catch (err) {
        this.currentAlbumTracks = [];
      }
      this._resolveTrackIndex(this._lastTrackId);
    },

    _resolveTrackIndex(trackId) {
      this._lastTrackId = trackId;
      this.trackIndex = trackId == null ? null : this.currentAlbumTracks.findIndex((t) => t.id === trackId);
      if (this.trackIndex === -1) this.trackIndex = null;
    },

    get song() {
      if (!this.currentAlbumId || this.trackIndex == null) return null;
      const track = this.currentAlbumTracks[this.trackIndex];
      if (!track) return null;
      const album = Alpine.store("library").byId[this.currentAlbumId];
      return { title: track.title, artist: track.artist, album: album ? album.album : "" };
    },

    get elapsedNow() {
      if (this.state !== "play") return this.elapsed;
      return Math.min(this.elapsed + (this.now - this._statusAt) / 1000, this.duration || Infinity);
    },

    get seekPct() {
      return this.duration > 0 ? (this.elapsedNow / this.duration) * 100 : 0;
    },

    _connectWebSocket() {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      const base = API ? new URL(API) : location;
      const ws = new WebSocket(`${proto}//${base.host}/ws`);
      ws.onopen = () => { this._wsRetryMs = 1000; };
      ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === "status") this.apply(msg);
      };
      ws.onclose = () => {
        setTimeout(() => this._connectWebSocket(), this._wsRetryMs);
        this._wsRetryMs = Math.min(this._wsRetryMs * 2, 15000);
      };
      ws.onerror = () => ws.close();
      this._ws = ws;
    },

    toggle() { sendCommand(this.state === "play" ? "/transport/pause" : "/transport/play", "POST"); },
    next() { sendCommand("/transport/skip-forward", "POST"); },
    previous() { sendCommand("/transport/skip-backward", "POST"); },
    // No seek() -- spindle's transport model (DESIGN.md's CD-transport
    // rules) has no arbitrary-position seek, only whole-track skip, same
    // as a real CD player. The seek bar is click-inert; see index.html.
    setVolume(volume) {
      // The slider is disabled in the UI when volumeEnabled is false
      // (see index.html), but guard here too: spindle would accept and
      // store this percent regardless, it just wouldn't audibly do
      // anything -- better to not even send a request that can't have
      // an effect than to silently rely on the UI-disabled state alone.
      if (!this.volumeEnabled) return;
      sendCommand("/volume", "PUT", { percent: Number(volume) });
    },
  });

  Alpine.store("queue", {
    // Raw {position, album_id} entries from spindle -- upcoming only,
    // per DESIGN.md's queue model. `blocks` below is what the template
    // actually renders: the currently-playing album (if any) prepended,
    // matching Sleeves' original "current + upcoming in one strip" UX.
    entries: [],
    currentAlbumId: null,

    apply(data) {
      this.entries = data.queue;
      this.currentAlbumId = data.current_album;
      for (const id of [data.current_album, ...data.queue.map((e) => e.album_id)]) {
        if (id != null) Alpine.store("library").ensure(id);
      }
    },

    get blocks() {
      const library = Alpine.store("library");
      const toBlock = (id, isCurrent, chipId) => {
        const album = library.byId[id];
        return {
          id: chipId,
          album_id: id,
          album: album ? album.album : "",
          albumartist: album ? album.albumartist : "",
          is_current: isCurrent,
        };
      };
      const list = [];
      if (this.currentAlbumId != null) list.push(toBlock(this.currentAlbumId, true, "current"));
      for (const e of this.entries) list.push(toBlock(e.album_id, false, `q${e.position}`));
      return list;
    },

    // spindle deliberately never autostarts on its own -- DESIGN.md's
    // queue model puts that decision on whatever's controlling it, since
    // spindle expects to be driven by other applications. The original
    // MPD-backed Sleeves autoplayed when adding to an empty, stopped
    // queue; replicating that here (as an explicit choice Sleeves makes,
    // not spindle) keeps that "add an album and it just plays" feel.
    // Safe because Sleeves never exposes a bare Stop -- the only way
    // playback is "stop" here is an empty player (see player.state),
    // never a stopped-but-cued album that this would wrongly resume.
    async addAlbum(albumId) {
      const wasStopped = Alpine.store("player").state === "stop";
      await sendCommand("/queue", "POST", { album_id: albumId });
      if (wasStopped) sendCommand("/transport/play", "POST");
    },

    async removeBlock(blockId) {
      if (!blockId) return;
      if (blockId === "current") {
        await sendCommand("/transport/reject", "POST");
        return;
      }
      const position = this.entries.find((e) => `q${e.position}` === blockId)?.position;
      if (position != null) await sendCommand(`/queue/${position}`, "DELETE");
    },
  });

  Alpine.store("library", {
    albums: [],
    byId: {},
    filterText: "",
    filterGenre: "",

    async load() {
      try {
        const raw = await getJson("/albums");
        this.albums = raw.map(normalizeAlbum);
        this.byId = Object.fromEntries(this.albums.map((a) => [a.id, a]));
      } catch (err) {
        this.albums = [];
      }
    },

    // Fills in an album the initial /albums load hasn't produced yet
    // (e.g. added to the library after Sleeves loaded) so queue chips
    // and now-playing don't stay permanently blank for it.
    async ensure(id) {
      if (this.byId[id]) return;
      try {
        const detail = await getJson(`/albums/${id}`);
        this.byId = { ...this.byId, [id]: normalizeAlbum(detail) };
      } catch (err) { /* stays blank; a later status push will retry via apply() */ }
    },

    get genres() {
      return Array.from(new Set(this.albums.map((a) => a.genre).filter(Boolean))).sort();
    },

    get filtered() {
      const text = this.filterText.trim().toLowerCase();
      const list = this.albums.filter((a) => {
        if (this.filterGenre && a.genre !== this.filterGenre) return false;
        if (!text) return true;
        return a.album.toLowerCase().includes(text) || a.albumartist.toLowerCase().includes(text);
      });
      return [...list].sort(
        (a, b) =>
          a.albumartist.localeCompare(b.albumartist) ||
          (a.year ?? 0) - (b.year ?? 0) ||
          a.album.localeCompare(b.album)
      );
    },
  });

  Alpine.store("albumModal", {
    detail: null,
    loading: false,

    async load(albumId) {
      this.detail = null;
      if (!albumId) return;
      this.loading = true;
      try {
        const raw = await getJson(`/albums/${albumId}`);
        this.detail = { ...normalizeAlbum(raw), tracks: raw.tracks.map(normalizeTrack) };
      } catch (err) {
        this.detail = null;
      } finally {
        this.loading = false;
      }
    },

    async addToQueue() {
      const id = Alpine.store("ui").modalAlbumId;
      if (!id) return;
      await Alpine.store("queue").addAlbum(id);
      Alpine.store("ui").closeModal();
    },
  });

  // Kick off initial loads from inside alpine:init itself, not a separate
  // DOMContentLoaded listener -- Alpine's own "start walking the DOM" step
  // is triggered by its internal DOMContentLoaded listener, and listeners
  // for the same event fire in registration order. A sibling listener here
  // could run before or after that depending on script load timing, racing
  // whether the stores exist yet when the DOM is first bound. Doing it here
  // guarantees the stores already exist (we just defined them above) and
  // that Alpine's directive walk (which happens right after alpine:init
  // finishes) binds to them before the async fetches resolve.
  Alpine.store("library").load();
  Alpine.store("player").init();
});
