#!/usr/bin/env python3
"""
netzcheck.py - einfacher Netzwerk-Test fuer das lokale Netz.

Startet einen kleinen Webserver (nur Python-Standardbibliothek).
Testgeraete oeffnen die angezeigte Adresse im Browser, die Uebersicht
liegt unter http://localhost:8080/regie

Start:    python netzcheck.py          (Port 8080)
          python netzcheck.py 8081     (anderer Port)
Beenden:  Ctrl + C
"""

import json
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
OFFLINE_NACH = 6.0      # Sekunden ohne Ping -> Geraet gilt als offline
LIVE_MAX_ALTER = 6.0    # Sekunden ohne Live-Nachricht -> Live-Kanal gilt als gestoert
LIVE_INTERVALL = 2.0    # Sekunden zwischen Live-Nachrichten

geraete = {}            # id -> Daten
lock = threading.Lock()
START = time.time()


# ---------------------------------------------------------------- HTML

CLIENT_HTML = """<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Netzwerk-Test</title>
<style>
 body{font-family:system-ui,sans-serif;max-width:520px;margin:40px auto;padding:0 16px;color:#222}
 h1{font-size:1.4em} input,button{font-size:1.1em;padding:10px;width:100%;box-sizing:border-box;margin:6px 0}
 button{background:#1a5fb4;color:#fff;border:0;border-radius:6px;cursor:pointer}
 .box{border:1px solid #ccc;border-radius:8px;padding:14px;margin-top:16px}
 .ok{color:#1a7f37;font-weight:bold} .bad{color:#c01c28;font-weight:bold} .muted{color:#777}
 td{padding:4px 8px 4px 0}
</style></head><body>
<h1>Netzwerk-Test</h1>
<div id="start">
 <p>Gib diesem Ger&auml;t einen Namen (z.&nbsp;B. &laquo;Laptop Anna&raquo;):</p>
 <input id="name" placeholder="Ger&auml;tename" maxlength="40">
 <button onclick="los()">Verbinden</button>
</div>
<div id="lauf" class="box" style="display:none">
 <table>
  <tr><td>Ger&auml;t</td><td id="g"></td></tr>
  <tr><td>Verbindung</td><td id="v" class="muted">...</td></tr>
  <tr><td>Antwortzeit</td><td id="rtt" class="muted">...</td></tr>
  <tr><td>Live-Kanal</td><td id="live" class="muted">...</td></tr>
 </table>
 <p class="muted">Seite einfach offen lassen.</p>
</div>
<script>
let id = localStorage.getItem("nc_id") || (Math.random().toString(36).slice(2,10));
localStorage.setItem("nc_id", id);
let name = "", letzteRtt = null, liveZaehler = 0, letzteLive = 0, fehler = 0;
const $ = x => document.getElementById(x);
$("name").value = localStorage.getItem("nc_name") || "";

function los(){
  name = $("name").value.trim() || ("Geraet-" + id.slice(0,4));
  localStorage.setItem("nc_name", name);
  $("start").style.display = "none"; $("lauf").style.display = "block";
  $("g").textContent = name;
  live(); ping(); setInterval(ping, 2000); setInterval(anzeigen, 1000);
}
function live(){
  const es = new EventSource("/events?id=" + encodeURIComponent(id));
  es.onmessage = () => { liveZaehler++; letzteLive = Date.now(); };
}
async function ping(){
  const t0 = performance.now();
  try {
    const r = await fetch("/ping", {method:"POST", cache:"no-store",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({id, name, rtt: letzteRtt, live_anzahl: liveZaehler,
        live_alter: letzteLive ? (Date.now()-letzteLive)/1000 : null})});
    if (!r.ok) throw new Error(r.status);
    letzteRtt = Math.round(performance.now() - t0); fehler = 0;
  } catch(e) { fehler++; }
}
function anzeigen(){
  $("v").textContent = fehler ? "unterbrochen (" + fehler + ")" : "verbunden";
  $("v").className = fehler ? "bad" : "ok";
  $("rtt").textContent = letzteRtt === null ? "..." : letzteRtt + " ms";
  $("rtt").className = letzteRtt === null ? "muted" : (letzteRtt < 200 ? "ok" : "bad");
  const ok = letzteLive && (Date.now()-letzteLive) < %LIVE_MS%;
  $("live").textContent = ok ? "\\u2713 empfangen (" + liveZaehler + ")" : "\\u2717 keine Live-Daten";
  $("live").className = ok ? "ok" : "bad";
}
</script></body></html>
"""

REGIE_HTML = """<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Netzwerk-Test &ndash; &Uuml;bersicht</title>
<style>
 body{font-family:system-ui,sans-serif;margin:30px;color:#222}
 table{border-collapse:collapse;width:100%;max-width:1100px}
 th,td{border-bottom:1px solid #ddd;padding:8px;text-align:left}
 th{background:#f3f3f3} .ok{color:#1a7f37;font-weight:bold} .bad{color:#c01c28;font-weight:bold}
 .warn{color:#b35c00;font-weight:bold} .muted{color:#888}
 #fazit{font-size:1.2em;margin:16px 0;padding:12px;border-radius:8px;background:#f3f3f3;max-width:1076px}
</style></head><body>
<h1>Netzwerk-Test &ndash; &Uuml;bersicht</h1>
<p>Adresse f&uuml;r Testger&auml;te: <b id="adr"></b></p>
<div id="fazit">Warte auf Ger&auml;te ...</div>
<table><thead><tr>
 <th>Ger&auml;t</th><th>IP-Adresse</th><th>Status</th><th>Antwortzeit (letzte / &Oslash; / max)</th>
 <th>Live-Kanal</th><th>Pings</th><th>Zuletzt gesehen</th><th>Browser</th>
</tr></thead><tbody id="t"></tbody></table>
<script>
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function laden(){
  try {
    const d = await (await fetch("/status", {cache:"no-store"})).json();
    document.getElementById("adr").textContent = d.adressen.join("  |  ");
    const rows = d.geraete.map(g => {
      const st = g.online ? '<span class="ok">online</span>' : '<span class="bad">offline</span>';
      const rtt = g.rtt_letzte === null ? '<span class="muted">-</span>' :
        '<span class="' + (g.rtt_letzte < 200 ? "ok" : "warn") + '">' + g.rtt_letzte + " ms</span> / " +
        g.rtt_schnitt + " / " + g.rtt_max + " ms";
      const lv = g.live_ok ? '<span class="ok">\\u2713</span> (' + g.live_anzahl + ")" : '<span class="bad">\\u2717</span>';
      return "<tr><td>" + esc(g.name) + "</td><td>" + esc(g.ip) + "</td><td>" + st + "</td><td>" + rtt +
        "</td><td>" + lv + "</td><td>" + g.pings + "</td><td>vor " + g.zuletzt + " s</td><td class='muted'>" +
        esc(g.browser) + "</td></tr>";
    });
    document.getElementById("t").innerHTML = rows.join("") ||
      '<tr><td colspan="8" class="muted">Noch keine Ger&auml;te verbunden.</td></tr>';
    const on = d.geraete.filter(g => g.online), f = document.getElementById("fazit");
    if (!on.length) { f.innerHTML = "Warte auf Ger&auml;te ..."; }
    else if (on.every(g => g.live_ok && g.rtt_letzte !== null && g.rtt_letzte < 200)) {
      f.innerHTML = '<span class="ok">Alles gr&uuml;n</span> &ndash; ' + on.length + " Ger&auml;t(e) online, Live-Kanal ok.";
    } else if (on.some(g => !g.live_ok)) {
      f.innerHTML = '<span class="bad">Live-Kanal \\u2717</span> bei mindestens einem Ger&auml;t &ndash; Proxy oder VPN pr&uuml;fen.';
    } else {
      f.innerHTML = '<span class="warn">Verbunden, aber langsame Antwortzeiten</span> (&gt; 200 ms).';
    }
  } catch(e) {
    document.getElementById("fazit").innerHTML = '<span class="bad">Server nicht erreichbar.</span>';
  }
}
laden(); setInterval(laden, 1000);
</script></body></html>
"""


# ---------------------------------------------------------------- Hilfsfunktionen

def lokale_adressen():
    ips = []
    try:  # sendet keine Daten, ermittelt nur das bevorzugte Netzwerk-Interface
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    ips = [ip for ip in ips if not ip.startswith("127.")]
    return ips or ["127.0.0.1"]


def kurz_browser(ua):
    for key in ("Edg/", "OPR/", "Firefox/", "Chrome/", "Safari/"):
        if key in ua:
            name = {"Edg/": "Edge", "OPR/": "Opera"}.get(key, key.rstrip("/"))
            break
    else:
        name = "unbekannt"
    for os_key, os_name in (("Windows", "Windows"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                            ("Android", "Android"), ("Mac OS", "macOS"), ("Linux", "Linux")):
        if os_key in ua:
            return name + " / " + os_name
    return name


# ---------------------------------------------------------------- Server

class Handler(BaseHTTPRequestHandler):
    server_version = "netzcheck/1.0"

    def log_message(self, fmt, *args):  # keine Log-Flut im Terminal
        pass

    def senden(self, code, body, ctype):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        pfad = urlparse(self.path)
        if pfad.path == "/":
            self.senden(200, CLIENT_HTML.replace("%LIVE_MS%", str(int(LIVE_MAX_ALTER * 1000))),
                        "text/html; charset=utf-8")
        elif pfad.path == "/regie":
            self.senden(200, REGIE_HTML, "text/html; charset=utf-8")
        elif pfad.path == "/status":
            self.senden(200, json.dumps(status()), "application/json")
        elif pfad.path == "/events":
            self.live_kanal()
        else:
            self.senden(404, "Nicht gefunden", "text/plain; charset=utf-8")

    def do_POST(self):
        if urlparse(self.path).path != "/ping":
            self.senden(404, "Nicht gefunden", "text/plain; charset=utf-8")
            return
        try:
            laenge = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(laenge) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self.senden(400, "Ungueltig", "text/plain; charset=utf-8")
            return
        gid = str(d.get("id") or uuid.uuid4().hex[:8])[:32]
        jetzt = time.time()
        with lock:
            g = geraete.get(gid)
            if g is None:
                g = geraete[gid] = {"name": "", "ip": "", "browser": "", "pings": 0, "rtts": [],
                                    "zuletzt": jetzt, "live_anzahl": 0, "live_alter": None}
                neu = True
            else:
                neu = False
            g["name"] = str(d.get("name") or gid)[:40]
            g["ip"] = self.client_address[0]
            g["browser"] = kurz_browser(self.headers.get("User-Agent", ""))
            g["pings"] += 1
            g["zuletzt"] = jetzt
            if isinstance(d.get("rtt"), (int, float)):
                g["rtts"] = (g["rtts"] + [float(d["rtt"])])[-50:]
            g["live_anzahl"] = int(d.get("live_anzahl") or 0)
            la = d.get("live_alter")
            g["live_alter"] = float(la) if isinstance(la, (int, float)) else None
        if neu:
            print("  + Geraet verbunden: %s (%s)" % (g["name"], g["ip"]))
        self.senden(200, json.dumps({"ok": True, "zeit": jetzt}), "application/json")

    def live_kanal(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            n = 0
            while True:
                n += 1
                msg = json.dumps({"n": n, "zeit": time.time()})
                self.wfile.write(("data: %s\n\n" % msg).encode("utf-8"))
                self.wfile.flush()
                time.sleep(LIVE_INTERVALL)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass


def status():
    jetzt = time.time()
    liste = []
    with lock:
        for gid, g in geraete.items():
            r = g["rtts"]
            la = g["live_alter"]
            liste.append({
                "id": gid, "name": g["name"], "ip": g["ip"], "browser": g["browser"],
                "pings": g["pings"],
                "online": (jetzt - g["zuletzt"]) < OFFLINE_NACH,
                "zuletzt": round(jetzt - g["zuletzt"]),
                "rtt_letzte": round(r[-1]) if r else None,
                "rtt_schnitt": round(sum(r) / len(r)) if r else None,
                "rtt_max": round(max(r)) if r else None,
                "live_anzahl": g["live_anzahl"],
                "live_ok": la is not None and la < LIVE_MAX_ALTER,
            })
    liste.sort(key=lambda x: x["name"].lower())
    return {"adressen": ["http://%s:%d" % (ip, PORT) for ip in lokale_adressen()],
            "laufzeit": round(jetzt - START), "geraete": liste}


def main():
    if sys.version_info < (3, 7):
        print("Fehler: Python 3.7 oder neuer wird benoetigt.")
        sys.exit(1)
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError as e:
        print("Fehler: Port %d kann nicht geoeffnet werden (%s)." % (PORT, e))
        print("Ist der Port schon belegt? Anderen Port testen: python netzcheck.py 8081")
        sys.exit(1)
    server.daemon_threads = True
    print("=" * 60)
    print(" Netzwerk-Test laeuft")
    print("=" * 60)
    print(" Auf den Testgeraeten im Browser oeffnen:")
    for ip in lokale_adressen():
        print("     http://%s:%d" % (ip, PORT))
    print()
    print(" Uebersicht auf diesem Laptop:")
    print("     http://localhost:%d/regie" % PORT)
    print()
    print(" Beenden mit Ctrl + C")
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
