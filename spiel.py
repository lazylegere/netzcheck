#!/usr/bin/env python3
"""
spiel.py - Quiz-Server für den Abend: Schätz-Börse, Perfekte Minute, Wer wird Millionär, Bau-Challenge
und Punkte für weitere Spiele.
Nur Python-Standardbibliothek (Python 3.7+).

Benötigte Dateien im selben Ordner:
  millionaer.py        Logik «Wer wird Millionär»
  challenges.py        Logik «Perfekte Minute» und «Bau-Challenge»
  fragen.json          Fragen Schätz-Börse
  millionaer.json      Fragen-Sets Millionär
  erklaerungen.json    Spielerklärungen (Leinwand und Teams)
  abend.json           Willkommensseite und Programm des Abends
  basis.css, basis.js  gemeinsame Grundlagen aller Seiten
  design.css           Erscheinungsbild Leinwand und Team-Ansicht
  seite_team.html, seite_regie.html, seite_leinwand.html, seite_punkte.html
  zusatz_team.html, zusatz_regie.html, zusatz_leinwand.html   Perfekte Minute, Bau-Challenge, Rangliste, Ton
Optional:
  logo.svg oder logo.png (auch .jpg/.webp) - wird automatisch angezeigt

Teams: Die Regie legt die Teams vorab an (Tischplan: Nummer, Captain, Personen).
Der Captain wählt beim Login seine Teamnummer und gibt den Teamnamen ein.

«60 Sekunden schätzen»: Beim Start ertönt auf der Leinwand ein Ton, die Zeit läuft unsichtbar.
Der Schiedsrichter-Tisch tippt, sobald sich die Person des geprüften Teams setzt. Der Server misst die Sekunden.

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
sys.path.insert(0, BASIS)
try:
    from millionaer import Millionaer, MioFehler, lade_sets, sicherung, JOKER, JOKER_NAME, REGIE_AKTIONEN as MIO_AKTIONEN
except ImportError as e:
    print("FEHLER: millionaer.py nicht gefunden oder fehlerhaft (%s). Die Datei muss neben spiel.py liegen." % e, flush=True)
    sys.exit(1)
try:
    from challenges import Challenges, ChFehler, RUNDEN as CH_RUNDEN, REGIE_AKTIONEN as CH_AKTIONEN
except ImportError as e:
    print("FEHLER: challenges.py nicht gefunden oder fehlerhaft (%s). Die Datei muss neben spiel.py liegen." % e, flush=True)
    sys.exit(1)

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

# Spiele, deren Punkte die Moderation von Hand einträgt
SPIELE = [("finale", "Finale"), ("korrektur", "Korrektur")]
SPIEL_KEYS = [k for k, _ in SPIELE]
# Spiele, die das System selbst zählt
AUTO_SPIELE = [("schaetz", "Schätz-Börse"), ("minute", "Perfekte Minute"), ("millionaer", "Millionär"),
               ("bau", "Bau-Challenge")]
# Ranglisten, die auf der Leinwand gezeigt werden können
RL_SPIELE = [("gesamt", "Gesamtstand")] + AUTO_SPIELE + [("finale", "Finale")]
RL_NAMEN = dict(RL_SPIELE)

LW_MODI = ("tischplan", "willkommen", "programm", "lobby", "erklaerung", "schaetz", "millionaer", "minute", "bau", "text")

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


# ------------------------------------------------------------------ Dateien

def lies_text(name):
    pfad = os.path.join(BASIS, name)
    try:
        with open(pfad, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        print("FEHLER: %s nicht gefunden. Die Datei muss im selben Ordner wie spiel.py liegen." % name, flush=True)
        sys.exit(1)


def lies_json(name, standard):
    pfad = os.path.join(BASIS, name)
    try:
        with open(pfad, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: %s nicht gefunden - es werden Standardwerte verwendet." % name, flush=True)
    except ValueError as e:
        print("FEHLER: %s ist kein gültiges JSON (%s) - es werden Standardwerte verwendet." % (name, e), flush=True)
    return standard


def lade_fragen():
    daten = lies_json("fragen.json", [])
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


def finde_logo():
    for name, typ in (("logo.svg", "image/svg+xml"), ("logo.png", "image/png"), ("logo.webp", "image/webp"),
                      ("logo.jpg", "image/jpeg"), ("logo.jpeg", "image/jpeg")):
        pfad = os.path.join(BASIS, name)
        if os.path.isfile(pfad):
            with open(pfad, "rb") as fh:
                return {"name": name, "typ": typ, "daten": fh.read()}
    return None


FRAGEN = lade_fragen()
FMAP = {f["id"]: f for f in FRAGEN}
MIO_SETS, MIO_FMAP = lade_sets(BASIS)
MIO = Millionaer(MIO_SETS, MIO_FMAP)
CH = Challenges()
ERKL = {k: v for k, v in lies_json("erklaerungen.json", {}).items() if isinstance(v, dict)}
ABEND = lies_json("abend.json", {})
if not isinstance(ABEND, dict):
    ABEND = {}
LOGO = finde_logo()

BASIS_CSS = lies_text("basis.css")
DESIGN_CSS = lies_text("design.css")
BASIS_JS = lies_text("basis.js")


def seite(name, zusatz=None):
    html = lies_text(name).replace("/*CSS*/", BASIS_CSS).replace("/*DESIGN*/", DESIGN_CSS).replace("/*HELP*/", BASIS_JS)
    if zusatz:
        i = html.rfind("</body>")
        extra = lies_text(zusatz)
        html = html[:i] + extra + html[i:] if i >= 0 else html + extra
    return html


SEITEN = {"/": seite("seite_team.html", "zusatz_team.html"), "/regie": seite("seite_regie.html", "zusatz_regie.html"),
          "/punkte": seite("seite_punkte.html"), "/leinwand": seite("seite_leinwand.html", "zusatz_leinwand.html")}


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
    return {"modus": "tischplan", "rangliste": False, "text": "", "erklaerung": "schaetz", "programm_jetzt": -1,
            "rangliste_spiel": "gesamt", "verdeckt": False}


def neuer_zustand():
    plan, reserve = vorschlag_listen()
    return {
        "version": 1, "frisch": True, "spielcode": code_aus_key(), "anmeldung_offen": True, "max_teams": 8,
        "teams": [], "plan": plan, "reserve": reserve, "regeln": dict(STANDARD_REGELN),
        "spiel": neues_spiel(), "antworten": {}, "manuell": {}, "mio": MIO.neu(), "ch": CH.neu(),
        "leinwand": neue_leinwand(), "sek60": None, "ton": None,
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


# ------------------------------------------------------------------ Teams

def neues_team(nr, vorbereitet=True):
    return {"id": "t" + secrets.token_hex(4), "nr": nr, "name": "Team %d" % nr, "name_gesetzt": False,
            "token": secrets.token_urlsafe(18), "captain": "", "personen": [], "vorbereitet": vorbereitet}


def team_normal(t, i):
    """Ergänzt fehlende Felder (z. B. bei Sicherungen aus älteren Versionen)."""
    t.setdefault("id", "t" + secrets.token_hex(4))
    t.setdefault("token", secrets.token_urlsafe(18))
    try:
        t["nr"] = int(t.get("nr") or (i + 1))
    except (TypeError, ValueError):
        t["nr"] = i + 1
    t.setdefault("captain", "")
    if not isinstance(t.get("personen"), list):
        t["personen"] = []
    t.setdefault("vorbereitet", False)
    t.setdefault("name_gesetzt", True)
    if not t.get("name"):
        t["name"], t["name_gesetzt"] = "Team %d" % t["nr"], False
    return t


def teams_ordnen():
    for i, t in enumerate(S["teams"]):
        team_normal(t, i)
    S["teams"].sort(key=lambda t: t["nr"])


def vorbereitet():
    return any(t.get("vorbereitet") for t in S["teams"])


def personen_liste(t):
    """Personennummern für die Losziehung: Captain = 1, danach in der Reihenfolge des Tischplans."""
    liste = []
    if t.get("captain"):
        liste.append({"nr": 1, "name": t["captain"], "captain": True})
    for p in t.get("personen", []):
        liste.append({"nr": len(liste) + 1, "name": p, "captain": False})
    return liste


def name_pruefen(name, selbst=None):
    if any(x is not selbst and x["name"].casefold() == name.casefold() for x in S["teams"]):
        raise Fehler("Diesen Teamnamen gibt es schon. Bitte einen anderen wählen.", 409)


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
    if MIO.pruefe_zeit(S["mio"], S["teams"]):
        geaendert()
    if CH.pruefe_zeit(S["ch"]):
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
    mio = MIO.berechne(S["mio"], S["teams"])
    ch = CH.punkte(S["ch"], S["teams"])
    rows = []
    for i, t in enumerate(S["teams"], 1):
        man = S["manuell"].get(t["id"], {})
        c = ch.get(t["id"], {})
        teile = {"schaetz": schaetz_punkte(t["id"]), "minute": c.get("minute", 0),
                 "millionaer": mio.get(t["id"], {}).get("total", 0), "bau": c.get("bau", 0)}
        for k in SPIEL_KEYS:
            teile[k] = man.get(k, 0) or 0
        rows.append({"id": t["id"], "nr": t.get("nr", i), "name": t["name"], "teile": teile,
                     "total": zahl(sum(teile.values()))})
    return rows


def rangliste():
    rows = sorted(punkte_tabelle(), key=lambda r: -r["total"])
    rang, vorher = 0, None
    for i, r in enumerate(rows, 1):
        if r["total"] != vorher:
            rang, vorher = i, r["total"]
        r["rang"] = rang
    return rows


def rangliste_von(key):
    """Rangliste eines einzelnen Spiels oder Gesamtstand. Gleichstand = gleicher (besserer) Rang."""
    def wert(r):
        if key == "gesamt":
            return r["total"]
        return zahl(r["teile"].get(key, 0) or 0)
    rows = sorted(punkte_tabelle(), key=lambda r: (-wert(r), r["nr"]))
    out, rang, vorher = [], 0, None
    for i, r in enumerate(rows, 1):
        v = wert(r)
        if v != vorher:
            rang, vorher = i, v
        out.append({"rang": rang, "nr": r["nr"], "name": r["name"], "total": v})
    return out


def saeubern(name):
    name = re.sub(r"[\x00-\x1f\x7f]", " ", str(name or ""))
    return re.sub(r"\s+", " ", name).strip()


# ------------------------------------------------------------------ «60 Sekunden schätzen»

def ton_ausloesen(art):
    S["ton"] = {"id": secrets.token_hex(4), "zeit": time.time(), "art": art}


def ch_minute():
    try:
        return (CH.sicht_regie(S["ch"], S["teams"]) or {}).get("minute") or {}
    except Exception:
        return {}


def ist_60(c):
    r = (c or {}).get("runde") or {}
    return r.get("id") == "schaetzen" or r.get("wertung") == "ziel"


def sek60_aktiv():
    """Liefert den Stand der Perfekten Minute, wenn «60 Sekunden schätzen» gerade läuft."""
    z = S.get("sek60")
    if not z:
        return None
    c = ch_minute()
    if c.get("phase") == "laeuft" and ist_60(c) and c.get("index") == z.get("index"):
        return c
    return None


def ch_team_sicht(t):
    try:
        return CH.sicht_team("minute", S["ch"], S["teams"], t) or {}
    except Exception:
        return {}


def pruefer_nr(t):
    """Nummer des Teams, das t prüft (Schiedsrichter-Ring)."""
    v = ch_team_sicht(t).get("pruefer")
    try:
        if v:
            return int(v)
    except (TypeError, ValueError):
        pass
    nrs = sorted(x["nr"] for x in S["teams"])
    if len(nrs) < 2 or t["nr"] not in nrs:
        return None
    return nrs[(nrs.index(t["nr"]) + 1) % len(nrs)]


def geprueft_von(t):
    """Das Team, das t prüft. Dessen Person steht beim «60 Sekunden schätzen» am Tisch von t."""
    for g in S["teams"]:
        if g is not t and pruefer_nr(g) == t["nr"]:
            return g
    return None


# ------------------------------------------------------------------ Texte

def _liste_text(werte):
    werte = [str(w) for w in werte]
    if not werte:
        return ""
    if len(werte) == 1:
        return werte[0]
    return ", ".join(werte[:-1]) + " und " + werte[-1]


def platzhalter():
    R, M = S["regeln"], S["mio"]["regeln"]
    L = M["leiter"]
    sicher = [L[s - 1] for s in M["sicher"] if 1 <= s <= len(L)]
    joker = [JOKER_NAME[a] for a in JOKER if M.get("joker_" + a)]
    zeiten = sorted(set(M["zeiten"]))
    MP, BR = S["ch"]["minute"]["regeln"], S["ch"]["bau"]["regeln"]
    return {
        "punkte_max": R["punkte_max"], "jetons": R["jetons"], "jeton_faktor": R["jeton_faktor"],
        "antwortzeit": R["antwortzeit"], "anzahl": len(S["plan"]),
        "toleranz_prozent": zahl(R["toleranz_prozent"]), "toleranz_jahre": zahl(R["toleranz_jahre"]),
        "anzahl_mio": len(S["mio"]["plan"]), "leiter_max": L[-1] if L else 0,
        "leiter_text": " · ".join(str(x) for x in L),
        "sicher_text": (_liste_text(sicher) + " Punkte") if sicher else "keine",
        "joker_text": ("die Joker " + _liste_text(joker)) if joker else "keine Joker",
        "joker_anzahl": len(joker), "telefon_s": M["telefon_s"], "schatten_bonus": M["schatten_bonus"],
        "zeit_text": ("%d Sekunden" % zeiten[0]) if len(zeiten) == 1 else ("%d bis %d Sekunden" % (zeiten[0], zeiten[-1])),
        "mp_anzahl": len(CH_RUNDEN["minute"]), "mp_sek": MP.get("sekunden", 60),
        "mp_max": MP["punkte"][0] if MP["punkte"] else 0, "mp_punkte_text": " · ".join(str(x) for x in MP["punkte"]),
        "bau_planung": BR["planung"], "bau_min": zahl(round(BR["bauzeit"] / 60.0, 1)),
        "bau_max": BR["punkte"][0] if BR["punkte"] else 0, "bau_punkte_text": " · ".join(str(x) for x in BR["punkte"]),
    }


def fuellen(text, werte):
    return re.sub(r"\{(\w+)\}", lambda mt: str(werte.get(mt.group(1), mt.group(0))), str(text or ""))


def erklaerung(key):
    e = ERKL.get(key)
    if not e:
        return {"key": key, "kicker": "", "titel": key, "untertitel": "", "punkte": []}
    w = platzhalter()
    return {"key": key, "kicker": fuellen(e.get("kicker"), w), "titel": fuellen(e.get("titel"), w),
            "untertitel": fuellen(e.get("untertitel"), w),
            "punkte": [{"titel": fuellen(p.get("titel"), w), "text": fuellen(p.get("text"), w)}
                       for p in e.get("punkte", []) if isinstance(p, dict)]}


# ------------------------------------------------------------------ Sichten

def laeuft_etwas():
    return (S["spiel"]["phase"] == "frage" or S["mio"]["phase"] == "frage"
            or S["ch"]["minute"]["phase"] == "laeuft" or S["ch"]["bau"]["phase"] == "laeuft")


def szene():
    """Was gerade läuft. Eine laufende Frage oder ein laufender Timer hat immer Vorrang."""
    if S["mio"]["phase"] == "frage":
        return "millionaer"
    if S["spiel"]["phase"] == "frage":
        return "schaetz"
    if S["ch"]["bau"]["phase"] == "laeuft":
        return "bau"
    if S["ch"]["minute"]["phase"] == "laeuft":
        return "minute"
    return S["leinwand"]["modus"]


def frage_oeffentlich(f, fid, mit_loesung):
    sp = S["spiel"]
    fr = {"id": fid, "nr": sp["index"] + 1, "anzahl": len(S["plan"]), "text": f["frage"],
          "einheit": f["einheit"], "typ": f["typ"]}
    if mit_loesung:
        fr["loesung"] = f["loesung"]
        fr["loesung_anzeige"] = f["anzeige"]
    return fr


def schaetz_team(t):
    sp, R = S["spiel"], S["regeln"]
    fid = aktuelle_fid()
    f = FMAP.get(fid) if fid else None
    benutzt = jetons_benutzt(t["id"])
    out = {"phase": sp["phase"], "jetons_max": R["jetons"], "jetons_rest": max(0, R["jetons"] - benutzt),
           "jeton_faktor": R["jeton_faktor"], "punkte": schaetz_punkte(t["id"]), "frage": None, "antwort": None,
           "ergebnis": None, "rest": None, "antwortzeit": R["antwortzeit"], "anzahl": len(S["plan"]),
           "nr": sp["index"] + 1}
    if f and sp["phase"] in ("frage", "zu", "aufgeloest"):
        out["frage"] = frage_oeffentlich(f, fid, sp["phase"] == "aufgeloest")
        a = S["antworten"].get(fid, {}).get(t["id"])
        if a:
            out["antwort"] = {"wert": a["wert"], "jeton": bool(a.get("jeton"))}
        if sp["phase"] == "aufgeloest":
            out["ergebnis"] = ergebnis(fid, t["id"])
        out["rest"] = rest()
    return out


def sicht_team(t):
    pruefe_zeit()
    lw = S["leinwand"]
    s = szene()
    if s not in ("schaetz", "millionaer", "erklaerung", "minute", "bau"):
        s = "willkommen"
    out = {"team": {"id": t["id"], "nr": t.get("nr"), "name": t["name"]}, "szene": s, "logo": bool(LOGO)}
    if s == "schaetz":
        out["schaetz"] = schaetz_team(t)
    elif s == "millionaer":
        out["mio"] = MIO.sicht_team(S["mio"], S["teams"], t)
    elif s in ("minute", "bau"):
        out["ch"] = CH.sicht_team(s, S["ch"], S["teams"], t)
        if s == "minute" and sek60_aktiv():
            g = geprueft_von(t)
            gs = ch_team_sicht(g) if g else {}
            out["sek60"] = {"pruefe_nr": g["nr"] if g else None, "pruefe_name": g["name"] if g else "",
                            "spieler": gs.get("gezogen_namen") or [], "erledigt": bool(gs.get("wert")),
                            "eigene_erledigt": bool((out["ch"] or {}).get("wert"))}
            out["ch"] = dict(out["ch"] or {}, wert=None)   # Zeit bleibt bis zur Auswertung geheim
    elif s == "erklaerung":
        out["erklaerung"] = erklaerung(lw["erklaerung"])
    else:
        out["abend"] = ABEND
        out["programm_jetzt"] = lw["programm_jetzt"]
        out["text"] = lw["text"] if lw["modus"] == "text" else ""
    return out


def schaetz_leinwand():
    sp, R = S["spiel"], S["regeln"]
    out = {"phase": sp["phase"], "frage": None, "rest": None, "beantwortet": None, "ergebnisse": None,
           "anzahl": len(S["plan"]), "nr": sp["index"] + 1, "erste": sp["index"] == 0 and not sp["aufgedeckt"],
           "teams": len(S["teams"]),
           "regeln": {"punkte_max": R["punkte_max"], "jetons": R["jetons"], "jeton_faktor": R["jeton_faktor"],
                      "toleranz_prozent": R["toleranz_prozent"], "toleranz_jahre": R["toleranz_jahre"],
                      "antwortzeit": R["antwortzeit"]}}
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
    return out


def tischplan_sicht():
    return {"teams": [{"id": t["id"], "nr": t["nr"], "name": t["name"], "belegt": bool(t.get("name_gesetzt")),
                       "online": online(t["id"]), "personen": personen_liste(t)} for t in S["teams"]],
            "spielcode": S["spielcode"] if S["anmeldung_offen"] else None}


def sicht_leinwand():
    pruefe_zeit()
    lw = S["leinwand"]
    s = szene()
    if lw["rangliste"] and not laeuft_etwas():
        s = "rangliste"
    out = {"szene": s, "logo": bool(LOGO),
           "teams": [{"id": t["id"], "nr": t.get("nr"), "name": t["name"]} for t in S["teams"]]}
    if S.get("ton"):
        out["ton"] = {"id": S["ton"]["id"], "art": S["ton"].get("art"), "alter": time.time() - S["ton"]["zeit"]}
    if s == "tischplan":
        out["tisch"] = tischplan_sicht()
    elif s == "lobby":
        out["spielcode"] = S["spielcode"] if S["anmeldung_offen"] else None
        out["anmeldung_offen"] = S["anmeldung_offen"]
    elif s in ("willkommen", "programm"):
        out["abend"] = ABEND
        out["programm_jetzt"] = lw["programm_jetzt"]
    elif s == "erklaerung":
        out["erklaerung"] = erklaerung(lw["erklaerung"])
    elif s == "schaetz":
        out["schaetz"] = schaetz_leinwand()
    elif s == "millionaer":
        out["mio"] = MIO.sicht_leinwand(S["mio"], S["teams"])
    elif s in ("minute", "bau"):
        out["ch"] = CH.sicht_leinwand(s, S["ch"], S["teams"])
    elif s == "rangliste":
        key = lw.get("rangliste_spiel") or "gesamt"
        if key not in RL_NAMEN:
            key = "gesamt"
        out["rangliste_key"], out["rangliste_titel"] = key, RL_NAMEN[key]
        if key == "gesamt" and lw.get("verdeckt"):
            out["rangliste_verdeckt"], out["rangliste"] = True, []
        else:
            out["rangliste"] = rangliste_von(key)
    elif s == "text":
        out["text"] = lw["text"]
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
            "leinwand_ton": online("_leinwand_ton"),
            "jetons": {t["id"]: jetons_benutzt(t["id"]) for t in S["teams"]},
            "punkte": punkte_tabelle(), "rangliste": rangliste(), "antworten_aktuell": antw,
            "lw_key": LW_KEY, "spiele": SPIELE, "auto_spiele": AUTO_SPIELE, "rl_spiele": RL_SPIELE,
            "ohne_passwort": not REGIE_KEY,
            "standard_regeln": STANDARD_REGELN, "szene": szene(),
            "mio": MIO.sicht_regie(S["mio"], S["teams"], online), "ch": CH.sicht_regie(S["ch"], S["teams"]),
            "abend": ABEND, "erklaerungen": [[k, v.get("titel", k)] for k, v in ERKL.items()],
            "logo": LOGO["name"] if LOGO else None}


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
    return {"teams": [{"id": t["id"], "nr": t["nr"], "name": t["name"], "captain": t.get("captain", ""),
                       "belegt": bool(t.get("name_gesetzt"))} for t in S["teams"]],
            "anmeldung_offen": S["anmeldung_offen"], "vorbereitet": vorbereitet()}, False


def t_beitreten(b, ip):
    pruefe_code(b, ip)
    name = saeubern(b.get("name"))
    if not name:
        raise Fehler("Bitte euren Teamnamen eingeben.")
    tid = b.get("team_id")
    if tid:
        t = team_by_id(tid)
        if not t:
            raise Fehler("Dieses Team gibt es nicht mehr.", 404)
        if t.get("name_gesetzt"):
            raise Fehler("Team %d ist schon angemeldet. Tippt in der Liste auf Team %d, um auf diesem Gerät "
                         "weiterzuspielen." % (t["nr"], t["nr"]), 409)
        name_pruefen(name, t)
        t["name"], t["name_gesetzt"] = name, True
        return {"token": t["token"], "name": name}, True
    if vorbereitet():
        raise Fehler("Bitte zuerst eure Teamnummer wählen.", 409)
    name_pruefen(name)
    if not S["anmeldung_offen"]:
        raise Fehler("Die Anmeldung ist geschlossen. Bitte bei der Moderation melden.", 403)
    if len(S["teams"]) >= S["max_teams"]:
        raise Fehler("Es sind schon alle Plätze vergeben. Bitte bei der Moderation melden.", 403)
    t = neues_team(max([x["nr"] for x in S["teams"]] or [0]) + 1, vorbereitet=False)
    t["name"], t["name_gesetzt"] = name, True
    S["teams"].append(t)
    return {"token": t["token"], "name": name}, True


def t_uebernehmen(b, ip):
    pruefe_code(b, ip)
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Dieses Team gibt es nicht mehr.", 404)
    if not t.get("name_gesetzt"):
        raise Fehler("Team %d ist noch nicht angemeldet. Tippt auf die Nummer und gebt euren Teamnamen ein." % t["nr"], 409)
    return {"token": t["token"], "name": t["name"]}, False


def eigenes_team(b):
    t = team_by_token(b.get("token"))
    if not t:
        raise Fehler("Euer Team ist nicht angemeldet.", 401)
    return t


def t_antwort(b, ip):
    t = eigenes_team(b)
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


def t_mio(name):
    def aktion(b, ip):
        t = eigenes_team(b)
        pruefe_zeit()
        getattr(MIO, "t_" + name)(S["mio"], S["teams"], t, b)
        MIO.pruefe_zeit(S["mio"], S["teams"])
        return {"ok": True}, True
    return aktion


def t_ch_wert(b, ip):
    t = eigenes_team(b)
    pruefe_zeit()
    CH.t_wert(S["ch"], S["teams"], t, b)
    return {"ok": True}, True


def t_sitzt(b, ip):
    """«60 Sekunden schätzen»: Der Schiedsrichter-Tisch meldet, dass sich die Person des geprüften Teams gesetzt hat."""
    jetzt = time.time()
    t = eigenes_team(b)
    pruefe_zeit()
    c = sek60_aktiv()
    if not c:
        raise Fehler("Gerade läuft «60 Sekunden schätzen» nicht.", 409)
    g = geprueft_von(t)
    if not g:
        raise Fehler("Es gibt kein Team, das ihr prüft. Bitte bei der Moderation melden.", 409)
    if ch_team_sicht(g).get("wert"):
        raise Fehler("Für Team %d ist die Zeit schon gespeichert." % g["nr"], 409)
    sek = round(max(0.0, jetzt - S["sek60"]["start"]), 1)
    w = {"spiel": "minute", "index": c.get("index"), "wert": str(sek)}
    try:
        CH.t_wert(S["ch"], S["teams"], g, w)
    except ChFehler:
        CH.regie("wert", S["ch"], S["teams"], dict(w, team_id=g["id"]))
    return {"ok": True}, True


TEAM_AKTIONEN = {"teams": t_teams, "beitreten": t_beitreten, "uebernehmen": t_uebernehmen, "antwort": t_antwort,
                 "mio_einloggen": t_mio("einloggen"), "mio_aussteigen": t_mio("aussteigen"),
                 "mio_joker": t_mio("joker"), "mio_abgenommen": t_mio("abgenommen"), "ch_wert": t_ch_wert,
                 "ch_sitzt": t_sitzt}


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
        S["leinwand"].update(modus="schaetz", rangliste=True, rangliste_spiel="schaetz")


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
    if "erklaerung" in b:
        if b["erklaerung"] not in ERKL:
            raise Fehler("Unbekannte Erklärung.")
        lw["erklaerung"] = b["erklaerung"]
    if "modus" in b:
        if b["modus"] not in LW_MODI:
            raise Fehler("Unbekannter Modus.")
        lw["modus"] = b["modus"]
        lw["rangliste"] = False
    if "rangliste" in b:
        lw["rangliste"] = bool(b["rangliste"])
        if lw["rangliste"]:
            key = b.get("rangliste_spiel") or "gesamt"
            if key not in RL_NAMEN:
                raise Fehler("Unbekannte Rangliste.")
            lw["rangliste_spiel"] = key
    if "verdeckt" in b:
        lw["verdeckt"] = bool(b["verdeckt"])
    if "text" in b:
        lw["text"] = str(b["text"] or "")
    if "programm_jetzt" in b:
        try:
            n = int(b["programm_jetzt"])
        except (TypeError, ValueError):
            raise Fehler("Ungültiger Programmpunkt.")
        anzahl = len((ABEND.get("programm") or {}).get("punkte") or [])
        lw["programm_jetzt"] = max(-1, min(n, anzahl - 1))


def team_daten_loeschen(tid):
    for antw in S["antworten"].values():
        antw.pop(tid, None)
    S["manuell"].pop(tid, None)
    MIO.team_entfernen(S["mio"], tid)
    CH.team_entfernen(S["ch"], tid)


def r_tischplan(b):
    """Text: eine Zeile pro Team (Zeile 1 = Team 1). Zuerst Captain, dann weitere Personen.
    Trennzeichen: Komma, Semikolon oder Tab (aus Excel kopiert)."""
    zeilen = str(b.get("text") or "").replace("\r", "").split("\n")
    while zeilen and not zeilen[-1].strip():
        zeilen.pop()
    if not zeilen:
        raise Fehler("Der Tischplan ist leer. Bitte pro Team eine Zeile eingeben.")
    if len(zeilen) > 50:
        raise Fehler("Höchstens 50 Teams.")
    bestehend = {t["nr"]: t for t in S["teams"]}
    neu = []
    for i, z in enumerate(zeilen):
        nr = i + 1
        namen = [saeubern(x) for x in re.split(r"[;,\t]", z)]
        namen = [x for x in namen if x]
        t = bestehend.pop(nr, None) or neues_team(nr)
        t["vorbereitet"] = True
        t["captain"] = namen[0] if namen else ""
        t["personen"] = namen[1:]
        neu.append(t)
    for t in bestehend.values():          # Teams mit höherer Nummer: nur behalten, wenn schon angemeldet
        if t.get("name_gesetzt"):
            neu.append(t)
        else:
            team_daten_loeschen(t["id"])
    S["teams"] = neu
    S["max_teams"] = max(S["max_teams"], len(zeilen))
    teams_ordnen()


def r_teams_anlegen(b):
    try:
        n = int(b.get("anzahl", 8))
    except (TypeError, ValueError):
        raise Fehler("Ungültige Zahl.")
    if not 1 <= n <= 50:
        raise Fehler("Bitte eine Zahl zwischen 1 und 50.")
    vorhanden = {t["nr"] for t in S["teams"]}
    for nr in range(1, n + 1):
        if nr not in vorhanden:
            S["teams"].append(neues_team(nr))
    for t in S["teams"]:
        if t["nr"] <= n:
            t["vorbereitet"] = True
    S["max_teams"] = max(S["max_teams"], n)
    teams_ordnen()


def r_team_login_reset(b):
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Unbekanntes Team.")
    t.update(name="Team %d" % t["nr"], name_gesetzt=False, token=secrets.token_urlsafe(18))


def r_team_umbenennen(b):
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Unbekanntes Team.")
    name = saeubern(b.get("name"))
    if not name:
        raise Fehler("Der Name darf nicht leer sein.")
    name_pruefen(name, t)
    t["name"], t["name_gesetzt"] = name, True


def r_team_loeschen(b):
    t = team_by_id(b.get("team_id"))
    if not t:
        raise Fehler("Unbekanntes Team.")
    S["teams"].remove(t)
    team_daten_loeschen(t["id"])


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
    if neu["leinwand"]["modus"] not in LW_MODI:
        neu["leinwand"]["modus"] = "tischplan"
    if neu["leinwand"].get("rangliste_spiel") not in RL_NAMEN:
        neu["leinwand"]["rangliste_spiel"] = "gesamt"
    neu["mio"] = MIO.importieren(d.get("mio"))
    neu["ch"] = CH.importieren(d.get("ch"))
    if isinstance(d.get("sek60"), dict):
        neu["sek60"] = d["sek60"]
    neu["plan"] = [x for x in neu["plan"] if x in FMAP]
    neu["reserve"] = [x for x in neu["reserve"] if x in FMAP and x not in neu["plan"]]
    sp = neu["spiel"]
    sp["aufgedeckt"] = [x for x in sp.get("aufgedeckt", []) if x in FMAP]
    sp["index"] = max(0, min(int(sp.get("index", 0)), max(0, len(neu["plan"]) - 1)))
    neu["version"] = S["version"]
    S.clear()
    S.update(neu)
    teams_ordnen()


def r_reset_spiel(b):
    S["antworten"], S["manuell"], S["spiel"] = {}, {}, neues_spiel()
    S["mio"] = MIO.zuruecksetzen(S["mio"])
    S["ch"] = CH.zuruecksetzen(S["ch"])
    S["leinwand"] = neue_leinwand()
    S["sek60"] = None


def r_reset_alles(b):
    """Punkte und Logins löschen. Der Tischplan (Nummern, Captains, Personen) bleibt."""
    r_reset_spiel(b)
    bleiben = []
    for t in S["teams"]:
        if t.get("vorbereitet"):
            t.update(name="Team %d" % t["nr"], name_gesetzt=False, token=secrets.token_urlsafe(18))
            bleiben.append(t)
    S["teams"], S["anmeldung_offen"] = bleiben, True


def r_tischplan_loeschen(b):
    r_reset_spiel(b)
    S["teams"], S["anmeldung_offen"] = [], True


def r_ton_test(b):
    ton_ausloesen("test")


def r_mio(name):
    def aktion(b):
        pruefe_zeit()
        MIO.regie(name, S["mio"], S["teams"], b)
        if name in ("zeigen", "aufloesen", "naechste", "zurueck", "zuruecknehmen"):
            S["leinwand"].update(modus="millionaer", rangliste=False)
    return aktion


CH_LEINWAND = ("zeigen", "ziehen", "start", "auswerten", "aufdecken", "naechste", "zurueck", "runde", "zur_eingabe")


def r_ch(name):
    def aktion(b):
        pruefe_zeit()
        k = b.get("spiel")
        if k not in S["ch"]:
            raise Fehler("Unbekanntes Spiel.")
        if name != "zeigen":
            CH.regie(name, S["ch"], S["teams"], b)
        if name == "start" and k == "minute":
            c = ch_minute()
            if c.get("phase") == "laeuft" and ist_60(c):
                S["sek60"] = {"start": time.time(), "index": c.get("index")}
                ton_ausloesen("start")
        if name in CH_LEINWAND:
            S["leinwand"].update(modus=k, rangliste=False)
    return aktion


REGIE_AKTIONEN = {
    "auswahl": r_auswahl, "verschieben": r_verschieben, "vorschlag": r_vorschlag, "leeren": r_leeren,
    "regeln": r_regeln, "frage_zeigen": r_frage_zeigen, "zeit_plus": r_zeit_plus, "schliessen": r_schliessen,
    "aufloesen": r_aufloesen, "naechste": r_naechste, "zurueck": r_zurueck, "abbrechen": r_abbrechen,
    "ersetzen": r_ersetzen, "antwort_setzen": r_antwort_setzen, "leinwand": r_leinwand,
    "tischplan": r_tischplan, "teams_anlegen": r_teams_anlegen, "team_login_reset": r_team_login_reset,
    "team_umbenennen": r_team_umbenennen, "team_loeschen": r_team_loeschen, "anmeldung": r_anmeldung,
    "max_teams": r_max_teams, "neuer_code": r_neuer_code, "punkte": r_punkte, "import": r_import,
    "reset_spiel": r_reset_spiel, "reset_alles": r_reset_alles, "tischplan_loeschen": r_tischplan_loeschen,
    "ton_test": r_ton_test,
}
for _n in MIO_AKTIONEN:
    REGIE_AKTIONEN["mio_" + _n] = r_mio(_n)
for _n in tuple(CH_AKTIONEN) + ("zeigen",):
    REGIE_AKTIONEN["ch_" + _n] = r_ch(_n)

try:
    import finale
    finale.einbauen(sys.modules[__name__])
except Exception as e:
    print("FEHLER: finale.py konnte nicht geladen werden (%s). Das Spiel läuft ohne Finale." % e, flush=True)


# ------------------------------------------------------------------ HTTP

def key_ok(k):
    return (not REGIE_KEY) or hmac.compare_digest(str(k or ""), REGIE_KEY)


def lw_ok(k):
    return (not REGIE_KEY) or hmac.compare_digest(str(k or ""), LW_KEY)


class Handler(BaseHTTPRequestHandler):
    server_version = "Spiel/5"

    def log_message(self, *args):
        pass

    def ip(self):
        xf = self.headers.get("X-Forwarded-For")
        return xf.split(",")[0].strip() if xf else self.client_address[0]

    def senden(self, status, body, ctype="application/json; charset=utf-8", cache="no-store"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path.rstrip("/") or "/"
        try:
            if p in SEITEN:
                return self.senden(200, SEITEN[p], "text/html; charset=utf-8")
            if p == "/logo":
                if not LOGO:
                    return self.senden(404, {"fehler": "Kein Logo."})
                return self.senden(200, LOGO["daten"], LOGO["typ"], "public, max-age=300")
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
            if p in ("/api/leinwand/state", "/api/leinwand/ton"):
                if not lw_ok(q.get("lw")):
                    return self.senden(403, {"fehler": "Leinwand-Link ungültig. Bitte den Link aus der Regie "
                                                       "(Reiter «Teams & Links») verwenden."})
                if p.endswith("ton"):
                    with LOCK:
                        ZULETZT["_leinwand_ton"] = time.time()
                    return self.senden(200, {"ok": True})
                with LOCK:
                    ZULETZT["_leinwand"] = time.time()
                    body = json.dumps(sicht_leinwand(), ensure_ascii=False)
                return self.senden(200, body)
            if p in ("/api/regie/state", "/api/regie/fragen"):
                if not key_ok(q.get("key") or self.headers.get("X-Regie-Key")):
                    return self.senden(403, {"fehler": "Passwort fehlt oder ist falsch. Adresse: …/regie?key=DEINPASSWORT"})
                if p.endswith("fragen"):
                    return self.senden(200, {"fragen": FRAGEN, "mio_sets": MIO_SETS, "mio_fragen": MIO_FMAP})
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
            except (Fehler, MioFehler, ChFehler) as e:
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
    print("Spiel laeuft auf Port %d - %d Schaetzfragen, %d Millionaer-Sets geladen." % (PORT, len(FRAGEN), len(MIO_SETS)), flush=True)
    print("Logo: %s" % (LOGO["name"] if LOGO else "keines gefunden"), flush=True)
    if not REGIE_KEY:
        print("WARNUNG: Kein REGIE_KEY gesetzt - Regie ohne Passwort erreichbar.", flush=True)
    print("Lokal: http://localhost:%d/regie" % PORT + ("?key=..." if REGIE_KEY else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Beendet.")


if __name__ == "__main__":
    main()
