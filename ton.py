"""
ton.py - Ton, Musik und Timer. Wird am Ende von folien.py eingebunden.
Am Ende bindet ton.py die weiteren Pakete ein, in dieser Reihenfolge:
  show.py   (Opener, Spiel-Intros, Countdown, Siegerehrung)
  drama.py  (Spannung bei Auflösungen, Ranglisten mit Überholmanövern)
  emoji.py  (Live-Reaktionen vom Publikum, Konfetti auf den Team-Laptops)
  awards.py (Awards beim Dinner)
Jedes Paket ist einzeln abgesichert: Fehlt eines oder hat es einen Fehler, laufen alle anderen weiter.

Medien (optional, im selben Ordner wie spiel.py):
  jingle.mp3                Intro. Regie: «▶ Jingle» spielt 15 s und blendet aus, beliebig oft.
  pause.wav oder pause.mp3  Pausenmusik. Läuft automatisch, solange die Pause-Folie gezeigt wird.
  lift.wav oder lift.mp3    Fahrstuhlmusik. Läuft automatisch während der Büroklammer-Kette.
  Produktbilder             Dateiname wie in finale.json bei «bild» (z. B. produkt1.jpg, auch .png).
Die Medien werden einmal in die Leinwand-Seite eingebettet, nicht bei jeder Abfrage mitgeschickt.

Signale (auf der Leinwand erzeugt): Start Becher-Flip, Ende Bauzeit, Ende eines Finale-Timers.
Timer im Finale: Publikums-Tipp 40 s, Preisschätzen 45 s (in der Regie +15 s).
Nach Ablauf nimmt der Server keine Stimmen, Tipps oder Preise mehr an.

Wichtig: S["ton"] gehört spiel.py (Signal bei «60 Sekunden schätzen»: id, art, zeit).
Dieses Modul speichert seinen Zustand deshalb unter S["ton_lw"] und ERGÄNZT in der
Leinwand-Sicht out["ton"], statt es zu ersetzen.
"""

import base64
import json
import os
import time

M = None
MEDIEN = {}
TONSPUREN = ("jingle", "pause", "lift")
TYP = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
       ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
STANDARD_ZEITEN = {"pub": 40, "preis": 45}
SCHLUESSEL = "ton_lw"
MEINE_FELDER = ("jingle_zeit", "stop_zeit", "signal_zeit", "musik", "timer", "zeiten")
PAKETE = (("show", "Opener, Spiel-Intros, Countdown, Siegerehrung"),
          ("drama", "Spannung und Ranglisten"),
          ("emoji", "Live-Reaktionen und Konfetti"),
          ("awards", "Awards beim Dinner"))


def _data(pfad):
    ext = os.path.splitext(pfad)[1].lower()
    with open(pfad, "rb") as fh:
        return "data:%s;base64,%s" % (TYP.get(ext, "application/octet-stream"), base64.b64encode(fh.read()).decode())


def _suchen(name, endungen):
    for e in endungen:
        for n in (name + e, name + e.upper()):
            p = os.path.join(M.BASIS, n)
            if os.path.isfile(p):
                return p
    return None


def lade():
    MEDIEN.clear()
    for key in TONSPUREN:
        p = _suchen(key, (".mp3", ".wav", ".m4a", ".ogg"))
        if p:
            MEDIEN[key] = _data(p)
    try:
        import finale
        for it in finale.INHALT.get("preis") or []:
            b = str(it.get("bild") or "")
            if not b or b.startswith(("http:", "https:", "data:")):
                continue
            p = os.path.join(M.BASIS, b)
            if not os.path.isfile(p):
                p = _suchen(os.path.splitext(b)[0], (".jpg", ".jpeg", ".png", ".webp"))
            if p:
                MEDIEN[b] = _data(p)
            else:
                print("WARNUNG: Bild %s fürs Preisschätzen nicht gefunden." % b, flush=True)
    except Exception as e:
        print("WARNUNG: Produktbilder nicht geladen (%s)." % e, flush=True)


# ------------------------------------------------------------------ Zustand

def _aufraeumen():
    """Alter Fehler: Dieses Modul hat früher S["ton"] belegt. Das gehört spiel.py.
    Liegt dort ein Eintrag ohne «id» (also von hier), wird er nach S["ton_lw"] verschoben."""
    S = M.S
    alt = S.get("ton")
    if isinstance(alt, dict) and "id" not in alt:
        if not isinstance(S.get(SCHLUESSEL), dict):
            S[SCHLUESSEL] = {k: alt[k] for k in MEINE_FELDER if k in alt}
        S["ton"] = None


def T():
    _aufraeumen()
    G = M.S.get(SCHLUESSEL)
    if not isinstance(G, dict):
        G = M.S[SCHLUESSEL] = {}
    for k, v in (("jingle_zeit", 0), ("stop_zeit", 0), ("signal_zeit", 0), ("musik", None)):
        G.setdefault(k, v)
    if not isinstance(G.get("timer"), dict):
        G["timer"] = {}
    if not isinstance(G.get("zeiten"), dict):
        G["zeiten"] = dict(STANDARD_ZEITEN)
    return G


def _fin():
    G = M.S.get("fin")
    return G if isinstance(G, dict) else {}


def _teil(was):
    G = _fin()
    P = G.get("pub") if was == "pub" else G.get("preis")
    return G, P if isinstance(P, dict) else {}


def _timer(was):
    G, P = _teil(was)
    t = T()["timer"].get(was)
    if not isinstance(t, dict):
        return None
    if (G.get("teil") != ("publikum" if was == "pub" else "preis") or P.get("phase") != "offen"
            or t.get("index") != P.get("index")):
        return None
    return t


def rest(was):
    t = _timer(was)
    return None if t is None else max(0.0, float(t.get("bis") or 0) - time.time())


def abgelaufen(was):
    t = _timer(was)
    return t is not None and time.time() > float(t.get("bis") or 0) + 1.0


def _ch(k):
    S = M.S
    for basis in (S.get("ch"), S.get("challenges")):
        if isinstance(basis, dict) and isinstance(basis.get(k), dict):
            return basis[k]
    for kand in (S.get(k), S.get("ch_" + k)):
        if isinstance(kand, dict) and kand.get("phase"):
            return kand
    return {}


def _runde_id(k):
    c = _ch(k)
    try:
        i = int(c.get("index") or 0)
    except (TypeError, ValueError):
        i = 0
    r = c.get("runden")
    if isinstance(r, list) and 0 <= i < len(r) and isinstance(r[i], dict) and r[i].get("id"):
        return r[i]["id"]
    try:
        import challenges
        R = challenges.RUNDEN.get(k) or []
        if 0 <= i < len(R):
            return R[i].get("id")
    except Exception:
        pass
    return None


def musik_auto():
    try:
        if _ch("minute").get("phase") == "laeuft" and _runde_id("minute") == "kette":
            return "lift"
    except Exception:
        pass
    lw = M.S.get("leinwand") or {}
    fo = M.S.get("folien") or {}
    if lw.get("modus") == "folie" and fo.get("aktiv") == "pause":
        return "pause"
    return None


def musik():
    m = T()["musik"]
    if m == "aus":
        return None
    if m in ("pause", "lift"):
        return m
    return musik_auto()


# ------------------------------------------------------------------ Sichten

def _sicht_lw():
    G = T()
    jetzt = time.time()
    B = _fin().get("becher") or {}
    start = B.get("start")
    return {"jingle": G["jingle_zeit"], "jingle_alter": (jetzt - G["jingle_zeit"]) if G["jingle_zeit"] else None,
            "stop": G["stop_zeit"], "signal": G["signal_zeit"],
            "signal_alter": (jetzt - G["signal_zeit"]) if G["signal_zeit"] else None,
            "musik": musik(), "bau": _ch("bau").get("phase"),
            "becher_start": start, "becher_seit": (jetzt - start) if start else None}


def _fin_timer():
    for was, label in (("pub", "Abstimmen"), ("preis", "Tippen")):
        r = rest(was)
        if r is not None:
            G, P = _teil(was)
            return {"was": was, "label": label, "rest": round(r, 2), "dauer": T()["zeiten"].get(was),
                    "index": P.get("index")}
    return None


def _sicht_regie():
    G = T()
    return {"musik": musik(), "musik_manuell": G["musik"], "zeiten": G["zeiten"],
            "medien": [k for k in TONSPUREN if k in MEDIEN],
            "bilder": sorted(k for k in MEDIEN if k not in TONSPUREN),
            "timer": {"pub": rest("pub"), "preis": rest("preis")}}


# ------------------------------------------------------------------ Regie-Aktionen

def r_jingle(b):
    G = T()
    if b.get("stop"):
        G["stop_zeit"] = time.time()
        return
    if "jingle" not in MEDIEN:
        raise M.Fehler("jingle.mp3 fehlt auf GitHub.")
    G["jingle_zeit"] = time.time()


def r_musik(b):
    w = b.get("wert")
    if w in (None, "", "auto"):
        T()["musik"] = None
    elif w in ("pause", "lift", "aus"):
        if w != "aus" and w not in MEDIEN:
            raise M.Fehler("%s.wav fehlt auf GitHub." % w)
        T()["musik"] = w
    else:
        raise M.Fehler("Unbekannte Musik.")


def r_signal(b):
    T()["signal_zeit"] = time.time()


def r_zeit_plus(b):
    was = b.get("was")
    if was not in ("pub", "preis"):
        raise M.Fehler("Unbekannter Timer.")
    G, P = _teil(was)
    if G.get("teil") != ("publikum" if was == "pub" else "preis") or P.get("phase") != "offen":
        raise M.Fehler("Gerade läuft kein Timer.")
    try:
        s = max(5, min(120, int(b.get("s") or 15)))
    except (TypeError, ValueError):
        s = 15
    jetzt = time.time()
    t = _timer(was)
    if t is None:
        T()["timer"][was] = {"index": P.get("index"), "bis": jetzt + s}
    else:
        t["bis"] = max(float(t.get("bis") or 0), jetzt) + s


def r_zeiten(b):
    Z = T()["zeiten"]
    for k in ("pub", "preis"):
        if k in b:
            try:
                v = int(float(b[k]))
            except (TypeError, ValueError):
                raise M.Fehler("Ungültige Zeit.")
            if not 10 <= v <= 300:
                raise M.Fehler("Die Zeit muss zwischen 10 und 300 Sekunden liegen.")
            Z[k] = v


# ------------------------------------------------------------------ Einbauen

def _wrap_oeffnen(name, was):
    alt = M.REGIE_AKTIONEN.get(name)
    if not alt:
        return False
    def neu(b):
        alt(b)
        G, P = _teil(was)
        T()["timer"][was] = {"index": P.get("index"), "bis": time.time() + float(T()["zeiten"].get(was) or 40)}
    M.REGIE_AKTIONEN[name] = neu
    return True


def _wrap_team(name, was, text):
    alt = M.TEAM_AKTIONEN.get(name)
    if not alt:
        return False
    def neu(b, ip):
        if abgelaufen(was):
            raise M.Fehler(text, 409)
        return alt(b, ip)
    M.TEAM_AKTIONEN[name] = neu
    return True


def _pakete_einbauen():
    """Lädt show, drama, emoji und awards nacheinander. Jedes einzeln abgesichert."""
    import importlib
    for name, was in PAKETE:
        try:
            mod = importlib.import_module(name)
        except ImportError as e:
            print("FEHLER: %s.py nicht gefunden (%s) – %s fehlt, alles andere läuft normal." % (name, e, was), flush=True)
            continue
        except Exception as e:
            print("FEHLER: %s.py hat einen Fehler (%s) – %s fehlt, alles andere läuft normal." % (name, e, was), flush=True)
            continue
        if getattr(mod, "_ton_eingebaut", False):
            continue        # schon eingebaut (z. B. durch einen alten Block in einer anderen Datei)
        try:
            mod.einbauen(M)
            mod._ton_eingebaut = True
        except Exception as e:
            print("FEHLER: %s.py konnte nicht eingebaut werden (%s) – %s fehlt, alles andere läuft normal."
                  % (name, e, was), flush=True)


def einbauen(modul):
    global M
    M = modul
    lade()
    T()

    _wrap_oeffnen("fin_pub_oeffnen", "pub")
    _wrap_oeffnen("fin_preis_oeffnen", "preis")
    _wrap_team("fin_tipp", "pub", "Die Zeit ist abgelaufen.")
    _wrap_team("pub_stimme", "pub", "Die Zeit ist abgelaufen – die Abstimmung ist geschlossen.")
    _wrap_team("fin_preis", "preis", "Die Zeit ist abgelaufen.")
    alt_stand = M.TEAM_AKTIONEN.get("pub_stand")
    if alt_stand:
        def pub_stand(b, ip):
            res, flag = alt_stand(b, ip)
            try:
                if isinstance(res, dict):
                    res["rest"] = rest("pub")
            except Exception:
                pass
            return res, flag
        M.TEAM_AKTIONEN["pub_stand"] = pub_stand

    alt_lw = M.sicht_leinwand
    def sicht_leinwand():
        try:
            _aufraeumen()          # schützt spiel.py vor einem alten S["ton"] ohne «id»
        except Exception:
            pass
        out = alt_lw()
        try:
            basis = out.get("ton") if isinstance(out.get("ton"), dict) else {}
            ergaenzt = dict(basis)          # Signal von spiel.py (id, art, alter) bleibt erhalten
            ergaenzt.update(_sicht_lw())
            out["ton"] = ergaenzt
            if isinstance(out.get("fin"), dict):
                out["fin"]["timer"] = _fin_timer()
        except Exception:
            pass
        return out
    M.sicht_leinwand = sicht_leinwand

    alt_team = M.sicht_team
    def sicht_team(t):
        try:
            _aufraeumen()
        except Exception:
            pass
        out = alt_team(t)
        try:
            if isinstance(out.get("fin"), dict):
                out["fin"]["timer"] = _fin_timer()
        except Exception:
            pass
        return out
    M.sicht_team = sicht_team

    alt_regie = M.sicht_regie
    def sicht_regie():
        try:
            _aufraeumen()
        except Exception:
            pass
        out = alt_regie()
        try:
            out["ton"] = _sicht_regie()
            if isinstance(out.get("fin"), dict):
                out["fin"]["timer"] = _fin_timer()
        except Exception:
            pass
        return out
    M.sicht_regie = sicht_regie

    M.REGIE_AKTIONEN["ton_jingle"] = r_jingle
    M.REGIE_AKTIONEN["ton_musik"] = r_musik
    M.REGIE_AKTIONEN["ton_signal"] = r_signal
    M.REGIE_AKTIONEN["ton_zeit_plus"] = r_zeit_plus
    M.REGIE_AKTIONEN["ton_zeiten"] = r_zeiten

    teile = []
    for url, datei, medien in (("/leinwand", "ton_leinwand.html", True), ("/regie", "ton_regie.html", False)):
        pfad = os.path.join(M.BASIS, datei)
        if url in M.SEITEN and os.path.isfile(pfad):
            with open(pfad, encoding="utf-8") as fh:
                extra = fh.read()
            if medien:
                extra = "<script>window.MEDIEN=%s;</script>" % json.dumps(MEDIEN) + extra
            html = M.SEITEN[url]
            i = html.rfind("</body>")
            M.SEITEN[url] = html[:i] + extra + html[i:] if i >= 0 else html + extra
            teile.append(datei)
    groesse = sum(len(v) for v in MEDIEN.values()) * 3 // 4 // 1024
    print("Ton: %s · Bilder: %s · Timer Publikums-Tipp %d s, Preisschätzen %d s · Ansichten: %s · Medien %d KB"
          % (", ".join(k for k in TONSPUREN if k in MEDIEN) or "keine Musik",
             ", ".join(sorted(k for k in MEDIEN if k not in TONSPUREN)) or "keine",
             STANDARD_ZEITEN["pub"], STANDARD_ZEITEN["preis"], ", ".join(teile) or "noch keine", groesse), flush=True)

    # Weitere Pakete: Show, Drama, Emoji, Awards. Fehler hier dürfen nichts anderes stören.
    _pakete_einbauen()
