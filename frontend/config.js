// Copyright (C) 2026 Robert Palmqvist
// SPDX-License-Identifier: GPL-3.0-or-later

// The one file to edit when pointing Sleeves at a spindle instance.
//
// "" (same-origin) is correct only if Sleeves is served from spindle
// itself, or reverse-proxied alongside it under one hostname. That's
// NOT the common case -- Sleeves has no backend of its own, so every
// request below is made directly by whatever browser has this page
// open, wherever that device actually is. If you're opening Sleeves
// from a phone, laptop, etc. on the LAN (not literally the same
// machine spindle runs on), set spindle's full address instead:
//
//   window.SPINDLE_API_BASE = "http://192.168.1.50:7878";
//
// Two mistakes that look like "it's broken" but are really this value:
//   - Using "http://127.0.0.1:7878" (or "localhost") here resolves to
//     the BROWSER's own machine, not spindle's -- it only works if
//     you're opening Sleeves on the exact same machine spindle runs on.
//     Use spindle's actual LAN IP or hostname instead.
//   - spindle's own config.toml defaults [api] bind to 127.0.0.1 too
//     (loopback-only, since it has no auth yet) -- it needs
//     bind = "0.0.0.0:7878" (or spindle's specific LAN IP) for this to
//     be reachable from anywhere but spindle's own machine. See
//     spindle's packaging/config.example.toml.
//
// Quick way to check which half is wrong: curl the URL you're about to
// put below, from the device Sleeves will be opened on. If that fails,
// it's spindle/network-side, not this file.
window.SPINDLE_API_BASE = "";
