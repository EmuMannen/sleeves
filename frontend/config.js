// The one file to edit when pointing Sleeves at a spindle instance.
//
// "" (same-origin) is correct if Sleeves is served from spindle itself,
// or reverse-proxied alongside it under one hostname. If spindle runs
// on a different host/port, set its full origin instead -- spindle's
// API allows cross-origin requests from anywhere (see spindle-api's
// CorsLayer), so this is the only change needed:
//
//   window.SPINDLE_API_BASE = "http://spindle.local:7878";
window.SPINDLE_API_BASE = "";
