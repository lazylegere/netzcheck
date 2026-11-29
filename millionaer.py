"""
millionaer.py - «Wer wird Millionär» im Mehrspielermodus.

Wird von spiel.py importiert. Die Fragen stehen in millionaer.json.

Der Stand jedes Teams (Stufe, Punkte, ausgeschieden ...) wird nie gespeichert,
sondern immer aus den eingeloggten Antworten der aufgelösten Fragen neu
berechnet. Korrekturen der Regie wirken dadurch sofort und widerspruchsfrei.

Regeln (Standard, in der Regie einstellbar):
  - Richtige Antwort: nächste Stufe. Punkte werden nicht addiert.
  - Falsche Antwort: zurück auf die letzte erreichte Sicherheitsstufe.
  - Aussteigen oder keine Antwort bis Zeitende: aktuellen Stand behalten.
  - Joker je einmal pro Spiel: 50:50, Telefon (+Zusatzzeit ab «Abgenommen»), Spion.
  - Schattenmodus: ausgeschiedene Teams spielen weiter, richtige Antwort = Bonuspunkt.
"""

import json
import os
import time

BUCHSTABEN = "ABCD"
JOKER = ("5050", "telefon", "spion")
JOKER_NAME = {"5050": "50:50", "telefon": "Telefon", "spion": "Spion"}

STANDARD_REGELN = {
    "leiter": [2, 4, 6, 9, 13, 18, 24, 30],     # Punkte pro Stufe
    "sicher": [3, 6],                            # Fragen mit Sicherheitsstufe
    "zeiten": [20, 20, 30, 30, 30, 60, 60, 60],  # Bedenkzeit pro Frage (Sekunden)
    "joker_5050": True, "joker_telefon": False, "joker_spion": False,
    "telefon_s": 30,          # Zusatzzeit Telefonjoker
    "schatten": True,         # Ausgeschiedene spielen weiter
    "schatten_bonus": 1,      # Bonuspunkte pro richtige Antwort im Schattenmodus
    "auto_schliessen": True,  # Frage schliesst, sobald alle eingeloggt haben
}

REGIE_AKTIONEN = ("set", "tauschen", "regeln", "zeigen", "zeit_plus", "schliessen", "aufloesen",
                  "zuruecknehmen", "naechste", "zurueck", "abbrechen", "antwort", "reset")


class MioFehler(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.text = text
        self.status = status


def standard_regeln():
    return json.loads(json.dumps(STANDARD_REGELN))


def _idx(wert):
    """'A'..'D' oder 0..3 -> 0..3, sonst None."""
    if isinstance(wert, bool):
        return None
    if isinstance(wert, str):
        s = wert.strip().upper()
        return BUCHSTABEN.index(s) if len(s) == 1 and s in BUCHSTABEN else None
    if isinstance(wert, int) and 0 <= wert <= 3:
        return wert
    return None


def sicherung(leiter, sicher, stufe):
    """Punkte der höchsten erreichten Sicherheitsstufe."""
    werte = [leiter[s - 1] for s in sicher if 1 <= s <= stufe and s <= len(leiter)]
    return max(werte) if werte else 0


def lade_sets(basis):
    pfad = os.path.join(basis, "millionaer.json")
    try:
        with open(pfad, encoding="utf-8") as fh:
            daten = json.load(fh)
    except FileNotFoundError:
        print("WARNUNG: millionaer.json nicht gefunden - keine Millionär-Fragen.", flush=True)
        return [], {}
    except ValueError as e:
        print("FEHLER: millionaer.json ist kein gültiges JSON: %s" % e, flush=True)
        return [], {}
    roh = daten.get("sets", []) if isinstance(daten, dict) else daten
    sets, fmap = [], {}
    for s_nr, s in enumerate(roh):
        sid = str(s.get("id") or chr(65 + s_nr))
        ids = []
        for n, q in enumerate(s.get("fragen", []), 1):
            antw = [str(a) for a in (q.get("antworten") or [])]
            r = _idx(q.get("richtig"))
            if len(antw) != 4 or r is None or not q.get("frage"):
                print("WARNUNG: Millionär %s, Frage %d ist unvollständig und wird übersprungen." % (sid, n), flush=True)
                continue
            b = _idx(q.get("bleibt"))
            if b is None or b == r:
                b = next(i for i in range(4) if i != r)
            fid = "%s%d" % (sid, n)
            while fid in fmap:
                fid += "_x"
            fmap[fid] = {"id": fid, "set": sid, "nr": n, "frage": str(q["frage"]), "antworten": antw,
                         "richtig": r, "bleibt": b, "info": q.get("info", "") or "", "pruefen": q.get("pruefen", "") or ""}
            ids.append(fid)
        sets.append({"id": sid, "name": s.get("name") or "Set %s" % sid, "fragen": ids})
    return sets, fmap


class Millionaer:
    def __init__(self, sets, fmap):
        self.sets = sets
        self.fmap = fmap

    # ------------------------------------------------------------ Zustand

    def neu(self):
        plan = list(self.sets[0]["fragen"]) if self.sets else []
        R = standard_regeln()
        self._regeln_an_plan(R, len(plan))
        return {"plan": plan, "set": self.sets[0]["id"] if self.sets else "", "regeln": R,
                "phase": "bereit", "index": 0, "deadline": None, "gestartet": False,
                "antworten": {}, "joker": {}, "telefon": {}, "aufgedeckt": []}

    @staticmethod
    def _regeln_an_plan(R, n):
        """Leiter und Zeiten auf die Anzahl Fragen bringen."""
        if n <= 0:
            return
        for k, rest in (("leiter", None), ("zeiten", 30)):
            liste = list(R.get(k) or [])
            while len(liste) < n:
                liste.append(rest if rest is not None else (liste[-1] if liste else 1))
            R[k] = liste[:n]
        R["sicher"] = sorted({int(s) for s in R.get("sicher", []) if 1 <= int(s) <= n})

    def importieren(self, d):
        m = self.neu()
        if not isinstance(d, dict):
            return m
        for k in ("plan", "set", "phase", "index", "deadline", "gestartet", "antworten", "joker", "telefon", "aufgedeckt"):
            if k in d:
                m[k] = d[k]
        m["regeln"] = dict(standard_regeln(), **(d.get("regeln") or {}))
        m["plan"] = [f for f in m["plan"] if f in self.fmap] or self.neu()["plan"]
        self._regeln_an_plan(m["regeln"], len(m["plan"]))
        m["index"] = max(0, min(int(m.get("index") or 0), max(0, len(m["plan"]) - 1)))
        m["aufgedeckt"] = sorted({int(i) for i in m["aufgedeckt"] if 0 <= int(i) < len(m["plan"])})
        if m["phase"] not in ("bereit", "frage", "zu", "aufgeloest", "ende"):
            m["phase"] = "bereit"
        if m["phase"] == "frage" and not m.get("deadline"):
            m["phase"] = "zu"
        return m

    def zuruecksetzen(self, m):
        neu = self.neu()
        neu["plan"], neu["set"], neu["regeln"] = m["plan"], m.get("set", ""), m["regeln"]
        return neu

    def team_entfernen(self, m, tid):
        for antw in m["antworten"].values():
            antw.pop(tid, None)
        m["joker"].pop(tid, None)
        m["telefon"].pop(tid, None)

    # ------------------------------------------------------------ Hilfen

    def frage(self, m, i=None):
        i = m["index"] if i is None else i
        if 0 <= i < len(m["plan"]):
            return self.fmap.get(m["plan"][i])
        return None

    def gestartet(self, m):
        return bool(m.get("gestartet") or m["aufgedeckt"] or m["index"] > 0 or m["phase"] != "bereit")

    def berechne(self, m, teams, bis=None):
        """Stand aller Teams aus den aufgelösten Fragen (optional nur Fragen < bis)."""
        R = m["regeln"]
        L = R["leiter"]
        sicher = set(int(s) for s in R["sicher"])
        auf = sorted(i for i in m["aufgedeckt"] if 0 <= i < len(m["plan"]) and (bis is None or i < bis))
        out = {}
        for t in teams:
            tid = t["id"]
            st = {"status": "aktiv", "stufe": 0, "punkte": 0, "bonus": 0, "bei": None}
            for i in auf:
                f = self.fmap.get(m["plan"][i])
                if not f:
                    continue
                a = m["antworten"].get(str(i), {}).get(tid)
                if st["status"] == "aktiv":
                    st["bei"] = i
                    if a and a.get("aus"):
                        st["status"] = "ausgestiegen"
                    elif a and a.get("wahl") is not None:
                        if a["wahl"] == f["richtig"]:
                            st["stufe"] = i + 1
                            st["punkte"] = L[i] if i < len(L) else st["punkte"]
                            if i == len(m["plan"]) - 1:
                                st["status"] = "gewonnen"
                        else:
                            st["status"] = "raus"
                            st["punkte"] = sicherung(L, sicher, st["stufe"])
                    else:
                        st["status"] = "zeit"
                elif st["status"] in ("raus", "ausgestiegen", "zeit") and R.get("schatten"):
                    if a and a.get("wahl") is not None and a["wahl"] == f["richtig"]:
                        st["bonus"] += R.get("schatten_bonus", 0) or 0
            st["total"] = st["punkte"] + st["bonus"]
            out[tid] = st
        return out

    @staticmethod
    def _rolle(vor, R):
        if not vor:
            return "zuschauer"
        if vor["status"] == "aktiv":
            return "aktiv"
        if vor["status"] == "gewonnen":
            return "fertig"
        return "schatten" if R.get("schatten") else "zuschauer"

    def rollen(self, m, teams):
        vor = self.berechne(m, teams, bis=m["index"])
        return {tid: self._rolle(st, m["regeln"]) for tid, st in vor.items()}, vor

    def team_dl(self, m, tid):
        dl = m.get("deadline") or 0
        tel = m["telefon"].get(tid)
        if tel and tel.get("frage") == m["index"] and tel.get("ab"):
            dl += m["regeln"]["telefon_s"]
        return dl

    def entfernt(self, m, tid):
        f = self.frage(m)
        if f and m["joker"].get(tid, {}).get("5050") == m["index"]:
            return [k for k in range(4) if k not in (f["richtig"], f["bleibt"])]
        return []

    def verteilung(self, m, ohne=None, nur=None):
        n = [0, 0, 0, 0]
        for tid, a in m["antworten"].get(str(m["index"]), {}).items():
            if tid == ohne or (nur is not None and tid not in nur):
                continue
            if a.get("wahl") is not None:
                n[a["wahl"]] += 1
        return n

    def pruefe_zeit(self, m, teams):
        """Schliesst die Frage nach Ablauf der Zeit oder wenn alle eingeloggt haben. True = geändert."""
        if m["phase"] != "frage" or not m.get("deadline"):
            return False
        jetzt = time.time()
        letzte = max([m["deadline"]] + [self.team_dl(m, t["id"]) for t in teams])
        if jetzt > letzte + 1.0:
            m["phase"] = "zu"
            return True
        if m["regeln"].get("auto_schliessen", True):
            rollen, _ = self.rollen(m, teams)
            noetig = [tid for tid, r in rollen.items() if r in ("aktiv", "schatten")]
            antw = m["antworten"].get(str(m["index"]), {})
            if noetig and all(tid in antw for tid in noetig):
                m["phase"] = "zu"
                return True
        return False

    def _offen(self, m, tid):
        if m["phase"] != "frage":
            raise MioFehler("Die Zeit für diese Frage ist abgelaufen.", 409)
        if time.time() > self.team_dl(m, tid) + 1.5:
            raise MioFehler("Die Zeit für diese Frage ist abgelaufen.", 409)

    def _pruefe_id(self, m, b):
        if b.get("frage_id") and b.get("frage_id") != m["plan"][m["index"]]:
            raise MioFehler("Diese Frage ist nicht mehr aktiv.", 409)

    # ------------------------------------------------------------ Team-Aktionen

    def t_einloggen(self, m, teams, t, b):
        self._offen(m, t["id"])
        self._pruefe_id(m, b)
        rollen, _ = self.rollen(m, teams)
        if rollen.get(t["id"]) not in ("aktiv", "schatten"):
            raise MioFehler("Ihr spielt diese Frage nicht mehr mit.")
        antw = m["antworten"].setdefault(str(m["index"]), {})
        if t["id"] in antw:
            raise MioFehler("Ihr habt schon eingeloggt.", 409)
        w = _idx(b.get("wahl"))
        if w is None:
            raise MioFehler("Bitte zuerst eine Antwort wählen.")
        if w in self.entfernt(m, t["id"]):
            raise MioFehler("Diese Antwort wurde durch den 50:50-Joker entfernt.")
        antw[t["id"]] = {"wahl": w, "zeit": time.time()}

    def t_aussteigen(self, m, teams, t, b):
        self._offen(m, t["id"])
        self._pruefe_id(m, b)
        rollen, _ = self.rollen(m, teams)
        if rollen.get(t["id"]) != "aktiv":
            raise MioFehler("Aussteigen ist nur möglich, solange ihr im Spiel seid.")
        antw = m["antworten"].setdefault(str(m["index"]), {})
        if t["id"] in antw:
            raise MioFehler("Ihr habt schon eingeloggt.", 409)
        antw[t["id"]] = {"aus": True, "zeit": time.time()}

    def t_joker(self, m, teams, t, b):
        self._offen(m, t["id"])
        self._pruefe_id(m, b)
        art = b.get("art")
        if art not in JOKER:
            raise MioFehler("Unbekannter Joker.")
        if not m["regeln"].get("joker_" + art):
            raise MioFehler("Dieser Joker ist heute nicht im Spiel.")
        rollen, _ = self.rollen(m, teams)
        if rollen.get(t["id"]) != "aktiv":
            raise MioFehler("Joker gibt es nur, solange ihr im Spiel seid.")
        if t["id"] in m["antworten"].get(str(m["index"]), {}):
            raise MioFehler("Ihr habt schon eingeloggt.", 409)
        benutzt = m["joker"].setdefault(t["id"], {})
        if art in benutzt:
            raise MioFehler("Diesen Joker habt ihr schon eingesetzt.")
        benutzt[art] = m["index"]
        if art == "telefon":
            m["telefon"][t["id"]] = {"frage": m["index"], "ab": None}

    def t_abgenommen(self, m, teams, t, b):
        self._offen(m, t["id"])
        tel = m["telefon"].get(t["id"])
        if not tel or tel.get("frage") != m["index"]:
            raise MioFehler("Ihr habt den Telefonjoker bei dieser Frage nicht eingesetzt.")
        if tel.get("ab"):
            return
        tel["ab"] = time.time()

    # ------------------------------------------------------------ Regie-Aktionen

    def regie(self, name, m, teams, b):
        if name not in REGIE_AKTIONEN:
            raise MioFehler("Unbekannte Aktion.")
        getattr(self, "r_" + name)(m, teams, b)

    def _gesperrt(self, m, pos):
        if not self.gestartet(m):
            return False
        if m["phase"] == "ende" or pos < m["index"]:
            return True
        return pos == m["index"] and m["phase"] != "bereit"

    def r_set(self, m, teams, b):
        if self.gestartet(m):
            raise MioFehler("Der Millionär läuft schon. Zuerst unter «Sicherung» den Spielstand zurücksetzen.")
        s = next((x for x in self.sets if x["id"] == b.get("set")), None)
        if not s:
            raise MioFehler("Unbekanntes Set.")
        if not s["fragen"]:
            raise MioFehler("Dieses Set hat keine Fragen.")
        m["plan"], m["set"] = list(s["fragen"]), s["id"]
        self._regeln_an_plan(m["regeln"], len(m["plan"]))

    def r_tauschen(self, m, teams, b):
        try:
            pos = int(b.get("pos"))
        except (TypeError, ValueError):
            raise MioFehler("Ungültige Position.")
        fid = b.get("fid")
        if not (0 <= pos < len(m["plan"])) or fid not in self.fmap:
            raise MioFehler("Ungültige Auswahl.")
        if self._gesperrt(m, pos):
            raise MioFehler("Diese Frage wurde schon gespielt oder läuft gerade.")
        if fid in m["plan"]:
            j = m["plan"].index(fid)
            if self._gesperrt(m, j):
                raise MioFehler("Die andere Frage wurde schon gespielt.")
            m["plan"][pos], m["plan"][j] = m["plan"][j], m["plan"][pos]
        else:
            m["plan"][pos] = fid
        m["set"] = "gemischt"

    def r_regeln(self, m, teams, b):
        neu = b.get("regeln") or {}
        R = dict(m["regeln"])
        n = len(m["plan"])

        def liste(k, lo, hi, typ, laenge=None):
            v = neu.get(k)
            if isinstance(v, str):
                v = [x for x in v.replace(";", ",").split(",") if x.strip()]
            if not isinstance(v, list):
                raise MioFehler("Ungültige Liste bei «%s»." % k)
            try:
                v = [typ(float(str(x).strip().replace("'", ""))) for x in v]
            except ValueError:
                raise MioFehler("Ungültige Zahl bei «%s»." % k)
            if laenge is not None and len(v) != laenge:
                raise MioFehler("«%s» braucht genau %d Werte (einen pro Frage)." % (k, laenge))
            if any(not (lo <= x <= hi) for x in v):
                raise MioFehler("Werte bei «%s» müssen zwischen %s und %s liegen." % (k, lo, hi))
            return v

        if "leiter" in neu:
            R["leiter"] = liste("leiter", 0, 1000, int, n)
        if "zeiten" in neu:
            R["zeiten"] = liste("zeiten", 5, 600, int, n)
        if "sicher" in neu:
            R["sicher"] = sorted(set(liste("sicher", 1, max(1, n), int)))
        for k in ("joker_5050", "joker_telefon", "joker_spion", "schatten", "auto_schliessen"):
            if k in neu:
                R[k] = bool(neu[k])
        for k, lo, hi in (("telefon_s", 5, 300), ("schatten_bonus", 0, 20)):
            if k in neu:
                try:
                    v = int(float(neu[k]))
                except (TypeError, ValueError):
                    raise MioFehler("Ungültiger Wert bei «%s»." % k)
                if not lo <= v <= hi:
                    raise MioFehler("«%s» muss zwischen %s und %s liegen." % (k, lo, hi))
                R[k] = v
        m["regeln"] = R

    def r_zeigen(self, m, teams, b):
        if m["phase"] != "bereit":
            raise MioFehler("Die Frage läuft schon.")
        if not self.frage(m):
            raise MioFehler("Keine Frage für diese Stufe.")
        m["phase"] = "frage"
        m["deadline"] = time.time() + m["regeln"]["zeiten"][m["index"]]
        m["gestartet"] = True

    def r_zeit_plus(self, m, teams, b):
        s = max(5, min(300, int(b.get("s", 15))))
        if m["phase"] == "frage":
            m["deadline"] = max(m["deadline"] or 0, time.time()) + s
        elif m["phase"] == "zu":
            m["phase"], m["deadline"] = "frage", time.time() + s
        else:
            raise MioFehler("Gerade läuft keine Frage.")

    def r_schliessen(self, m, teams, b):
        if m["phase"] != "frage":
            raise MioFehler("Gerade läuft keine Frage.")
        m["phase"] = "zu"

    def r_aufloesen(self, m, teams, b):
        if m["phase"] not in ("frage", "zu"):
            raise MioFehler("Diese Frage kann jetzt nicht aufgelöst werden.")
        m["phase"], m["deadline"] = "aufgeloest", None
        if m["index"] not in m["aufgedeckt"]:
            m["aufgedeckt"].append(m["index"])
            m["aufgedeckt"].sort()

    def r_zuruecknehmen(self, m, teams, b):
        if m["phase"] != "aufgeloest":
            raise MioFehler("Die aktuelle Frage ist nicht aufgelöst.")
        if any(i > m["index"] for i in m["aufgedeckt"]):
            raise MioFehler("Spätere Fragen sind schon aufgelöst.")
        if m["index"] in m["aufgedeckt"]:
            m["aufgedeckt"].remove(m["index"])
        m["phase"] = "zu"

    def r_naechste(self, m, teams, b):
        if m["phase"] != "aufgeloest":
            raise MioFehler("Zuerst die aktuelle Frage auflösen.")
        if m["index"] < len(m["plan"]) - 1:
            m["index"] += 1
            m["phase"] = "aufgeloest" if m["index"] in m["aufgedeckt"] else "bereit"
            m["deadline"] = None
        else:
            m["phase"], m["deadline"] = "ende", None

    def r_zurueck(self, m, teams, b):
        if m["phase"] == "ende":
            m["index"] = max(0, len(m["plan"]) - 1)
        elif m["phase"] in ("frage", "zu"):
            raise MioFehler("Zuerst die laufende Frage auflösen oder abbrechen.")
        elif m["index"] > 0:
            m["index"] -= 1
        else:
            raise MioFehler("Das ist schon die erste Frage.")
        m["phase"] = "aufgeloest" if m["index"] in m["aufgedeckt"] else "bereit"
        m["deadline"] = None

    def r_abbrechen(self, m, teams, b):
        if m["phase"] not in ("frage", "zu"):
            raise MioFehler("Gerade läuft keine Frage.")
        i = m["index"]
        m["antworten"].pop(str(i), None)
        for benutzt in m["joker"].values():
            for art in [a for a, q in benutzt.items() if q == i]:
                del benutzt[art]
        for tid in [tid for tid, tel in m["telefon"].items() if tel.get("frage") == i]:
            del m["telefon"][tid]
        m["phase"], m["deadline"] = "bereit", None

    def r_antwort(self, m, teams, b):
        tid = b.get("team_id")
        if not any(t["id"] == tid for t in teams):
            raise MioFehler("Unbekanntes Team.")
        try:
            i = int(b["index"]) if b.get("index") is not None else m["index"]
        except (TypeError, ValueError):
            raise MioFehler("Ungültige Frage.")
        if not 0 <= i < len(m["plan"]):
            raise MioFehler("Ungültige Frage.")
        antw = m["antworten"].setdefault(str(i), {})
        w = b.get("wahl")
        if w in (None, "", "-"):
            antw.pop(tid, None)
        elif str(w).lower() == "aus":
            antw[tid] = {"aus": True, "zeit": time.time(), "von_regie": True}
        else:
            k = _idx(w)
            if k is None:
                raise MioFehler("Ungültige Antwort.")
            antw[tid] = {"wahl": k, "zeit": time.time(), "von_regie": True}

    def r_reset(self, m, teams, b):
        m.update(self.zuruecksetzen(m))

    # ------------------------------------------------------------ Sichten

    def _basis(self, m):
        R = m["regeln"]
        i = m["index"]
        L = R["leiter"]
        return {"phase": m["phase"], "index": i, "nr": i + 1, "anzahl": len(m["plan"]), "leiter": L,
                "sicher": sorted(R["sicher"]), "es_geht_um": L[i] if i < len(L) else None}

    def _frage_oeffentlich(self, m, mit_loesung):
        f = self.frage(m)
        if not f or m["phase"] not in ("frage", "zu", "aufgeloest"):
            return None
        out = {"id": f["id"], "text": f["frage"], "antworten": f["antworten"]}
        if mit_loesung:
            out["richtig"] = f["richtig"]
            out["info"] = f["info"]
        return out

    def sicht_team(self, m, teams, t):
        R = m["regeln"]
        tid = t["id"]
        rollen, vor_alle = self.rollen(m, teams)
        vor = vor_alle.get(tid) or {"status": "aktiv", "stufe": 0, "punkte": 0, "bonus": 0, "total": 0}
        jetzt = self.berechne(m, teams).get(tid) or vor
        out = self._basis(m)
        out.update({
            "rolle": rollen.get(tid, "zuschauer"), "vor": vor, "stand": jetzt,
            "sicher_punkte": sicherung(R["leiter"], R["sicher"], vor["stufe"]),
            "joker": {a: {"aktiv": bool(R.get("joker_" + a)), "benutzt": a in m["joker"].get(tid, {})} for a in JOKER},
            "schatten_bonus": R.get("schatten_bonus", 0), "telefon_s": R["telefon_s"],
            "frage": self._frage_oeffentlich(m, m["phase"] == "aufgeloest"),
            "antwort": None, "entfernt": [], "spion": None, "telefon": None, "rest": None,
        })
        if out["frage"]:
            a = m["antworten"].get(str(m["index"]), {}).get(tid)
            if a:
                out["antwort"] = {"wahl": a.get("wahl"), "aus": bool(a.get("aus"))}
            out["entfernt"] = self.entfernt(m, tid)
            if m["joker"].get(tid, {}).get("spion") == m["index"]:
                v = self.verteilung(m, ohne=tid)
                out["spion"] = {"n": v, "summe": sum(v)}
            tel = m["telefon"].get(tid)
            if tel and tel.get("frage") == m["index"]:
                out["telefon"] = {"ab": bool(tel.get("ab"))}
            if m["phase"] == "frage":
                out["rest"] = max(0.0, self.team_dl(m, tid) - time.time())
                out["zeit_total"] = R["zeiten"][m["index"]] + (R["telefon_s"] if (tel and tel.get("ab") and tel.get("frage") == m["index"]) else 0)
        return out

    def sicht_leinwand(self, m, teams):
        R = m["regeln"]
        rollen, vor = self.rollen(m, teams)
        out = self._basis(m)
        out["im_spiel"] = sum(1 for r in rollen.values() if r == "aktiv")
        out["im_schatten"] = sum(1 for r in rollen.values() if r == "schatten")
        out["teams"] = len(teams)
        out["frage"] = self._frage_oeffentlich(m, m["phase"] == "aufgeloest")
        antw = m["antworten"].get(str(m["index"]), {})
        relevant = [tid for tid, r in rollen.items() if r in ("aktiv", "schatten")]
        out["eingeloggt"] = sum(1 for tid in relevant if tid in antw)
        out["relevant"] = len(relevant)
        if m["phase"] == "frage":
            letzte = max([m["deadline"]] + [self.team_dl(m, t["id"]) for t in teams])
            out["rest"] = max(0.0, letzte - time.time())
            out["zeit_total"] = R["zeiten"][m["index"]]
            namen = {t["id"]: t["name"] for t in teams}
            out["telefon"] = [namen[tid] for tid, tel in m["telefon"].items()
                              if tid in namen and tel.get("frage") == m["index"] and tel.get("ab")]
        if m["phase"] == "aufgeloest":
            aktive = [tid for tid, r in rollen.items() if r == "aktiv"]
            out["verteilung"] = self.verteilung(m, nur=aktive)
            nach = self.berechne(m, teams)
            res = []
            for t in teams:
                r = rollen.get(t["id"])
                if r == "fertig":
                    continue
                a = antw.get(t["id"]) or {}
                res.append({"name": t["name"], "rolle": r, "wahl": a.get("wahl"), "aus": bool(a.get("aus")),
                            "status": nach[t["id"]]["status"], "punkte": nach[t["id"]]["total"],
                            "vorher": vor[t["id"]]["total"]})
            out["ergebnisse"] = res
        if m["phase"] == "ende":
            nach = self.berechne(m, teams)
            rows = sorted(({"name": t["name"], "status": nach[t["id"]]["status"], "stufe": nach[t["id"]]["stufe"],
                            "punkte": nach[t["id"]]["total"], "bonus": nach[t["id"]]["bonus"]} for t in teams),
                          key=lambda r: -r["punkte"])
            rang, vorher = 0, None
            for k, r in enumerate(rows, 1):
                if r["punkte"] != vorher:
                    rang, vorher = k, r["punkte"]
                r["rang"] = rang
            out["rangliste"] = rows
        return out

    def sicht_regie(self, m, teams, online):
        R = m["regeln"]
        rollen, vor = self.rollen(m, teams)
        nach = self.berechne(m, teams)
        antw = m["antworten"].get(str(m["index"]), {})
        out = self._basis(m)
        out.update({"plan": m["plan"], "set": m.get("set", ""), "regeln": R, "standard_regeln": standard_regeln(),
                    "gestartet": self.gestartet(m), "aufgedeckt": m["aufgedeckt"], "rest": None})
        if m["phase"] == "frage":
            out["rest"] = max(0.0, m["deadline"] - time.time())
        rows = []
        for t in teams:
            tid = t["id"]
            a = antw.get(tid)
            tel = m["telefon"].get(tid)
            rows.append({"id": tid, "name": t["name"], "online": online(tid), "rolle": rollen.get(tid),
                         "vor": vor[tid], "nach": nach[tid],
                         "antwort": None if not a else ("aus" if a.get("aus") else BUCHSTABEN[a["wahl"]]),
                         "von_regie": bool(a and a.get("von_regie")),
                         "joker": {art: q for art, q in m["joker"].get(tid, {}).items()},
                         "telefon": None if not tel or tel.get("frage") != m["index"] else ("läuft" if tel.get("ab") else "gewählt")})
        out["teams"] = rows
        out["verteilung"] = self.verteilung(m)
        out["eingeloggt"] = sum(1 for tid, r in rollen.items() if r in ("aktiv", "schatten") and tid in antw)
        out["relevant"] = sum(1 for r in rollen.values() if r in ("aktiv", "schatten"))
        return out
