"""
show.py - Show-Effekte für die Leinwand. Wird von ton.py eingebunden.

  Opener       Regie «▶ Show starten»: Leinwand zeigt Willkommen, darüber läuft der Opener (ca. 31 s):
               Countdown 5–1 (6 s) · Jingle startet (21 s) · Lichtpunkt · Explosion + Warp-Flug ·
               Funken setzen das Logo zusammen · Lichtwellen · Logo kippt in 3D · Titel aus Glitzer ·
               Titel steht · Überblendung ins Willkommen.
               Der Jingle wird von der Leinwand selbst gestartet (nach dem Countdown), nicht vom Server.
  Spiel-Intros Beim ERSTEN Zeigen einer Spielerklärung läuft vorher ein 4-s-Intro
               (grosse Zahl, Lichtstreifen, Titel). Regie: «Intro nochmals», Intros an/aus.
  Countdown    Letzte 10 Sekunden (Schätz-Börse, Millionär, Finale-Timer): Rand pulsiert rot, leises Ticken.
               NICHT bei der Perfekten Minute (dort gibt es «60 Sekunden schätzen» ohne sichtbare Uhr).
  Siegerehrung Platz 3 und 2: Trommelwirbel und Scheinwerfer. Platz 1: langer Wirbel, Becken,
               Siegername riesig, Konfetti-Sturm.

Ansichten: show_leinwand.html (/leinwand), show_regie.html (/regie), show_team.html (/, Titel blitzt kurz auf).
Zustand: S["show"]. Nichts davon ist für die Punkte relevant.
"""

import os
import time

M = None


def G():
    g = M.S.get("show")
    if not isinstance(g, dict):
        g = M.S["show"] = {}
    for k, v in (("opener", 0), ("intro", 0), ("intro_titel", ""), ("intro_kicker", ""), ("intro_aktuell", ""),
                 ("aktuell_titel", ""), ("aktuell_kicker", ""), ("test", 0), ("intros", True), ("tick", True)):
        g.setdefault(k, v)
    if not isinstance(g.get("gesehen"), list):
        g["gesehen"] = []
    return g


def _alter(ts):
    return round(time.time() - ts, 2) if ts else None


def _sicht_lw():
    g = G()
    return {"opener": g["opener"], "opener_alter": _alter(g["opener"]),
            "intro": g["intro"], "intro_alter": _alter(g["intro"]),
            "intro_titel": g["intro_titel"], "intro_kicker": g["intro_kicker"],
            "test": g["test"], "test_alter": _alter(g["test"]),
            "intros": bool(g["intros"]), "tick": bool(g["tick"])}


def _intro_pruefen(out):
    """Neue Spielerklärung auf der Leinwand? Beim ersten Mal Intro auslösen."""
    g = G()
    if out.get("szene") != "erklaerung":
        g["intro_aktuell"] = ""
        return
    e = out.get("erklaerung") if isinstance(out.get("erklaerung"), dict) else {}
    key = "%s|%s" % (e.get("kicker") or "", e.get("titel") or "")
    if key == g["intro_aktuell"]:
        return
    g["intro_aktuell"] = key
    g["aktuell_titel"] = e.get("titel") or ""
    g["aktuell_kicker"] = e.get("kicker") or ""
    if g["intros"] and key not in g["gesehen"]:
        g["gesehen"].append(key)
        g["intro"] = time.time()
        g["intro_titel"] = g["aktuell_titel"]
        g["intro_kicker"] = g["aktuell_kicker"]


# ------------------------------------------------------------------ Regie-Aktionen

def r_opener(b):
    # Nur Zeitstempel setzen. Die Leinwand spielt Countdown, Jingle und Opener selbst ab.
    G()["opener"] = time.time()


def r_intro(b):
    g = G()
    if not g["intro_aktuell"]:
        raise M.Fehler("Zeig zuerst eine Spielerklärung auf der Leinwand.")
    g["intro"] = time.time()
    g["intro_titel"] = g["aktuell_titel"]
    g["intro_kicker"] = g["aktuell_kicker"]


def r_einstellungen(b):
    g = G()
    for k in ("intros", "tick"):
        if k in b:
            g[k] = bool(b[k])


def r_reset(b):
    G()["gesehen"] = []


def r_test(b):
    G()["test"] = time.time()


# ------------------------------------------------------------------ Einbauen

def einbauen(modul):
    global M
    M = modul
    G()

    alt_lw = M.sicht_leinwand
    def sicht_leinwand():
        out = alt_lw()
        try:
            _intro_pruefen(out)
            out["show"] = _sicht_lw()
        except Exception as e:
            print("WARNUNG show (Leinwand): %s" % e, flush=True)
        return out
    M.sicht_leinwand = sicht_leinwand

    alt_team = M.sicht_team
    def sicht_team(t):
        out = alt_team(t)
        try:
            g = G()
            out["show"] = {"intro": g["intro"], "intro_alter": _alter(g["intro"]),
                           "intro_titel": g["intro_titel"], "intro_kicker": g["intro_kicker"]}
        except Exception:
            pass
        return out
    M.sicht_team = sicht_team

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        try:
            g = G()
            out["show"] = {"intros": bool(g["intros"]), "tick": bool(g["tick"]), "gesehen": len(g["gesehen"]),
                           "aktuell": g["aktuell_titel"] if g["intro_aktuell"] else "",
                           "opener_alter": _alter(g["opener"])}
        except Exception:
            pass
        return out
    M.sicht_regie = sicht_regie

    M.REGIE_AKTIONEN["show_opener"] = r_opener
    M.REGIE_AKTIONEN["show_intro"] = r_intro
    M.REGIE_AKTIONEN["show_einstellungen"] = r_einstellungen
    M.REGIE_AKTIONEN["show_reset"] = r_reset
    M.REGIE_AKTIONEN["show_test"] = r_test

    teile = []
    for url, datei in (("/leinwand", "show_leinwand.html"), ("/regie", "show_regie.html"), ("/", "show_team.html")):
        pfad = os.path.join(M.BASIS, datei)
        if url in M.SEITEN and os.path.isfile(pfad):
            with open(pfad, encoding="utf-8") as fh:
                extra = fh.read()
            html = M.SEITEN[url]
            i = html.rfind("</body>")
            M.SEITEN[url] = html[:i] + extra + html[i:] if i >= 0 else html + extra
            teile.append(datei)
    print("Show: Opener (31 s), Spiel-Intros, Countdown, Siegerehrung · Ansichten: %s" % (", ".join(teile) or "noch keine"),
          flush=True)
