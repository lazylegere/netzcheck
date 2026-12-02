"""
folien.py - Folien für den Nachmittag: Hinweise 1-6, Dinner-Ort raten und auflösen, Wege, Apéro, Abschluss, Pause.
Dazu: Erinnerungs-Banner für die Hinweise (nur zwischen den Spielen), Ort-Tipp der Teams und Rundown in der Regie.
Ausserdem: Schätz-Börse «Einloggen ist endgültig» – sobald alle angemeldeten Teams eingeloggt haben, schliesst die Frage.

Wird von finale.py eingebunden (am Ende von finale.py). Inhalte stehen in folien.json.
Ansichten: folien_regie.html (Folien-Leiste + Banner), folien_leinwand.html (Leinwand),
folien_team.html (Knopf «Wir wissen, wo wir essen!» auf den Team-Laptops),
rundown_regie.html (Rundown-Plan in der Regie),
schaetz_team.html (Schätz-Börse auf den Team-Laptops: Antwort einloggen statt ändern),
ablauf_leinwand.html (Pause-Folie mit Countdown und Finalplan, Tischplan-Text «Nur Captains»),
ablauf_team.html (Login-Text «Nur der Captain»).
Optional: finale_plan.png (oder .jpg) - Bild des Finalplans für die Pause-Folie.
Am Ende wird ton.py eingebunden (Jingle, Musik, Signale, Timer im Finale).

Der Dinner-Ort steht nur in folien.json. Leinwand und Team-Laptops bekommen ihn erst,
wenn eine Folie ab «Auflösung» gezeigt oder das Abendprogramm freigegeben wurde.

Ort-Tipp: Jedes Team hat EINEN Versuch, ab Hinweis 1 bis zum Ende der Bau-Challenge
(spätestens bis zur Auflösung).
Punkte nach REIHENFOLGE der richtigen Tipps (Zeitpunkt der Abgabe auf dem Server):
erster richtiger Tipp = 6, zweiter = 5, dritter = 4 ... mindestens 1. Falsche Tipps zählen nicht mit.
Markiert die Regie einen frühen Tipp als falsch, rücken die späteren richtigen Tipps automatisch nach.
Gezählt wird, sobald die Tipps geschlossen sind (Ende Bau-Challenge oder Auflösung) - also auch
für die Auswahl der Finalteams.
Bewertung: Die Regie markiert richtig/falsch. Ohne Bewertung gilt der Vorschlag (Stichwort-Erkennung).
"""

import base64
import copy
import json
import os
import time

M = None
INHALT = {}
PLAN_BILD = None
REIHENFOLGE = ["hinweis1", "hinweis2", "hinweis3", "hinweis4", "hinweis5", "hinweis6",
               "raten", "ort", "tipps", "wege", "apero", "abschluss", "pause"]
TITEL = {"raten": "Wo essen wir?", "ort": "Auflösung Dinner-Ort", "tipps": "Wer wusste es?",
         "wege": "Wege zum Wankdorf", "apero": "Apéro ist offen", "abschluss": "Abschluss", "pause": "Pause"}
VERRATEN = ("ort", "tipps", "wege", "apero", "abschluss")   # diese Folien verraten den Ort
STICHWORTE = ("wankdorf", "stade de suisse", "stadion", "sky lounge", "skylounge", "young boys", " yb", "yb ")
WANN = {1: "nach der Anmoderation (Anmeldung geschlossen)", 2: "wenn die Schätz-Börse beendet ist",
        3: "wenn die Perfekte Minute beendet ist", 4: "wenn die Erklärung zum Millionär gezeigt wird",
        5: "wenn der Millionär beendet ist", 6: "wenn die Erklärung zur Bau-Challenge gezeigt wird"}


def lade(basis):
    global INHALT, PLAN_BILD
    try:
        with open(os.path.join(basis, "folien.json"), encoding="utf-8") as fh:
            INHALT = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: folien.json nicht gefunden - die Folien sind leer.", flush=True)
        INHALT = {}
    except ValueError as e:
        print("FEHLER: folien.json ist kein gültiges JSON (%s)." % e, flush=True)
        INHALT = {}
    PLAN_BILD = None
    for name, typ in (("finale_plan.png", "png"), ("finale_plan.jpg", "jpeg"), ("finale_plan.jpeg", "jpeg")):
        p = os.path.join(basis, name)
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                PLAN_BILD = "data:image/%s;base64,%s" % (typ, base64.b64encode(fh.read()).decode())
            break


def anzahl_hinweise():
    return len(INHALT.get("hinweise") or []) or 6


def max_punkte():
    """Punkte für den ersten richtigen Tipp (= Anzahl Hinweise, also 6)."""
    return anzahl_hinweise()


def neu():
    return {"aktiv": None, "ort_frei": False, "hinweise": 0, "tipps": {}, "pause": None}


def F():
    G = M.S.get("folien")
    if not isinstance(G, dict):
        G = M.S["folien"] = neu()
    for k, v in neu().items():
        G.setdefault(k, v)
    if not isinstance(G["tipps"], dict):
        G["tipps"] = {}
    return G


def _modus():
    return (M.S.get("leinwand") or {}).get("modus")


# ------------------------------------------------------------------ Ort-Tipp

def vorschlag(text):
    t = " " + str(text or "").lower() + " "
    return "richtig" if any(w in t for w in STICHWORTE) else "falsch"


def ist_richtig(e):
    return bool(e) and (e.get("bewertung") or vorschlag(e.get("text"))) == "richtig"


def reihenfolge():
    """Alle Tipps in der Reihenfolge der Abgabe: [(team_id, eintrag), ...]."""
    G = F()
    return sorted(G["tipps"].items(), key=lambda kv: (float(kv[1].get("zeit") or 0), str(kv[0])))


def punkte_map():
    """{team_id: punkte} - erster richtiger Tipp max_punkte(), dann je 1 weniger, mindestens 1."""
    out, platz = {}, 0
    for tid, e in reihenfolge():
        if ist_richtig(e):
            out[tid] = max(1, max_punkte() - platz)
            platz += 1
        else:
            out[tid] = 0
    return out


def tipps_zu():
    """Tipps sind geschlossen nach der Auswertung der Bau-Challenge oder spätestens mit der Auflösung."""
    if F()["ort_frei"]:
        return True
    try:
        return _ch_phase("bau") in ("aufgeloest", "ende")
    except Exception:
        return False


def ort_punkte(tid):
    """Zählt, sobald die Tipps geschlossen sind."""
    if not tipps_zu():
        return 0
    return punkte_map().get(tid, 0)


def tipps_liste(mit_text=True):
    teams = {t["id"]: t for t in (M.S.get("teams") or [])}
    pm = punkte_map()
    out, platz = [], 0
    for rang, (tid, e) in enumerate(reihenfolge(), 1):
        t = teams.get(tid)
        if not t:
            continue
        richtig = ist_richtig(e)
        if richtig:
            platz += 1
        z = {"team_id": tid, "nr": t.get("nr"), "name": t.get("name") or ("Team %s" % t.get("nr")),
             "rang": rang, "zeit": e.get("zeit"), "nach": e.get("nach"), "bewertung": e.get("bewertung"),
             "vorschlag": vorschlag(e.get("text")), "richtig": richtig, "platz": platz if richtig else None,
             "punkte": pm.get(tid, 0), "von_regie": bool(e.get("von_regie"))}
        if mit_text:
            z["text"] = e.get("text", "")
        out.append(z)
    return out


def t_ort_tipp(b, ip):
    t = M.eigenes_team(b)
    G = F()
    if tipps_zu():
        raise M.Fehler("Die Tipps sind geschlossen – die Bau-Challenge ist vorbei.", 409)
    if G["hinweise"] < 1:
        raise M.Fehler("Getippt werden kann ab dem ersten Hinweis.", 409)
    if t["id"] in G["tipps"]:
        raise M.Fehler("Ihr habt euren Tipp schon abgegeben.", 409)
    text = " ".join(str(b.get("text") or "").split())[:120]
    if len(text) < 2:
        raise M.Fehler("Bitte einen Ort eingeben.")
    G["tipps"][t["id"]] = {"text": text, "nach": G["hinweise"], "zeit": time.time(), "bewertung": None}
    return {"ok": True}, True


# ------------------------------------------------------------------ Schätz-Börse: Einloggen ist endgültig

def _team_angemeldet(t):
    """Zählt ein Team mit? Nur Teams, die sich eingeloggt haben (vorbereitete, leere Tische zählen nicht)."""
    for k in ("name_gesetzt", "belegt", "angemeldet"):
        if k in t:
            return bool(t.get(k))
    return bool(t.get("token"))


def _schaetz_fid():
    f = getattr(M, "aktuelle_fid", None)
    if callable(f):
        return f()
    sp = M.S.get("spiel") or {}
    plan = M.S.get("plan") or []
    i = sp.get("index", 0)
    return plan[i] if 0 <= i < len(plan) and sp.get("phase") != "ende" else None


def _schaetz_alle_pruefen():
    """Haben alle angemeldeten Teams eingeloggt, schliesst die Frage sofort."""
    sp = M.S.get("spiel") or {}
    if sp.get("phase") != "frage":
        return False
    fid = _schaetz_fid()
    if not fid:
        return False
    teams = [t for t in (M.S.get("teams") or []) if _team_angemeldet(t)]
    if not teams:
        return False
    antw = (M.S.get("antworten") or {}).get(fid) or {}
    if all(t["id"] in antw for t in teams):
        sp["phase"], sp["deadline"] = "zu", time.time()
        return True
    return False


# ------------------------------------------------------------------ Banner: wann ist welcher Hinweis fällig?

def _dict(x):
    return x if isinstance(x, dict) else {}


def _ch_phase(k):
    S = M.S
    for kand in (_dict(S.get("ch")).get(k), _dict(S.get("challenges")).get(k), S.get(k), S.get("ch_" + k)):
        if isinstance(kand, dict) and kand.get("phase"):
            return kand.get("phase")
    return None


def _mio_phase():
    m = M.S.get("mio")
    if isinstance(m, dict):
        for kand in (m, _dict(m.get("spiel"))):
            if kand.get("phase"):
                return kand.get("phase")
    return None


def _bedingung(n):
    S = M.S
    lw = _dict(S.get("leinwand"))
    if n == 1:
        return S.get("anmeldung_offen") is False
    if n == 2:
        return _dict(S.get("spiel")).get("phase") == "ende"
    if n == 3:
        return _ch_phase("minute") == "ende"
    if n == 4:
        return lw.get("modus") == "erklaerung" and "millionaer" in json.dumps(lw, ensure_ascii=False)
    if n == 5:
        return _mio_phase() in ("ende", "beendet", "fertig")
    if n == 6:
        return (lw.get("modus") == "erklaerung" and '"bau"' in json.dumps(lw, ensure_ascii=False)) \
            or _ch_phase("bau") not in (None, "bereit")
    return False


def faellig():
    G = F()
    n = G["hinweise"] + 1
    if tipps_zu() or n > anzahl_hinweise():
        return None
    try:
        return n if _bedingung(n) else None
    except Exception:
        return None


# ------------------------------------------------------------------ Folien

def _pause_folie(G):
    P = G.get("pause") or {}
    I = INHALT.get("pause") or {}
    plan = bool(P.get("plan"))
    bis = float(P.get("bis") or 0)
    return {"typ": "pause", "bis": bis, "rest": max(0.0, bis - time.time()), "dauer": P.get("dauer") or 600,
            "plan": PLAN_BILD if plan else None, "mit_plan": plan,
            "kicker": I.get("kicker") or "Pause",
            "titel": (I.get("titel_finale") or "Gleich kommt das Finale.") if plan else (I.get("titel") or "Kurze Pause."),
            "text": (I.get("text_finale") or "So sieht das Finale aus – helft beim Aufbau mit!") if plan
            else (I.get("text") or "Holt euch etwas zu trinken. Gleich geht es weiter.")}


def folie(fid):
    I = INHALT
    G = F()
    if fid and fid.startswith("hinweis"):
        n = int(fid[-1])
        h = I.get("hinweise") or []
        return {"typ": "hinweis", "nr": n, "anzahl": len(h) or 6, "text": h[n - 1] if n <= len(h) else "",
                "getippt": len(G["tipps"])}
    if fid == "raten":
        return dict(I.get("raten") or {}, typ="raten", hinweise=list(I.get("hinweise") or []),
                    getippt=len(G["tipps"]))
    if fid == "tipps":
        liste = tipps_liste()
        for z in liste:
            for k in ("team_id", "vorschlag", "bewertung", "von_regie", "zeit"):
                z.pop(k, None)
        return {"typ": "tipps", "tipps": liste, "teams": len(M.S.get("teams") or [])}
    if fid == "pause":
        return _pause_folie(G)
    if fid in ("ort", "wege", "apero", "abschluss"):
        return dict(copy.deepcopy(I.get(fid) or {}), typ=fid)
    return {"typ": "leer"}


def _abend_freigeben(out):
    ab = out.get("abend")
    if not isinstance(ab, dict):
        return
    ab = copy.deepcopy(ab)
    pr = ab.get("programm")
    if isinstance(pr, dict) and isinstance(pr.get("punkte"), list):
        ort = (INHALT.get("ort") or {})
        name = " ".join(x for x in ((ort.get("titel") or "").rstrip("."), ort.get("untertitel") or "") if x)
        for p in pr["punkte"]:
            if isinstance(p, dict) and "wo essen" in str(p.get("titel", "")).lower():
                p["titel"], p["text"] = "Auflösung", name
        pr["punkte"] = pr["punkte"] + copy.deepcopy(INHALT.get("abendprogramm") or [])
        pr["titel"] = "Der Tag."
    out["abend"] = ab


# ------------------------------------------------------------------ Regie-Aktionen

def r_zeigen(b):
    fid = b.get("id")
    if fid not in REIHENFOLGE:
        raise M.Fehler("Unbekannte Folie.")
    G = F()
    G["aktiv"] = fid
    if fid.startswith("hinweis"):
        G["hinweise"] = max(G["hinweise"], int(fid[-1]))
    if fid in VERRATEN:
        G["ort_frei"] = True
    if fid == "pause":
        try:
            minuten = max(1, min(60, float(b.get("min") or 10)))
        except (TypeError, ValueError):
            minuten = 10
        G["pause"] = {"bis": time.time() + minuten * 60, "dauer": int(minuten * 60), "plan": bool(b.get("plan"))}
    M.S["leinwand"].update(modus="folie", rangliste=False)


def r_ort(b):
    F()["ort_frei"] = bool(b.get("frei"))


def r_tipp_bewerten(b):
    G = F()
    e = G["tipps"].get(b.get("team_id"))
    if not e:
        raise M.Fehler("Dieses Team hat keinen Tipp abgegeben.")
    w = b.get("bewertung")
    if w not in ("richtig", "falsch", None, ""):
        raise M.Fehler("Ungültige Bewertung.")
    e["bewertung"] = w or None


def r_tipp_loeschen(b):
    G = F()
    if G["tipps"].pop(b.get("team_id"), None) is None:
        raise M.Fehler("Dieses Team hat keinen Tipp abgegeben.")


def r_tipp_setzen(b):
    """Regie trägt einen Tipp von Hand ein (z. B. Laptop-Ausfall). Zählt mit dem Zeitpunkt des Eintrags."""
    G = F()
    tid = b.get("team_id")
    if not M.team_by_id(tid):
        raise M.Fehler("Unbekanntes Team.")
    text = " ".join(str(b.get("text") or "").split())[:120]
    if len(text) < 2:
        raise M.Fehler("Bitte einen Ort eingeben.")
    try:
        nach = int(b.get("nach") or G["hinweise"] or 1)
    except (TypeError, ValueError):
        raise M.Fehler("Ungültige Hinweis-Nummer.")
    if not 1 <= nach <= anzahl_hinweise():
        raise M.Fehler("Hinweis 1 bis %d." % anzahl_hinweise())
    G["tipps"][tid] = {"text": text, "nach": nach, "zeit": time.time(), "bewertung": None, "von_regie": True}


def r_reset(b):
    M.S["folien"] = neu()


# ------------------------------------------------------------------ Einbauen

def _anhaengen(url, datei):
    pfad = os.path.join(M.BASIS, datei)
    if url in M.SEITEN and os.path.isfile(pfad):
        with open(pfad, encoding="utf-8") as fh:
            extra = fh.read()
        html = M.SEITEN[url]
        i = html.rfind("</body>")
        M.SEITEN[url] = html[:i] + extra + html[i:] if i >= 0 else html + extra
        return True
    return False


def einbauen(modul):
    global M
    M = modul
    lade(M.BASIS)
    F()

    alt_neuer = M.neuer_zustand
    def neuer_zustand():
        z = alt_neuer()
        z["folien"] = neu()
        return z
    M.neuer_zustand = neuer_zustand

    alt_import = M.REGIE_AKTIONEN["import"]
    def r_import(b):
        alt_import(b)
        d = (b.get("daten") or {}).get("folien")
        G = neu()
        if isinstance(d, dict):
            G["aktiv"] = d.get("aktiv") if d.get("aktiv") in REIHENFOLGE else None
            G["ort_frei"] = bool(d.get("ort_frei"))
            try:
                G["hinweise"] = max(0, min(6, int(d.get("hinweise") or 0)))
            except (TypeError, ValueError):
                pass
            if isinstance(d.get("tipps"), dict):
                G["tipps"] = {k: v for k, v in d["tipps"].items() if isinstance(v, dict)}
            if isinstance(d.get("pause"), dict):
                G["pause"] = d["pause"]
        M.S["folien"] = G
    M.REGIE_AKTIONEN["import"] = r_import

    for name in ("reset_spiel", "reset_alles"):
        alt = M.REGIE_AKTIONEN.get(name)
        if alt:
            def neu_reset(b, _alt=alt):
                _alt(b)
                M.S["folien"] = neu()
            M.REGIE_AKTIONEN[name] = neu_reset

    # Schätz-Börse: eingeloggt ist endgültig, Frage schliesst, sobald alle eingeloggt haben
    alt_antwort = M.TEAM_AKTIONEN.get("antwort")
    if alt_antwort:
        def t_antwort(b, ip):
            t = M.eigenes_team(b)
            fid = _schaetz_fid()
            if fid and t["id"] in ((M.S.get("antworten") or {}).get(fid) or {}):
                raise M.Fehler("Ihr habt schon eingeloggt – die Antwort ist endgültig.", 409)
            res = alt_antwort(b, ip)
            _schaetz_alle_pruefen()
            return res
        M.TEAM_AKTIONEN["antwort"] = t_antwort
    alt_setzen = M.REGIE_AKTIONEN.get("antwort_setzen")
    if alt_setzen:
        def r_antwort_setzen(b):
            alt_setzen(b)
            _schaetz_alle_pruefen()
        M.REGIE_AKTIONEN["antwort_setzen"] = r_antwort_setzen

    # Ort-Tipp-Punkte in den Gesamtstand (sobald die Tipps geschlossen sind - auch für die Finalteams)
    if hasattr(M, "punkte_tabelle"):
        alt_pt = M.punkte_tabelle
        def punkte_tabelle(*a, **k):
            rows = alt_pt(*a, **k)
            try:
                pm = punkte_map() if tipps_zu() else {}
            except Exception:
                pm = {}
            for r in rows:
                try:
                    p = pm.get(r.get("id"), 0)
                    if isinstance(r.get("teile"), dict):
                        r["teile"]["ort"] = p
                    r["total"] = M.zahl((r.get("total") or 0) + p) if hasattr(M, "zahl") else (r.get("total") or 0) + p
                except Exception:
                    pass
            return rows
        M.punkte_tabelle = punkte_tabelle
    else:
        print("WARNUNG: punkte_tabelle nicht gefunden - Ort-Tipp-Punkte zählen nicht automatisch.", flush=True)

    if "folie" not in M.LW_MODI:
        M.LW_MODI = tuple(M.LW_MODI) + ("folie",)

    alt_lw = M.sicht_leinwand
    def sicht_leinwand():
        out = alt_lw()
        G = F()
        if _modus() == "folie" and out.get("szene") in (None, "folie", "willkommen", "text", "lobby", "programm",
                                                       "tischplan", "erklaerung"):
            out["szene"] = "folie"
            out["folie"] = folie(G["aktiv"])
        if G["ort_frei"]:
            _abend_freigeben(out)
        return out
    M.sicht_leinwand = sicht_leinwand

    alt_team = M.sicht_team
    def sicht_team(t):
        out = alt_team(t)
        G = F()
        # Erklärung (z. B. Millionär, Bau-Challenge) auch auf den Team-Laptops statt «Herzlich willkommen»
        try:
            if _modus() == "erklaerung" and out.get("szene") in (None, "willkommen", "erklaerung"):
                lw = alt_lw()
                if isinstance(lw.get("erklaerung"), dict) and lw["erklaerung"].get("titel"):
                    out["szene"] = "erklaerung"
                    out["erklaerung"] = lw["erklaerung"]
        except Exception:
            pass
        e = G["tipps"].get(t["id"])
        zu = tipps_zu()
        o = {"offen": G["hinweise"] >= 1 and not zu, "hinweise": G["hinweise"],
             "anzahl": anzahl_hinweise(), "frei": zu, "moeglich": max_punkte(),
             "getippt": len(G["tipps"])}
        if e:
            rang = next((i for i, (tid, _) in enumerate(reihenfolge(), 1) if tid == t["id"]), None)
            o["mein"] = {"text": e.get("text", ""), "nach": e.get("nach"), "rang": rang}
            if G["ort_frei"]:
                o["mein"]["punkte"] = punkte_map().get(t["id"], 0)
        out["ort_tipp"] = o
        if G["ort_frei"]:
            _abend_freigeben(out)
        return out
    M.sicht_team = sicht_team

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        G = F()
        n = G["hinweise"] + 1
        out["folien"] = {"aktiv": G["aktiv"] if _modus() == "folie" else None, "zuletzt": G["aktiv"],
                         "ort_frei": G["ort_frei"], "tipps_zu": tipps_zu(), "hinweise": G["hinweise"],
                         "anzahl_hinweise": len(INHALT.get("hinweise") or []), "max_punkte": max_punkte(),
                         "titel": TITEL, "texte": {"hinweise": INHALT.get("hinweise") or []},
                         "naechster": n if n <= anzahl_hinweise() and not tipps_zu() else None,
                         "wann": WANN.get(n, ""), "faellig": faellig(), "tipps": tipps_liste(),
                         "teams": len(M.S.get("teams") or []), "plan_bild": bool(PLAN_BILD)}
        return out
    M.sicht_regie = sicht_regie

    M.TEAM_AKTIONEN["ort_tipp"] = t_ort_tipp
    M.REGIE_AKTIONEN["folie_zeigen"] = r_zeigen
    M.REGIE_AKTIONEN["folie_ort"] = r_ort
    M.REGIE_AKTIONEN["folie_reset"] = r_reset
    M.REGIE_AKTIONEN["folie_tipp_bewerten"] = r_tipp_bewerten
    M.REGIE_AKTIONEN["folie_tipp_loeschen"] = r_tipp_loeschen
    M.REGIE_AKTIONEN["folie_tipp_setzen"] = r_tipp_setzen

    teile = [d for u, d in (("/regie", "folien_regie.html"), ("/leinwand", "folien_leinwand.html"),
                            ("/", "folien_team.html"), ("/regie", "rundown_regie.html"),
                            ("/", "schaetz_team.html"), ("/leinwand", "ablauf_leinwand.html"),
                            ("/", "ablauf_team.html")) if _anhaengen(u, d)]
    print("Folien: %d Hinweise, Finalplan-Bild %s, Ansichten: %s"
          % (len(INHALT.get("hinweise") or []), "ja" if PLAN_BILD else "fehlt", ", ".join(teile) or "noch keine"),
          flush=True)
    print("Schätz-Börse: Einloggen endgültig, Frage schliesst, sobald alle eingeloggt haben.", flush=True)


_einbauen_ohne_ton = einbauen
def einbauen(modul):
    _einbauen_ohne_ton(modul)
    try:
        import ton
        ton.einbauen(modul)
    except Exception as e:
        print("FEHLER: ton.py konnte nicht geladen werden (%s)." % e, flush=True)
