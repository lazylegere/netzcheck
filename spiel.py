#!/usr/bin/env python3
"""
spiel.py - Quiz-Server: Schätz-Börse und Punkte für weitere Spiele.
Nur Python-Standardbibliothek (Python 3.7+).

Benötigte Dateien im selben Ordner:
  fragen.json          Fragenkatalog
  erklaerungen.json    Spielerklärungen für Leinwand und Teams
  basis.css, basis.js  gemeinsames Aussehen und Hilfsfunktionen aller Seiten
  seite_team.html, seite_regie.html, seite_leinwand.html, seite_punkte.html
Optional:
  logo.svg oder logo.png (auch .jpg/.webp) - wird automatisch angezeigt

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


# ------------------------------------------------------------------ Spielerklärungen

def lade_erklaerungen():
    pfad = os.path.join(BASIS, "erklaerungen.json")
    try:
        with open(pfad, encoding="utf-8") as fh:
            daten = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: erklaerungen.json nicht gefunden - keine Spielerklärungen.", flush=True)
        return []
    except ValueError as e:
        print("FEHLER: erklaerungen.json ist kein gültiges JSON (%s)." % e, flush=True)
        return []
    liste = daten.get("erklaerungen", []) if isinstance(daten, dict) else daten
    aus, keys = [], set()
    for i, e in enumerate(liste):
        if not isinstance(e, dict) or not e.get("spiel") or not e.get("titel"):
            print("WARNUNG: Erklärung %d ohne «spiel» oder «titel» übersprungen." % (i + 1), flush=True)
            continue
        k = str(e["spiel"])
        if k in keys:
            continue
        keys.add(k)
        punkte = e.get("punkte") or []
        if isinstance(punkte, str):
            punkte = [punkte]
        aus.append({"spiel": k, "titel": str(e["titel"]), "symbol": str(e.get("symbol") or ""),
                    "punkte": [str(p) for p in punkte]})
    return aus


ERKLAERUNGEN = lade_erklaerungen()
EMAP = {e["spiel"]: e for e in ERKLAERUNGEN}


class _Werte(dict):
    def __missing__(self, k):
        return "{" + k + "}"


def zahl_text(v):
    if isinstance(v, bool):
        return "ja" if v else "nein"
    if isinstance(v, float) and v == int(v):
        v = int(v)
    if isinstance(v, (int, float)):
        return ("%s" % v).replace(".", ",")
    return str(v)


def erklaerung_fertig(key):
    """Erklärung mit eingesetzten Zahlen aus den aktuellen Regeln, z. B. {jetons}."""
    e = EMAP.get(key)
    if not e:
        return None
    werte = _Werte({k: zahl_text(v) for k, v in S["regeln"].items()})
    werte["anzahl"] = str(len(S["plan"]))

    def fuell(t):
        try:
            return str(t).format_map(werte)
        except (ValueError, IndexError, KeyError):
            return str(t)

    return {"spiel": e["spiel"], "titel": fuell(e["titel"]), "symbol": e["symbol"],
            "punkte": [fuell(p) for p in e["punkte"]]}


# ------------------------------------------------------------------ Logo

LOGO_DATEIEN = [("logo.svg", "image/svg+xml"), ("logo.png", "image/png"), ("logo.jpg", "image/jpeg"),
                ("logo.jpeg", "image/jpeg"), ("logo.webp", "image/webp")]


def lade_logo():
    for name, ctype in LOGO_DATEIEN:
        pfad = os.path.join(BASIS, name)
        if os.path.isfile(pfad):
            with open(pfad, "rb") as fh:
                return name, ctype, fh.read()
    return None


LOGO = lade_logo()


# ------------------------------------------------------------------ Zustand

def code_aus_key():
    h = int(hashlib.sha256(("spielcode:" + REGIE_KEY).encode()).hexdigest(), 16)
    return str(1000 + h % 9000)


def vorschlag_listen():
    plan = sorted([f for f in FRAGEN if isinstance(f.get("vorschlag"), int)], key=lambda f: f["vorschlag"])
    reserve = [f["id"] for f in FRAGEN if f.get("vorschlag") == "R"]
    return [f["id"] for f in plan], reserve


def neues_spiel():
    return {"phase": "bereit", "index": 0, "deadline": None, "aufgedeckt": []}


def neue_leinwand():
    return {"modus": "lobby", "rangliste": False, "text": "", "erklaerung": ""}


def neuer_zustand():
    plan, reserve = vorschlag_listen()
    return {
        "version": 1, "frisch": True, "spielcode": code_aus_key(), "anmeldung_offen": True, "max_teams": 9,
        "teams": [], "plan": plan, "reserve": reserve, "regeln": dict(STANDARD_REGELN),
        "spiel": neues_spiel(), "antworten": {}, "manuell": {},
        "leinwand": neue_leinwand(),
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
    sp, R, lw = S["spiel"], S["regeln"], S["leinwand"]
    fid = aktuelle_fid()
    f = FMAP.get(fid) if fid else None
    benutzt = jetons_benutzt(t["id"])
    out = {"team": {"id": t["id"], "name": t["name"]}, "phase": sp["phase"], "jetons_max": R["jetons"],
           "jetons_rest": max(0, R["jetons"] - benutzt), "jeton_faktor": R["jeton_faktor"],
           "punkte": schaetz_punkte(t["id"]), "frage": None, "antwort": None, "ergebnis": None, "rest": None,
           "erklaerung": None}
    if f and sp["phase"] in ("frage", "zu", "aufgeloest"):
        out["frage"] = frage_oeffentlich(f, fid, sp["phase"] == "aufgeloest")
        a = S["antworten"].get(fid, {}).get(t["id"])
        if a:
            out["antwort"] = {"wert": a["wert"], "jeton": bool(a.get("jeton"))}
        if sp["phase"] == "aufgeloest":
            out["ergebnis"] = ergebnis(fid, t["id"])
        out["rest"] = rest()
    # Erklärung nur, solange keine Frage läuft
    if lw.get("modus") == "erklaerung" and sp["phase"] not in ("frage", "zu"):
        out["erklaerung"] = erklaerung_fertig(lw.get("erklaerung"))
    return out


def sicht_leinwand():
    pruefe_zeit()
    sp, R, lw = S["spiel"], S["regeln"], S["leinwand"]
    out = {"modus": lw["modus"], "text": lw["text"], "phase": sp["phase"],
           "teams": [{"id": t["id"], "name": t["name"]} for t in S["teams"]],
           "anmeldung_offen": S["anmeldung_offen"], "spielcode": None, "frage": None, "rest": None,
           "beantwortet": None, "ergebnisse": None, "rangliste": None, "anzahl": len(S["plan"]),
           "nr": sp["index"] + 1, "erste": sp["index"] == 0 and not sp["aufgedeckt"], "erklaerung": None,
           "regeln": {"punkte_max": R["punkte_max"], "jetons": R["jetons"], "jeton_faktor": R["jeton_faktor"],
                      "toleranz_prozent": R["toleranz_prozent"], "toleranz_jahre": R["toleranz_jahre"],
                      "antwortzeit": R["antwortzeit"]}}
    if lw["modus"] == "lobby" and S["anmeldung_offen"]:
        out["spielcode"] = S["spielcode"]
    if lw["modus"] == "erklaerung":
        out["erklaerung"] = erklaerung_fertig(lw.get("erklaerung"))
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
            "standard_regeln": STANDARD_REGELN,
            "erklaerungen": [{"spiel": e["spiel"], "titel": e["titel"], "symbol": e["symbol"]} for e in ERKLAERUNGEN]}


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
        if b["modus"] not in ("lobby", "schaetz", "text", "erklaerung"):
            raise Fehler("Unbekannter Modus.")
        if b["modus"] == "erklaerung":
            spiel = b.get("spiel")
            if spiel not in EMAP:
                raise Fehler("Für dieses Spiel gibt es keine Erklärung (erklaerungen.json prüfen).")
            lw["erklaerung"] = spiel
            lw["rangliste"] = False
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
    neu["leinwand"] = dict(neue_leinwand(), **(d.get("leinwand") or {}))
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
    S["leinwand"] = neue_leinwand()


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


# ------------------------------------------------------------------ Seiten (aus eigenen Dateien)

SEITEN_DATEIEN = {"team": "seite_team.html", "regie": "seite_regie.html",
                  "punkte": "seite_punkte.html", "leinwand": "seite_leinwand.html"}


def lade_text(name):
    with open(os.path.join(BASIS, name), encoding="utf-8") as fh:
        return fh.read()


def lade_seiten():
    teile = {}
    for name in ("basis.css", "basis.js"):
        try:
            teile[name] = lade_text(name)
        except FileNotFoundError:
            print("FEHLER: %s nicht gefunden - bitte auf GitHub hochladen." % name, flush=True)
            teile[name] = ""
    seiten = {}
    for k, datei in SEITEN_DATEIEN.items():
        try:
            html = lade_text(datei)
        except FileNotFoundError:
            print("FEHLER: %s nicht gefunden - bitte auf GitHub hochladen." % datei, flush=True)
            html = ("<!doctype html><meta charset='utf-8'><h1>Seite fehlt</h1>"
                    "<p>Die Datei <b>%s</b> wurde nicht gefunden. Bitte auf GitHub hochladen.</p>" % datei)
        seiten[k] = html.replace("/*CSS*/", teile["basis.css"]).replace("/*HELP*/", teile["basis.js"])
    return seiten


SEITEN = lade_seiten()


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
                return self.html(SEITEN["team"])
            if p == "/regie":
                return self.html(SEITEN["regie"])
            if p == "/punkte":
                return self.html(SEITEN["punkte"])
            if p == "/leinwand":
                return self.html(SEITEN["leinwand"])
            if p == "/logo":
                if not LOGO:
                    return self.senden(404, {"fehler": "Kein Logo (logo.svg oder logo.png) gefunden."})
                return self.senden(200, LOGO[2], LOGO[1])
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


def main():
    threading.Thread(target=ticker, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print("Spiel laeuft auf Port %d - %d Fragen, %d Erklaerungen geladen." % (PORT, len(FRAGEN), len(ERKLAERUNGEN)),
          flush=True)
    print("Logo: %s" % (LOGO[0] if LOGO else "keines gefunden (logo.svg oder logo.png hochladen)"), flush=True)
    if not REGIE_KEY:
        print("WARNUNG: Kein REGIE_KEY gesetzt - Regie ohne Passwort erreichbar.", flush=True)
    print("Lokal: http://localhost:%d/regie" % PORT + ("?key=..." if REGIE_KEY else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Beendet.")


if __name__ == "__main__":
    main()
