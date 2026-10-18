#!/usr/bin/env python3
# Copyright (C) 2026 Robert Palmqvist
# SPDX-License-Identifier: GPL-3.0-or-later

# Same CLI as `python3 -m http.server` (same flags, same default
# behavior), except every response also gets Cache-Control: no-cache --
# so a browser always revalidates with the server before reusing a
# cached file instead of silently running a stale app.js after Sleeves
# gets redeployed. Stdlib only, no dependencies, consistent with the
# rest of this deployment's "no packages, no venv" approach.
#
# `no-cache` (despite the name) still lets the browser cache locally;
# it just forces a conditional request first, which on a LAN comes back
# as a bodyless "304 Not Modified" when nothing changed -- effectively
# free, and it closes off the stale-cache class of bug entirely.

import functools
from http.server import SimpleHTTPRequestHandler, test


class NoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", "-b", default="0.0.0.0")
    parser.add_argument("--directory", "-d", default=".")
    parser.add_argument("port", default=8000, type=int, nargs="?")
    args = parser.parse_args()
    handler = functools.partial(NoCacheHandler, directory=args.directory)
    test(HandlerClass=handler, port=args.port, bind=args.bind)
