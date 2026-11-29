"""
finale.py - Das Finale: Startbonus, Becher-Flip, Publikums-Tipp, Preisschätzen und Siegerehrung.

Wird ganz am Ende des Regie-Teils von spiel.py eingebunden:
    import finale
    finale.einbauen(sys.modules[__name__])
und hängt sich dort in Zustand, Sichten und Aktionen ein. Inhalte stehen in finale.json.
Optional: qr_publikum.png (QR-Code zur Abstimmungsseite), seite_publikum.html,
finale_regie.html, finale_leinwand.html, finale_team.html (Ansichten),
sieger_regie.html, sieger_leinwand.html, sieger_team.html (Siegerehrung).

Wichtig: Der Finalstand (Summe) erscheint nie auf der Leinwand und nie auf den Team-Laptops,
nur in der Regie - bis zur Siegerehrung. Dort deckt die Regie in 4 Schritten auf:
  1 = Plätze 4 bis Ende, 2 = Platz 3, 3 = Platz 2, 4 = Platz 1.

Becher-Flip: Die Regie startet die Stoppuhr (Leinwand), danach klickt sie die Teams in der
Reihenfolge an, in der sie ins Ziel kommen. Die Zeit pro Team wird gespeichert.
"""

import base64
import json
import os
import re
import time

TEILE = ("start", "becher", "publikum", "preis", "ende", "sieger")
STANDARD_REGELN = {"bonus": [2, 1, 0], "becher": [3, 1, 0], "pub_punkt": 1,
                   "einsatz_min": 1, "einsatz_max": 5, "laeufer": 9}
INHALT = {"publikum": [], "preis": []}
QR = None
M = None   # spiel-Modul


class FinFehler(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.text = text
        self.status = status


def _kopie(x):
    return json.loads(json.dumps(x))


def _zahl(v):
    s = str(v).strip().replace("'", "").replace("’", "").replace(" ", "").replace(",", ".")
    s = re.sub(r"^(chf|fr\.?)", "", s, flags=re.I)
    x = float(s)
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError
    return int(x) if x == int(x) else round(x, 2)


# ------------------------------------------------------------------ Laden

def lade(basis):
    global QR
    pfad = os.path.join(basis, "finale.json")
    try:
        with open(pfad, encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: finale.json nicht gefunden - das Finale hat keine Fragen.", flush=True)
        d = {}
    except ValueError as e:
        print("FEHLER: finale.json ist kein gültiges JSON (%s)." % e, flush=True)
        d = {}
    pub = []
    for q in d.get("publikum") or []:
        if isinstance(q, dict) and q.get("frage") and q.get("a") and q.get("b"):
            pub.append({"frage": str(q["frage"]), "a": str(q["a"]), "b": str(q["b"])})
    preis = []
    for p in d.get("preis") or []:
        try:
            wert = _zahl(p.get("preis"))
        except (TypeError, ValueError, AttributeError):
            print("WARNUNG: Preis-Gegenstand ohne gültigen Preis übersprungen.", flush=True)
            continue
        preis.append({"name": str(p.get("name") or ""), "text": str(p.get("text") or ""), "preis": wert,
                      "quelle": str(p.get("quelle") or ""), "bild": str(p.get("bild") or "")})
    INHALT["publikum"], INHALT["preis"] = pub, preis
    q = os.path.join(basis, "qr_publikum.png")
    if os.path.isfile(q):
        with open(q, "rb") as fh:
            QR = "data:image/png;base64," + base64.b64encode(fh.read()).decode()


# ------------------------------------------------------------------ Zustand

def neuer_becher():
    return {"ziel": [], "start": None, "stop": None, "zeiten": {}}


def neu(regeln=None):
    return {"finalisten": [], "qual": [], "bestaetigt": False, "teil": "start",
            "becher": neuer_becher(),
            "pub": {"index": 0, "phase": "bereit", "stimmen": {}, "tipps": {}, "manuell": {}, "aufgeloest": []},
            "preis": {"index": 0, "phase": "bereit", "tipps": {}, "aufgeloest": []},
            "sieger": {"stufe": 0},
            "regeln": dict(_kopie(STANDARD_REGELN), **(regeln or {}))}


def importieren(d):
    F = neu()
    if not isinstance(d, dict):
        return F
    for k in ("finalisten", "qual"):
        if isinstance(d.get(k), list):
            F[k] = d[k]
    F["bestaetigt"] = bool(d.get("bestaetigt"))
    if d.get("teil") in TEILE:
        F["teil"] = d["teil"]
    for k in ("becher", "pub", "preis", "sieger"):
        if isinstance(d.get(k), dict):
            F[k].update(d[k])
    if not isinstance(F["becher"].get("zeiten"), dict):
        F["becher"]["zeiten"] = {}
    F["regeln"] = dict(_kopie(STANDARD_REGELN), **(d.get("regeln") or {}))
    return F


def F():
    if "fin" not in M.S or not isinstance(M.S["fin"], dict):
        M.S["fin"] = neu()
    G = M.S["fin"]
    b = G.setdefault("becher", neuer_becher())
    for k, v in neuer_becher().items():
        b.setdefault(k, v)
    s = G.setdefault("sieger", {"stufe": 0})
    if not isinstance(s, dict):
        G["sieger"] = {"stufe": 0}
    return G


def team(tid):
    return M.team_by_id(tid)


def _name(tid):
    t = team(tid)
    return t["name"] if t else "?"


def _nr(tid):
    t = team(tid)
    return t.get("nr") if t else None


# ------------------------------------------------------------------ Wertung

def pub_resultat(G, q):
    st = G["pub"]["stimmen"].get(str(q), {})
    a = sum(1 for v in st.values() if v == "a")
    b = sum(1 for v in st.values() if v == "b")
    man = G["pub"]["manuell"].get(str(q))
    if man in ("a", "b", "gleich"):
        sieger = man
    elif a + b == 0:
        sieger = None
    else:
        sieger = "a" if a > b else "b" if b > a else "gleich"
    n = a + b
    return {"a": a, "b": b, "anzahl": n, "pa": round(100.0 * a / n) if n else 0, "pb": round(100.0 * b / n) if n else 0,
            "sieger": sieger, "manuell": man in ("a", "b", "gleich")}


def preis_ranking(G, r):
    if not 0 <= r < len(INHALT["preis"]):
        return []
    soll = INHALT["preis"][r]["preis"]
    tipps = G["preis"]["tipps"].get(str(r), {})
    zeilen = []
    for tid in G["finalisten"]:
        t = tipps.get(tid)
        diff = round(abs(t["preis"] - soll), 2) if t else None
        zeilen.append({"team_id": tid, "nr": _nr(tid), "name": _name(tid), "preis": t["preis"] if t else None,
                       "einsatz": t["einsatz"] if t else 0, "diff": diff, "von_regie": bool(t and t.get("von_regie"))})
    alle = [z["diff"] for z in zeilen if z["diff"] is not None]
    for z in zeilen:
        if z["diff"] is None:
            z["rang"], z["punkte"] = None, 0
            continue
        z["rang"] = 1 + sum(1 for d in alle if d < z["diff"] - 1e-9)
        z["punkte"] = z["einsatz"] if z["rang"] == 1 else (0 if z["rang"] == 2 else -z["einsatz"])
    zeilen.sort(key=lambda z: (z["rang"] is None, z["rang"] or 0, z["nr"] or 0))
    return zeilen


def punkte(G=None):
    G = G or F()
    R = G["regeln"]
    p = {tid: {"bonus": 0, "becher": 0, "publikum": 0, "preis": 0} for tid in G["finalisten"]}
    for i, tid in enumerate(G["finalisten"]):
        p[tid]["bonus"] = R["bonus"][i] if i < len(R["bonus"]) else 0
    for i, tid in enumerate(G["becher"]["ziel"]):
        if tid in p:
            p[tid]["becher"] = R["becher"][i] if i < len(R["becher"]) else 0
    for q in G["pub"]["aufgeloest"]:
        s = pub_resultat(G, q)["sieger"]
        for tid in p:
            tip = G["pub"]["tipps"].get(str(q), {}).get(tid)
            if s == "gleich" or (s and tip == s):
                p[tid]["publikum"] += R["pub_punkt"]
    for r in G["preis"]["aufgeloest"]:
        for z in preis_ranking(G, r):
            if z["team_id"] in p:
                p[z["team_id"]]["preis"] += z["punkte"]
    for tid in p:
        p[tid]["total"] = sum(v for k, v in p[tid].items())
    return p


def endstand(G=None):
    """Platz 1-3 aus dem Finale (Gleichstand: besseres Team der Qualifikation), ab Platz 4 die Qualifikation."""
    G = G or F()
    p = punkte(G)
    fin = [{"team_id": tid, "nr": _nr(tid), "name": _name(tid), "punkte": p[tid]["total"], "qual_platz": i + 1,
            "teile": p[tid]} for i, tid in enumerate(G["finalisten"])]
    fin.sort(key=lambda z: (-z["punkte"], z["qual_platz"]))
    for i, z in enumerate(fin):
        z["platz"] = i + 1
    rest = []
    for q in G["qual"]:
        if q.get("team_id") in G["finalisten"] or not team(q.get("team_id")):
            continue
        rest.append({"team_id": q["team_id"], "nr": _nr(q["team_id"]), "name": _name(q["team_id"]),
                     "punkte": q.get("total"), "platz": len(fin) + len(rest) + 1, "qual_rang": q.get("rang")})
    return {"finale": fin, "rest": rest}


# ------------------------------------------------------------------ Siegerehrung

def _stufe(G):
    try:
        return max(0, min(4, int((G.get("sieger") or {}).get("stufe", 0))))
    except (TypeError, ValueError):
        return 0


def sichtbar(platz, stufe):
    """Ab welcher Stufe ein Platz aufgedeckt ist: Plätze 4+ bei 1, Platz 3 bei 2, Platz 2 bei 3, Platz 1 bei 4."""
    if platz is None:
        return False
    if platz >= 4:
        return stufe >= 1
    return stufe >= 5 - platz


def _personen(tid):
    t = team(tid)
    if not t:
        return []
    try:
        return [p["name"] for p in M.personen_liste(t) if p.get("name")]
    except Exception:
        return [x for x in [t.get("captain")] + list(t.get("personen") or []) if x]


def sieger_sicht(G=None):
    G = G or F()
    es = endstand(G)
    stufe = _stufe(G)
    alle = es["finale"] + es["rest"]
    plaetze = []
    for z in alle:
        if sichtbar(z["platz"], stufe):
            plaetze.append({"platz": z["platz"], "nr": z["nr"], "name": z["name"], "punkte": z["punkte"],
                            "finale": z["platz"] <= len(es["finale"]),
                            "personen": _personen(z["team_id"]) if z["platz"] <= 3 else []})
    return {"stufe": stufe, "anzahl": len(alle), "rest_n": len(es["rest"]), "plaetze": plaetze}


def mein_platz(G, tid):
    es = endstand(G)
    for z in es["finale"] + es["rest"]:
        if z["team_id"] == tid:
            return z
    return None


# ------------------------------------------------------------------ Sichten

def _becher_sicht(G):
    B = G["becher"]
    R = G["regeln"]["becher"]
    start = B.get("start")
    elapsed = round((B.get("stop") or time.time()) - start, 1) if start else None
    ziel = [{"team_id": t, "nr": _nr(t), "name": _name(t), "platz": i + 1, "punkte": R[i] if i < len(R) else 0,
             "zeit": (B.get("zeiten") or {}).get(t)} for i, t in enumerate(B["ziel"])]
    return {"ziel": ziel, "gestartet": bool(start), "laeuft": bool(start and not B.get("stop")), "elapsed": elapsed}


def _fortschritt(G):
    n = len(G["finalisten"])
    return {"becher": bool(n) and len(G["becher"]["ziel"]) >= n,
            "pub": len(G["pub"]["aufgeloest"]), "pub_n": len(INHALT["publikum"]),
            "preis": len(G["preis"]["aufgeloest"]), "preis_n": len(INHALT["preis"])}


def _pub_basis(G, mit_resultat):
    P = G["pub"]
    i = P["index"]
    q = INHALT["publikum"][i] if 0 <= i < len(INHALT["publikum"]) else None
    tipps_i = P["tipps"].get(str(i), {})
    out = {"index": i, "anzahl": len(INHALT["publikum"]), "phase": P["phase"], "frage": q,
           "stimmen": len(P["stimmen"].get(str(i), {})),
           "getippt": sum(1 for tid in G["finalisten"] if tid in tipps_i),
           "getippt_nr": [_nr(tid) for tid in G["finalisten"] if tid in tipps_i],
           "aufgeloest_n": len(P["aufgeloest"])}
    if P["phase"] in ("tipps", "resultat"):
        out["tipps"] = [{"nr": _nr(tid), "name": _name(tid), "wahl": tipps_i.get(tid)} for tid in G["finalisten"]]
    if mit_resultat or P["phase"] == "resultat":
        r = pub_resultat(G, i)
        out["resultat"] = r
        if P["phase"] == "resultat":
            for z in out.get("tipps") or []:
                z["punkt"] = r["sieger"] == "gleich" or (r["sieger"] is not None and z["wahl"] == r["sieger"])
    return out


def _preis_basis(G, regie):
    P = G["preis"]
    r = P["index"]
    it = INHALT["preis"][r] if 0 <= r < len(INHALT["preis"]) else None
    tipps_r = P["tipps"].get(str(r), {})
    out = {"index": r, "anzahl": len(INHALT["preis"]), "phase": P["phase"],
           "item": {"name": it["name"], "text": it["text"], "bild": it["bild"]} if it else None,
           "getippt": sum(1 for tid in G["finalisten"] if tid in tipps_r),
           "getippt_nr": [_nr(tid) for tid in G["finalisten"] if tid in tipps_r],
           "aufgeloest_n": len(P["aufgeloest"]),
           "einsatz_min": G["regeln"]["einsatz_min"], "einsatz_max": G["regeln"]["einsatz_max"]}
    if it and (regie or P["phase"] == "aufgeloest"):
        out["loesung"] = {"preis": it["preis"], "quelle": it["quelle"]}
    if P["phase"] in ("aufgedeckt", "aufgeloest") or regie:
        rk = preis_ranking(G, r)
        if P["phase"] != "aufgeloest" and not regie:
            rk = [{"nr": z["nr"], "name": z["name"], "preis": z["preis"], "einsatz": z["einsatz"]} for z in rk]
            rk.sort(key=lambda z: z["nr"] or 0)
        out["tipps"] = rk
    return out


def _finalisten(G):
    R = G["regeln"]
    return [{"team_id": tid, "nr": _nr(tid), "name": _name(tid), "qual_platz": i + 1,
             "bonus": R["bonus"][i] if i < len(R["bonus"]) else 0} for i, tid in enumerate(G["finalisten"])]


def sicht_leinwand():
    G = F()
    fin = _finalisten(G) if G["bestaetigt"] else []
    for f in fin:                      # Startbonus und Qualifikationsplatz bleiben auf der Leinwand geheim
        f.pop("bonus", None)
        f.pop("qual_platz", None)
    out = {"teil": G["teil"], "bestaetigt": G["bestaetigt"], "finalisten": fin,
           "regeln": {k: G["regeln"][k] for k in ("becher", "pub_punkt", "einsatz_min", "einsatz_max", "laeufer")},
           "qr": QR, "fortschritt": _fortschritt(G)}
    if G["teil"] == "becher":
        out["becher"] = _becher_sicht(G)
    elif G["teil"] == "publikum":
        out["pub"] = _pub_basis(G, False)
    elif G["teil"] == "preis":
        out["preis"] = _preis_basis(G, False)
    elif G["teil"] == "sieger" and G["bestaetigt"]:
        out["sieger"] = sieger_sicht(G)
    return out


def sicht_team(t):
    G = F()
    ist = G["bestaetigt"] and t["id"] in G["finalisten"]
    out = {"teil": G["teil"], "bestaetigt": G["bestaetigt"], "finalist": ist, "qr": QR,
           "finalisten": _finalisten(G) if G["bestaetigt"] else []}
    if G["teil"] == "sieger" and G["bestaetigt"]:       # Siegerehrung: für alle Teams, nicht nur Finalteams
        stufe = _stufe(G)
        z = mein_platz(G, t["id"])
        auf = bool(z) and sichtbar(z["platz"], stufe)
        out["sieger"] = {"stufe": stufe, "anzahl": len(G["qual"]) or len(M.S["teams"]),
                         "mein_platz": z["platz"] if auf else None, "punkte": z["punkte"] if auf else None,
                         "finale": ist}
        return out
    if not ist:
        return out
    if G["teil"] == "publikum":
        p = _pub_basis(G, False)
        p["mein_tipp"] = G["pub"]["tipps"].get(str(G["pub"]["index"]), {}).get(t["id"])
        out["pub"] = p
    elif G["teil"] == "preis":
        p = _preis_basis(G, False)
        mt = G["preis"]["tipps"].get(str(G["preis"]["index"]), {}).get(t["id"])
        p["mein_tipp"] = {"preis": mt["preis"], "einsatz": mt["einsatz"]} if mt else None
        if G["preis"]["phase"] == "aufgeloest":
            for z in preis_ranking(G, G["preis"]["index"]):
                if z["team_id"] == t["id"]:
                    p["mein_ergebnis"] = {"rang": z["rang"], "punkte": z["punkte"], "diff": z["diff"]}
        out["preis"] = p
    elif G["teil"] == "becher":
        R = G["regeln"]["becher"]
        if t["id"] in G["becher"]["ziel"]:
            i = G["becher"]["ziel"].index(t["id"])
            out["becher"] = {"platz": i + 1, "punkte": R[i] if i < len(R) else 0}
    return out


def sicht_regie():
    G = F()
    rl = M.rangliste()
    vorschlag = [r["id"] for r in rl[:3]]
    gleich = len(rl) > 3 and rl[2]["total"] == rl[3]["total"]
    fp = _fortschritt(G)
    return {"teil": G["teil"], "bestaetigt": G["bestaetigt"], "finalisten": _finalisten(G),
            "vorschlag": [{"team_id": r["id"], "nr": r["nr"], "name": r["name"], "total": r["total"], "rang": r["rang"]}
                          for r in rl[:4]],
            "gleichstand_platz3": gleich, "regeln": G["regeln"],
            "becher": _becher_sicht(G),
            "pub": dict(_pub_basis(G, True), alle=INHALT["publikum"], aufgeloest=G["pub"]["aufgeloest"],
                        tipps_roh=G["pub"]["tipps"].get(str(G["pub"]["index"]), {}),
                        manuell=G["pub"]["manuell"].get(str(G["pub"]["index"]))),
            "preis": dict(_preis_basis(G, True), alle=INHALT["preis"], aufgeloest=G["preis"]["aufgeloest"]),
            "punkte": punkte(G), "endstand": endstand(G), "qr": QR, "hat_vorschlag": vorschlag,
            "sieger": {"stufe": _stufe(G)},
            "fertig": bool(fp["becher"]) and fp["pub"] >= fp["pub_n"] and fp["preis"] >= fp["preis_n"]}


# ------------------------------------------------------------------ Team-Aktionen

def _finalist(b):
    t = M.eigenes_team(b)
    G = F()
    if not (G["bestaetigt"] and t["id"] in G["finalisten"]):
        raise FinFehler("Ihr seid nicht im Finale.", 403)
    return t, G


def t_tipp(b, ip):
    t, G = _finalist(b)
    if G["teil"] != "publikum" or G["pub"]["phase"] != "offen":
        raise FinFehler("Tippen ist gerade nicht möglich.", 409)
    if b.get("wahl") not in ("a", "b"):
        raise FinFehler("Bitte A oder B wählen.")
    G["pub"]["tipps"].setdefault(str(G["pub"]["index"]), {})[t["id"]] = b["wahl"]
    return {"ok": True}, True


def t_preis(b, ip):
    t, G = _finalist(b)
    if G["teil"] != "preis" or G["preis"]["phase"] != "offen":
        raise FinFehler("Tippen ist gerade nicht möglich.", 409)
    G["preis"]["tipps"].setdefault(str(G["preis"]["index"]), {})[t["id"]] = _preis_eintrag(G, b, False)
    return {"ok": True}, True


def _preis_eintrag(G, b, von_regie):
    R = G["regeln"]
    try:
        e = int(float(str(b.get("einsatz")).replace(",", ".")))
    except (TypeError, ValueError):
        raise FinFehler("Bitte einen Einsatz wählen.")
    if not R["einsatz_min"] <= e <= R["einsatz_max"]:
        raise FinFehler("Der Einsatz muss zwischen %d und %d Punkten liegen." % (R["einsatz_min"], R["einsatz_max"]))
    try:
        p = _zahl(b.get("preis"))
    except (TypeError, ValueError):
        raise FinFehler("Bitte einen gültigen Preis eingeben, z. B. 49.90.")
    if p < 0 or p > 1000000:
        raise FinFehler("Dieser Preis ist nicht möglich.")
    return {"preis": p, "einsatz": e, "zeit": time.time(), "von_regie": von_regie}


def t_pub_stand(b, ip):
    """Publikums-Seite: aktuelle Frage. Läuft ohne Login."""
    G = F()
    P = G["pub"]
    i = P["index"]
    aktiv = G["teil"] == "publikum" and P["phase"] == "offen" and 0 <= i < len(INHALT["publikum"])
    voter = str(b.get("voter") or "")[:40]
    out = {"aktiv": aktiv, "index": i, "anzahl": len(INHALT["publikum"]), "phase": P["phase"] if G["teil"] == "publikum" else "warten"}
    if aktiv:
        out["frage"] = INHALT["publikum"][i]
        out["meine"] = P["stimmen"].get(str(i), {}).get(voter)
    return out, False


def t_pub_stimme(b, ip):
    G = F()
    P = G["pub"]
    i = P["index"]
    if not (G["teil"] == "publikum" and P["phase"] == "offen"):
        raise FinFehler("Die Abstimmung ist gerade geschlossen.", 409)
    voter = str(b.get("voter") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", voter):
        raise FinFehler("Ungültige Anfrage. Bitte die Seite neu laden.")
    if b.get("wahl") not in ("a", "b"):
        raise FinFehler("Bitte A oder B wählen.")
    st = P["stimmen"].setdefault(str(i), {})
    if voter not in st and len(st) >= 2000:
        raise FinFehler("Zu viele Stimmen.", 429)
    st[voter] = b["wahl"]
    return {"ok": True}, True


# ------------------------------------------------------------------ Regie-Aktionen

def _lw():
    M.S["leinwand"].update(modus="finale", rangliste=False)


def r_vorschlag(b):
    G = F()
    if G["bestaetigt"]:
        raise FinFehler("Die Finalteams sind schon bestätigt. Zuerst «Finale zurücksetzen».")
    G["finalisten"] = [r["id"] for r in M.rangliste()[:3]]


def r_setzen(b):
    G = F()
    if G["bestaetigt"]:
        raise FinFehler("Die Finalteams sind schon bestätigt. Zuerst «Finale zurücksetzen».")
    try:
        platz = int(b.get("platz"))
    except (TypeError, ValueError):
        raise FinFehler("Ungültiger Platz.")
    if not 0 <= platz <= 2:
        raise FinFehler("Platz 1 bis 3.")
    tid = b.get("team_id")
    if not team(tid):
        raise FinFehler("Unbekanntes Team.")
    fin = list(G["finalisten"]) + [None] * (3 - len(G["finalisten"]))
    if tid in fin:
        j = fin.index(tid)
        fin[j], fin[platz] = fin[platz], fin[j]
    else:
        fin[platz] = tid
    G["finalisten"] = [x for x in fin if x]


def r_bestaetigen(b):
    G = F()
    if len(G["finalisten"]) != 3 or len(set(G["finalisten"])) != 3:
        raise FinFehler("Bitte genau drei verschiedene Finalteams wählen.")
    G["bestaetigt"] = True
    G["qual"] = [{"team_id": r["id"], "total": r["total"], "rang": r["rang"]} for r in M.rangliste()]
    G["teil"] = "start"
    G["sieger"] = {"stufe": 0}
    _lw()


def r_teil(b):
    G = F()
    teil = b.get("teil")
    if teil not in TEILE:
        raise FinFehler("Unbekannter Teil.")
    if teil != "start" and not G["bestaetigt"]:
        raise FinFehler("Zuerst die Finalteams bestätigen.")
    G["teil"] = teil
    _lw()


def r_sieger(b):
    """Siegerehrung: Stufe 0 = Titel, 1 = Plätze 4+, 2 = Platz 3, 3 = Platz 2, 4 = Platz 1."""
    G = F()
    if not G["bestaetigt"]:
        raise FinFehler("Zuerst die Finalteams bestätigen.")
    try:
        s = int(b.get("stufe"))
    except (TypeError, ValueError):
        raise FinFehler("Ungültiger Schritt.")
    if not 0 <= s <= 4:
        raise FinFehler("Schritt 0 bis 4.")
    G["sieger"] = {"stufe": s}
    G["teil"] = "sieger"
    _lw()


def r_becher_start(b):
    G = F()
    if not G["bestaetigt"]:
        raise FinFehler("Zuerst die Finalteams bestätigen.")
    B = G["becher"]
    if B["ziel"] or B.get("start"):
        raise FinFehler("Der Becher-Flip wurde schon gestartet. Für einen neuen Versuch zuerst «Becher-Flip neu».")
    B["start"], B["stop"], B["zeiten"] = time.time(), None, {}
    G["teil"] = "becher"
    _lw()


def r_becher_ziel(b):
    G = F()
    B = G["becher"]
    tid = b.get("team_id")
    if tid not in G["finalisten"]:
        raise FinFehler("Dieses Team ist nicht im Finale.")
    if tid in B["ziel"]:
        raise FinFehler("Dieses Team ist schon im Ziel.")
    jetzt = time.time()
    B["ziel"].append(tid)
    if B.get("start"):
        B["zeiten"][tid] = round(jetzt - B["start"], 1)
        if len(B["ziel"]) >= len(G["finalisten"]):
            B["stop"] = jetzt
    G["teil"] = "becher"
    _lw()


def r_becher_rueckgaengig(b):
    B = F()["becher"]
    if not B["ziel"]:
        raise FinFehler("Noch kein Team im Ziel.")
    tid = B["ziel"].pop()
    B["zeiten"].pop(tid, None)
    B["stop"] = None


def r_becher_reset(b):
    F()["becher"] = neuer_becher()


def _pub_index_setzen(G, i):
    if not 0 <= i < len(INHALT["publikum"]):
        raise FinFehler("Diese Frage gibt es nicht.")
    G["pub"]["index"] = i
    G["pub"]["phase"] = "resultat" if i in G["pub"]["aufgeloest"] else "bereit"


def r_pub_frage(b):
    G = F()
    if G["pub"]["phase"] in ("offen", "tipps"):
        raise FinFehler("Zuerst die laufende Frage auflösen.")
    try:
        _pub_index_setzen(G, int(b.get("index")))
    except (TypeError, ValueError):
        raise FinFehler("Ungültige Frage.")
    G["teil"] = "publikum"
    _lw()


def r_pub_oeffnen(b):
    G = F()
    if not G["bestaetigt"]:
        raise FinFehler("Zuerst die Finalteams bestätigen.")
    if not INHALT["publikum"]:
        raise FinFehler("In finale.json gibt es keine Publikums-Fragen.")
    if G["pub"]["phase"] != "bereit":
        raise FinFehler("Diese Frage ist schon offen oder aufgelöst.")
    G["pub"]["phase"], G["teil"] = "offen", "publikum"
    _lw()


def r_pub_tipps(b):
    G = F()
    if G["pub"]["phase"] != "offen":
        raise FinFehler("Die Frage ist nicht offen.")
    G["pub"]["phase"] = "tipps"
    _lw()


def r_pub_aufloesen(b):
    G = F()
    if G["pub"]["phase"] not in ("offen", "tipps"):
        raise FinFehler("Diese Frage kann jetzt nicht aufgelöst werden.")
    i = G["pub"]["index"]
    if pub_resultat(G, i)["sieger"] is None:
        raise FinFehler("Noch keine Stimmen. Resultat per Handzeichen unten von Hand setzen.")
    G["pub"]["phase"] = "resultat"
    if i not in G["pub"]["aufgeloest"]:
        G["pub"]["aufgeloest"].append(i)
    _lw()


def r_pub_zuruecknehmen(b):
    G = F()
    i = G["pub"]["index"]
    if i in G["pub"]["aufgeloest"]:
        G["pub"]["aufgeloest"].remove(i)
    G["pub"]["phase"] = "tipps"


def r_pub_naechste(b):
    G = F()
    if G["pub"]["phase"] != "resultat":
        raise FinFehler("Zuerst die aktuelle Frage auflösen.")
    i = G["pub"]["index"] + 1
    if i >= len(INHALT["publikum"]):
        raise FinFehler("Das war die letzte Frage. Weiter mit dem Preisschätzen.")
    _pub_index_setzen(G, i)
    _lw()


def r_pub_manuell(b):
    G = F()
    w = b.get("wahl")
    key = str(G["pub"]["index"])
    if w in (None, "", "auto"):
        G["pub"]["manuell"].pop(key, None)
    elif w in ("a", "b", "gleich"):
        G["pub"]["manuell"][key] = w
    else:
        raise FinFehler("Ungültige Wahl.")


def r_pub_tipp_setzen(b):
    G = F()
    tid, w = b.get("team_id"), b.get("wahl")
    if tid not in G["finalisten"]:
        raise FinFehler("Dieses Team ist nicht im Finale.")
    tipps = G["pub"]["tipps"].setdefault(str(G["pub"]["index"]), {})
    if w in (None, ""):
        tipps.pop(tid, None)
    elif w in ("a", "b"):
        tipps[tid] = w
    else:
        raise FinFehler("Ungültige Wahl.")


def _preis_index_setzen(G, r):
    if not 0 <= r < len(INHALT["preis"]):
        raise FinFehler("Diese Runde gibt es nicht.")
    G["preis"]["index"] = r
    G["preis"]["phase"] = "aufgeloest" if r in G["preis"]["aufgeloest"] else "bereit"


def r_preis_runde(b):
    G = F()
    if G["preis"]["phase"] in ("offen", "aufgedeckt"):
        raise FinFehler("Zuerst die laufende Runde auflösen.")
    try:
        _preis_index_setzen(G, int(b.get("index")))
    except (TypeError, ValueError):
        raise FinFehler("Ungültige Runde.")
    G["teil"] = "preis"
    _lw()


def r_preis_oeffnen(b):
    G = F()
    if not G["bestaetigt"]:
        raise FinFehler("Zuerst die Finalteams bestätigen.")
    if not INHALT["preis"]:
        raise FinFehler("In finale.json gibt es keine Gegenstände.")
    if G["preis"]["phase"] != "bereit":
        raise FinFehler("Diese Runde ist schon offen oder aufgelöst.")
    G["preis"]["phase"], G["teil"] = "offen", "preis"
    _lw()


def r_preis_aufdecken(b):
    G = F()
    if G["preis"]["phase"] != "offen":
        raise FinFehler("Die Runde ist nicht offen.")
    G["preis"]["phase"] = "aufgedeckt"
    _lw()


def r_preis_aufloesen(b):
    G = F()
    if G["preis"]["phase"] not in ("offen", "aufgedeckt"):
        raise FinFehler("Diese Runde kann jetzt nicht aufgelöst werden.")
    r = G["preis"]["index"]
    G["preis"]["phase"] = "aufgeloest"
    if r not in G["preis"]["aufgeloest"]:
        G["preis"]["aufgeloest"].append(r)
    _lw()


def r_preis_zuruecknehmen(b):
    G = F()
    r = G["preis"]["index"]
    if r in G["preis"]["aufgeloest"]:
        G["preis"]["aufgeloest"].remove(r)
    G["preis"]["phase"] = "aufgedeckt"


def r_preis_naechste(b):
    G = F()
    if G["preis"]["phase"] != "aufgeloest":
        raise FinFehler("Zuerst die aktuelle Runde auflösen.")
    r = G["preis"]["index"] + 1
    if r >= len(INHALT["preis"]):
        raise FinFehler("Das war die letzte Runde.")
    _preis_index_setzen(G, r)
    _lw()


def r_preis_setzen(b):
    G = F()
    tid = b.get("team_id")
    if tid not in G["finalisten"]:
        raise FinFehler("Dieses Team ist nicht im Finale.")
    tipps = G["preis"]["tipps"].setdefault(str(G["preis"]["index"]), {})
    if b.get("preis") in (None, ""):
        tipps.pop(tid, None)
        return
    tipps[tid] = _preis_eintrag(G, b, True)


def r_regeln(b):
    G = F()
    neu_r = b.get("regeln") or {}
    R = dict(G["regeln"])
    for k in ("bonus", "becher"):
        if k in neu_r:
            v = neu_r[k]
            if isinstance(v, str):
                v = [x for x in re.split(r"[,;\s]+", v) if x]
            try:
                v = [int(float(x)) for x in v]
            except (TypeError, ValueError):
                raise FinFehler("«%s»: bitte drei Zahlen, mit Komma getrennt." % k)
            if len(v) != 3 or any(abs(x) > 100 for x in v):
                raise FinFehler("«%s»: genau drei Zahlen." % k)
            R[k] = v
    for k, lo, hi in (("pub_punkt", 0, 20), ("einsatz_min", 0, 50), ("einsatz_max", 1, 50), ("laeufer", 1, 20)):
        if k in neu_r:
            try:
                v = int(float(neu_r[k]))
            except (TypeError, ValueError):
                raise FinFehler("Ungültiger Wert bei «%s»." % k)
            if not lo <= v <= hi:
                raise FinFehler("«%s» muss zwischen %d und %d liegen." % (k, lo, hi))
            R[k] = v
    if R["einsatz_min"] > R["einsatz_max"]:
        raise FinFehler("Der kleinste Einsatz ist grösser als der grösste.")
    G["regeln"] = R


def r_reset(b):
    M.S["fin"] = neu(F()["regeln"])


TEAM = {"fin_tipp": t_tipp, "fin_preis": t_preis, "pub_stand": t_pub_stand, "pub_stimme": t_pub_stimme}
REGIE = {"vorschlag": r_vorschlag, "setzen": r_setzen, "bestaetigen": r_bestaetigen, "teil": r_teil,
         "sieger": r_sieger, "becher_start": r_becher_start,
         "becher_ziel": r_becher_ziel, "becher_rueckgaengig": r_becher_rueckgaengig, "becher_reset": r_becher_reset,
         "pub_frage": r_pub_frage, "pub_oeffnen": r_pub_oeffnen, "pub_tipps": r_pub_tipps,
         "pub_aufloesen": r_pub_aufloesen, "pub_zuruecknehmen": r_pub_zuruecknehmen, "pub_naechste": r_pub_naechste,
         "pub_manuell": r_pub_manuell, "pub_tipp_setzen": r_pub_tipp_setzen,
         "preis_runde": r_preis_runde, "preis_oeffnen": r_preis_oeffnen, "preis_aufdecken": r_preis_aufdecken,
         "preis_aufloesen": r_preis_aufloesen, "preis_zuruecknehmen": r_preis_zuruecknehmen,
         "preis_naechste": r_preis_naechste, "preis_setzen": r_preis_setzen, "regeln": r_regeln, "reset": r_reset}


# ------------------------------------------------------------------ Einbauen

def _fehler_um(fn):
    def w(*a):
        try:
            return fn(*a)
        except FinFehler as e:
            raise M.Fehler(e.text, e.status)
    return w


def _anhaengen(pfad_url, datei):
    pfad = os.path.join(M.BASIS, datei)
    if pfad_url in M.SEITEN and os.path.isfile(pfad):
        with open(pfad, encoding="utf-8") as fh:
            extra = fh.read()
        html = M.SEITEN[pfad_url]
        i = html.rfind("</body>")
        M.SEITEN[pfad_url] = html[:i] + extra + html[i:] if i >= 0 else html + extra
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
        z["fin"] = neu()
        return z
    M.neuer_zustand = neuer_zustand

    alt_import = M.r_import
    def r_import(b):
        alt_import(b)
        M.S["fin"] = importieren((b.get("daten") or {}).get("fin"))
    M.r_import = r_import
    M.REGIE_AKTIONEN["import"] = r_import

    alt_reset = M.r_reset_spiel
    def r_reset_spiel(b):
        regeln = F()["regeln"]
        alt_reset(b)
        M.S["fin"] = neu(regeln)
    M.r_reset_spiel = r_reset_spiel
    M.REGIE_AKTIONEN["reset_spiel"] = r_reset_spiel

    alt_loeschen = M.team_daten_loeschen
    def team_daten_loeschen(tid):
        alt_loeschen(tid)
        G = F()
        if tid in G["finalisten"]:
            M.S["fin"] = neu(G["regeln"])
    M.team_daten_loeschen = team_daten_loeschen

    if "finale" not in M.LW_MODI:
        M.LW_MODI = tuple(M.LW_MODI) + ("finale",)

    alt_team = M.sicht_team
    def sicht_team(t):
        out = alt_team(t)
        if M.szene() == "finale":
            out["szene"] = "finale"
            out["fin"] = sicht_team_f(t)
        return out
    M.sicht_team = sicht_team

    alt_lw = M.sicht_leinwand
    def sicht_leinwand():
        out = alt_lw()
        if out.get("szene") == "finale":
            out["fin"] = sicht_leinwand_f()
        if out.get("rangliste_key") == "finale":      # Finalstand nie auf der Leinwand (nur Siegerehrung)
            out["rangliste_verdeckt"], out["rangliste"] = True, []
        return out
    M.sicht_leinwand = sicht_leinwand

    alt_regie = M.sicht_regie
    def sicht_regie():
        out = alt_regie()
        out["fin"] = sicht_regie_f()
        return out
    M.sicht_regie = sicht_regie

    for k, fn in TEAM.items():
        M.TEAM_AKTIONEN[k] = _fehler_um(fn)
    for k, fn in REGIE.items():
        M.REGIE_AKTIONEN["fin_" + k] = _fehler_um(fn)

    teile = [d for u, d in (("/regie", "finale_regie.html"), ("/leinwand", "finale_leinwand.html"),
                             ("/", "finale_team.html"), ("/regie", "sieger_regie.html"),
                             ("/leinwand", "sieger_leinwand.html"), ("/", "sieger_team.html")) if _anhaengen(u, d)]
    if os.path.isfile(os.path.join(M.BASIS, "seite_publikum.html")):
        M.SEITEN["/publikum"] = M.seite("seite_publikum.html")
        teile.append("seite_publikum.html")
    print("Finale: %d Publikums-Fragen, %d Gegenstände, QR-Code %s, Ansichten: %s"
          % (len(INHALT["publikum"]), len(INHALT["preis"]), "ja" if QR else "fehlt",
             ", ".join(teile) or "noch keine"), flush=True)


sicht_team_f, sicht_leinwand_f, sicht_regie_f = sicht_team, sicht_leinwand, sicht_regie

_einbauen_ohne_folien = einbauen
def einbauen(modul):
    _einbauen_ohne_folien(modul)
    try:
        import folien
        folien.einbauen(modul)
    except Exception as e:
        print("FEHLER: folien.py konnte nicht geladen werden (%s)." % e, flush=True)

