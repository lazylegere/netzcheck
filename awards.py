"""
awards.py - Awards des Nachmittags, gezeigt beim Dinner vor der Siegerehrung.
Wird am Ende von emoji.py eingebunden.

Die Awards werden immer live aus dem Spielstand berechnet (nichts wird doppelt gespeichert):
  schaetz  Präziseste Schätzung   kleinste Abweichung in % (Zahlenfragen) bzw. Volltreffer
  kette    Längste Kette          meiste Büroklammern (Perfekte Minute)
  uhr      Innere Uhr             am nächsten an 60 Sekunden (Perfekte Minute)
  mio      Millionär-Profis       höchste erreichte Stufe
  turm     Höchster Turm          Bau-Challenge, eingestürzte Türme zählen nicht
  ort      Spürnase               erster richtiger Ort-Tipp
Ein Award ohne Daten fällt automatisch weg. Bei Gleichstand gewinnen alle gleichauf.

Regie: Panel «🏆 Awards» (awards_regie.html). Leinwand: awards_leinwand.html.
Gespeichert wird nur, was gerade gezeigt wird und welche Awards ausgeschaltet sind (S["awards"]).
"""

import sys

M = None
REIHE = ("schaetz", "kette", "uhr", "mio", "turm", "ort")
TITEL = {"schaetz": ("🎯", "Präziseste Schätzung"), "kette": ("📎", "Längste Kette"),
         "uhr": ("⏱️", "Innere Uhr"), "mio": ("💰", "Millionär-Profis"),
         "turm": ("🗼", "Höchster Turm"), "ort": ("🕵️", "Spürnase")}


def zt(x, nk=1):
    """Zahl im Schweizer Format: 1’234,5 – ohne überflüssige Nullen."""
    if x is None:
        return "–"
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    s = ("{:,.%df}" % nk).format(x).replace(",", "X").replace(".", ",").replace("X", "’")
    if nk:
        s = s.rstrip("0").rstrip(",")
    return s


def A():
    a = M.S.get("awards")
    if not isinstance(a, dict):
        a = M.S["awards"] = {}
    a.setdefault("zeige", None)
    if not isinstance(a.get("aus"), list):
        a["aus"] = []
    return a


def _teams():
    return [t for t in (M.S.get("teams") or []) if isinstance(t, dict)]


def _t(t):
    return {"nr": t.get("nr"), "name": t.get("name") or "Team %s" % t.get("nr")}


def _beste(kandidaten, klein=True):
    """kandidaten: [(score, team, extra)] -> (bester score, [(team, extra)]) mit Gleichstand, ohne Doppel."""
    if not kandidaten:
        return None, []
    best = min(k[0] for k in kandidaten) if klein else max(k[0] for k in kandidaten)
    out, gesehen = [], set()
    for s, t, x in kandidaten:
        if abs(s - best) < 1e-9 and t["id"] not in gesehen:
            gesehen.add(t["id"])
            out.append((t, x))
    out.sort(key=lambda p: p[0].get("nr") or 0)
    return best, out


# ------------------------------------------------------------------ einzelne Awards

def _schaetz():
    S = M.S
    kand = []
    for fid in (S.get("spiel") or {}).get("aufgedeckt") or []:
        f = M.FMAP.get(fid)
        if not f:
            continue
        for t in _teams():
            e = M.ergebnis(fid, t["id"])
            if not e or e.get("wert") is None or e.get("abw") is None:
                continue
            if f.get("typ") == "zahl":
                kand.append((float(e["abw"]), t, (f, e)))
            elif float(e["abw"]) == 0:
                kand.append((0.0, t, (f, e)))
    best, sieger = _beste(kand)
    if not sieger:
        return None
    f, e = sieger[0][1]
    tipp = str(int(round(e["wert"]))) if f.get("typ") == "jahr" else zt(e["wert"], 2)
    einheit = (" " + f["einheit"]) if f.get("einheit") else ""
    loesung = f.get("anzeige") or (str(int(f["loesung"])) if f.get("typ") == "jahr" else zt(f["loesung"], 2) + einheit)
    wert = "Volltreffer!" if best == 0 else "nur %s %% daneben" % zt(best, 1 if best < 10 else 0)
    return {"wert": wert, "detail": "«%s» – Tipp %s%s, Lösung %s" % (f.get("frage", ""), tipp, einheit, loesung),
            "sieger": [_t(t) for t, _ in sieger]}


def _ch_werte(k, rid):
    runden = (getattr(M, "CH_RUNDEN", None) or {}).get(k) or []
    idx = next((i for i, r in enumerate(runden) if r.get("id") == rid), None)
    G = ((M.S.get("ch") or {}).get(k)) or {}
    if idx is None or idx not in (G.get("ausgewertet") or []):
        return None
    return (G.get("werte") or {}).get(str(idx)) or {}


def _wert_kand(werte, score):
    kand = []
    for t in _teams():
        w = werte.get(t["id"])
        if not w or w.get("einsturz") or w.get("wert") is None:
            continue
        s = score(float(w["wert"]))
        if s is not None:
            kand.append((s, t, float(w["wert"])))
    return kand


def _kette():
    w = _ch_werte("minute", "kette")
    if not w:
        return None
    best, sieger = _beste(_wert_kand(w, lambda v: v if v > 0 else None), klein=False)
    if not sieger:
        return None
    return {"wert": "%s Büroklammern" % zt(best, 0), "detail": "In 60 Sekunden zu einer Kette verbunden.",
            "sieger": [_t(t) for t, _ in sieger]}


def _uhr():
    w = _ch_werte("minute", "schaetzen")
    if not w:
        return None
    best, sieger = _beste(_wert_kand(w, lambda v: abs(v - 60) if v > 0 else None))
    if not sieger:
        return None
    sek = sieger[0][1]
    wert = "Auf die Zehntelsekunde genau!" if best < 0.05 else "nur %s Sekunden daneben" % zt(best, 1)
    return {"wert": wert, "detail": "Mit geschlossenen Augen nach %s Sekunden hingesetzt." % zt(sek, 1),
            "sieger": [_t(t) for t, _ in sieger]}


def _mio():
    m = M.S.get("mio") or {}
    if not m.get("aufgedeckt"):
        return None
    st = M.MIO.berechne(m, _teams())
    kand = [(v.get("stufe") or 0, t, v) for t in _teams() for v in [st.get(t["id"]) or {}] if (v.get("stufe") or 0) > 0]
    best, sieger = _beste(kand, klein=False)
    if not sieger:
        return None
    n = len(m.get("plan") or [])
    v = sieger[0][1]
    if best >= n and n:
        wert, detail = "Alle %d Fragen richtig!" % n, "Ganz oben auf der Leiter – %s Punkte." % zt(v.get("punkte"), 0)
    else:
        wert = "%d von %d Fragen richtig" % (best, n)
        detail = "Bis zur %d. Stufe geklettert." % best
    return {"wert": wert, "detail": detail, "sieger": [_t(t) for t, _ in sieger]}


def _turm():
    w = _ch_werte("bau", "turm")
    if not w:
        return None
    best, sieger = _beste(_wert_kand(w, lambda v: v if v > 0 else None), klein=False)
    if not sieger:
        return None
    wert = ("%s Meter" % zt(best / 100.0, 2)) if best >= 100 else ("%s cm" % zt(best, 1))
    return {"wert": wert, "detail": "Frei stehend – und 10 Sekunden gehalten.", "sieger": [_t(t) for t, _ in sieger]}


def _ort():
    fo = sys.modules.get("folien")
    if not fo or not fo.tipps_zu():
        return None
    erste = [z for z in fo.tipps_liste() if z.get("richtig") and z.get("platz") == 1]
    if not erste:
        return None
    z = erste[0]
    return {"wert": "Als erstes Team richtig", "detail": "Schon nach Hinweis %s: «%s»" % (z.get("nach"), z.get("text", "")),
            "sieger": [{"nr": z.get("nr"), "name": z.get("name")}]}


FN = {"schaetz": _schaetz, "kette": _kette, "uhr": _uhr, "mio": _mio, "turm": _turm, "ort": _ort}


def alle(mit_aus=True):
    aus = A()["aus"]
    out = []
    for k in REIHE:
        try:
            d = FN[k]()
        except Exception as e:
            print("WARNUNG: Award «%s» konnte nicht berechnet werden (%s)." % (k, e), flush=True)
            d = None
        icon, titel = TITEL[k]
        e = {"id": k, "icon": icon, "titel": titel, "daten": bool(d), "an": k not in aus}
        if d:
            e.update(d)
        if d and (mit_aus or e["an"]):
            out.append(e)
        elif not d and mit_aus:
            out.append(e)
    return out


def sichtbar():
    return [a for a in alle(mit_aus=False) if a.get("daten") and a.get("an")]


# ------------------------------------------------------------------ Regie

def r_awards(b):
    a = A()
    if "aus" in b:
        k = b.get("aus")
        if k not in REIHE:
            raise M.Fehler("Unbekannter Award.")
        if b.get("an"):
            a["aus"] = [x for x in a["aus"] if x != k]
        elif k not in a["aus"]:
            a["aus"].append(k)
        return
    z = b.get("zeige")
    ids = [x["id"] for x in sichtbar()]
    if z not in ("intro", "alle") and z not in ids:
        raise M.Fehler("Dieser Award hat noch keine Daten oder ist ausgeschaltet.")
    a["zeige"] = z
    M.S["leinwand"].update(modus="awards", rangliste=False)


def r_weiter(b):
    a = A()
    ids = [x["id"] for x in sichtbar()]
    if not ids:
        raise M.Fehler("Noch keine Awards – es gibt noch keine Daten aus den Spielen.")
    z = a.get("zeige")
    if z == "alle":
        nxt = "alle"
    elif z in ids:
        p = ids.index(z)
        nxt = ids[p + 1] if p + 1 < len(ids) else "alle"
    else:
        nxt = ids[0]
    a["zeige"] = nxt
    M.S["leinwand"].update(modus="awards", rangliste=False)


# ------------------------------------------------------------------ Einbauen

def _anhaengen(url, datei):
    import os
    pfad = os.path.join(M.BASIS, datei)
    if url in M.SEITEN and os.path.isfile(pfad):
        with open(pfad, encoding="utf-8") as fh:
            extra = fh.read()
        html = M.SEITEN[url]
        if isinstance(html, bytes):
            html = html.decode("utf-8")
        i = html.rfind("</body>")
        M.SEITEN[url] = html[:i] + extra + html[i:] if i >= 0 else html + extra
        return True
    return False


def einbauen(modul):
    global M
    M = modul
    if "awards" not in M.LW_MODI:
        M.LW_MODI = tuple(M.LW_MODI) + ("awards",)

    alt_lw = M.sicht_leinwand
    def sicht_leinwand():
        out = alt_lw()
        if out.get("szene") == "awards":
            liste = sichtbar()
            z = A().get("zeige") or "intro"
            ids = [x["id"] for x in liste]
            if z not in ("intro", "alle") and z not in ids:
                z = "alle"
            out["awards"] = {"zeige": z, "liste": liste, "pos": ids.index(z) + 1 if z in ids else 0,
                             "anzahl": len(liste)}
        return out
    M.sicht_leinwand = sicht_leinwand

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        try:
            out["awards"] = {"zeige": A().get("zeige"), "liste": alle(),
                             "auf_leinwand": (M.S.get("leinwand") or {}).get("modus") == "awards"}
        except Exception as e:
            out["awards"] = {"fehler": str(e), "liste": []}
        return out
    M.sicht_regie = sicht_regie

    for name in ("reset_spiel", "reset_alles"):
        alt = M.REGIE_AKTIONEN.get(name)
        if alt:
            def neu_reset(b, _alt=alt):
                _alt(b)
                M.S["awards"] = {"zeige": None, "aus": []}
            M.REGIE_AKTIONEN[name] = neu_reset

    M.REGIE_AKTIONEN["awards"] = r_awards
    M.REGIE_AKTIONEN["awards_weiter"] = r_weiter

    # Reaktionen (Emojis) im Modus «Auto» auch während der Awards
    try:
        em = sys.modules.get("emoji")
        if em and hasattr(em, "aktiv") and hasattr(em, "modus"):
            alt_aktiv = em.aktiv
            def aktiv():
                return alt_aktiv() or (em.modus() == "auto" and (M.S.get("leinwand") or {}).get("modus") == "awards")
            em.aktiv = aktiv
    except Exception:
        pass

    teile = [d for u, d in (("/leinwand", "awards_leinwand.html"), ("/regie", "awards_regie.html")) if _anhaengen(u, d)]
    print("Awards: %s · Ansichten: %s" % (", ".join(TITEL[k][1] for k in REIHE), ", ".join(teile) or "noch keine"),
          flush=True)
