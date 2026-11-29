"""
folien.py - Folien für den Nachmittag: Hinweise 1-6, Dinner-Ort raten und auflösen, Wege, Apéro, Abschluss.

Wird von finale.py eingebunden (am Ende von finale.py). Inhalte stehen in folien.json.
Ansichten: folien_regie.html (Folien-Leiste in der Regie), folien_leinwand.html (Leinwand).

Der Dinner-Ort steht nur in folien.json. Leinwand und Team-Laptops bekommen ihn erst,
wenn eine Folie ab «Auflösung» gezeigt oder das Abendprogramm freigegeben wurde.
Nach der Freigabe zeigt das Programm auch den Abend (abendprogramm in folien.json).
"""

import copy
import json
import os

M = None
INHALT = {}
REIHENFOLGE = ["hinweis1", "hinweis2", "hinweis3", "hinweis4", "hinweis5", "hinweis6",
               "raten", "ort", "wege", "apero", "abschluss"]
TITEL = {"raten": "Wo essen wir?", "ort": "Auflösung Dinner-Ort", "wege": "Wege zum Wankdorf",
         "apero": "Apéro ist offen", "abschluss": "Abschluss"}
VERRATEN = ("ort", "wege", "apero", "abschluss")   # diese Folien verraten den Ort


def lade(basis):
    global INHALT
    try:
        with open(os.path.join(basis, "folien.json"), encoding="utf-8") as fh:
            INHALT = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: folien.json nicht gefunden - die Folien sind leer.", flush=True)
        INHALT = {}
    except ValueError as e:
        print("FEHLER: folien.json ist kein gültiges JSON (%s)." % e, flush=True)
        INHALT = {}


def neu():
    return {"aktiv": None, "ort_frei": False, "hinweise": 0}


def F():
    G = M.S.get("folien")
    if not isinstance(G, dict):
        G = M.S["folien"] = neu()
    for k, v in neu().items():
        G.setdefault(k, v)
    return G


def _modus():
    return (M.S.get("leinwand") or {}).get("modus")


def folie(fid):
    I = INHALT
    if fid and fid.startswith("hinweis"):
        n = int(fid[-1])
        h = I.get("hinweise") or []
        return {"typ": "hinweis", "nr": n, "anzahl": len(h) or 6, "text": h[n - 1] if n <= len(h) else ""}
    if fid == "raten":
        return dict(I.get("raten") or {}, typ="raten", hinweise=list(I.get("hinweise") or []))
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


# ------------------------------------------------------------------ Aktionen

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
    M.S["leinwand"].update(modus="folie", rangliste=False)


def r_ort(b):
    F()["ort_frei"] = bool(b.get("frei"))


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
        M.S["folien"] = G
    M.REGIE_AKTIONEN["import"] = r_import

    for name in ("reset_spiel", "reset_alles"):
        alt = M.REGIE_AKTIONEN.get(name)
        if alt:
            def neu_reset(b, _alt=alt):
                _alt(b)
                M.S["folien"] = neu()
            M.REGIE_AKTIONEN[name] = neu_reset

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
        if F()["ort_frei"]:
            _abend_freigeben(out)
        return out
    M.sicht_team = sicht_team

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        G = F()
        out["folien"] = {"aktiv": G["aktiv"] if _modus() == "folie" else None, "zuletzt": G["aktiv"],
                         "ort_frei": G["ort_frei"], "hinweise": G["hinweise"],
                         "anzahl_hinweise": len(INHALT.get("hinweise") or []),
                         "titel": TITEL, "texte": {"hinweise": INHALT.get("hinweise") or []}}
        return out
    M.sicht_regie = sicht_regie

    M.REGIE_AKTIONEN["folie_zeigen"] = r_zeigen
    M.REGIE_AKTIONEN["folie_ort"] = r_ort
    M.REGIE_AKTIONEN["folie_reset"] = r_reset

    teile = [d for u, d in (("/regie", "folien_regie.html"), ("/leinwand", "folien_leinwand.html")) if _anhaengen(u, d)]
    print("Folien: %d Hinweise, Ansichten: %s" % (len(INHALT.get("hinweise") or []), ", ".join(teile) or "noch keine"),
          flush=True)
