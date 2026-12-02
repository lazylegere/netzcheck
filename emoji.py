"""
emoji.py - Live-Reaktionen vom Publikum und Konfetti auf den Team-Laptops.
Wird am Ende von drama.py eingebunden.

Publikum: Auf der Abstimmungsseite (/publikum) erscheint unten eine Leiste mit 6 Emojis.
Ein Tipp schickt das Emoji an den Server, die Leinwand lässt es live aufsteigen.
Nur diese 6 Emojis sind erlaubt, kein Text. Gedrosselt pro Handy, pro Adresse und insgesamt.
Modus (Regie): auto = an während Finale und Siegerehrung, an, aus.

Wichtig: Emojis lösen KEINE Aktualisierung von Regie und Team-Laptops aus. Die Leinwand
holt sie über einen eigenen, leichten Abruf (emoji_feed). So bleibt der Server ruhig,
auch wenn 50 Leute gleichzeitig tippen.

Ansichten: emoji_leinwand.html (/leinwand), emoji_publikum.html (/publikum),
emoji_regie.html (/regie), konfetti_team.html (/ - Konfetti bei Erfolgen).
"""

import collections
import os
import time

M = None
ERLAUBT = ("🎉", "❤️", "👏", "😂", "😱", "🔥")
MODI = ("auto", "an", "aus")
PUFFER = collections.deque(maxlen=600)   # (seq, zeit, emoji)
SEQ = [0]
LETZTE = {}
GLOBAL = collections.deque(maxlen=200)


def modus():
    try:
        m = M.S.get("emoji_modus", "auto")
    except Exception:
        m = "auto"
    return m if m in MODI else "auto"


def aktiv():
    m = modus()
    if m == "an":
        return True
    if m == "aus":
        return False
    try:
        return M.szene() == "finale"
    except Exception:
        return False


def _frei(schluessel, jetzt, abstand, max_5s):
    z = [t for t in LETZTE.get(schluessel, ()) if jetzt - t < 5]
    if (z and jetzt - z[-1] < abstand) or len(z) >= max_5s:
        LETZTE[schluessel] = z
        return False
    z.append(jetzt)
    LETZTE[schluessel] = z
    if len(LETZTE) > 6000:
        LETZTE.clear()
    return True


def t_emoji(b, ip):
    if not aktiv():
        raise M.Fehler("Reaktionen sind gerade geschlossen.", 409)
    e = str(b.get("e") or "")
    if e not in ERLAUBT:
        raise M.Fehler("Unbekannte Reaktion.")
    voter = str(b.get("voter") or "")[:40]
    jetzt = time.time()
    while GLOBAL and jetzt - GLOBAL[0] > 1:
        GLOBAL.popleft()
    if len(GLOBAL) >= 60:
        return {"ok": True, "gedrosselt": True}, False
    # Pro Handy höchstens ~5 pro Sekunde und 20 in 5 s. Pro Adresse grosszügig (Mobilfunk teilt Adressen).
    if not _frei("v:" + voter, jetzt, 0.18, 20) or not _frei("i:" + str(ip), jetzt, 0.0, 150):
        return {"ok": True, "gedrosselt": True}, False
    GLOBAL.append(jetzt)
    SEQ[0] += 1
    PUFFER.append((SEQ[0], jetzt, e))
    return {"ok": True}, False


def t_feed(b, ip):
    try:
        seit = int(b.get("seit", -1))
    except (TypeError, ValueError):
        seit = -1
    jetzt = time.time()
    out = {"an": aktiv(), "seq": SEQ[0]}
    if seit >= 0:
        out["neu"] = [[s, e] for s, t, e in PUFFER if s > seit and jetzt - t < 6][-90:]
    return out, False


def t_stand(b, ip):
    return {"an": aktiv(), "emojis": list(ERLAUBT)}, False


def pro_minute():
    jetzt = time.time()
    return sum(1 for s, t, e in PUFFER if jetzt - t < 60)


def r_modus(b):
    m = b.get("modus")
    if m not in MODI:
        raise M.Fehler("Unbekannter Modus.")
    M.S["emoji_modus"] = m


def _anhaengen(url, datei):
    pfad = os.path.join(M.BASIS, datei)
    if url not in M.SEITEN or not os.path.isfile(pfad):
        return False
    with open(pfad, encoding="utf-8") as fh:
        extra = fh.read()
    html = M.SEITEN[url]
    ist_bytes = isinstance(html, bytes)
    if ist_bytes:
        html = html.decode("utf-8")
    i = html.rfind("</body>")
    html = html[:i] + extra + html[i:] if i >= 0 else html + extra
    M.SEITEN[url] = html.encode("utf-8") if ist_bytes else html
    return True


def einbauen(modul):
    global M
    M = modul
    M.TEAM_AKTIONEN["emoji"] = t_emoji
    M.TEAM_AKTIONEN["emoji_feed"] = t_feed
    M.TEAM_AKTIONEN["emoji_stand"] = t_stand
    M.REGIE_AKTIONEN["emoji_modus"] = r_modus

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        try:
            out["emoji"] = {"modus": modus(), "aktiv": aktiv(), "pro_min": pro_minute()}
        except Exception:
            pass
        return out
    M.sicht_regie = sicht_regie

    teile = [d for u, d in (("/leinwand", "emoji_leinwand.html"), ("/publikum", "emoji_publikum.html"),
                            ("/regie", "emoji_regie.html"), ("/", "konfetti_team.html")) if _anhaengen(u, d)]
    print("Reaktionen: %s · Ansichten: %s" % (" ".join(ERLAUBT), ", ".join(teile) or "keine"), flush=True)
