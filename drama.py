"""
drama.py - Spannung auf der Leinwand.

- Schätz-Börse: Bei der Auflösung fliegen die Tipps auf den Zahlenstrahl, Trommelwirbel, dann fällt die Lösung.
- Millionär: Scheinwerfer, eingeloggte Antworten leuchten orange, Trommelwirbel, dann leuchtet die richtige Antwort.
- Ranglisten: Der Gesamtstand zeigt Überholmanöver gegenüber dem zuletzt gezeigten Gesamtstand
  (erst wachsen die Punkte, dann ziehen die Teams an ihren neuen Platz). Andere Ranglisten bauen
  sich vom letzten zum ersten Platz auf.

Wird am Ende von ton.py eingebunden. Ansicht: drama_leinwand.html (wird an die Leinwand angehängt).
Regie-Aktionen (Rundown): drama_an {"an": true/false} schaltet alle Effekte ein/aus,
drama_reset {} setzt den Ranglisten-Vergleich zurück (nach Tests, vor dem Anlass).
Ohne Server-Unterstützung lassen sich die Effekte auch mit «?drama=0» im Leinwand-Link ausschalten.
"""

import os

M = None


def _zustand():
    d = M.S.get("drama")
    if not isinstance(d, dict):
        d = {"an": True, "reset": 0}
        M.S["drama"] = d
    d.setdefault("an", True)
    d.setdefault("reset", 0)
    return d


def _lesen():
    d = M.S.get("drama") if isinstance(M.S, dict) else None
    if not isinstance(d, dict):
        return {"an": True, "reset": 0}
    return {"an": bool(d.get("an", True)), "reset": int(d.get("reset", 0) or 0)}


def r_an(b):
    _zustand()["an"] = bool(b.get("an", True))


def r_reset(b):
    d = _zustand()
    d["reset"] = int(d.get("reset", 0) or 0) + 1


def _anhaengen(pfad, html):
    seiten = getattr(M, "SEITEN", None)
    if not isinstance(seiten, dict) or pfad not in seiten:
        return False
    s = seiten[pfad]
    if isinstance(s, bytes):
        t = s.decode("utf-8")
    elif isinstance(s, str):
        t = s
    else:
        return False
    i = t.rfind("</body>")
    t = t[:i] + html + t[i:] if i >= 0 else t + html
    seiten[pfad] = t.encode("utf-8") if isinstance(s, bytes) else t
    return True


def einbauen(modul):
    global M
    M = modul
    teile = []
    pfad = os.path.join(M.BASIS, "drama_leinwand.html")
    if os.path.isfile(pfad):
        with open(pfad, encoding="utf-8") as fh:
            if _anhaengen("/leinwand", fh.read()):
                teile.append("drama_leinwand.html")

    M.REGIE_AKTIONEN["drama_an"] = r_an
    M.REGIE_AKTIONEN["drama_reset"] = r_reset

    alt_lw = M.sicht_leinwand

    def sicht_leinwand():
        out = alt_lw()
        try:
            out["drama"] = _lesen()
        except Exception:
            pass
        return out

    M.sicht_leinwand = sicht_leinwand

    alt_rg = getattr(M, "sicht_regie", None)
    if alt_rg:
        def sicht_regie():
            out = alt_rg()
            try:
                out["drama"] = _lesen()
            except Exception:
                pass
            return out

        M.sicht_regie = sicht_regie

    print("Drama: Auflösungen Schätz-Börse und Millionär, Ranglisten mit Überholmanövern · Ansicht: %s"
          % (", ".join(teile) or "fehlt (drama_leinwand.html)"), flush=True)
