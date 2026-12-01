"""
challenges.py - «Perfekte Minute» und «Bau-Challenge».

Wird von spiel.py importiert.

Perfekte Minute: 3 Challenges (Büroklammer-Kette, Papierflieger, 60 Sekunden schätzen).
Bau-Challenge: 1 Runde (Planung + Bauzeit, ohne Halbzeit).
Ablauf pro Runde:
  bereit -> gezogen (Losziehung, nur wenn Personen gezogen werden) -> laeuft (Timer)
  -> eingabe (Schiedsrichter tragen ein) -> aufgeloest -> nächste Runde ... -> ende

Losziehung: Personennummern aus dem Tischplan (Captain = 1). Innerhalb eines Spiels
kommt keine Nummer zweimal dran.
Punkte: Rangpunkte pro Runde. Sie werden immer aus den eingetragenen Werten neu
berechnet. Bei Gleichstand bekommen alle Teams den besseren Rang.
Perfekte Minute: Ergebnisse und Punkte bleiben auf Leinwand und Team-Laptops verdeckt,
bis alle Challenges gespielt sind. Dann gibt es das Gesamtergebnis.
Schiedsrichter-Ring: Team 2 prüft Team 1, Team 3 prüft Team 2 ... Team 1 prüft das letzte Team.
"""

import json
import random
import re
import time

SPIEL_TITEL = {"minute": "Perfekte Minute", "bau": "Bau-Challenge"}
PHASEN = ("bereit", "gezogen", "laeuft", "eingabe", "aufgeloest", "ende")
VERDECKT_BIS_ENDE = ("minute",)

RUNDEN = {
    "minute": [
        {"id": "kette", "titel": "Büroklammer-Kette", "spieler": 2, "timer": True, "sek": 60,
         "text": "Die zwei gezogenen Personen hängen in {sek} Sekunden so viele Büroklammern wie möglich "
                 "zu einer Kette. Gezählt wird, was beim Hochheben zusammenhält.",
         "einheit": "Büroklammern", "wertung": "hoch", "ganzzahl": True, "hinweis_eingabe": "Anzahl Büroklammern"},
        {"id": "flieger", "titel": "Papierflieger", "spieler": 1, "alle_bauen": True, "timer": True, "sek": 90,
         "text": "Das ganze Team baut in {sek} Sekunden einen Papierflieger und schreibt die Teamnummer darauf. "
                 "Danach wirft die gezogene Person ihn in die Zonen im Gang. Die Zone zählt 1 bis 5.",
         "einheit": "Zone", "wertung": "hoch", "ganzzahl": True, "max": 5,
         "hinweis_eingabe": "Zone 1 bis 5, 0 = keine Zone",
         "merke": "Teamnummer auf den Flieger schreiben – der Stift liegt auf dem Tisch."},
        {"id": "schaetzen", "titel": "60 Sekunden schätzen", "spieler": 1, "timer": False,
         "text": "Die gezogene Person geht zum Tisch des Teams, das euch prüft, steht mit geschlossenen "
                 "Augen auf und setzt sich still hin, wenn sie glaubt, dass 60 Sekunden um sind. "
                 "Wer am nächsten an 60 Sekunden liegt, gewinnt.",
         "einheit": "Sekunden", "wertung": "ziel", "ziel": 60, "hinweis_eingabe": "gemessene Zeit, z. B. 57,3"},
    ],
    "bau": [
        {"id": "turm", "titel": "Bau-Challenge", "spieler": 0, "timer": True,
         "text": "Baut als Team mit dem Material auf eurem Tisch den höchsten Turm. Er muss frei stehen "
                 "und nach Ablauf 10 Sekunden halten. Gemessen wird in Zentimetern.",
         "einheit": "cm", "wertung": "hoch", "einsturz": True, "hinweis_eingabe": "Höhe in cm"},
    ],
}

STANDARD_REGELN = {
    "minute": {"punkte": [9, 8, 7, 6, 5, 4, 2, 0], "sek_kette": 60, "sek_flieger": 90, "nummern_max": 0},
    "bau": {"punkte": [14, 12, 10, 8, 6, 4, 2, 0], "planung": 60, "bauzeit": 600},
}
REGEL_GRENZEN = {"sek_kette": (5, 600), "sek_flieger": (5, 600), "sekunden": (5, 600), "nummern_max": (0, 50),
                 "planung": (0, 900), "bauzeit": (30, 3600)}

REGIE_AKTIONEN = ("ziehen", "start", "zeit_plus", "stopp", "abbrechen", "wert", "auswerten", "aufdecken",
                  "zur_eingabe", "naechste", "zurueck", "runde", "regeln", "reset")


class ChFehler(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.text = text
        self.status = status


def _kopie(x):
    return json.loads(json.dumps(x))


def _zahl(v):
    x = float(v)
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError
    return int(x) if x == int(x) else round(x, 2)


def _personen(t):
    return ([t["captain"]] if t.get("captain") else []) + list(t.get("personen") or [])


class Challenges:
    # ------------------------------------------------------------ Zustand
    def neu(self):
        return {k: self._spiel_neu(k) for k in RUNDEN}

    def _spiel_neu(self, k, regeln=None):
        R = dict(STANDARD_REGELN[k], **(regeln or {}))
        return {"index": 0, "phase": "bereit", "deadline": None, "segment": 0, "gezogen": {}, "werte": {},
                "ausgewertet": [], "aufgedeckt": {}, "regeln": _kopie(R)}

    def zuruecksetzen(self, C):
        return {k: self._spiel_neu(k, ((C or {}).get(k) or {}).get("regeln")) for k in RUNDEN}

    def importieren(self, d):
        neu = self.neu()
        if not isinstance(d, dict):
            return neu
        for k in RUNDEN:
            g = d.get(k)
            if not isinstance(g, dict):
                continue
            x = neu[k]
            for f in ("index", "phase", "deadline", "segment", "gezogen", "werte", "aufgedeckt"):
                if f in g:
                    x[f] = g[f]
            x["ausgewertet"] = [int(i) for i in g.get("ausgewertet") or [] if str(i).lstrip("-").isdigit()]
            x["ausgewertet"] = [i for i in x["ausgewertet"] if 0 <= i < len(RUNDEN[k])]
            x["regeln"] = dict(STANDARD_REGELN[k], **(g.get("regeln") or {}))
            try:
                x["index"] = max(0, min(int(x.get("index") or 0), len(RUNDEN[k]) - 1))
            except (TypeError, ValueError):
                x["index"] = 0
            if x["phase"] not in PHASEN:
                x["phase"] = "bereit"
            for f in ("gezogen", "werte", "aufgedeckt"):
                if not isinstance(x[f], dict):
                    x[f] = {}
        return neu

    def team_entfernen(self, C, tid):
        for G in C.values():
            for w in G["werte"].values():
                w.pop(tid, None)

    # ------------------------------------------------------------ Zeit
    def sekunden(self, G, r):
        R = G["regeln"]
        return int(R.get("sek_" + r["id"], r.get("sek", R.get("sekunden", 60))))

    def segmente(self, k, G, idx):
        r = RUNDEN[k][idx]
        R = G["regeln"]
        if not r.get("timer"):
            return []
        if k == "bau":
            segs = [{"name": "Planung", "s": int(R["planung"]), "halbzeit": False},
                    {"name": "Bauen", "s": int(R["bauzeit"]), "halbzeit": False}]
        else:
            segs = [{"name": "Los", "s": self.sekunden(G, r), "halbzeit": False}]
        return [s for s in segs if s["s"] > 0]

    def pruefe_zeit(self, C):
        geaendert = False
        jetzt = time.time()
        for k, G in C.items():
            while G["phase"] == "laeuft" and G.get("deadline") and jetzt > G["deadline"] + 0.5:
                segs = self.segmente(k, G, G["index"])
                if G["segment"] + 1 < len(segs):
                    G["segment"] += 1
                    G["deadline"] = G["deadline"] + segs[G["segment"]]["s"]
                else:
                    G["phase"], G["deadline"] = "eingabe", None
                geaendert = True
        return geaendert

    def rest(self, G):
        if G["phase"] == "laeuft" and G.get("deadline"):
            return max(0.0, G["deadline"] - time.time())
        return None

    # ------------------------------------------------------------ Losziehung
    def nummern_max(self, G, teams):
        n = int(G["regeln"].get("nummern_max") or 0)
        if n > 0:
            return n
        groessen = [len(_personen(t)) for t in teams if _personen(t)]
        return min(groessen) if groessen else 9

    def benutzt(self, G, ausser=None):
        s = set()
        for i, nums in G["gezogen"].items():
            if i != ausser:
                s.update(nums)
        return s

    # ------------------------------------------------------------ Schiedsrichter-Ring
    def ring(self, teams):
        nrs = sorted({x.get("nr") for x in teams if x.get("nr")})
        if len(nrs) < 2:
            return []
        return [{"team": n, "pruefer": nrs[(i + 1) % len(nrs)]} for i, n in enumerate(nrs)]

    # ------------------------------------------------------------ Wertung
    def ranking(self, k, G, idx, teams):
        r = RUNDEN[k][idx]
        P = list(G["regeln"]["punkte"])
        werte = G["werte"].get(str(idx), {})
        zeilen = []
        for t in teams:
            w = werte.get(t["id"])
            wert = w.get("wert") if w else None
            score = None
            if wert is not None:
                if r["wertung"] == "ziel":
                    score = abs(wert - r.get("ziel", 0))
                elif wert > 0:
                    score = -wert
            z = {"team_id": t["id"], "nr": t.get("nr"), "name": t["name"], "wert": wert,
                 "einsturz": bool(w and w.get("einsturz")), "von_regie": bool(w and w.get("von_regie")),
                 "abw": round(score, 2) if (score is not None and r["wertung"] == "ziel") else None, "_s": score}
            zeilen.append(z)
        alle = [z["_s"] for z in zeilen if z["_s"] is not None]
        for z in zeilen:
            if z["_s"] is None:
                z["rang"], z["punkte"] = None, 0
            else:
                z["rang"] = 1 + sum(1 for s in alle if s < z["_s"] - 1e-9)
                z["punkte"] = P[z["rang"] - 1] if z["rang"] - 1 < len(P) else 0
        zeilen.sort(key=lambda z: (z["rang"] is None, z["rang"] or 0, z["wert"] is None, z["nr"] or 0))
        for z in zeilen:
            z.pop("_s")
        return zeilen

    def punkte(self, C, teams):
        out = {t["id"]: {k: 0 for k in RUNDEN} for t in teams}
        for k, G in C.items():
            for idx in G["ausgewertet"]:
                if 0 <= idx < len(RUNDEN[k]):
                    for z in self.ranking(k, G, idx, teams):
                        if z["team_id"] in out:
                            out[z["team_id"]][k] += z["punkte"]
        return out

    def gesamt(self, k, C, teams):
        p = self.punkte(C, teams)
        rows = sorted(({"team_id": t["id"], "nr": t.get("nr"), "name": t["name"], "punkte": p[t["id"]][k]}
                       for t in teams), key=lambda r: (-r["punkte"], r["nr"] or 0))
        for r in rows:
            r["rang"] = 1 + sum(1 for x in rows if x["punkte"] > r["punkte"])
        return rows

    # ------------------------------------------------------------ Sichten
    def runde_info(self, k, G, idx):
        r = RUNDEN[k][idx]
        segs = self.segmente(k, G, idx)
        sek = self.sekunden(G, r) if k == "minute" else 0
        return {"id": r["id"], "titel": r["titel"], "text": r["text"].replace("{sek}", str(sek)),
                "merke": r.get("merke", ""),
                "spieler": r["spieler"], "alle_bauen": bool(r.get("alle_bauen")), "einheit": r["einheit"],
                "wertung": r["wertung"], "ziel": r.get("ziel"), "max": r.get("max"),
                "ganzzahl": bool(r.get("ganzzahl")), "einsturz": bool(r.get("einsturz")),
                "hinweis_eingabe": r.get("hinweis_eingabe", ""), "timer": bool(segs),
                "zeit_total": sum(s["s"] for s in segs), "segmente": segs}

    def _basis(self, k, C, teams):
        G = C[k]
        idx = G["index"]
        segs = self.segmente(k, G, idx)
        seg = None
        if G["phase"] == "laeuft" and segs and G["segment"] < len(segs):
            seg = dict(segs[G["segment"]], nr=G["segment"] + 1, anzahl=len(segs))
        werte = G["werte"].get(str(idx), {})
        nxt = RUNDEN[k][idx + 1]["titel"] if idx + 1 < len(RUNDEN[k]) else None
        return {"spiel": k, "spiel_titel": SPIEL_TITEL[k], "index": idx, "anzahl": len(RUNDEN[k]),
                "phase": G["phase"], "runde": self.runde_info(k, G, idx), "naechste_titel": nxt,
                "gezogen": list(G["gezogen"].get(str(idx), [])), "rest": self.rest(G), "segment": seg,
                "eingetragen": sum(1 for t in teams if t["id"] in werte), "teams": len(teams),
                "verdeckt_bis_ende": k in VERDECKT_BIS_ENDE and G["phase"] != "ende",
                "ring": self.ring(teams)}

    def _sichtbar_ab(self, G, idx, n):
        """Die Rangliste wird von unten aufgedeckt. Liefert den Index der ersten sichtbaren Zeile."""
        a = G["aufgedeckt"].get(str(idx))
        if a is None:
            return 0
        return n - max(0, min(int(a), n))

    def sicht_leinwand(self, k, C, teams):
        out = self._basis(k, C, teams)
        G = C[k]
        idx = G["index"]
        if G["phase"] == "aufgeloest" and not out["verdeckt_bis_ende"]:
            rk = self.ranking(k, G, idx, teams)
            ab = self._sichtbar_ab(G, idx, len(rk))
            out["ranking"] = [{"verdeckt": True} if i < ab else dict(z, verdeckt=False) for i, z in enumerate(rk)]
        if G["phase"] == "ende":
            out["gesamt"] = self.gesamt(k, C, teams)
        return out

    def sicht_team(self, k, C, teams, t):
        out = self._basis(k, C, teams)
        G = C[k]
        idx = G["index"]
        namen = {i + 1: n for i, n in enumerate(_personen(t))}
        out["gezogen_namen"] = [{"nr": n, "name": namen.get(n, "")} for n in out["gezogen"]]
        out["pruefer"], out["pruefe"] = None, None
        for x in out["ring"]:
            if x["team"] == t.get("nr"):
                out["pruefer"] = x["pruefer"]
            if x["pruefer"] == t.get("nr"):
                out["pruefe"] = x["team"]
        w = G["werte"].get(str(idx), {}).get(t["id"])
        out["wert"] = {"wert": w["wert"], "einsturz": bool(w.get("einsturz")),
                       "von_regie": bool(w.get("von_regie"))} if w else None
        out["ergebnis"] = None
        if G["phase"] == "aufgeloest" and not out["verdeckt_bis_ende"]:
            rk = self.ranking(k, G, idx, teams)
            ab = self._sichtbar_ab(G, idx, len(rk))
            for i, z in enumerate(rk):
                if z["team_id"] == t["id"]:
                    out["ergebnis"] = {"verdeckt": True} if i < ab else z
        out["total"] = None if out["verdeckt_bis_ende"] else self.punkte(C, teams).get(t["id"], {}).get(k, 0)
        return out

    def sicht_regie(self, C, teams):
        out = {}
        for k, G in C.items():
            idx = G["index"]
            b = self._basis(k, C, teams)
            b["runden"] = [{"id": r["id"], "titel": r["titel"], "ausgewertet": i in G["ausgewertet"]}
                           for i, r in enumerate(RUNDEN[k])]
            b["regeln"] = G["regeln"]
            b["nummern_max"] = self.nummern_max(G, teams)
            b["benutzt"] = sorted(self.benutzt(G, ausser=str(idx)))
            b["ranking"] = self.ranking(k, G, idx, teams)
            b["aufgedeckt"] = G["aufgedeckt"].get(str(idx))
            b["gesamt"] = self.gesamt(k, C, teams)
            out[k] = b
        return out

    # ------------------------------------------------------------ Eingabe
    def _setze(self, k, G, idx, tid, b, von_regie):
        r = RUNDEN[k][idx]
        werte = G["werte"].setdefault(str(idx), {})
        if b.get("einsturz"):
            if not r.get("einsturz"):
                raise ChFehler("Bei dieser Challenge gibt es kein «eingestürzt».")
            werte[tid] = {"wert": 0, "einsturz": True, "zeit": time.time(), "von_regie": von_regie}
            return
        roh = b.get("wert")
        if roh is None or str(roh).strip() == "":
            if von_regie:
                werte.pop(tid, None)
                return
            raise ChFehler("Bitte einen Wert eingeben.")
        try:
            w = _zahl(str(roh).strip().replace(",", ".").replace("'", "").replace("’", "").replace(" ", ""))
        except (TypeError, ValueError):
            raise ChFehler("Bitte eine gültige Zahl eingeben.")
        if w < 0:
            raise ChFehler("Der Wert darf nicht negativ sein.")
        if w > 100000:
            raise ChFehler("Dieser Wert ist zu gross.")
        if r.get("ganzzahl") and w != int(w):
            raise ChFehler("Bitte eine ganze Zahl eingeben.")
        if r.get("max") is not None and w > r["max"]:
            raise ChFehler("Höchstens %s %s." % (r["max"], r["einheit"]))
        werte[tid] = {"wert": w, "einsturz": False, "zeit": time.time(), "von_regie": von_regie}

    def t_wert(self, C, teams, t, b):
        k = b.get("spiel")
        G = C.get(k)
        if not G:
            raise ChFehler("Unbekanntes Spiel.")
        try:
            idx = int(b.get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        if idx != G["index"]:
            raise ChFehler("Diese Runde ist nicht mehr aktiv.", 409)
        offen = G["phase"] == "eingabe" or (G["phase"] == "laeuft" and not self.segmente(k, G, idx))
        if not offen:
            raise ChFehler("Die Eingabe ist gerade nicht offen.", 409)
        self._setze(k, G, idx, t["id"], b, von_regie=False)

    # ------------------------------------------------------------ Regie
    def regie(self, name, C, teams, b):
        k = b.get("spiel")
        if k not in C:
            raise ChFehler("Unbekanntes Spiel.")
        if name not in REGIE_AKTIONEN:
            raise ChFehler("Unbekannte Aktion.")
        if name == "reset":
            C[k] = self._spiel_neu(k, C[k]["regeln"])
            return
        getattr(self, "_r_" + name)(k, C[k], teams, b)

    def _phase_fuer(self, G, idx):
        if idx in G["ausgewertet"]:
            return "aufgeloest"
        return "gezogen" if G["gezogen"].get(str(idx)) else "bereit"

    def _r_ziehen(self, k, G, teams, b):
        r = RUNDEN[k][G["index"]]
        if not r["spieler"]:
            raise ChFehler("Bei dieser Runde wird niemand gezogen, das ganze Team spielt.")
        if G["phase"] not in ("bereit", "gezogen"):
            raise ChFehler("Die Runde läuft schon.")
        idx = str(G["index"])
        frei = [n for n in range(1, self.nummern_max(G, teams) + 1) if n not in self.benutzt(G, ausser=idx)]
        if len(frei) < r["spieler"]:
            raise ChFehler("Es sind nicht mehr genug Nummern übrig (%d frei, %d nötig). Unter «Einstellungen» "
                           "kannst du die höchste Personennummer anpassen." % (len(frei), r["spieler"]))
        G["gezogen"][idx] = sorted(random.SystemRandom().sample(frei, r["spieler"]))
        G["phase"] = "gezogen"

    def _r_start(self, k, G, teams, b):
        r = RUNDEN[k][G["index"]]
        if G["phase"] not in ("bereit", "gezogen"):
            raise ChFehler("Die Runde läuft schon.")
        if r["spieler"] and not G["gezogen"].get(str(G["index"])):
            raise ChFehler("Zuerst die Nummern ziehen.")
        segs = self.segmente(k, G, G["index"])
        G["phase"], G["segment"] = "laeuft", 0
        G["deadline"] = time.time() + segs[0]["s"] if segs else None

    def _r_zeit_plus(self, k, G, teams, b):
        try:
            s = max(5, min(600, int(b.get("s", 30))))
        except (TypeError, ValueError):
            s = 30
        segs = self.segmente(k, G, G["index"])
        if not segs:
            raise ChFehler("Diese Runde hat keinen Timer.")
        if G["phase"] == "laeuft" and G.get("deadline"):
            G["deadline"] = max(G["deadline"], time.time()) + s
        elif G["phase"] == "eingabe":
            G["phase"], G["segment"], G["deadline"] = "laeuft", len(segs) - 1, time.time() + s
        else:
            raise ChFehler("Gerade läuft kein Timer.")

    def _r_stopp(self, k, G, teams, b):
        if G["phase"] != "laeuft":
            raise ChFehler("Gerade läuft nichts.")
        G["phase"], G["deadline"] = "eingabe", None

    def _r_abbrechen(self, k, G, teams, b):
        if G["phase"] not in ("laeuft", "eingabe"):
            raise ChFehler("Gerade läuft keine Runde.")
        G["werte"].pop(str(G["index"]), None)
        G["deadline"], G["segment"] = None, 0
        G["phase"] = self._phase_fuer(G, G["index"])

    def _r_wert(self, k, G, teams, b):
        try:
            idx = int(b.get("index", G["index"]))
        except (TypeError, ValueError):
            raise ChFehler("Ungültige Runde.")
        if not 0 <= idx < len(RUNDEN[k]):
            raise ChFehler("Ungültige Runde.")
        tid = b.get("team_id")
        if not any(t["id"] == tid for t in teams):
            raise ChFehler("Unbekanntes Team.")
        self._setze(k, G, idx, tid, b, von_regie=True)

    def _r_auswerten(self, k, G, teams, b):
        if G["phase"] not in ("laeuft", "eingabe"):
            raise ChFehler("Diese Runde kann jetzt nicht ausgewertet werden.")
        idx = G["index"]
        G["phase"], G["deadline"] = "aufgeloest", None
        if idx not in G["ausgewertet"]:
            G["ausgewertet"].append(idx)
        if b.get("schrittweise") and k not in VERDECKT_BIS_ENDE:
            G["aufgedeckt"][str(idx)] = 0
        else:
            G["aufgedeckt"].pop(str(idx), None)

    def _r_aufdecken(self, k, G, teams, b):
        if G["phase"] != "aufgeloest":
            raise ChFehler("Zuerst auswerten.")
        key = str(G["index"])
        a = G["aufgedeckt"].get(key)
        if a is None:
            raise ChFehler("Es ist schon alles aufgedeckt.")
        if b.get("alle") or a + 1 >= len(teams):
            G["aufgedeckt"].pop(key, None)
        else:
            G["aufgedeckt"][key] = a + 1

    def _r_zur_eingabe(self, k, G, teams, b):
        if G["phase"] != "aufgeloest":
            raise ChFehler("Die Runde ist nicht ausgewertet.")
        idx = G["index"]
        if idx in G["ausgewertet"]:
            G["ausgewertet"].remove(idx)
        G["aufgedeckt"].pop(str(idx), None)
        G["phase"] = "eingabe"

    def _r_naechste(self, k, G, teams, b):
        if G["phase"] != "aufgeloest":
            raise ChFehler("Zuerst die aktuelle Runde auswerten.")
        if G["index"] < len(RUNDEN[k]) - 1:
            G["index"] += 1
            G["phase"] = self._phase_fuer(G, G["index"])
        else:
            G["phase"] = "ende"
        G["deadline"], G["segment"] = None, 0

    def _r_zurueck(self, k, G, teams, b):
        if G["phase"] == "ende":
            G["index"] = len(RUNDEN[k]) - 1
        elif G["phase"] in ("bereit", "gezogen", "aufgeloest") and G["index"] > 0:
            G["index"] -= 1
        else:
            raise ChFehler("Zurück geht gerade nicht.")
        G["phase"] = self._phase_fuer(G, G["index"])
        G["deadline"], G["segment"] = None, 0

    def _r_runde(self, k, G, teams, b):
        if G["phase"] in ("laeuft", "eingabe"):
            raise ChFehler("Zuerst die laufende Runde auswerten oder abbrechen.")
        try:
            idx = int(b.get("index"))
        except (TypeError, ValueError):
            raise ChFehler("Ungültige Runde.")
        if not 0 <= idx < len(RUNDEN[k]):
            raise ChFehler("Ungültige Runde.")
        G["index"] = idx
        G["phase"] = self._phase_fuer(G, idx)
        G["deadline"], G["segment"] = None, 0

    def _r_regeln(self, k, G, teams, b):
        neu = b.get("regeln") or {}
        R = dict(G["regeln"])
        if "punkte" in neu:
            p = neu["punkte"]
            if isinstance(p, str):
                p = [x for x in re.split(r"[,;\s]+", p) if x]
            try:
                p = [int(float(x)) for x in p]
            except (TypeError, ValueError):
                raise ChFehler("Rangpunkte: bitte nur Zahlen, mit Komma getrennt.")
            if not p or len(p) > 50 or any(x < 0 or x > 1000 for x in p):
                raise ChFehler("Rangpunkte: 1 bis 50 Zahlen zwischen 0 und 1000.")
            R["punkte"] = p
        for key, (lo, hi) in REGEL_GRENZEN.items():
            if key in neu and key in R:
                try:
                    v = int(float(neu[key]))
                except (TypeError, ValueError):
                    raise ChFehler("Ungültiger Wert bei «%s»." % key)
                if not lo <= v <= hi:
                    raise ChFehler("«%s» muss zwischen %d und %d liegen." % (key, lo, hi))
                R[key] = v
        G["regeln"] = R
