#!/usr/bin/env python3
"""
spiel.py - Quiz-Server: Schätz-Börse und Punkte für weitere Spiele.
Nur Python-Standardbibliothek (Python 3.7+). Braucht fragen.json im selben Ordner.

Start lokal:  python spiel.py            (Port 8080)
              python spiel.py 8081       (anderer Port)
Cloud:        Port aus der Umgebungsvariable PORT (Render setzt sie selbst)
Passwort:     Umgebungsvariable REGIE_KEY

Ansichten:
  /                  Teams (Anmeldung mit dem gemeinsamen Spiel-Code)
  /regie?key=...     Regie
  /punkte?key=...    Punkte-Eingabe für die Moderation (Handy)
  /leinwand?lw=...   Leinwand (Link steht in der Regie unter "Teams & Links")
"""

import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASIS = os.path.dirname(os.path.abspath(__file__))
if os.environ.get("PORT"):
    PORT = int(os.environ["PORT"])
elif len(sys.argv) > 1 and sys.argv[1].isdigit():
    PORT = int(sys.argv[1])
else:
    PORT = 8080

REGIE_KEY = os.environ.get("REGIE_KEY", "")
LW_KEY = hashlib.sha256(("leinwand:" + REGIE_KEY).encode()).hexdigest()[:12]
BOOT = uuid.uuid4().hex[:8]
ONLINE_SEK = 8.0

SPIELE = [("millionaer", "Millionär"), ("minute", "Perfekte Minute"), ("bau", "Bau-Challenge"),
          ("finale", "Finale"), ("korrektur", "Korrektur")]
SPIEL_KEYS = [k for k, _ in SPIELE]

STANDARD_REGELN = {
    "punkte_max": 3,          # Punkte bei (fast) genauem Treffer
    "toleranz_prozent": 50,   # Zahlen: ab dieser Abweichung 0 Punkte
    "toleranz_jahre": 30,     # Jahreszahlen: ab dieser Abweichung 0 Punkte
    "jetons": 3,              # Jetons pro Team
    "jeton_faktor": 2,        # Jeton multipliziert die Punkte
    "antwortzeit": 45,        # Sekunden pro Frage
    "min_pro_frage": 1.5,     # Zeitplanung
    "einfuehrung_min": 1.5,
    "zielzeit_min": 15,
    "zeige_antwortzahl": True,  # Leinwand: "x von y Teams haben geantwortet"
}
REGEL_GRENZEN = {
    "punkte_max": (1, 10, int), "toleranz_prozent": (1, 1000, float), "toleranz_jahre": (1, 500, float),
    "jetons": (0, 20, int), "jeton_faktor": (1, 5, int), "antwortzeit": (10, 600, int),
    "min_pro_frage": (0.25, 10, float), "einfuehrung_min": (0, 60, float), "zielzeit_min": (1, 180, float),
}


class Fehler(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.text = text
        self.status = status


# ------------------------------------------------------------------ Fragen

def lade_fragen():
    pfad = os.path.join(BASIS, "fragen.json")
    try:
        with open(pfad, encoding="utf-8") as fh:
            daten = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: fragen.json nicht gefunden - der Fragenkatalog ist leer.", flush=True)
        return []
    liste = daten.get("fragen", []) if isinstance(daten, dict) else daten
    aus, ids = [], set()
    for i, q in enumerate(liste):
        try:
            loesung = float(q["loesung"])
        except (KeyError, TypeError, ValueError):
            print("WARNUNG: Frage %d ohne gueltige Loesung uebersprungen." % (i + 1), flush=True)
            continue
        fid = str(q.get("id") or "f%d" % (i + 1))
        while fid in ids:
            fid += "_x"
        ids.add(fid)
        typ = "jahr" if str(q.get("typ", "zahl")).lower().startswith("j") else "zahl"
        aus.append({
            "id": fid, "typ": typ, "thema": q.get("thema", ""), "schwierigkeit": q.get("schwierigkeit", ""),
            "frage": q.get("frage", ""), "loesung": loesung, "einheit": q.get("einheit", ""),
            "anzeige": q.get("anzeige", "") or "", "info": q.get("info", "") or "",
            "pruefen": q.get("pruefen", "") or "", "vorschlag": q.get("vorschlag"),
        })
    return aus


FRAGEN = lade_fragen()
FMAP = {f["id"]: f for f in FRAGEN}


def code_aus_key():
    h = int(hashlib.sha256(("spielcode:" + REGIE_KEY).encode()).hexdigest(), 16)
    return str(1000 + h % 9000)


def vorschlag_listen():
    plan = sorted([f for f in FRAGEN if isinstance(f.get("vorschlag"), int)], key=lambda f: f["vorschlag"])
    reserve = [f["id"] for f in FRAGEN if f.get("vorschlag") == "R"]
    return [f["id"] for f in plan], reserve


def neues_spiel():
    return {"phase": "bereit", "index": 0, "deadline": None, "aufgedeckt": []}


def neuer_zustand():
    plan, reserve = vorschlag_listen()
    return {
        "version": 1, "frisch": True, "spielcode": code_aus_key(), "anmeldung_offen": True, "max_teams": 9,
        "teams": [], "plan": plan, "reserve": reserve, "regeln": dict(STANDARD_REGELN),
        "spiel": neues_spiel(), "antworten": {}, "manuell": {},
        "leinwand": {"modus": "lobby", "rangliste": False, "text": ""},
    }


LOCK = threading.RLock()
COND = threading.Condition(LOCK)
S = neuer_zustand()
ZULETZT = {}
FEHLVERSUCHE = {}


def geaendert():
    S["version"] += 1
    S["frisch"] = False
    COND.notify_all()


# ------------------------------------------------------------------ Hilfen

def online(kennung):
    return time.time() - ZULETZT.get(kennung, 0) < ONLINE_SEK


def aktuelle_fid():
    sp = S["spiel"]
    if sp["phase"] == "ende":
        return None
    if 0 <= sp["index"] < len(S["plan"]):
        return S["plan"][sp["index"]]
    return None


def rest():
    sp = S["spiel"]
    if sp["phase"] == "frage" and sp["deadline"]:
        return max(0.0, sp["deadline"] - time.time())
    return None


def pruefe_zeit():
    sp = S["spiel"]
    if sp["phase"] == "frage" and sp["deadline"] and time.time() > sp["deadline"] + 1.0:
        sp["phase"] = "zu"
        geaendert()


def team_by_token(token):
    if not token:
        return None
    for t in S["teams"]:
        if hmac.compare_digest(t["token"], str(token)):
            return t
    return None


def team_by_id(tid):
    for t in S["teams"]:
        if t["id"] == tid:
            return t
    return None


def basis_punkte(f, wert, R):
    if wert is None:
        return 0, None
    P = int(R["punkte_max"])
    sol = f["loesung"]
    if f["typ"] == "jahr":
        abw = abs(wert - sol)
        T = float(R["toleranz_jahre"])
    else:
        abw = abs(wert - sol) / abs(sol) * 100 if sol else abs(wert) * 100
        T = float(R["toleranz_prozent"])
    x = abw / T
    if x >= 1:
        return 0, abw
    return max(1, int(math.floor(P * (1 - x) + 0.5))), abw


def ergebnis(fid, tid):
    f = FMAP.get(fid)
    a = S["antworten"].get(fid, {}).get(tid)
    if not f or not a:
        return None
    b, abw = basis_punkte(f, a.get("wert"), S["regeln"])
    mult = int(S["regeln"]["jeton_faktor"]) if a.get("jeton") else 1
    return {"wert": a.get("wert"), "jeton": bool(a.get("jeton")), "abw": abw, "basis": b,
            "punkte": b * mult, "von_regie": bool(a.get("von_regie"))}


def schaetz_punkte(tid):
    return sum((ergebnis(fid, tid) or {}).get("punkte", 0) for fid in S["spiel"]["aufgedeckt"])


def jetons_benutzt(tid, ausser=None):
    n = 0
    for fid, antw in S["antworten"].items():
        if fid == ausser:
            continue
        a = antw.get(tid)
        if a and a.get("jeton"):
            n += 1
    return n


def zahl(v):
    if isinstance(v, bool):
        raise ValueError
    x = float(v)
    if not math.isfinite(x):
        raise ValueError
    return int(x) if x == int(x) else x


def punkte_tabelle():
    rows = []
    for nr, t in enumerate(S["teams"], 1):
        man = S["manuell"].get(t["id"], {})
        teile = {"schaetz": schaetz_punkte(t["id"])}
        for k in SPIEL_KEYS:
            teile[k] = man.get(k, 0) or 0
        rows.append({"id": t["id"], "nr": nr, "name": t["name"], "teile": teile, "total": zahl(sum(teile.values()))})
    return rows


def rangliste():
    rows = sorted(punkte_tabelle(), key=lambda r: -r["total"])
    rang, vorher = 0, None
    for i, r in enumerate(rows, 1):
        if r["total"] != vorher:
            rang, vorher = i, r["total"]
        r["rang"] = rang
    return rows


def saeubern(name):
    name = re.sub(r"[\x00-\x1f\x7f]", " ", str(name or ""))
    return re.sub(r"\s+", " ", name).strip()


# ------------------------------------------------------------------ Sichten

def frage_oeffentlich(f, fid, mit_loesung):
    sp = S["spiel"]
    fr = {"id": fid, "nr": sp["index"] + 1, "anzahl": len(S["plan"]), "text": f["frage"],
          "einheit": f["einheit"], "typ": f["typ"]}
    if mit_loesung:
        fr["loesung"] = f["loesung"]
        fr["loesung_anzeige"] = f["anzeige"]
    return fr


def sicht_team(t):
    pruefe_zeit()
    sp, R = S["spiel"], S["regeln"]
    fid = aktuelle_fid()
    f = FMAP.get(fid) if fid else None
    benutzt = jetons_benutzt(t["id"])
    out = {"team": {"id": t["id"], "name": t["name"]}, "phase": sp["phase"], "jetons_max": R["jetons"],
           "jetons_rest": max(0, R["jetons"] - benutzt), "jeton_faktor": R["jeton_faktor"],
           "punkte": schaetz_punkte(t["id"]), "frage": None, "antwort": None, "ergebnis": None, "rest": None}
    if f and sp["phase"] in ("frage", "zu", "aufgeloest"):
        out["frage"] = frage_oeffentlich(f, fid, sp["phase"] == "aufgeloest")
        a = S["antworten"].get(fid, {}).get(t["id"])
        if a:
            out["antwort"] = {"wert": a["wert"], "jeton": bool(a.get("jeton"))}
        if sp["phase"] == "aufgeloest":
            out["ergebnis"] = ergebnis(fid, t["id"])
        out["rest"] = rest()
    return out


def sicht_leinwand():
    pruefe_zeit()
    sp, R, lw = S["spiel"], S["regeln"], S["leinwand"]
    out = {"modus": lw["modus"], "text": lw["text"], "phase": sp["phase"],
           "teams": [{"id": t["id"], "name": t["name"]} for t in S["teams"]],
           "anmeldung_offen": S["anmeldung_offen"], "spielcode": None, "frage": None, "rest": None,
           "beantwortet": None, "ergebnisse": None, "rangliste": None, "anzahl": len(S["plan"]),
           "nr": sp["index"] + 1, "erste": sp["index"] == 0 and not sp["aufgedeckt"],
           "regeln": {"punkte_max": R["punkte_max"], "jetons": R["jetons"], "jeton_faktor": R["jeton_faktor"],
                      "toleranz_prozent": R["toleranz_prozent"], "toleranz_jahre": R["toleranz_jahre"],
                      "antwortzeit": R["antwortzeit"]}}
    if lw["modus"] == "lobby" and S["anmeldung_offen"]:
        out["spielcode"] = S["spielcode"]
    fid = aktuelle_fid()
    f = FMAP.get(fid) if fid else None
    if f and sp["phase"] in ("frage", "zu", "aufgeloest"):
        out["frage"] = frage_oeffentlich(f, fid, sp["phase"] == "aufgeloest")
        out["rest"] = rest()
        if R["zeige_antwortzahl"]:
            out["beantwortet"] = sum(1 for t in S["teams"] if t["id"] in S["antworten"].get(fid, {}))
        if sp["phase"] == "aufgeloest":
            res = []
            for t in S["teams"]:
                e = ergebnis(fid, t["id"]) or {"wert": None, "jeton": False, "abw": None, "basis": 0, "punkte": 0}
                res.append({"name": t["name"], "wert": e["wert"], "jeton": e["jeton"], "abw": e["abw"],
                            "basis": e["basis"], "punkte": e["punkte"]})
            out["ergebnisse"] = res
    if lw["rangliste"]:
        out["rangliste"] = [{"rang": r["rang"], "name": r["name"], "total": r["total"]} for r in rangliste()]
    return out


def sicht_regie():
    pruefe_zeit()
    fid = aktuelle_fid()
    antw = []
    for t in S["teams"]:
        antw.append({"team_id": t["id"], "name": t["name"], "online": online(t["id"]),
                     "ergebnis": ergebnis(fid, t["id"]) if fid else None})
    return {"export": S, "boot": BOOT, "rest": rest(), "aktuelle_fid": fid,
            "online": {t["id"]: online(t["id"]) for t in S["teams"]}, "leinwand_online": online("_leinwand"),
            "jetons": {t["id"]: jetons_benutzt(t["id"]) for t in S["teams"]},
            "punkte": punkte_tabelle(), "rangliste": rangliste(), "antworten_aktuell": antw,
            "lw_key": LW_KEY, "spiele": SPIELE, "ohne_passwort": not REGIE_KEY,
            "standard_regeln": STANDARD_REGELN}


# ------------------------------------------------------------------ Team-Aktionen

def pruefe_code(b, ip):
    jetzt = time.time()
    liste = [x for x in FEHLVERSUCHE.get(ip, []) if jetzt - x < 300]
    FEHLVERSUCHE[ip] = liste
    if len(liste) >= 15:
        raise Fehler("Zu viele falsche Versuche. Bitte ein paar Minuten warten.", 429)
    if str(b.get("code", "")).strip() != S["spielcode"]:
        liste.append(jetzt)
        raise Fehler("Falscher Spiel-Code. Er steht auf der Leinwand.", 403)


def t_teams(b, ip):
    pruefe_code(b, ip)
    return {"teams": [{"id": t["id"], "name": t["name"]} for t in S["teams"]],
            "anmeldung_offen": S["anmeldung_offen"]}, False


def t_beitreten(b, ip):
    pruefe_code(b, ip)
    name = saeubern(b.get("name"))
    if not name:
        raise Fehler("Bitte einen Teamnamen eingeben.")
    if any(t["name"].casefold() == name.casefold() for t in S["teams"]):
        raise Fehler("Diesen Namen gibt es schon. Ist das euer Team? Dann unten bei «Unser Team ist schon "
                     "angemeldet» auswählen. Sonst bitte einen anderen Namen wählen.", 409)
    if not S["anmeldung_offen"]:
        raise Fehler("Die Anmeldung ist geschlossen. Bitte bei der Moderation melden.", 403)
    if len(S["teams"]) >= S["max_teams"]:
        raise Fehler("Es sind schon alle Plätze vergeben. Bitte bei der Moderation melden.", 403)
    t = {"id": "t" + secrets.token_hex(4), "name": name, "token": secrets.token_urlsafe(18)}
    S["teams"].append(t)
    return {"token": t["token"], "name": name}, True


def t_uebernehmen(b, ip):
    pruefe_code(b, ip)
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Dieses Team gibt es nicht mehr.", 404)
    return {"token": t["token"], "name": t["name"]}, False


def t_antwort(b, ip):
    t = team_by_token(b.get("token"))
    if not t:
        raise Fehler("Euer Team ist nicht angemeldet.", 401)
    pruefe_zeit()
    sp = S["spiel"]
    fid = aktuelle_fid()
    if sp["phase"] != "frage" or not fid:
        raise Fehler("Die Zeit für diese Frage ist abgelaufen.", 409)
    if b.get("frage_id") != fid:
        raise Fehler("Diese Frage ist nicht mehr aktiv.", 409)
    try:
        wert = zahl(b.get("wert"))
    except (TypeError, ValueError):
        raise Fehler("Bitte eine gültige Zahl eingeben.")
    jeton = bool(b.get("jeton"))
    if jeton and jetons_benutzt(t["id"], ausser=fid) >= S["regeln"]["jetons"]:
        raise Fehler("Ihr habt keine Jetons mehr.")
    S["antworten"].setdefault(fid, {})[t["id"]] = {"wert": wert, "jeton": jeton, "zeit": time.time()}
    return {"ok": True}, True


TEAM_AKTIONEN = {"teams": t_teams, "beitreten": t_beitreten, "uebernehmen": t_uebernehmen, "antwort": t_antwort}


# ------------------------------------------------------------------ Regie-Aktionen

def gestartet():
    sp = S["spiel"]
    return sp["phase"] != "bereit" or sp["index"] > 0 or bool(sp["aufgedeckt"])


def gesperrt(pos):
    """Plan-Positionen, die schon gespielt wurden oder gerade laufen."""
    sp = S["spiel"]
    if not gestartet():
        return False
    if sp["phase"] == "ende":
        return True
    if pos < sp["index"]:
        return True
    return pos == sp["index"] and sp["phase"] != "bereit"


def frage_pruefen(fid):
    if fid not in FMAP:
        raise Fehler("Unbekannte Frage.")


def r_auswahl(b):
    fid, status = b.get("fid"), b.get("status")
    frage_pruefen(fid)
    if fid in S["plan"] and gesperrt(S["plan"].index(fid)):
        raise Fehler("Diese Frage wurde schon gespielt oder läuft gerade.")
    if fid in S["plan"]:
        pos = S["plan"].index(fid)
        S["plan"].remove(fid)
        if gestartet() and pos < S["spiel"]["index"]:
            S["spiel"]["index"] -= 1
    if fid in S["reserve"]:
        S["reserve"].remove(fid)
    if status == "spielen":
        S["plan"].append(fid)
    elif status == "reserve":
        S["reserve"].append(fid)


def r_verschieben(b):
    fid, d = b.get("fid"), int(b.get("richtung", 0))
    for liste, ist_plan in ((S["plan"], True), (S["reserve"], False)):
        if fid in liste:
            i, j = liste.index(fid), liste.index(fid) + d
            if not (0 <= j < len(liste)):
                raise Fehler("Geht nicht weiter.")
            if ist_plan and (gesperrt(i) or gesperrt(j)):
                raise Fehler("Schon gespielte Fragen können nicht mehr verschoben werden.")
            liste[i], liste[j] = liste[j], liste[i]
            return
    raise Fehler("Frage ist nicht ausgewählt.")


def r_vorschlag(b):
    if gestartet():
        raise Fehler("Das Spiel läuft schon. Zuerst unter «Sicherung» den Spielstand zurücksetzen.")
    S["plan"], S["reserve"] = vorschlag_listen()


def r_leeren(b):
    if gestartet():
        raise Fehler("Das Spiel läuft schon. Zuerst unter «Sicherung» den Spielstand zurücksetzen.")
    S["plan"], S["reserve"] = [], []


def r_regeln(b):
    neu = b.get("regeln") or {}
    R = dict(S["regeln"])
    for k, (lo, hi, typ) in REGEL_GRENZEN.items():
        if k in neu:
            try:
                v = typ(float(neu[k]))
            except (TypeError, ValueError):
                raise Fehler("Ungültiger Wert bei «%s»." % k)
            if not (lo <= v <= hi):
                raise Fehler("«%s» muss zwischen %s und %s liegen." % (k, lo, hi))
            R[k] = v
    if "zeige_antwortzahl" in neu:
        R["zeige_antwortzahl"] = bool(neu["zeige_antwortzahl"])
    S["regeln"] = R


def r_frage_zeigen(b):
    sp = S["spiel"]
    if sp["phase"] != "bereit":
        raise Fehler("Die Frage läuft schon.")
    if not aktuelle_fid():
        raise Fehler("Keine Frage ausgewählt.")
    sp["phase"], sp["deadline"] = "frage", time.time() + S["regeln"]["antwortzeit"]
    S["leinwand"].update(modus="schaetz", rangliste=False)


def r_zeit_plus(b):
    sp = S["spiel"]
    s = max(5, min(300, int(b.get("s", 15))))
    if sp["phase"] == "frage":
        sp["deadline"] = max(sp["deadline"] or 0, time.time()) + s
    elif sp["phase"] == "zu":
        sp["phase"], sp["deadline"] = "frage", time.time() + s
    else:
        raise Fehler("Gerade läuft keine Frage.")


def r_schliessen(b):
    sp = S["spiel"]
    if sp["phase"] != "frage":
        raise Fehler("Gerade läuft keine Frage.")
    sp["phase"], sp["deadline"] = "zu", time.time()


def r_aufloesen(b):
    sp = S["spiel"]
    if sp["phase"] not in ("frage", "zu"):
        raise Fehler("Diese Frage kann jetzt nicht aufgelöst werden.")
    fid = aktuelle_fid()
    sp["phase"], sp["deadline"] = "aufgeloest", None
    if fid not in sp["aufgedeckt"]:
        sp["aufgedeckt"].append(fid)
    S["leinwand"].update(modus="schaetz", rangliste=False)


def r_naechste(b):
    sp = S["spiel"]
    if sp["phase"] != "aufgeloest":
        raise Fehler("Zuerst die aktuelle Frage auflösen.")
    if sp["index"] < len(S["plan"]) - 1:
        sp["index"] += 1
        fid = S["plan"][sp["index"]]
        if fid in sp["aufgedeckt"]:
            sp["phase"], sp["deadline"] = "aufgeloest", None
        else:
            sp["phase"], sp["deadline"] = "frage", time.time() + S["regeln"]["antwortzeit"]
        S["leinwand"].update(modus="schaetz", rangliste=False)
    else:
        sp["phase"], sp["deadline"] = "ende", None
        S["leinwand"].update(modus="schaetz", rangliste=True)


def r_zurueck(b):
    sp = S["spiel"]
    if sp["phase"] == "ende":
        sp["index"] = max(0, len(S["plan"]) - 1)
    elif sp["index"] > 0:
        sp["index"] -= 1
    else:
        raise Fehler("Das ist schon die erste Frage.")
    fid = S["plan"][sp["index"]] if sp["index"] < len(S["plan"]) else None
    sp["phase"] = "aufgeloest" if fid in sp["aufgedeckt"] else "bereit"
    sp["deadline"] = None
    S["leinwand"]["rangliste"] = False


def r_abbrechen(b):
    sp = S["spiel"]
    if sp["phase"] not in ("frage", "zu"):
        raise Fehler("Gerade läuft keine Frage.")
    S["antworten"].pop(aktuelle_fid(), None)
    sp["phase"], sp["deadline"] = "bereit", None


def r_ersetzen(b):
    sp = S["spiel"]
    rid = b.get("reserve_fid")
    if rid not in S["reserve"]:
        raise Fehler("Diese Frage ist nicht in der Reserve.")
    if sp["phase"] not in ("bereit", "frage", "zu"):
        raise Fehler("Eine aufgelöste Frage kann nicht mehr ersetzt werden.")
    alt = aktuelle_fid()
    if not alt:
        raise Fehler("Keine aktuelle Frage.")
    S["plan"][sp["index"]] = rid
    S["reserve"].remove(rid)
    S["antworten"].pop(alt, None)
    sp["phase"], sp["deadline"] = "bereit", None


def r_antwort_setzen(b):
    tid = b.get("team_id")
    if not team_by_id(tid):
        raise Fehler("Unbekanntes Team.")
    fid = b.get("fid") or aktuelle_fid()
    frage_pruefen(fid)
    antw = S["antworten"].setdefault(fid, {})
    alt = antw.get(tid)
    if "wert" in b and b["wert"] is None:
        antw.pop(tid, None)
        return
    if "wert" in b:
        try:
            wert = zahl(b["wert"])
        except (TypeError, ValueError):
            raise Fehler("Bitte eine gültige Zahl eingeben.")
    elif alt:
        wert = alt["wert"]
    else:
        raise Fehler("Dieses Team hat noch keine Antwort.")
    jeton = bool(b["jeton"]) if "jeton" in b else bool(alt and alt.get("jeton"))
    if jeton and jetons_benutzt(tid, ausser=fid) >= S["regeln"]["jetons"]:
        raise Fehler("Dieses Team hat keine Jetons mehr.")
    antw[tid] = {"wert": wert, "jeton": jeton, "zeit": time.time(), "von_regie": True}


def r_leinwand(b):
    lw = S["leinwand"]
    if "modus" in b:
        if b["modus"] not in ("lobby", "schaetz", "text"):
            raise Fehler("Unbekannter Modus.")
        lw["modus"] = b["modus"]
    if "rangliste" in b:
        lw["rangliste"] = bool(b["rangliste"])
    if "text" in b:
        lw["text"] = str(b["text"] or "")


def r_team_umbenennen(b):
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Unbekanntes Team.")
    name = saeubern(b.get("name"))
    if not name:
        raise Fehler("Der Name darf nicht leer sein.")
    if any(x is not t and x["name"].casefold() == name.casefold() for x in S["teams"]):
        raise Fehler("Diesen Namen gibt es schon.")
    t["name"] = name


def r_team_loeschen(b):
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Unbekanntes Team.")
    S["teams"].remove(t)
    for antw in S["antworten"].values():
        antw.pop(t["id"], None)
    S["manuell"].pop(t["id"], None)


def r_anmeldung(b):
    S["anmeldung_offen"] = bool(b.get("offen"))


def r_max_teams(b):
    try:
        n = int(b.get("n"))
    except (TypeError, ValueError):
        raise Fehler("Ungültige Zahl.")
    if not 1 <= n <= 50:
        raise Fehler("Bitte eine Zahl zwischen 1 und 50.")
    S["max_teams"] = n


def r_neuer_code(b):
    alt = S["spielcode"]
    while S["spielcode"] == alt:
        S["spielcode"] = str(random.randint(1000, 9999))


def r_punkte(b):
    tid, spiel = b.get("team_id"), b.get("spiel")
    if not team_by_id(tid):
        raise Fehler("Unbekanntes Team.")
    if spiel not in SPIEL_KEYS:
        raise Fehler("Unbekanntes Spiel.")
    w = b.get("wert")
    try:
        w = 0 if w in (None, "") else zahl(str(w).replace(",", "."))
    except (TypeError, ValueError):
        raise Fehler("Bitte eine Zahl eingeben.")
    S["manuell"].setdefault(tid, {})[spiel] = w


def r_import(b):
    d = b.get("daten")
    if not isinstance(d, dict) or not isinstance(d.get("teams"), list):
        raise Fehler("Ungültige Sicherung.")
    neu = neuer_zustand()
    for k in ("spielcode", "anmeldung_offen", "max_teams", "teams", "plan", "reserve", "antworten", "manuell"):
        if k in d:
            neu[k] = d[k]
    neu["regeln"] = dict(STANDARD_REGELN, **(d.get("regeln") or {}))
    neu["spiel"] = dict(neues_spiel(), **(d.get("spiel") or {}))
    neu["leinwand"] = dict(neu["leinwand"], **(d.get("leinwand") or {}))
    neu["plan"] = [x for x in neu["plan"] if x in FMAP]
    neu["reserve"] = [x for x in neu["reserve"] if x in FMAP and x not in neu["plan"]]
    sp = neu["spiel"]
    sp["aufgedeckt"] = [x for x in sp.get("aufgedeckt", []) if x in FMAP]
    sp["index"] = max(0, min(int(sp.get("index", 0)), max(0, len(neu["plan"]) - 1)))
    neu["version"] = S["version"]
    S.clear()
    S.update(neu)


def r_reset_spiel(b):
    S["antworten"], S["manuell"], S["spiel"] = {}, {}, neues_spiel()
    S["leinwand"] = {"modus": "lobby", "rangliste": False, "text": ""}


def r_reset_alles(b):
    r_reset_spiel(b)
    S["teams"], S["anmeldung_offen"] = [], True


REGIE_AKTIONEN = {
    "auswahl": r_auswahl, "verschieben": r_verschieben, "vorschlag": r_vorschlag, "leeren": r_leeren,
    "regeln": r_regeln, "frage_zeigen": r_frage_zeigen, "zeit_plus": r_zeit_plus, "schliessen": r_schliessen,
    "aufloesen": r_aufloesen, "naechste": r_naechste, "zurueck": r_zurueck, "abbrechen": r_abbrechen,
    "ersetzen": r_ersetzen, "antwort_setzen": r_antwort_setzen, "leinwand": r_leinwand,
    "team_umbenennen": r_team_umbenennen, "team_loeschen": r_team_loeschen, "anmeldung": r_anmeldung,
    "max_teams": r_max_teams, "neuer_code": r_neuer_code, "punkte": r_punkte, "import": r_import,
    "reset_spiel": r_reset_spiel, "reset_alles": r_reset_alles,
}


# ------------------------------------------------------------------ HTTP

def key_ok(k):
    return (not REGIE_KEY) or hmac.compare_digest(str(k or ""), REGIE_KEY)


def lw_ok(k):
    return (not REGIE_KEY) or hmac.compare_digest(str(k or ""), LW_KEY)


class Handler(BaseHTTPRequestHandler):
    server_version = "Spiel/1"

    def log_message(self, *args):
        pass

    def ip(self):
        xf = self.headers.get("X-Forwarded-For")
        return xf.split(",")[0].strip() if xf else self.client_address[0]

    def senden(self, status, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def html(self, seite):
        self.senden(200, seite, "text/html; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.rstrip("/") or "/"
        try:
            if p == "/":
                return self.html(TEAM_HTML)
            if p == "/regie":
                return self.html(REGIE_HTML)
            if p == "/punkte":
                return self.html(PUNKTE_HTML)
            if p == "/leinwand":
                return self.html(LEINWAND_HTML)
            if p == "/healthz":
                return self.senden(200, {"ok": True})
            if p == "/api/events":
                return self.events()
            if p == "/api/team/state":
                with LOCK:
                    t = team_by_token(q.get("token"))
                    if t:
                        ZULETZT[t["id"]] = time.time()
                        body = json.dumps(sicht_team(t), ensure_ascii=False)
                if not t:
                    return self.senden(401, {"fehler": "Team nicht gefunden."})
                return self.senden(200, body)
            if p == "/api/leinwand/state":
                if not lw_ok(q.get("lw")):
                    return self.senden(403, {"fehler": "Leinwand-Link ungültig. Bitte den Link aus der Regie "
                                                       "(Reiter «Teams & Links») verwenden."})
                with LOCK:
                    ZULETZT["_leinwand"] = time.time()
                    body = json.dumps(sicht_leinwand(), ensure_ascii=False)
                return self.senden(200, body)
            if p in ("/api/regie/state", "/api/regie/fragen"):
                if not key_ok(q.get("key") or self.headers.get("X-Regie-Key")):
                    return self.senden(403, {"fehler": "Passwort fehlt oder ist falsch. Adresse: …/regie?key=DEINPASSWORT"})
                if p.endswith("fragen"):
                    return self.senden(200, {"fragen": FRAGEN})
                with LOCK:
                    body = json.dumps(sicht_regie(), ensure_ascii=False)
                return self.senden(200, body)
            return self.senden(404, {"fehler": "Nicht gefunden."})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.rstrip("/")
        try:
            laenge = int(self.headers.get("Content-Length") or 0)
            if laenge > 5_000_000:
                return self.senden(413, {"fehler": "Zu gross."})
            try:
                b = json.loads(self.rfile.read(laenge) or b"{}")
                if not isinstance(b, dict):
                    raise ValueError
            except ValueError:
                return self.senden(400, {"fehler": "Ungültige Anfrage."})
            teile = p.split("/")
            if len(teile) != 4 or teile[1] != "api":
                return self.senden(404, {"fehler": "Nicht gefunden."})
            bereich, aktion = teile[2], teile[3]
            try:
                if bereich == "team" and aktion in TEAM_AKTIONEN:
                    with LOCK:
                        res, aenderung = TEAM_AKTIONEN[aktion](b, self.ip())
                        if aenderung:
                            geaendert()
                    return self.senden(200, res)
                if bereich == "regie" and aktion in REGIE_AKTIONEN:
                    if not key_ok(q.get("key") or self.headers.get("X-Regie-Key")):
                        return self.senden(403, {"fehler": "Passwort fehlt oder ist falsch."})
                    with LOCK:
                        REGIE_AKTIONEN[aktion](b)
                        geaendert()
                    return self.senden(200, {"ok": True})
            except Fehler as e:
                return self.senden(e.status, {"fehler": e.text})
            return self.senden(404, {"fehler": "Unbekannte Aktion."})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            self.wfile.write(b"retry: 2000\n\n")
            letzte, start = -1, time.time()
            while time.time() - start < 300:
                with COND:
                    if S["version"] == letzte:
                        COND.wait(timeout=2.0)
                    v = S["version"]
                self.wfile.write(("data: %d\n\n" % v).encode())
                self.wfile.flush()
                letzte = v
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def ticker():
    while True:
        time.sleep(0.5)
        with LOCK:
            pruefe_zeit()




# ------------------------------------------------------------------ Seiten

CSS = r"""
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#1d2433;background:#f4f6fa}
button{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:9px 14px;background:#1a5fb4;color:#fff}
button.sek{background:#e3e8f0;color:#1d2433} button.warn{background:#c01c28} button.ok{background:#1a7f37}
button:disabled{opacity:.45;cursor:default}
input,select{font:inherit;padding:8px 10px;border:1px solid #c4cbd8;border-radius:8px;background:#fff;color:#1d2433}
.karte{background:#fff;border-radius:12px;padding:14px 16px;box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:14px}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #e6e9ef;vertical-align:top}
th{font-size:.85em;color:#5b6577;font-weight:600}
.name{overflow-wrap:anywhere;word-break:break-word}
.badge{display:inline-block;padding:2px 8px;border-radius:99px;font-size:.8em;background:#e3e8f0;white-space:nowrap}
.on{background:#d7f0de;color:#145c2a} .off{background:#f6d6d9;color:#8a1520}
.muted{color:#6b7385} .fehler{color:#c01c28;font-weight:600}
#netz{display:none;position:fixed;top:0;left:0;right:0;background:#c01c28;color:#fff;text-align:center;padding:6px;z-index:99}
"""
HELP = r"""
const $=s=>document.querySelector(s);
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function fmt(n){ if(n==null||n===''||isNaN(n)) return '–'; return Number(n).toLocaleString('de-CH',{maximumFractionDigits:3}); }
function fmtWert(n,typ){ if(n==null) return '–'; return typ==='jahr'?String(Math.round(n)):fmt(n); }
function fmtAbw(abw,typ){ if(abw==null) return '–'; if(abw===0) return 'genau'; return typ==='jahr'?(fmt(Math.round(abw*10)/10)+' J.'):(fmt(Math.round(abw*10)/10)+' %'); }
function parseZahl(s){ s=String(s==null?'':s).trim().replace(/[\s'’`]/g,''); if(!s) return null; s=s.replace(',','.'); if(!/^-?(\d+\.?\d*|\.\d+)$/.test(s)) return null; const v=parseFloat(s); return isFinite(v)?v:null; }
function live(laden){
  let sseZeit=0, letzteV=-1, letzterLoad=0;
  const los=async()=>{ letzterLoad=Date.now(); try{ await laden(); }catch(e){} };
  try{ const es=new EventSource('/api/events'); es.onmessage=e=>{ sseZeit=Date.now(); const v=+e.data; if(v!==letzteV){ letzteV=v; los(); } }; }catch(e){}
  setInterval(()=>{ const ok=Date.now()-sseZeit<6000; if(Date.now()-letzterLoad>(ok?3000:1500)) los(); },500);
  los();
}
"""
TEAM_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Quiz</title><style>/*CSS*/
body{font-size:20px} main{max-width:900px;margin:0 auto;padding:20px}
h1{font-size:1.6em;margin:.2em 0} h2{font-size:1.15em;margin:.2em 0 .6em}
.gross{font-size:1.25em;padding:14px 16px;width:100%}
.btnbreit{width:100%;font-size:1.2em;padding:14px;margin-top:10px}
.kopf{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
.teamname{font-size:1.5em;font-weight:800}
.jeton{display:inline-block;width:24px;height:24px;border-radius:50%;background:#e0a100;margin-right:4px;border:2px solid #b37f00}
.jeton.leer{background:transparent;border-color:#c4cbd8}
.frage{font-size:1.9em;font-weight:700;line-height:1.25;margin:10px 0 16px}
.uhr{font-size:2.2em;font-weight:800;font-variant-numeric:tabular-nums}
.uhr.knapp{color:#c01c28}
.vorschau{font-size:1.1em;margin:6px 0;min-height:1.4em}
.gesendet{background:#d7f0de;color:#145c2a;padding:12px 14px;border-radius:10px;font-size:1.15em;margin-top:12px}
.loesung{font-size:2.4em;font-weight:800;color:#1a5fb4}
.punkte{font-size:2.2em;font-weight:800}
label.jbox{display:flex;align-items:center;gap:10px;font-size:1.1em;margin-top:12px;cursor:pointer}
label.jbox input{width:26px;height:26px}
.teamwahl button{display:block;width:100%;margin:8px 0;text-align:left;background:#fff;color:#1d2433;border:1px solid #c4cbd8;font-size:1.1em;padding:14px}
</style></head><body><div id="netz">Verbindung unterbrochen – versuche erneut …</div><main id="app"></main>
<script>/*HELP*/
const app=$('#app');
let token=localStorage.getItem('teamToken')||'';
let code=sessionStorage.getItem('spielCode')||'';
let S=null, t0=0, ansicht='', fehler=0;
async function post(p,b){ const r=await fetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})}); let j={}; try{j=await r.json();}catch(e){} if(!r.ok){const e=new Error(j.fehler||('Fehler '+r.status)); e.status=r.status; throw e;} return j; }

function zeigeCode(msg){
  ansicht='code';
  app.innerHTML=`<h1>Willkommen!</h1><p>Gebt den <b>Spiel-Code</b> ein, der auf der Leinwand steht.</p>
  <input id="code" class="gross" inputmode="numeric" autocomplete="off" placeholder="Spiel-Code" value="${esc(code)}">
  <button class="btnbreit" id="weiter">Weiter</button><p class="fehler" id="msg">${esc(msg||'')}</p>`;
  const go=async()=>{ const c=$('#code').value.trim(); if(!c) return; try{ const j=await post('/api/team/teams',{code:c}); code=c; sessionStorage.setItem('spielCode',c); zeigeWahl(j); }catch(e){ $('#msg').textContent=e.message; } };
  $('#weiter').onclick=go; $('#code').onkeydown=e=>{ if(e.key==='Enter') go(); }; $('#code').focus();
}
function zeigeWahl(j,msg){
  ansicht='wahl';
  const teams=j.teams||[];
  app.innerHTML=`<h1>Euer Team</h1>
  ${j.anmeldung_offen?`<div class="karte"><h2>Neues Team anmelden</h2><input id="name" class="gross" placeholder="Euer Teamname" autocomplete="off"><button class="btnbreit" id="neu">Team anmelden</button></div>`:`<div class="karte"><b>Die Anmeldung für neue Teams ist geschlossen.</b></div>`}
  ${teams.length?`<div class="karte teamwahl"><h2>Unser Team ist schon angemeldet</h2><p class="muted">Zum Beispiel, wenn ihr das Gerät gewechselt habt.</p>${teams.map(t=>`<button data-id="${esc(t.id)}" class="name">${esc(t.name)}</button>`).join('')}</div>`:''}
  <p class="fehler" id="msg">${esc(msg||'')}</p><p><button class="sek" id="zurueck">← Anderer Spiel-Code</button></p>`;
  if($('#neu')){
    const go=async()=>{ const n=$('#name').value.trim(); if(!n){ $('#msg').textContent='Bitte einen Teamnamen eingeben.'; return; }
      try{ const r=await post('/api/team/beitreten',{code,name:n}); setToken(r.token); }catch(e){ $('#msg').textContent=e.message; } };
    $('#neu').onclick=go; $('#name').onkeydown=e=>{ if(e.key==='Enter') go(); }; $('#name').focus();
  }
  app.querySelectorAll('.teamwahl button').forEach(b=>b.onclick=async()=>{
    if(!confirm('Mit dem Team «'+b.textContent+'» weiterspielen?')) return;
    try{ const r=await post('/api/team/uebernehmen',{code,team_id:b.dataset.id}); setToken(r.token); }catch(e){ $('#msg').textContent=e.message; } });
  $('#zurueck').onclick=()=>{ code=''; sessionStorage.removeItem('spielCode'); zeigeCode(); };
}
function setToken(t){ token=t; localStorage.setItem('teamToken',t); ansicht=''; laden(); }
function zeigeVerloren(){
  if(ansicht==='verloren') return; ansicht='verloren';
  app.innerHTML=`<h1>Verbindung zum Spiel wird wiederhergestellt …</h1>
  <p>Euer Team wurde auf dem Server gerade nicht gefunden. Das passiert zum Beispiel nach einem Neustart – die Regie stellt den Spielstand wieder her. Diese Seite versucht es automatisch weiter.</p>
  <p class="muted">Falls das länger als ein paar Minuten dauert:</p><button class="sek" id="neu">Neu anmelden</button>`;
  $('#neu').onclick=()=>{ localStorage.removeItem('teamToken'); token=''; zeigeCode(); };
}

async function laden(){
  if(!token){ if(ansicht!=='code'&&ansicht!=='wahl') zeigeCode(); return; }
  try{
    const r=await fetch('/api/team/state?token='+encodeURIComponent(token),{cache:'no-store'});
    if(r.status===401){ $('#netz').style.display='none'; zeigeVerloren(); return; }
    if(!r.ok) throw new Error('HTTP '+r.status);
    S=await r.json(); t0=Date.now(); fehler=0; $('#netz').style.display='none'; render();
  }catch(e){ fehler++; if(fehler>=2) $('#netz').style.display='block'; }
}

function kopf(){
  return `<div class="kopf"><div><div class="teamname name">${esc(S.team.name)}</div><div class="muted">Schätz-Börse: <b id="meinep"></b> Punkte</div></div>
  ${S.jetons_max?`<div><div class="muted">Jetons</div><div id="jetons"></div></div>`:''}</div><hr>`;
}
function restSek(){ if(S.rest==null) return null; return Math.max(0,S.rest-(Date.now()-t0)/1000); }

function aufbauen(){
  const f=S.frage, ph=S.phase;
  let h=kopf();
  if(!f){
    h+= ph==='ende' ? `<h1>Die Schätz-Börse ist beendet.</h1><p>Danke fürs Mitspielen!</p>` : `<h1>Ihr seid dabei!</h1><p>Wartet auf die nächste Frage …</p>`;
  } else {
    h+=`<div class="muted">Frage ${f.nr} von ${f.anzahl}</div><div class="frage">${esc(f.text)}</div>`;
    if(ph==='frage'){
      h+=`<div class="uhr" id="uhr"></div>
      <label for="wert">Eure Schätzung${f.einheit?' (in '+esc(f.einheit)+')':''}${f.typ==='jahr'?' – Jahreszahl':''}</label>
      <input id="wert" class="gross" inputmode="decimal" autocomplete="off" placeholder="${f.typ==='jahr'?'z. B. 1950':'Zahl eingeben'}">
      <div class="vorschau muted" id="vorschau"></div>
      ${S.jetons_max?`<label class="jbox"><input type="checkbox" id="jeton"> Jeton setzen (Punkte ×${S.jeton_faktor})</label><div class="muted" id="jhint"></div>`:''}
      <button class="btnbreit" id="senden">Antwort senden</button><div id="status"></div><p class="fehler" id="msg"></p>`;
    } else if(ph==='zu'){
      h+=`<h2>Die Zeit ist um!</h2><div id="status"></div><p class="muted">Gleich kommt die Auflösung.</p>`;
    } else {
      h+=`<div class="muted">Lösung</div><div class="loesung">${esc(f.loesung_anzeige||fmtWert(f.loesung,f.typ)+(f.einheit?' '+f.einheit:''))}</div><div id="ergebnis"></div>`;
    }
  }
  app.innerHTML=h;
  if(f && ph==='frage'){
    const inp=$('#wert');
    if(S.antwort){ inp.value=String(S.antwort.wert); if($('#jeton')) $('#jeton').checked=S.antwort.jeton; }
    const vorschau=()=>{ const v=parseZahl(inp.value); $('#vorschau').innerHTML= inp.value.trim()===''?'' : (v===null?'<span class="fehler">Bitte nur eine Zahl eingeben (Tausender mit \' oder Leerzeichen).</span>':'= '+esc(fmtWert(v,f.typ))+(f.einheit?' '+esc(f.einheit):'')); };
    inp.oninput=vorschau; vorschau();
    const senden=async()=>{ const v=parseZahl(inp.value); if(v===null){ $('#msg').textContent='Bitte eine gültige Zahl eingeben.'; return; }
      $('#msg').textContent=''; $('#senden').disabled=true;
      try{ await post('/api/team/antwort',{token,frage_id:f.id,wert:v,jeton:$('#jeton')?$('#jeton').checked:false}); await laden(); }
      catch(e){ $('#msg').textContent=e.message; } finally{ if($('#senden')) $('#senden').disabled=false; } };
    $('#senden').onclick=senden; inp.onkeydown=e=>{ if(e.key==='Enter') senden(); };
    inp.focus();
  }
}
function aktualisieren(){
  if($('#meinep')) $('#meinep').textContent=fmt(S.punkte);
  if($('#jetons')){ let j=''; for(let i=0;i<S.jetons_max;i++) j+=`<span class="jeton ${i<S.jetons_rest?'':'leer'}"></span>`; $('#jetons').innerHTML=j; }
  const f=S.frage; if(!f) return;
  const a=S.antwort, einh=f.einheit?' '+esc(f.einheit):'';
  if(S.phase==='frage'){
    $('#status').innerHTML= a?`<div class="gesendet">✓ Gesendet: <b>${esc(fmtWert(a.wert,f.typ))}</b>${einh}${a.jeton?' · mit Jeton':''}<br><small>Ihr könnt bis zum Ablauf der Zeit noch ändern.</small></div>`:'';
    $('#senden').textContent=a?'Antwort ändern':'Antwort senden';
    if($('#jeton')){ const frei=(a&&a.jeton)||S.jetons_rest>0; $('#jeton').disabled=!frei; if(!frei) $('#jeton').checked=false;
      $('#jhint').textContent= S.jetons_rest>0 ? `Noch ${S.jetons_rest} Jeton${S.jetons_rest===1?'':'s'} übrig.` : (a&&a.jeton?'Euer letzter Jeton liegt auf dieser Frage.':'Keine Jetons mehr übrig.'); }
  } else if(S.phase==='zu'){
    $('#status').innerHTML= a?`<div class="gesendet">Eure Antwort: <b>${esc(fmtWert(a.wert,f.typ))}</b>${einh}${a.jeton?' · mit Jeton':''}</div>`:'<p>Keine Antwort abgegeben.</p>';
  } else if(S.phase==='aufgeloest'){
    const e=S.ergebnis;
    $('#ergebnis').innerHTML= e ? `<p>Eure Antwort: <b>${esc(fmtWert(e.wert,f.typ))}</b>${einh} · ${e.abw===0?'genau getroffen!':esc(fmtAbw(e.abw,f.typ))+' daneben'}</p>
      <div class="punkte">+${fmt(e.punkte)} Punkte</div>${e.jeton?`<p class="muted">Mit Jeton: ${fmt(e.basis)} × ${S.jeton_faktor}</p>`:''}` : '<p>Keine Antwort abgegeben – 0 Punkte.</p>';
  }
  tick();
}
function tick(){ const u=$('#uhr'); if(!u||!S) return; const r=restSek(); if(r==null){u.textContent='';return;} const s=Math.ceil(r); u.textContent='⏱ '+s+' s'; u.className='uhr'+(s<=10?' knapp':''); }
function render(){ const k=S.team.id+'|'+(S.frage?S.frage.id:'-')+'|'+S.phase; if(k!==ansicht){ ansicht=k; aufbauen(); } aktualisieren(); }
setInterval(tick,250);
live(laden);
</script></body></html>""".replace("/*CSS*/", CSS).replace("/*HELP*/", HELP)
LEINWAND_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Leinwand</title><style>/*CSS*/
html,body{height:100%} body{background:#0f2147;color:#fff;font-size:1.6vw;overflow:hidden}
.wrap{position:absolute;inset:0;padding:3vh 4vw;display:flex;flex-direction:column}
.mitte{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;gap:1.5vh}
.titel{font-size:4.5vw;font-weight:800;line-height:1.1}
.sub{font-size:2vw;color:#b8c6e6}
.url{font-size:3vw;font-weight:700;background:#fff;color:#0f2147;padding:.4vh 1.5vw;border-radius:12px}
.code{font-size:9vw;font-weight:900;letter-spacing:.15em;color:#ffd54a;line-height:1}
.chips{display:flex;flex-wrap:wrap;gap:1vw;justify-content:center;max-width:90vw}
.chip{background:rgba(255,255,255,.14);padding:.6vh 1.2vw;border-radius:99px;font-size:1.8vw}
.oben{display:flex;justify-content:space-between;color:#b8c6e6;font-size:1.6vw}
.frage{font-size:3.6vw;font-weight:800;line-height:1.2;text-align:center}
.frage.klein{font-size:2.2vw;font-weight:700}
.einheit{font-size:2vw;color:#b8c6e6;text-align:center;margin-top:1vh}
.uhr{font-size:6vw;font-weight:900;font-variant-numeric:tabular-nums}
.uhr.knapp{color:#ff6b6b}
.balken{width:60vw;height:1.6vh;background:rgba(255,255,255,.15);border-radius:99px;overflow:hidden}
.balken div{height:100%;background:#ffd54a;border-radius:99px}
.loesung{font-size:4.2vw;font-weight:900;color:#ffd54a;text-align:center}
.strahl{width:100%;height:auto;display:block}
.res{display:grid;grid-template-columns:1fr 1fr;gap:.4vh 3vw;font-size:1.5vw}
.res.eins{grid-template-columns:1fr}
.row{display:grid;grid-template-columns:2.6vw 1fr auto auto auto;gap:1vw;align-items:center;padding:.5vh .6vw;border-bottom:1px solid rgba(255,255,255,.12)}
.nr{width:2.4vw;height:2.4vw;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:1.2vw;color:#0f2147}
.p{font-weight:900;min-width:4vw;text-align:right}
.jt{color:#ffd54a;font-weight:700}
.overlay{position:absolute;inset:0;background:#0f2147;padding:4vh 8vw;display:flex;flex-direction:column}
.rl{font-size:2.1vw;margin-top:2vh}
.rl .z{display:grid;grid-template-columns:5vw 1fr auto;gap:2vw;padding:.9vh 1vw;border-bottom:1px solid rgba(255,255,255,.15);align-items:center}
.rl .z.top{background:rgba(255,213,74,.15);border-radius:10px}
.rl .t{font-weight:900;color:#ffd54a}
.muted{color:#b8c6e6}
</style></head><body><div id="netz">Verbindung unterbrochen – versuche erneut …</div><div id="app" class="wrap"></div>
<script>/*HELP*/
const LW=new URLSearchParams(location.search).get('lw')||'';
let S=null, t0=0, letzte='', fehler=0;
const FARBE={3:'#2ec27e',2:'#57e3c9',1:'#f5a742',0:'#8d99b3'};
function farbe(e,P){ if(e.wert==null) return '#5b6577'; if(e.basis>=P) return FARBE[3]; if(e.basis<=0) return FARBE[0]; const r=e.basis/P; return r>=0.6?FARBE[2]:FARBE[1]; }
async function laden(){
  try{
    const r=await fetch('/api/leinwand/state?lw='+encodeURIComponent(LW),{cache:'no-store'});
    const j=await r.json();
    if(!r.ok){ $('#app').innerHTML=`<div class="mitte"><div class="titel">Leinwand</div><div class="sub">${esc(j.fehler||'Fehler')}</div></div>`; letzte=''; return; }
    S=j; t0=Date.now(); fehler=0; $('#netz').style.display='none';
    const k=JSON.stringify(Object.assign({},S,{rest:null}));
    if(k!==letzte){ letzte=k; render(); } tick();
  }catch(e){ fehler++; if(fehler>=2) $('#netz').style.display='block'; }
}
function restSek(){ if(S.rest==null) return null; return Math.max(0,S.rest-(Date.now()-t0)/1000); }
function tick(){ const u=$('#uhr'); if(!u||!S) return; const r=restSek(); if(r==null) return; const s=Math.ceil(r); u.textContent=s+' s'; u.className='uhr'+(s<=10?' knapp':''); const b=$('#balk'); if(b) b.style.width=Math.max(0,Math.min(100,r/S.regeln.antwortzeit*100))+'%'; }

function lobby(){
  let h=`<div class="mitte"><div class="titel">Willkommen!</div>`;
  if(S.spielcode) h+=`<div class="sub">Öffnet auf dem Team-Laptop</div><div class="url">${esc(location.host)}</div><div class="sub">Spiel-Code</div><div class="code">${esc(S.spielcode)}</div>`;
  else h+=`<div class="sub">Alle Teams sind angemeldet.</div>`;
  h+=`<div class="chips">${S.teams.map(t=>`<span class="chip name">${esc(t.name)}</span>`).join('')}</div>
  <div class="sub">${S.teams.length} Team${S.teams.length===1?'':'s'} angemeldet</div></div>`;
  return h;
}
function nice(x){ const e=Math.pow(10,Math.floor(Math.log10(x))); const m=x/e; return (m<1.5?1:m<3?2:m<7?5:10)*e; }
function strahl(){
  const f=S.frage, typ=f.typ, sol=f.loesung, P=S.regeln.punkte_max;
  let R = typ==='jahr' ? S.regeln.toleranz_jahre : Math.abs(sol)*S.regeln.toleranz_prozent/100; if(!R) R=1;
  const tips=S.ergebnisse.map((e,i)=>Object.assign({},e)).filter(e=>e.wert!=null);
  let lo=Math.min(sol-R*0.3,...tips.map(e=>e.wert)), hi=Math.max(sol+R*0.3,...tips.map(e=>e.wert));
  lo=Math.max(lo,sol-2*R); hi=Math.min(hi,sol+2*R);
  if(typ!=='jahr' && sol>=0 && tips.every(e=>e.wert>=0)) lo=Math.max(lo,0);
  const pad=(hi-lo)*0.06||1; lo-=pad; hi+=pad;
  const W=1600,H=360,L=50,RR=W-50,Y=280;
  const x=v=>L+(Math.min(Math.max(v,lo),hi)-lo)/(hi-lo)*(RR-L);
  let s=`<svg class="strahl" viewBox="0 0 ${W} ${H}">`;
  const b1=x(sol-R), b2=x(sol+R);
  s+=`<rect x="${b1}" y="${Y-26}" width="${Math.max(0,b2-b1)}" height="52" rx="10" fill="rgba(46,194,126,.20)"/>`;
  s+=`<line x1="${L}" y1="${Y}" x2="${RR}" y2="${Y}" stroke="#9fb0d0" stroke-width="5"/>`;
  const step=nice((hi-lo)/6);
  for(let v=Math.ceil(lo/step)*step; v<=hi; v+=step){ const xx=x(v); s+=`<line x1="${xx}" y1="${Y-10}" x2="${xx}" y2="${Y+10}" stroke="#9fb0d0" stroke-width="3"/><text x="${xx}" y="${Y+46}" fill="#b8c6e6" font-size="28" text-anchor="middle">${esc(fmtWert(Math.round(v*1e6)/1e6,typ))}</text>`; }
  const xs=x(sol);
  s+=`<line x1="${xs}" y1="18" x2="${xs}" y2="${Y+26}" stroke="#ffd54a" stroke-width="6"/>`;
  // Tipps (nummeriert wie Tabelle)
  const pl=tips.map(e=>({e,xx:x(e.wert),aus:e.wert<lo+pad*0.5?'‹':e.wert>hi-pad*0.5?'›':''})).sort((a,b)=>a.xx-b.xx);
  const ebenen=[];
  pl.forEach(p=>{ let lv=0; while(ebenen[lv]!=null && p.xx-ebenen[lv]<64) lv++; ebenen[lv]=p.xx; p.lv=lv; });
  pl.forEach(p=>{ const cy=Y-62-(p.lv%4)*64; const c=farbe(p.e,P);
    s+=`<line x1="${p.xx}" y1="${cy+28}" x2="${p.xx}" y2="${Y}" stroke="${c}" stroke-width="3" opacity=".7"/>`;
    s+=`<circle cx="${p.xx}" cy="${cy}" r="28" fill="${c}" ${p.e.jeton?'stroke="#ffd54a" stroke-width="7"':''}/>`;
    s+=`<text x="${p.xx}" y="${cy+11}" font-size="32" font-weight="800" text-anchor="middle" fill="#0f2147">${p.aus==='‹'?'‹':''}${p.e.nr}${p.aus==='›'?'›':''}</text>`; });
  s+=`</svg>`;
  return s;
}
function schaetz(){
  const f=S.frage, ph=S.phase, Rg=S.regeln;
  if(ph==='ende') return `<div class="mitte"><div class="titel">Schätz-Börse beendet</div></div>`;
  if(!f){
    if(S.erste) return `<div class="mitte"><div class="titel">Schätz-Börse</div><div class="sub">Je näher eure Schätzung, desto mehr Punkte – bis zu ${Rg.punkte_max} pro Frage.</div>
      ${Rg.jetons?`<div class="sub">Ihr habt ${Rg.jetons} Jetons: Ein Jeton auf einer Frage zählt ×${Rg.jeton_faktor}.</div>`:''}<div class="sub">${S.anzahl} Fragen · ${Rg.antwortzeit} Sekunden pro Frage</div></div>`;
    return `<div class="mitte"><div class="titel">Schätz-Börse</div><div class="sub">Frage ${S.nr} von ${S.anzahl} kommt gleich …</div></div>`;
  }
  const oben=`<div class="oben"><span>Schätz-Börse</span><span>Frage ${f.nr} von ${f.anzahl}</span></div>`;
  if(ph==='frage'||ph==='zu'){
    return oben+`<div class="mitte"><div class="frage">${esc(f.text)}</div>${f.einheit?`<div class="einheit">Antwort in ${esc(f.einheit)}</div>`:f.typ==='jahr'?'<div class="einheit">Gesucht ist eine Jahreszahl</div>':''}
      ${ph==='frage'?`<div class="uhr" id="uhr"></div><div class="balken"><div id="balk"></div></div>`:`<div class="uhr">Zeit ist um!</div>`}
      ${S.beantwortet!=null?`<div class="sub">${S.beantwortet} von ${S.teams.length} Teams haben geantwortet</div>`:''}</div>`;
  }
  // aufgeloest
  const P=Rg.punkte_max;
  const res=S.ergebnisse.slice().sort((a,b)=>(b.punkte-a.punkte)||((a.wert==null)-(b.wert==null))||((a.abw??1e18)-(b.abw??1e18)));
  res.forEach((e,i)=>e.nr=i+1);
  S.ergebnisse=res;
  const einheit=f.einheit?' '+f.einheit:'';
  let h=oben+`<div class="frage klein">${esc(f.text)}</div><div class="loesung">${esc(f.loesung_anzeige||fmtWert(f.loesung,f.typ)+einheit)}</div>`;
  h+= res.some(e=>e.wert!=null) ? strahl() : '<div class="sub" style="text-align:center;margin:3vh">Keine Antworten.</div>';
  h+=`<div class="res ${res.length<=4?'eins':''}">`+res.map(e=>`<div class="row"><span class="nr" style="background:${farbe(e,P)}">${e.nr}</span><span class="name">${esc(e.name)}</span>
     <span>${e.wert==null?'<span class="muted">keine Antwort</span>':esc(fmtWert(e.wert,f.typ))}</span><span class="muted">${e.wert==null?'':esc(fmtAbw(e.abw,f.typ))}</span>
     <span class="p">${e.jeton?'<span class="jt">×'+Rg.jeton_faktor+'</span> ':''}${fmt(e.punkte)} P.</span></div>`).join('')+`</div>`;
  return h;
}
function rangliste(){
  return `<div class="overlay"><div class="titel" style="text-align:center">Rangliste</div><div class="rl">`+S.rangliste.map(r=>`<div class="z ${r.rang===1?'top':''}"><span class="t">${r.rang}.</span><span class="name">${esc(r.name)}</span><span class="t">${fmt(r.total)}</span></div>`).join('')+`</div></div>`;
}
function render(){
  let h='';
  if(S.modus==='lobby') h=lobby();
  else if(S.modus==='text') h=`<div class="mitte"><div class="titel name">${esc(S.text||'')}</div></div>`;
  else h=schaetz();
  if(S.rangliste) h+=rangliste();
  $('#app').innerHTML=h;
  tick();
}
setInterval(()=>{ if(S) tick(); },250);
live(laden);
</script></body></html>""".replace("/*CSS*/", CSS).replace("/*HELP*/", HELP)
REGIE_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Regie</title><style>/*CSS*/
.top{background:#0f2147;color:#fff;padding:10px 18px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;position:sticky;top:0;z-index:5}
.top b{margin-right:14px} .top button{background:transparent;color:#cfd8ea;padding:8px 12px} .top button.akt{background:#fff;color:#0f2147}
main{padding:16px 18px;max-width:1400px;margin:0 auto}
.banner{background:#fff3cd;border:1px solid #e0b84a;padding:12px 16px;border-radius:10px;margin-bottom:14px}
.banner button{margin-left:6px}
.zeile{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.knopf{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0;align-items:center}
button.gross{font-size:1.15em;padding:12px 20px}
.fragegross{font-size:1.35em;font-weight:600;margin:8px 0}
.lsg{font-size:1.6em;font-weight:800;color:#1a5fb4}
.warnung{color:#9a5b00;margin-top:4px}
.uhr{font-weight:800;font-variant-numeric:tabular-nums;margin-left:8px}
.chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{padding:4px 10px;border-radius:99px;background:#e3e8f0;font-weight:600}
.chip.done{background:#d7f0de;color:#145c2a} .chip.cur{background:#1a5fb4;color:#fff}
.plan{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.plan div{background:#eef1f6;padding:8px 12px;border-radius:8px}
.plan div.schlecht{background:#f6d6d9;color:#8a1520;font-weight:700}
.plan div.gut{background:#d7f0de;color:#145c2a;font-weight:700}
.grid2{display:grid;grid-template-columns:1fr 1.6fr;gap:14px} @media(max-width:1000px){.grid2{grid-template-columns:1fr}}
ol.liste{padding-left:1.6em;margin:6px 0} ol.liste li{margin:4px 0} .liste .z{display:flex;gap:6px;align-items:center} .liste .z span{flex:1}
.liste button{padding:2px 8px} .scroll{max-height:70vh;overflow:auto}
.stat button{padding:4px 8px;font-size:.85em}
.stat button.an{background:#1a5fb4;color:#fff} .stat button.anr{background:#e0a100;color:#fff} .stat button.aus{background:#e3e8f0;color:#1d2433}
tr.spielen{background:#eaf2ff} tr.reserve{background:#fff6e0}
.formgrid{display:grid;grid-template-columns:minmax(220px,320px) 130px 1fr;gap:8px 12px;align-items:center}
.formgrid input[type=number]{width:120px}
.code{font-family:ui-monospace,Consolas,monospace;font-size:2em;font-weight:800;letter-spacing:.12em}
.link{font-family:ui-monospace,Consolas,monospace;font-size:.9em;overflow-wrap:anywhere}
.toast{position:fixed;bottom:18px;right:18px;background:#1d2433;color:#fff;padding:12px 16px;border-radius:10px;max-width:420px;display:none;z-index:50}
.toast.err{background:#c01c28}
td input[type=number]{width:90px}
</style></head><body>
<div id="netz">Verbindung zum Server unterbrochen – versuche erneut …</div>
<div class="top"><b>Regie</b><span id="tabs"></span></div>
<main><div id="banner"></div><div id="inhalt"><p class="muted">Lade …</p></div></main><div id="toast" class="toast"></div>
<script>/*HELP*/
const KEY=new URLSearchParams(location.search).get('key')||'';
const TABS=[['spiel','Spiel'],['vorb','Vorbereitung'],['teams','Teams & Links'],['regeln','Regeln'],['punkte','Punkte'],['sich','Sicherung']];
let tab=localStorage.getItem('regieTab')||'vorb';
let S=null, E=null, F=[], FM={}, t0=0, dirty=false, gebaut='';
let filt={thema:'',schw:'',typ:'',q:'',nur:false};

async function api(p,b){
  const url=p+(p.includes('?')?'&':'?')+'key='+encodeURIComponent(KEY);
  const opt=b===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)};
  const r=await fetch(url,opt); let j={}; try{ j=await r.json(); }catch(e){}
  if(!r.ok){ const e=new Error(j.fehler||('Fehler '+r.status)); e.status=r.status; throw e; } return j;
}
function toast(m,err){ const d=$('#toast'); d.textContent=m; d.className='toast'+(err?' err':''); d.style.display='block'; clearTimeout(d._t); d._t=setTimeout(()=>d.style.display='none',err?6000:2500); }
async function aktion(a,b){ try{ await api('/api/regie/'+a,b||{}); await laden(true); return true; }catch(e){ toast(e.message,true); return false; } }

async function start(){
  try{ const j=await api('/api/regie/fragen'); F=j.fragen; F.forEach(f=>FM[f.id]=f); }
  catch(e){ if(e.status===403){ $('#inhalt').innerHTML=`<div class="karte"><h2>Kein Zugriff</h2><p>${esc(e.message)}</p><p class="muted">Das Passwort ist der Wert von <b>REGIE_KEY</b> bei Render (Environment).</p></div>`; return; } setTimeout(start,2000); return; }
  live(laden);
}
async function laden(force){
  try{
    const r=await api('/api/regie/state');
    const neu=!S || r.export.version!==S.export.version || r.boot!==S.boot;
    S=r; E=r.export; t0=Date.now(); $('#netz').style.display='none';
    sichern(); banner(); tabsZeichnen();
    if(neu||force) render(); else onlineAktualisieren();
  }catch(e){ if(e.status===403){ location.reload(); return; } $('#netz').style.display='block'; }
}
function tabsZeichnen(){ $('#tabs').innerHTML=TABS.map(([k,n])=>`<button class="${k===tab?'akt':''}" onclick="setTab('${k}')">${n}</button>`).join(''); }
function setTab(k){ tab=k; localStorage.setItem('regieTab',k); gebaut=''; tabsZeichnen(); render(true); }
function fokusDrin(){ const a=document.activeElement; return a && $('#inhalt').contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName); }
document.addEventListener('focusout',()=>setTimeout(()=>{ if(dirty && !fokusDrin()){ dirty=false; render(); } },200));
function render(zwingend){
  if(!S) return;
  if(!zwingend && fokusDrin()){ dirty=true; return; }
  const fn={spiel:tSpiel,vorb:tVorb,teams:tTeams,regeln:tRegeln,punkte:tPunkte,sich:tSich}[tab];
  fn(); tick();
}
function onlineAktualisieren(){
  document.querySelectorAll('[data-online]').forEach(el=>{ const id=el.dataset.online; const on=id==='_leinwand'?S.leinwand_online:S.online[id]; el.className='badge '+(on?'on':'off'); el.textContent=on?'online':'offline'; });
}
function onl(id){ const on=id==='_leinwand'?S.leinwand_online:S.online[id]; return `<span data-online="${esc(id)}" class="badge ${on?'on':'off'}">${on?'online':'offline'}</span>`; }
function restSek(){ if(S.rest==null) return null; return Math.max(0,S.rest-(Date.now()-t0)/1000); }
function tick(){ const u=$('#uhr'); if(!u||!S) return; const r=restSek(); u.textContent= r==null?'':'⏱ '+Math.ceil(r)+' s'; }
setInterval(tick,250);
function kurz(f){ if(!f) return '?'; const t=f.frage; return (t.length>70?t.slice(0,68)+'…':t); }

// ---------- Sicherung im Browser
function lese(k){ try{ return JSON.parse(localStorage.getItem(k)||'null'); }catch(e){ return null; } }
function hatInhalt(d){ return d && ((d.teams||[]).length || Object.keys(d.antworten||{}).length || Object.keys(d.manuell||{}).length); }
function sichern(){
  if(E.frisch) return;
  const alt=lese('spielSicherung');
  if(alt && alt.boot===S.boot && alt.version===E.version) return;
  if(alt && alt.boot!==S.boot && hatInhalt(alt.daten)) localStorage.setItem('spielSicherungVorher',JSON.stringify(alt));
  localStorage.setItem('spielSicherung',JSON.stringify({zeit:Date.now(),boot:S.boot,version:E.version,daten:E}));
}
function banner(){
  const alt=lese('spielSicherung'); let h='';
  if(E.frisch && alt && alt.boot!==S.boot && hatInhalt(alt.daten)){
    h+=`<div class="banner"><b>Der Server wurde neu gestartet.</b> Im Browser liegt eine Sicherung vom ${new Date(alt.zeit).toLocaleString('de-CH')} (${(alt.daten.teams||[]).length} Teams).
      <button onclick="wiederherstellen('spielSicherung')">Jetzt wiederherstellen</button></div>`;
  }
  if(S.ohne_passwort) h+=`<div class="banner">⚠ Kein <b>REGIE_KEY</b> gesetzt – Regie und Leinwand sind ohne Passwort erreichbar.</div>`;
  if($('#banner').innerHTML!==h) $('#banner').innerHTML=h;
}
async function wiederherstellen(k){ const alt=lese(k); if(!alt){ toast('Keine Sicherung gefunden.',true); return; }
  if(!confirm('Spielstand vom '+new Date(alt.zeit).toLocaleString('de-CH')+' wiederherstellen? Der aktuelle Stand auf dem Server wird ersetzt.')) return;
  if(await aktion('import',{daten:alt.daten})) toast('Spielstand wiederhergestellt.'); }

// ---------- Tab Spiel
function antwortenTabelle(f){
  const ph=E.spiel.phase; const rows=S.antworten_aktuell; const n=rows.filter(r=>r.ergebnis).length;
  let h=`<div class="karte"><h3 style="margin-top:0">Antworten: ${n} von ${rows.length} Teams ${ph!=='aufgeloest'&&n?'<span class="muted">(Punkte vorläufig)</span>':''}</h3>`;
  if(!rows.length) return h+`<p class="muted">Noch keine Teams angemeldet.</p></div>`;
  h+=`<table><tr><th>Team</th><th>Status</th><th>Antwort</th><th>Jeton</th><th>Abweichung</th><th>Punkte</th><th></th></tr>`;
  rows.forEach(r=>{ const e=r.ergebnis; const used=S.jetons[r.team_id]||0;
    h+=`<tr><td class="name">${esc(r.name)}</td><td>${onl(r.team_id)}</td>
      <td>${e?'<b>'+esc(fmtWert(e.wert,f.typ))+'</b>'+(e.von_regie?' <span class="badge">Regie</span>':''):'<span class="muted">–</span>'}</td>
      <td>${e&&e.jeton?'✓':''} <span class="muted">(${used}/${E.regeln.jetons})</span></td>
      <td>${e?esc(fmtAbw(e.abw,f.typ)):''}</td><td>${e?'<b>'+fmt(e.punkte)+'</b>':''}</td>
      <td><button class="sek" onclick="antwortEingeben('${r.team_id}')">Eingeben</button>${e?` <button class="sek" onclick="aktion('antwort_setzen',{team_id:'${r.team_id}',fid:'${f.id}',jeton:${!e.jeton}})">Jeton ${e.jeton?'weg':'setzen'}</button>`:''}</td></tr>`; });
  return h+`</table></div>`;
}
function antwortEingeben(tid){
  const r=S.antworten_aktuell.find(x=>x.team_id===tid); const fid=S.aktuelle_fid; if(!r||!fid) return;
  const v=prompt('Antwort für «'+r.name+'» eingeben.\n(Leer lassen = Antwort löschen)', r.ergebnis?r.ergebnis.wert:'');
  if(v===null) return;
  if(v.trim()===''){ aktion('antwort_setzen',{team_id:tid,fid,wert:null}); return; }
  const z=parseZahl(v); if(z===null){ toast('Keine gültige Zahl.',true); return; }
  aktion('antwort_setzen',{team_id:tid,fid,wert:z});
}
function textLeinwand(){ const t=prompt('Welcher Text soll auf der Leinwand stehen?', E.leinwand.text||'Gleich geht es weiter …'); if(t===null) return; aktion('leinwand',{modus:'text',text:t}); }
function ersetzen(){ const rid=$('#ersatz').value; if(!rid) return; if(!confirm('Aktuelle Frage durch «'+kurz(FM[rid])+'» ersetzen? Bisherige Antworten dieser Frage werden gelöscht.')) return; aktion('ersetzen',{reserve_fid:rid}); }
function tSpiel(){
  const sp=E.spiel, plan=E.plan, n=plan.length, lw=E.leinwand;
  let h=`<div class="karte"><div class="zeile"><b>Leinwand:</b>
    <button class="${lw.modus==='lobby'?'':'sek'}" onclick="aktion('leinwand',{modus:'lobby'})">Begrüssung / Anmeldung</button>
    <button class="${lw.modus==='schaetz'?'':'sek'}" onclick="aktion('leinwand',{modus:'schaetz'})">Schätz-Börse</button>
    <button class="${lw.modus==='text'?'':'sek'}" onclick="textLeinwand()">Text …</button>
    <button class="${lw.rangliste?'ok':'sek'}" onclick="aktion('leinwand',{rangliste:${!lw.rangliste}})">Rangliste ${lw.rangliste?'ausblenden':'einblenden'}</button>
    <span class="muted">Leinwand: ${onl('_leinwand')}</span></div>
    ${lw.modus==='text'?`<div class="muted" style="margin-top:6px">Text: «${esc(lw.text)}»</div>`:''}
    ${lw.modus==='lobby'?`<div class="muted" style="margin-top:6px">Spiel-Code: <b>${esc(E.spielcode)}</b> · Anmeldung ${E.anmeldung_offen?'offen':'geschlossen'} · ${E.teams.length} Teams</div>`:''}</div>`;
  if(!n){ $('#inhalt').innerHTML=h+`<div class="karte">Noch keine Fragen ausgewählt. Wähle sie unter <a href="#" onclick="setTab('vorb');return false">Vorbereitung</a> aus.</div>`; return; }
  h+=`<div class="karte"><div class="chips">${plan.map((fid,i)=>{ const d=sp.aufgedeckt.includes(fid), c=i===sp.index&&sp.phase!=='ende'; return `<span class="chip ${c?'cur':d?'done':''}" title="${esc(kurz(FM[fid]))}">${i+1}${d?' ✓':''}</span>`; }).join('')}</div></div>`;
  if(sp.phase==='ende'){
    h+=`<div class="karte"><h2>Schätz-Börse beendet</h2><p>Die Rangliste ist auf der Leinwand eingeblendet. Punkte der weiteren Spiele trägst du unter «Punkte» ein.</p><button class="sek" onclick="aktion('zurueck')">← Zurück zur letzten Frage</button></div>`;
    $('#inhalt').innerHTML=h; return;
  }
  const fid=plan[sp.index], f=FM[fid]||{id:fid,frage:'(Frage nicht im Katalog)',typ:'zahl'};
  const phT={bereit:'noch nicht gezeigt',frage:'Teams antworten',zu:'Zeit abgelaufen – bereit zum Auflösen',aufgeloest:'aufgelöst'}[sp.phase];
  let b='';
  if(sp.phase==='bereit') b=`<button class="gross" onclick="aktion('frage_zeigen')">▶ Frage ${sp.index+1} zeigen</button>`;
  if(sp.phase==='frage') b=`<button class="sek" onclick="aktion('zeit_plus',{s:15})">+15 s</button><button onclick="aktion('schliessen')">Antworten jetzt schliessen</button>`;
  if(sp.phase==='zu') b=`<button class="gross ok" onclick="aktion('aufloesen')">Auflösen</button><button class="sek" onclick="aktion('zeit_plus',{s:15})">Nochmals 15 s öffnen</button>`;
  if(sp.phase==='aufgeloest') b= sp.index<n-1 ? `<button class="gross" onclick="aktion('naechste')">▶ Nächste Frage zeigen (${sp.index+2})</button>` : `<button class="gross ok" onclick="aktion('naechste')">Schätz-Börse beenden und Rangliste zeigen</button>`;
  let b2='';
  if(sp.index>0) b2+=`<button class="sek" onclick="aktion('zurueck')">← Vorherige Frage</button>`;
  if(sp.phase==='frage'||sp.phase==='zu') b2+=`<button class="sek" onclick="if(confirm('Frage abbrechen? Die Antworten dieser Frage werden gelöscht.')) aktion('abbrechen')">Frage abbrechen</button>`;
  if(sp.phase!=='aufgeloest' && E.reserve.length) b2+=`<select id="ersatz">${E.reserve.map(r=>`<option value="${esc(r)}">${esc(kurz(FM[r]))}</option>`).join('')}</select><button class="sek" onclick="ersetzen()">Durch Reserve ersetzen</button>`;
  h+=`<div class="karte"><div class="muted">Frage ${sp.index+1} von ${n} · ${f.typ==='jahr'?'Jahreszahl':'Zahl'} · ${esc(f.thema||'')} · <b>${phT}</b><span id="uhr" class="uhr"></span></div>
    <div class="fragegross">${esc(f.frage)}</div>
    <div>Lösung: <span class="lsg">${esc(f.anzeige||fmtWert(f.loesung,f.typ))}</span></div>
    ${f.info?`<div class="muted">Info: ${esc(f.info)}</div>`:''}${f.pruefen?`<div class="warnung">⚠ ${esc(f.pruefen)}</div>`:''}
    <div class="knopf">${b}</div>${b2?`<div class="knopf">${b2}</div>`:''}</div>`;
  h+=antwortenTabelle(f);
  $('#inhalt').innerHTML=h;
}

// ---------- Tab Vorbereitung
function planung(){
  const R=E.regeln, n=E.plan.length, dauer=R.einfuehrung_min+n*R.min_pro_frage, max=n*R.punkte_max;
  const maxJ=max+Math.min(R.jetons,n)*R.punkte_max*(R.jeton_faktor-1);
  const z=E.plan.filter(id=>FM[id]&&FM[id].typ==='zahl').length;
  return {n,dauer,max,maxJ,z,j:n-z,lang:dauer>R.zielzeit_min};
}
function gesperrt(i){ const sp=E.spiel; const gest=sp.phase!=='bereit'||sp.index>0||sp.aufgedeckt.length; if(!gest) return false; if(sp.phase==='ende') return true; return i<sp.index || (i===sp.index && sp.phase!=='bereit'); }
function tVorb(){
  if(gebaut!=='vorb'){
    gebaut='vorb';
    const themen=[...new Set(F.map(f=>f.thema).filter(Boolean))], schw=[...new Set(F.map(f=>f.schwierigkeit).filter(Boolean))];
    $('#inhalt').innerHTML=`<div class="grid2"><div><div class="karte" id="planbox"></div></div>
     <div class="karte"><h3 style="margin-top:0">Fragenkatalog (${F.length})</h3>
      <div class="zeile" style="margin-bottom:10px">
       <select id="f_thema"><option value="">Alle Themen</option>${themen.map(t=>`<option>${esc(t)}</option>`).join('')}</select>
       <select id="f_schw"><option value="">Alle Schwierigkeiten</option>${schw.map(t=>`<option>${esc(t)}</option>`).join('')}</select>
       <select id="f_typ"><option value="">Zahl + Jahr</option><option value="zahl">Nur Zahl</option><option value="jahr">Nur Jahr</option></select>
       <input id="f_q" placeholder="Suchen …" style="flex:1;min-width:140px">
       <label><input type="checkbox" id="f_nur"> nur ausgewählte</label></div>
      <div class="scroll" id="katalog"></div></div></div>`;
    $('#f_thema').value=filt.thema; $('#f_schw').value=filt.schw; $('#f_typ').value=filt.typ; $('#f_q').value=filt.q; $('#f_nur').checked=filt.nur;
    const upd=()=>{ filt={thema:$('#f_thema').value,schw:$('#f_schw').value,typ:$('#f_typ').value,q:$('#f_q').value.trim().toLowerCase(),nur:$('#f_nur').checked}; katalog(); };
    ['f_thema','f_schw','f_typ','f_nur'].forEach(id=>$('#'+id).onchange=upd); $('#f_q').oninput=upd;
  }
  planBox(); katalog();
}
function planBox(){
  const p=planung(), R=E.regeln, sp=E.spiel;
  const gest=sp.phase!=='bereit'||sp.index>0||sp.aufgedeckt.length;
  let h=`<h3 style="margin-top:0">Ablauf</h3><div class="plan">
    <div>${p.n} Fragen <span class="muted">(${p.z} Zahl, ${p.j} Jahr)</span></div><div>${E.reserve.length} Reserve</div>
    <div class="${p.lang?'schlecht':'gut'}">ca. ${fmt(Math.round(p.dauer*10)/10)} Min. ${p.lang?'– länger als '+fmt(R.zielzeit_min)+' Min.!':'✓'}</div>
    <div>max. ${fmt(p.max)} P. <span class="muted">(mit Jetons ${fmt(p.maxJ)})</span></div></div>
    <div class="muted" style="font-size:.85em">Dauer = ${fmt(R.einfuehrung_min)} Min. Einführung + ${fmt(R.min_pro_frage)} Min. pro Frage (einstellbar unter «Regeln»)</div>`;
  h+=`<h4>Spielen (Reihenfolge)</h4>`+(E.plan.length?`<ol class="liste">${E.plan.map((id,i)=>{ const f=FM[id]; const lock=gesperrt(i);
    return `<li><div class="z"><span>${esc(kurz(f))} <span class="muted">· ${f?(f.typ==='jahr'?'Jahr':'Zahl'):''}</span>${lock?' <span class="badge">gespielt</span>':''}</span>
    <button class="sek" ${lock||i===0||gesperrt(i-1)?'disabled':''} onclick="aktion('verschieben',{fid:'${id}',richtung:-1})">↑</button>
    <button class="sek" ${lock||i===E.plan.length-1?'disabled':''} onclick="aktion('verschieben',{fid:'${id}',richtung:1})">↓</button>
    <button class="sek" ${lock?'disabled':''} title="In die Reserve" onclick="aktion('auswahl',{fid:'${id}',status:'reserve'})">R</button>
    <button class="sek" ${lock?'disabled':''} title="Entfernen" onclick="aktion('auswahl',{fid:'${id}',status:'keine'})">✕</button></div></li>`; }).join('')}</ol>`:'<p class="muted">Noch keine Fragen – im Katalog auf «Spielen» klicken.</p>');
  h+=`<h4>Reserve</h4>`+(E.reserve.length?`<ol class="liste">${E.reserve.map((id,i)=>`<li><div class="z"><span>${esc(kurz(FM[id]))}</span>
    <button class="sek" ${i===0?'disabled':''} onclick="aktion('verschieben',{fid:'${id}',richtung:-1})">↑</button>
    <button class="sek" ${i===E.reserve.length-1?'disabled':''} onclick="aktion('verschieben',{fid:'${id}',richtung:1})">↓</button>
    <button class="sek" onclick="aktion('auswahl',{fid:'${id}',status:'spielen'})">→ Spielen</button>
    <button class="sek" onclick="aktion('auswahl',{fid:'${id}',status:'keine'})">✕</button></div></li>`).join('')}</ol>`:'<p class="muted">Keine Reservefragen.</p>');
  h+=`<div class="knopf"><button class="sek" ${gest?'disabled':''} onclick="if(confirm('Auswahl durch den Vorschlag ersetzen?')) aktion('vorschlag')">Vorschlag laden</button>
    <button class="sek" ${gest?'disabled':''} onclick="if(confirm('Ganze Auswahl leeren?')) aktion('leeren')">Auswahl leeren</button></div>
    ${gest?'<p class="muted" style="font-size:.85em">Das Spiel läuft: Gespielte Fragen sind gesperrt. Kommende Fragen kannst du noch ändern.</p>':''}`;
  $('#planbox').innerHTML=h;
}
function katalog(){
  if(!$('#katalog')) return;
  const st=id=>E.plan.includes(id)?'spielen':E.reserve.includes(id)?'reserve':'';
  const liste=F.filter(f=>(!filt.thema||f.thema===filt.thema)&&(!filt.schw||f.schwierigkeit===filt.schw)&&(!filt.typ||f.typ===filt.typ)
    &&(!filt.nur||st(f.id))&&(!filt.q||(f.frage+' '+f.info+' '+f.thema).toLowerCase().includes(filt.q)));
  let h=`<table><tr><th>Auswahl</th><th>Frage</th><th>Lösung</th></tr>`;
  liste.forEach(f=>{ const s=st(f.id); const pos=E.plan.indexOf(f.id); const lock=pos>=0&&gesperrt(pos);
    h+=`<tr class="${s}"><td class="stat" style="white-space:nowrap">
      <button class="${s==='spielen'?'an':'aus'}" ${lock?'disabled':''} onclick="aktion('auswahl',{fid:'${f.id}',status:'spielen'})">Spielen${pos>=0?' ('+(pos+1)+')':''}</button>
      <button class="${s==='reserve'?'anr':'aus'}" ${lock?'disabled':''} onclick="aktion('auswahl',{fid:'${f.id}',status:'reserve'})">Reserve</button>
      <button class="aus" ${lock||!s?'disabled':''} onclick="aktion('auswahl',{fid:'${f.id}',status:'keine'})">–</button></td>
      <td><b>${esc(f.frage)}</b><div class="muted" style="font-size:.85em">${f.typ==='jahr'?'Jahr':'Zahl'} · ${esc(f.thema)} · ${esc(f.schwierigkeit)}${f.info?' · '+esc(f.info):''}</div>${f.pruefen?`<div class="warnung" style="font-size:.85em">⚠ ${esc(f.pruefen)}</div>`:''}</td>
      <td style="white-space:nowrap">${esc(f.anzeige||fmtWert(f.loesung,f.typ))}</td></tr>`; });
  if(!liste.length) h+=`<tr><td colspan="3" class="muted">Keine Fragen für diesen Filter.</td></tr>`;
  $('#katalog').innerHTML=h+'</table>';
}

// ---------- Tab Teams & Links
function kopieren(t){ navigator.clipboard.writeText(t).then(()=>toast('Kopiert.'),()=>prompt('Kopieren:',t)); }
function umbenennen(id){ const t=E.teams.find(x=>x.id===id); const n=prompt('Neuer Name für «'+t.name+'»:',t.name); if(n===null||!n.trim()) return; aktion('team_umbenennen',{team_id:id,name:n}); }
function loeschen(id){ const t=E.teams.find(x=>x.id===id); if(!confirm('Team «'+t.name+'» löschen? Seine Antworten und Punkte werden ebenfalls gelöscht.')) return; aktion('team_loeschen',{team_id:id}); }
function tTeams(){
  const o=location.origin, lwLink=o+'/leinwand?lw='+S.lw_key, ptLink=o+'/punkte?key='+encodeURIComponent(KEY);
  let h=`<div class="grid2"><div><div class="karte"><h3 style="margin-top:0">Anmeldung</h3>
    <div class="muted">Gemeinsamer Spiel-Code</div><div class="code">${esc(E.spielcode)}</div>
    <div class="knopf"><button class="sek" onclick="if(confirm('Neuen Spiel-Code erzeugen? Bereits angemeldete Teams bleiben angemeldet.')) aktion('neuer_code')">Neuer Code</button></div>
    <p>Anmeldung ist <b>${E.anmeldung_offen?'offen':'geschlossen'}</b>.
    <button class="${E.anmeldung_offen?'warn':'ok'}" onclick="aktion('anmeldung',{offen:${!E.anmeldung_offen}})">${E.anmeldung_offen?'Anmeldung schliessen':'Anmeldung öffnen'}</button></p>
    <p>Höchstens <input type="number" min="1" max="50" value="${E.max_teams}" style="width:80px" onchange="aktion('max_teams',{n:this.value})"> Teams</p>
    <p class="muted" style="font-size:.9em">Ist die Anmeldung geschlossen, kommen keine neuen Teams dazu. Angemeldete Teams können sich mit dem Spiel-Code trotzdem auf einem anderen Gerät wieder einloggen.</p></div>
    <div class="karte"><h3 style="margin-top:0">Links</h3>
    <p><b>Teams</b><br><span class="link">${esc(o)}/</span> <button class="sek" onclick="kopieren('${o}/')">Kopieren</button></p>
    <p><b>Leinwand</b> ${onl('_leinwand')}<br><span class="link">${esc(lwLink)}</span> <button class="sek" onclick="kopieren('${lwLink}')">Kopieren</button></p>
    <p><b>Punkte-Eingabe (Handy Moderation)</b><br><span class="link">${esc(ptLink)}</span> <button class="sek" onclick="kopieren('${ptLink}')">Kopieren</button></p>
    <p class="muted" style="font-size:.9em">Leinwand- und Punkte-Link nicht an Teams weitergeben.</p></div></div>
    <div class="karte"><h3 style="margin-top:0">Teams (${E.teams.length} von max. ${E.max_teams})</h3>`;
  if(!E.teams.length) h+=`<p class="muted">Noch keine Teams. Sie melden sich auf ${esc(o)} mit dem Spiel-Code an.</p>`;
  else h+=`<table><tr><th>#</th><th>Name</th><th>Status</th><th>Jetons</th><th></th></tr>`+E.teams.map((t,i)=>`<tr><td>${i+1}</td><td class="name"><b>${esc(t.name)}</b></td><td>${onl(t.id)}</td><td>${S.jetons[t.id]||0}/${E.regeln.jetons}</td>
     <td style="white-space:nowrap"><button class="sek" onclick="umbenennen('${t.id}')">Umbenennen</button> <button class="sek" onclick="loeschen('${t.id}')">Löschen</button></td></tr>`).join('')+`</table>`;
  $('#inhalt').innerHTML=h+`</div></div>`;
}

// ---------- Tab Regeln
const RF=[['punkte_max','Punkte bei genauem Treffer','',1],['toleranz_prozent','Zahlen: 0 Punkte ab Abweichung von','%',1],['toleranz_jahre','Jahreszahlen: 0 Punkte ab Abweichung von','Jahren',1],
  ['jetons','Jetons pro Team','',1],['jeton_faktor','Jeton multipliziert Punkte mit','×',1],['antwortzeit','Antwortzeit pro Frage','Sekunden',1],
  ['min_pro_frage','Zeitplanung: Minuten pro Frage','Min.',0.25],['einfuehrung_min','Zeitplanung: Einführung','Min.',0.5],['zielzeit_min','Zeitplanung: Zielzeit','Min.',1]];
function stufen(P,T,einheit){
  const g=x=>fmt(Math.round(x*T*10)/10)+' '+einheit; const out=[];
  if(P===1) return ['1 P.: unter '+g(1)+' daneben','0 P.: ab '+g(1)];
  for(let k=P;k>=1;k--){ if(k===P) out.push(k+' P.: bis '+g(0.5/P)+' daneben'); else if(k>1) out.push(k+' P.: bis '+g((P-k+0.5)/P)); else out.push('1 P.: unter '+g(1)); }
  out.push('0 P.: ab '+g(1)); return out;
}
function regelVorschau(){
  const v=id=>parseFloat($('#r_'+id).value);
  const P=Math.round(v('punkte_max'))||1;
  $('#stufen').innerHTML=`<b>Zahlen</b> (Abweichung in %): ${stufen(P,v('toleranz_prozent')||1,'%').join(' · ')}<br><b>Jahreszahlen</b> (Abweichung in Jahren): ${stufen(P,v('toleranz_jahre')||1,'Jahre').join(' · ')}<br>
    <b>Jeton:</b> Punkte der Frage ×${Math.round(v('jeton_faktor'))||1}, jedes Team hat ${Math.round(v('jetons'))||0} Jetons.`;
}
function tRegeln(){
  if(gebaut==='regeln') return;
  gebaut='regeln';
  const R=E.regeln;
  $('#inhalt').innerHTML=`<div class="karte"><h3 style="margin-top:0">Regeln Schätz-Börse</h3><div class="formgrid">
    ${RF.map(([k,l,e,st])=>`<label for="r_${k}">${l}</label><input type="number" id="r_${k}" step="${st}" value="${R[k]}"><span class="muted">${e}</span>`).join('')}
    <label for="r_zeige">Leinwand zeigt «x von y Teams haben geantwortet»</label><input type="checkbox" id="r_zeige" ${R.zeige_antwortzahl?'checked':''} style="width:24px;height:24px"><span></span></div>
    <div class="karte" style="background:#eef1f6;margin-top:14px" id="stufen"></div>
    <div class="knopf"><button onclick="regelnSpeichern()">Speichern</button><button class="sek" onclick="regelnStandard()">Standardwerte eintragen</button><button class="sek" onclick="gebaut='';render(true)">Änderungen verwerfen</button></div>
    <p class="muted" style="font-size:.9em">Änderungen gelten sofort – auch für schon aufgelöste Fragen (die Punkte werden neu berechnet). Die Antwortzeit gilt ab der nächsten Frage.</p></div>`;
  RF.forEach(([k])=>$('#r_'+k).oninput=regelVorschau); regelVorschau();
}
function regelnStandard(){ const R=S.standard_regeln; RF.forEach(([k])=>$('#r_'+k).value=R[k]); $('#r_zeige').checked=R.zeige_antwortzahl; regelVorschau(); }
async function regelnSpeichern(){ const r={}; RF.forEach(([k])=>r[k]=$('#r_'+k).value); r.zeige_antwortzahl=$('#r_zeige').checked;
  if(await aktion('regeln',{regeln:r})){ toast('Regeln gespeichert.'); gebaut=''; render(true); } }

// ---------- Tab Punkte
function tPunkte(){
  const sp=S.spiele, rows=S.punkte;
  let h=`<div class="karte"><div class="zeile"><h3 style="margin:0;flex:1">Punkte</h3>
    <button class="${E.leinwand.rangliste?'ok':'sek'}" onclick="aktion('leinwand',{rangliste:${!E.leinwand.rangliste}})">Rangliste auf Leinwand ${E.leinwand.rangliste?'ausblenden':'einblenden'}</button></div>
    <p class="muted">Die Schätz-Börse wird automatisch gezählt. Die anderen Spiele trägst du hier oder auf dem Handy (Punkte-Link unter «Teams & Links») ein. Die Werte werden beim Verlassen des Feldes gespeichert.</p>`;
  if(!rows.length){ $('#inhalt').innerHTML=h+'<p class="muted">Noch keine Teams.</p></div>'; return; }
  h+=`<div style="overflow:auto"><table><tr><th>Team</th><th>Schätz-Börse</th>${sp.map(([k,n])=>`<th>${esc(n)}</th>`).join('')}<th>Total</th><th>Rang</th></tr>`;
  rows.forEach(r=>{ const rg=S.rangliste.find(x=>x.id===r.id);
    h+=`<tr><td class="name"><b>${esc(r.name)}</b></td><td>${fmt(r.teile.schaetz)}</td>${sp.map(([k])=>`<td><input type="number" step="any" value="${r.teile[k]||''}" placeholder="0" onchange="aktion('punkte',{team_id:'${r.id}',spiel:'${k}',wert:this.value})"></td>`).join('')}
      <td><b>${fmt(r.total)}</b></td><td>${rg?rg.rang+'.':''}</td></tr>`; });
  $('#inhalt').innerHTML=h+`</table></div></div>`;
}

// ---------- Tab Sicherung
function herunterladen(){ const blob=new Blob([JSON.stringify(E,null,1)],{type:'application/json'}); const a=document.createElement('a'); a.href=URL.createObjectURL(blob);
  a.download='spielstand_'+new Date().toISOString().slice(0,16).replace(/[:T]/g,'-')+'.json'; a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),2000); }
function hochladen(inp){ const f=inp.files[0]; if(!f) return; const rd=new FileReader(); rd.onload=async()=>{ try{ const d=JSON.parse(rd.result);
  if(!confirm('Spielstand aus «'+f.name+'» laden? Der aktuelle Stand wird ersetzt.')) return; if(await aktion('import',{daten:d})) toast('Spielstand geladen.'); }catch(e){ toast('Datei ist keine gültige Sicherung.',true); } inp.value=''; }; rd.readAsText(f); }
function tSich(){
  const a=lese('spielSicherung'), v=lese('spielSicherungVorher');
  const info=x=>x?`${new Date(x.zeit).toLocaleString('de-CH')} · ${(x.daten.teams||[]).length} Teams`:'keine';
  $('#inhalt').innerHTML=`<div class="karte"><h3 style="margin-top:0">Sicherung</h3>
   <p>Dieser Browser speichert den Spielstand nach jeder Änderung automatisch. Startet der Server neu, erscheint oben ein Hinweis zum Wiederherstellen.</p>
   <table><tr><td>Letzte automatische Sicherung</td><td>${info(a)}</td><td><button class="sek" ${a?'':'disabled'} onclick="wiederherstellen('spielSicherung')">Wiederherstellen</button></td></tr>
   <tr><td>Sicherung vor dem letzten Server-Neustart</td><td>${info(v)}</td><td><button class="sek" ${v?'':'disabled'} onclick="wiederherstellen('spielSicherungVorher')">Wiederherstellen</button></td></tr></table>
   <div class="knopf"><button onclick="herunterladen()">Spielstand als Datei herunterladen</button>
   <label class="sek" style="background:#e3e8f0;padding:9px 14px;border-radius:8px;cursor:pointer">Spielstand aus Datei laden <input type="file" accept=".json,application/json" style="display:none" onchange="hochladen(this)"></label></div></div>
   <div class="karte"><h3 style="margin-top:0">Zurücksetzen</h3>
   <p>Fragenauswahl und Regeln bleiben in beiden Fällen erhalten.</p>
   <div class="knopf"><button class="warn" onclick="if(confirm('Alle Antworten und Punkte löschen? Die Teams bleiben angemeldet.')) aktion('reset_spiel')">Spielstand zurücksetzen (Teams bleiben)</button>
   <button class="warn" onclick="if(confirm('Wirklich alles zurücksetzen? Alle Teams, Antworten und Punkte werden gelöscht.')) aktion('reset_alles')">Alles zurücksetzen (inkl. Teams)</button></div></div>`;
}
start();
</script></body></html>""".replace("/*CSS*/", CSS).replace("/*HELP*/", HELP)
PUNKTE_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Punkte</title><style>/*CSS*/
body{font-size:18px} main{max-width:640px;margin:0 auto;padding:14px}
.spiele{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.spiele button{flex:1 1 30%;padding:12px 6px}
.spiele button.aus{background:#e3e8f0;color:#1d2433}
.t{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid #e6e9ef}
.t span{flex:1} .t input{width:110px;font-size:1.2em;text-align:right}
.ok{color:#1a7f37;width:1.2em}
</style></head><body><div id="netz">Verbindung unterbrochen – versuche erneut …</div><main id="app"><p class="muted">Lade …</p></main>
<script>/*HELP*/
const KEY=new URLSearchParams(location.search).get('key')||'';
let S=null, spiel=localStorage.getItem('punkteSpiel')||'millionaer', dirty=false, ver=-1;
async function api(p,b){ const url=p+'?key='+encodeURIComponent(KEY); const opt=b===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)};
  const r=await fetch(url,opt); let j={}; try{ j=await r.json(); }catch(e){} if(!r.ok){ const e=new Error(j.fehler||('Fehler '+r.status)); e.status=r.status; throw e; } return j; }
async function laden(){
  try{ S=await api('/api/regie/state'); $('#netz').style.display='none'; if(S.export.version!==ver){ ver=S.export.version; render(); } }
  catch(e){ if(e.status===403){ $('#app').innerHTML=`<h2>Kein Zugriff</h2><p>${esc(e.message)}</p>`; return; } $('#netz').style.display='block'; }
}
function fokus(){ const a=document.activeElement; return a && a.tagName==='INPUT'; }
document.addEventListener('focusout',()=>setTimeout(()=>{ if(dirty&&!fokus()){ dirty=false; render(); } },200));
async function speichern(inp){ const ok=inp.parentElement.querySelector('.ok'); ok.textContent='…';
  try{ await api('/api/regie/punkte',{team_id:inp.dataset.id,spiel,wert:inp.value}); ok.textContent='✓'; }catch(e){ ok.textContent='✗'; alert(e.message); } }
function setSpiel(k){ spiel=k; localStorage.setItem('punkteSpiel',k); render(true); }
function render(zw){
  if(!S) return; if(!zw&&fokus()){ dirty=true; return; }
  const name=(S.spiele.find(x=>x[0]===spiel)||['',''])[1];
  let h=`<h2 style="margin:4px 0">Punkte eintragen</h2><div class="spiele">${S.spiele.map(([k,n])=>`<button class="${k===spiel?'':'aus'}" onclick="setSpiel('${k}')">${esc(n)}</button>`).join('')}</div>
   <div class="karte"><b>${esc(name)}</b>`;
  if(!S.punkte.length) h+='<p class="muted">Noch keine Teams.</p>';
  S.punkte.forEach(r=>{ const v=r.teile[spiel]; h+=`<div class="t"><span class="name">${esc(r.name)}</span><input type="number" inputmode="decimal" step="any" data-id="${r.id}" value="${v||''}" placeholder="0" onchange="speichern(this)"><b class="ok"></b></div>`; });
  h+=`</div><div class="karte"><b>Zwischenstand</b>${S.rangliste.map(r=>`<div class="t"><span class="name">${r.rang}. ${esc(r.name)}</span><b>${fmt(r.total)}</b></div>`).join('')}</div>`;
  $('#app').innerHTML=h;
}
live(laden);
</script></body></html>""".replace("/*CSS*/", CSS).replace("/*HELP*/", HELP)


def main():
    threading.Thread(target=ticker, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print("Spiel laeuft auf Port %d - %d Fragen geladen." % (PORT, len(FRAGEN)), flush=True)
    if not REGIE_KEY:
        print("WARNUNG: Kein REGIE_KEY gesetzt - Regie ohne Passwort erreichbar.", flush=True)
    print("Lokal: http://localhost:%d/regie" % PORT + ("?key=..." if REGIE_KEY else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Beendet.")


if __name__ == "__main__":
    main()
