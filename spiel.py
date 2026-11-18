#!/usr/bin/env python3
"""
spiel.py - Spielsystem (Grundgeruest + Schaetz-Boerse).

Nur Python-Standardbibliothek, Python 3.8+.
Lokal:  python spiel.py   (Port 8080)   |   Cloud (Render): Port aus Umgebungsvariable PORT
Passwort fuer Regie: Umgebungsvariable REGIE_KEY

Seiten:
  /            Team-Ansicht (Captain-Laptop, Login mit Team-Code)
  /leinwand    Leinwand / Beamer
  /regie       Regie (Passwort: /regie?key=...)
  /punkte      Punkte-Eingabe fuer die Moderation (Handy, Passwort: /punkte?key=...)
Fragen werden aus fragen.json (gleicher Ordner) geladen.
"""

import copy, hashlib, hmac, json, math, os, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8080))
REGIE_KEY = os.environ.get("REGIE_KEY", "")
BASE = os.path.dirname(os.path.abspath(__file__))
BOOT_ID = uuid.uuid4().hex[:10]
ONLINE_SEK = 25

with open(os.path.join(BASE, "fragen.json"), encoding="utf-8") as fh:
    FRAGEN = json.load(fh)
FRAGEN_BY_ID = {f["id"]: f for f in FRAGEN}

STANDARD_REGELN = {
    "punkte_max": 3, "toleranz_zahl": 50, "toleranz_jahr": 30,
    "jetons": 3, "jeton_faktor": 2, "antwortzeit": 45,
    "min_pro_frage": 1.5, "intro_min": 1.5, "max_minuten": 15,
    "zeige_antwortstand": True,
}
KATEGORIEN = ["Millionär", "Perfekte Minute", "Bau-Challenge", "Finale", "Korrektur"]
STANDARD_SPIELEN = ["fuenfliber", "jungfraujoch", "toblerone", "mars", "harfe", "weihnachtskarte", "sms", "twelve"]
STANDARD_RESERVE = ["rheinfall", "dinner"]

lock = threading.RLock()
cond = threading.Condition()
last_seen = {}


def neuer_zustand():
    return {
        "boot_id": BOOT_ID, "version": 1, "pristine": True,
        "regeln": dict(STANDARD_REGELN),
        "teams": [{"id": "t%d" % i, "name": "Team %d" % i} for i in range(1, 10)],
        "auswahl": {"spielen": [i for i in STANDARD_SPIELEN if i in FRAGEN_BY_ID],
                    "reserve": [i for i in STANDARD_RESERVE if i in FRAGEN_BY_ID]},
        "phase": "lobby", "idx": 0, "frage_ende": None,
        "antworten": {}, "aufgeloest": [],
        "manuell": {k: {} for k in KATEGORIEN},
        "leinwand_rangliste": False,
    }


S = neuer_zustand()


def bump():
    S["version"] += 1
    S["pristine"] = False
    with cond:
        cond.notify_all()


def team_code(tid):
    h = hmac.new((REGIE_KEY or "lokal").encode(), tid.encode(), hashlib.sha256).digest()
    alpha = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(alpha[b % len(alpha)] for b in h[:4])


def team_by_code(code):
    code = (code or "").strip().upper()
    for t in S["teams"]:
        if team_code(t["id"]) == code:
            return t
    return None


def parse_zahl(v):
    if isinstance(v, bool):
        raise ValueError
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        t = str(v).strip()
        for ch in ["\u2019", "'", " ", "\u00a0", "\u202f"]:
            t = t.replace(ch, "")
        t = t.replace(",", ".")
        if t.count(".") > 1:
            t = t.replace(".", "")
        x = float(t)
    if math.isnan(x) or math.isinf(x) or abs(x) > 1e12:
        raise ValueError
    return x


def punkte_fuer(frage, wert, regeln):
    if wert is None:
        return 0
    l = float(frage["loesung"])
    pm = float(regeln["punkte_max"])
    if frage["typ"] == "Jahr":
        anteil = 1 - abs(wert - l) / max(float(regeln["toleranz_jahr"]), 1e-9)
    else:
        rel = abs(wert - l) / abs(l) * 100 if l != 0 else (0 if wert == 0 else 1e9)
        anteil = 1 - rel / max(float(regeln["toleranz_zahl"]), 1e-9)
    anteil = max(0.0, min(1.0, anteil))
    return int(math.floor(pm * anteil + 0.5))


def antwort_punkte(qid, tid):
    a = S["antworten"].get(qid, {}).get(tid)
    if not a or qid not in FRAGEN_BY_ID:
        return 0
    p = punkte_fuer(FRAGEN_BY_ID[qid], a.get("wert"), S["regeln"])
    if a.get("jeton"):
        p *= int(S["regeln"]["jeton_faktor"])
    return p


def jetons_benutzt(tid, ausser=None):
    n = 0
    for qid, ant in S["antworten"].items():
        if qid == ausser:
            continue
        a = ant.get(tid)
        if a and a.get("jeton"):
            n += 1
    return n


def punkte_tabelle():
    rows = []
    for t in S["teams"]:
        sb = sum(antwort_punkte(q, t["id"]) for q in S["aufgeloest"])
        man = {k: S["manuell"].get(k, {}).get(t["id"], 0) for k in KATEGORIEN}
        rows.append({"id": t["id"], "name": t["name"], "Schätz-Börse": sb, "manuell": man,
                     "total": sb + sum(man.values())})
    sortiert = sorted(rows, key=lambda r: -r["total"])
    rang, vorher = 0, None
    for i, r in enumerate(sortiert):
        if r["total"] != vorher:
            rang = i + 1
            vorher = r["total"]
        r["rang"] = rang
    return rows, sortiert


def aktuelle_frage():
    sp = S["auswahl"]["spielen"]
    if S["phase"] in ("bereit", "frage", "geschlossen", "aufloesung") and 0 <= S["idx"] < len(sp):
        return FRAGEN_BY_ID.get(sp[S["idx"]])
    return None


def online(tid):
    return time.time() - last_seen.get(tid, 0) < ONLINE_SEK


def frage_oeffentlich(f, mit_loesung):
    d = {"id": f["id"], "typ": f["typ"], "frage": f["frage"], "einheit": f["einheit"], "thema": f["thema"]}
    if mit_loesung:
        d.update({"loesung": f["loesung"], "anzeige": f["anzeige"], "info": f["info"]})
    return d


def tipps(qid):
    out = []
    for t in S["teams"]:
        a = S["antworten"].get(qid, {}).get(t["id"])
        if a:
            out.append({"team": t["name"], "wert": a["wert"], "jeton": bool(a.get("jeton")),
                        "punkte": antwort_punkte(qid, t["id"])})
    return out


def sicht_regie():
    rows, sortiert = punkte_tabelle()
    d = copy.deepcopy(S)
    d["server_now"] = time.time()
    d["kategorien"] = KATEGORIEN
    d["ohne_passwort"] = not REGIE_KEY
    d["codes"] = {t["id"]: team_code(t["id"]) for t in S["teams"]}
    d["online"] = {t["id"]: online(t["id"]) for t in S["teams"]}
    d["jetons_rest"] = {t["id"]: int(S["regeln"]["jetons"]) - jetons_benutzt(t["id"]) for t in S["teams"]}
    d["punkte"] = rows
    d["rangliste"] = sortiert
    f = aktuelle_frage()
    d["frage"] = f
    if f:
        d["antwort_punkte"] = {t["id"]: antwort_punkte(f["id"], t["id"]) for t in S["teams"]}
    return d


def sicht_leinwand():
    f = aktuelle_frage()
    sp = S["auswahl"]["spielen"]
    d = {"version": S["version"], "server_now": time.time(), "phase": S["phase"], "idx": S["idx"],
         "n": len(sp), "frage_ende": S["frage_ende"], "regeln": {
             "zeige_antwortstand": S["regeln"]["zeige_antwortstand"], "jetons": S["regeln"]["jetons"],
             "jeton_faktor": S["regeln"]["jeton_faktor"]},
         "teams": [{"name": t["name"], "online": online(t["id"])} for t in S["teams"]],
         "rangliste_an": S["leinwand_rangliste"] or S["phase"] == "ende"}
    if f:
        d["frage"] = frage_oeffentlich(f, S["phase"] == "aufloesung")
        d["anz_antworten"] = len([t for t in S["teams"] if t["id"] in S["antworten"].get(f["id"], {})])
        d["anz_teams"] = len(S["teams"])
        if S["phase"] == "aufloesung":
            d["tipps"] = tipps(f["id"])
            d["regeln"].update({"toleranz_zahl": S["regeln"]["toleranz_zahl"],
                                "toleranz_jahr": S["regeln"]["toleranz_jahr"]})
    if d["rangliste_an"]:
        d["rangliste"] = [{"name": r["name"], "total": r["total"], "rang": r["rang"]} for r in punkte_tabelle()[1]]
    return d


def sicht_team(t):
    f = aktuelle_frage()
    sp = S["auswahl"]["spielen"]
    d = {"version": S["version"], "server_now": time.time(), "team": t["name"], "phase": S["phase"],
         "idx": S["idx"], "n": len(sp), "frage_ende": S["frage_ende"],
         "jetons": int(S["regeln"]["jetons"]), "jeton_faktor": int(S["regeln"]["jeton_faktor"])}
    if f:
        d["frage"] = frage_oeffentlich(f, S["phase"] == "aufloesung")
        a = S["antworten"].get(f["id"], {}).get(t["id"])
        d["antwort"] = a
        d["jetons_rest"] = int(S["regeln"]["jetons"]) - jetons_benutzt(t["id"], ausser=f["id"])
        if S["phase"] == "aufloesung":
            d["punkte"] = antwort_punkte(f["id"], t["id"])
    else:
        d["jetons_rest"] = int(S["regeln"]["jetons"]) - jetons_benutzt(t["id"])
    return d


class Fehler(Exception):
    pass


def regie_aktion(name, b):
    global S
    sp = S["auswahl"]["spielen"]
    if name == "auswahl":
        spielen = [i for i in b.get("spielen", []) if i in FRAGEN_BY_ID]
        reserve = [i for i in b.get("reserve", []) if i in FRAGEN_BY_ID and i not in spielen]
        spielen = list(dict.fromkeys(spielen))
        reserve = list(dict.fromkeys(reserve))
        if S["phase"] != "lobby":
            alt = sp[:S["idx"] + 1]
            if spielen[:len(alt)] != alt:
                raise Fehler("Bereits gespielte Fragen und die aktuelle Frage können nicht verschoben werden.")
        S["auswahl"] = {"spielen": spielen, "reserve": reserve}
    elif name == "regeln":
        r = dict(S["regeln"])
        for k, v in b.items():
            if k not in STANDARD_REGELN:
                continue
            if k == "zeige_antwortstand":
                r[k] = bool(v)
                continue
            try:
                x = float(v)
            except (TypeError, ValueError):
                raise Fehler("Ungültiger Wert bei %s" % k)
            if x < 0 or (k in ("toleranz_zahl", "toleranz_jahr", "antwortzeit", "punkte_max") and x <= 0):
                raise Fehler("Wert bei %s muss grösser als 0 sein" % k)
            r[k] = int(x) if k in ("punkte_max", "jetons", "jeton_faktor", "antwortzeit") else x
        S["regeln"] = r
    elif name == "teams":
        neu = []
        ids = set()
        for t in b.get("teams", []):
            name_ = str(t.get("name", "")).strip()[:40] or "Team"
            tid = str(t.get("id") or "")
            if not tid or tid in ids:
                n = 1
                while ("t%d" % n) in ids or any(x["id"] == "t%d" % n for x in b.get("teams", [])):
                    n += 1
                tid = "t%d" % n
            ids.add(tid)
            neu.append({"id": tid, "name": name_})
        if not neu:
            raise Fehler("Mindestens ein Team nötig.")
        S["teams"] = neu
    elif name == "start":
        if not sp:
            raise Fehler("Keine Fragen ausgewählt.")
        S.update(phase="bereit", idx=0, frage_ende=None)
    elif name == "zeigen":
        if S["phase"] != "bereit":
            raise Fehler("Frage kann jetzt nicht gezeigt werden.")
        S["phase"] = "frage"
        S["frage_ende"] = time.time() + float(S["regeln"]["antwortzeit"])
    elif name == "zeit":
        if S["phase"] != "frage":
            raise Fehler("Keine laufende Frage.")
        S["frage_ende"] += float(b.get("sek", 15))
    elif name == "schliessen":
        if S["phase"] != "frage":
            raise Fehler("Keine laufende Frage.")
        S["phase"] = "geschlossen"
        S["frage_ende"] = time.time()
    elif name == "oeffnen":
        if S["phase"] != "geschlossen":
            raise Fehler("Frage ist nicht geschlossen.")
        S["phase"] = "frage"
        S["frage_ende"] = time.time() + float(b.get("sek", 20))
    elif name == "aufloesen":
        if S["phase"] not in ("frage", "geschlossen"):
            raise Fehler("Jetzt nicht möglich.")
        q = sp[S["idx"]]
        if q not in S["aufgeloest"]:
            S["aufgeloest"].append(q)
        S["phase"] = "aufloesung"
    elif name == "weiter":
        if S["phase"] != "aufloesung":
            raise Fehler("Erst auflösen.")
        if S["idx"] + 1 < len(sp):
            S.update(idx=S["idx"] + 1, phase="bereit", frage_ende=None)
        else:
            S.update(phase="ende", frage_ende=None)
    elif name == "lobby":
        S.update(phase="lobby", frage_ende=None)
    elif name == "ersetzen":
        pos = int(b.get("pos", -1))
        rid = b.get("rid")
        if not (0 <= pos < len(sp)) or rid not in S["auswahl"]["reserve"]:
            raise Fehler("Ungültig.")
        if pos < S["idx"] or (pos == S["idx"] and S["phase"] == "aufloesung"):
            raise Fehler("Bereits aufgelöste Fragen können nicht ersetzt werden.")
        alt = sp[pos]
        sp[pos] = rid
        res = S["auswahl"]["reserve"]
        res[res.index(rid)] = alt
        S["antworten"].pop(alt, None)
        if pos == S["idx"] and S["phase"] in ("frage", "geschlossen"):
            S.update(phase="bereit", frage_ende=None)
    elif name == "rangliste":
        S["leinwand_rangliste"] = bool(b.get("an"))
    elif name == "punkte":
        kat, tid = b.get("kat"), b.get("team")
        if kat not in KATEGORIEN or not any(t["id"] == tid for t in S["teams"]):
            raise Fehler("Ungültig.")
        try:
            S["manuell"].setdefault(kat, {})[tid] = int(round(float(b.get("wert", 0))))
        except (TypeError, ValueError):
            raise Fehler("Ungültige Zahl.")
    elif name == "antwort":
        qid, tid = b.get("qid"), b.get("team")
        if qid not in FRAGEN_BY_ID or not any(t["id"] == tid for t in S["teams"]):
            raise Fehler("Ungültig.")
        if b.get("wert") in (None, ""):
            S["antworten"].get(qid, {}).pop(tid, None)
        else:
            try:
                w = parse_zahl(b["wert"])
            except (ValueError, TypeError):
                raise Fehler("Ungültige Zahl.")
            jet = bool(b.get("jeton"))
            if jet and jetons_benutzt(tid, ausser=qid) >= int(S["regeln"]["jetons"]):
                raise Fehler("Dieses Team hat keine Jetons mehr.")
            S["antworten"].setdefault(qid, {})[tid] = {"wert": w, "jeton": jet, "t": time.time(), "regie": True}
    elif name == "reset":
        S.update(phase="lobby", idx=0, frage_ende=None, antworten={}, aufgeloest=[], leinwand_rangliste=False)
        if b.get("alles"):
            S["manuell"] = {k: {} for k in KATEGORIEN}
    elif name == "wiederherstellen":
        st = b.get("state")
        if not isinstance(st, dict) or "teams" not in st or "auswahl" not in st:
            raise Fehler("Ungültige Sicherung.")
        neu = neuer_zustand()
        for k in neu:
            if k in st and k not in ("boot_id", "version", "pristine"):
                neu[k] = st[k]
        neu["regeln"] = dict(STANDARD_REGELN, **{k: v for k, v in neu["regeln"].items() if k in STANDARD_REGELN})
        for k in KATEGORIEN:
            neu["manuell"].setdefault(k, {})
        neu["version"] = S["version"]
        if neu["phase"] == "frage":
            neu["phase"] = "geschlossen"
        S = neu
    elif name == "import_auswahl":
        if "auswahl" in b:
            if S["phase"] != "lobby":
                raise Fehler("Fragenauswahl nur in der Lobby importierbar.")
            regie_aktion("auswahl", b["auswahl"])
        if "regeln" in b:
            regie_aktion("regeln", b["regeln"])
    else:
        raise Fehler("Unbekannte Aktion.")


def timer_thread():
    while True:
        time.sleep(0.5)
        with lock:
            if S["phase"] == "frage" and S["frage_ende"] and time.time() > S["frage_ende"] + 1:
                S["phase"] = "geschlossen"
                bump()


TEAM_HTML = r'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Team</title><style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:#1b1f24;background:#f4f6fa}
button{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:9px 14px;background:#1a5fb4;color:#fff}
button.sek{background:#e4e8ef;color:#1b1f24} button.rot{background:#c01c28} button.gruen{background:#1a7f37}
button:disabled{opacity:.45;cursor:not-allowed}
input,select{font:inherit;padding:8px;border:1px solid #c3c9d3;border-radius:6px;background:#fff}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #e1e5eb;vertical-align:top}
th{font-size:.85em;color:#555;background:#eef1f6;position:sticky;top:0}
.karte{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:14px}
.ok{color:#1a7f37;font-weight:600} .warn{color:#b35900;font-weight:600} .bad{color:#c01c28;font-weight:600} .muted{color:#6b7280}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#bbb;margin-right:6px} .dot.on{background:#2ec27e}
.live{position:fixed;right:10px;bottom:8px;font-size:12px;color:#888}

body{background:#0f2147;color:#fff;font-size:22px}
.wrap{max-width:1100px;margin:0 auto;padding:28px}
.kopf{display:flex;justify-content:space-between;align-items:center;font-size:1.1em;opacity:.9}
.frage{font-size:2.3em;font-weight:700;line-height:1.2;margin:30px 0 18px}
.einheit{font-size:1.2em;opacity:.8}
.count{font-size:3.2em;font-weight:800;text-align:right}
.eing{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin-top:22px}
.eing input{font-size:2em;padding:14px 18px;width:360px;border-radius:12px;border:0}
.eing button{font-size:1.5em;padding:16px 26px;border-radius:12px;background:#2ec27e;color:#04210f;font-weight:700}
.jeton{font-size:1.3em;display:flex;gap:12px;align-items:center;margin-top:18px;cursor:pointer}
.jeton input{width:34px;height:34px}
.vorschau{font-size:1.2em;opacity:.85;margin-top:8px;min-height:1.4em}
.status{font-size:1.6em;margin-top:24px;padding:18px 22px;border-radius:14px;background:rgba(255,255,255,.1)}
.gross{font-size:3em;font-weight:800}
.login{max-width:520px;margin:12vh auto;text-align:center}
.login input{font-size:2em;text-align:center;letter-spacing:.2em;text-transform:uppercase;width:100%;padding:14px;border-radius:12px;border:0}
.login button{font-size:1.4em;width:100%;margin-top:14px;padding:16px;border-radius:12px}
.err{color:#ff8a8a;margin-top:12px;min-height:1.3em}
.jetons{font-size:1.1em}
</style></head><body><div class="wrap" id="app"></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let OFFSET=0;
function fmt(n,typ){ if(n==null||n==='') return '–'; if(typ==='Jahr') return String(Math.round(n)); return Number(n).toLocaleString('de-CH',{maximumFractionDigits:2}); }
function rest(ende){ if(!ende) return 0; return Math.max(0,Math.ceil((ende*1000-(Date.now()+OFFSET))/1000)); }
function setOffset(st){ if(st&&st.server_now) OFFSET=st.server_now*1000-Date.now(); }
function parseZahl(t){ t=String(t).trim().replace(/[\u2019'\s\u00a0\u202f]/g,'').replace(/,/g,'.'); if((t.match(/\./g)||[]).length>1) t=t.replace(/\./g,''); if(t===''||!/^-?\d*\.?\d+$/.test(t)) return null; return parseFloat(t); }
function live(url,cb){
  let ok=false; const el=document.createElement('div'); el.className='live'; document.body.appendChild(el);
  const show=()=>{el.textContent=ok?'● live':'○ polling';};
  try{ const es=new EventSource(url); es.onopen=()=>{ok=true;show()}; es.onmessage=()=>cb(); es.onerror=()=>{ok=false;show()}; }catch(e){}
  show(); cb(); setInterval(()=>{ if(!ok) cb(); },2000); setInterval(cb,10000);
}

let CODE=localStorage.getItem('teamCode')||''; let T=null; let renderKey=''; let busy=false;
async function login(){ const c=$('#code').value.trim().toUpperCase(); $('#err').textContent='';
  try{ const r=await fetch('/api/team/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:c})}); const j=await r.json();
    if(!r.ok){ $('#err').textContent=j.fehler||'Fehler'; return; } CODE=c; localStorage.setItem('teamCode',c); start(); }catch(e){ $('#err').textContent='Keine Verbindung zum Server.'; } }
function loginView(){ $('#app').innerHTML=`<div class="login"><h1>Willkommen!</h1><p>Gebt euren Team-Code ein:</p>
  <input id="code" maxlength="4" autocomplete="off" autofocus><button onclick="login()">Los geht's</button><div class="err" id="err"></div></div>`;
  $('#code').addEventListener('keydown',e=>{if(e.key==='Enter')login();}); }
async function laden(){ if(busy) return; busy=true;
  try{ const r=await fetch('/api/state?rolle=team&code='+encodeURIComponent(CODE)); if(r.status===404){ localStorage.removeItem('teamCode'); CODE=''; loginView(); return; }
    T=await r.json(); setOffset(T); render(); }catch(e){} finally{busy=false;} }
function jetonText(n){ return '🪙'.repeat(Math.max(0,n))+'<span style="opacity:.3">'+'🪙'.repeat(Math.max(0,T.jetons-n))+'</span>'; }
function render(){
  const f=T.frage, a=T.antwort;
  const key=[T.phase,T.idx,f&&f.id,a?a.wert+'|'+a.jeton:'-',T.punkte,T.jetons_rest,T.team].join('/');
  if(key===renderKey) return; 
  if(document.activeElement && document.activeElement.id==='wert' && T.phase==='frage' && renderKey.startsWith('frage/'+T.idx+'/')) { renderKey=key; updStatus(); return; }
  renderKey=key;
  let h=`<div class="kopf"><div><b>${esc(T.team)}</b></div><div class="jetons">Jetons: ${jetonText(T.jetons_rest)}</div></div>`;
  if(T.phase==='lobby'){ h+=`<div class="frage">Schätz-Börse</div><div class="status">Gleich geht es los. Lasst diese Seite offen.</div>`; }
  else if(T.phase==='ende'){ h+=`<div class="frage">Die Schätz-Börse ist fertig.</div><div class="status">Danke! Den Laptop könnt ihr jetzt zur Seite legen.</div>`; }
  else if(T.phase==='bereit'){ h+=`<div class="frage">Frage ${T.idx+1} von ${T.n}</div><div class="status">Gleich kommt die nächste Frage …</div>`; }
  else if(f){
    h+=`<div class="kopf" style="margin-top:14px"><div>Frage ${T.idx+1} von ${T.n}</div><div class="count" id="count"></div></div>
        <div class="frage">${esc(f.frage)}</div>${f.einheit?`<div class="einheit">Antwort in: <b>${esc(f.einheit)}</b></div>`:(f.typ==='Jahr'?'<div class="einheit">Antwort: <b>Jahreszahl</b></div>':'')}`;
    if(T.phase==='frage'){
      const kannJeton=T.jetons_rest>0;
      h+=`<div class="eing"><input id="wert" inputmode="decimal" autocomplete="off" placeholder="Eure Zahl" value="${a?esc(a.wert):''}"><button onclick="senden()">${a?'Ändern':'Senden'}</button></div>
          <div class="vorschau" id="vorschau"></div>
          <label class="jeton" style="${kannJeton?'':'opacity:.4'}"><input type="checkbox" id="jeton" ${a&&a.jeton?'checked':''} ${kannJeton?'':'disabled'}> Jeton setzen (×${T.jeton_faktor} Punkte)</label>
          <div class="err" id="err"></div>
          <div class="status" id="gesendet">${a?`✓ Gesendet: <b>${fmt(a.wert,f.typ)}</b>${a.jeton?' 🪙':''} – ihr könnt bis zum Ende der Zeit noch ändern.`:'Noch keine Antwort gesendet.'}</div>`;
    } else if(T.phase==='geschlossen'){
      h+=`<div class="status">Antworten geschlossen. Eure Antwort: <b>${a?fmt(a.wert,f.typ)+(a.jeton?' 🪙':''):'keine'}</b></div>`;
    } else if(T.phase==='aufloesung'){
      h+=`<div class="status">Lösung: <span class="gross">${esc(f.anzeige||fmt(f.loesung,f.typ))}</span><br>Eure Antwort: <b>${a?fmt(a.wert,f.typ)+(a.jeton?' 🪙':''):'keine'}</b><br>Punkte: <span class="gross">${T.punkte||0}</span></div>`;
    }
  }
  $('#app').innerHTML=h;
  const w=$('#wert'); if(w){ w.addEventListener('input',vorschau); w.addEventListener('keydown',e=>{if(e.key==='Enter')senden();}); vorschau(); }
  updStatus();
}
function vorschau(){ const v=parseZahl($('#wert').value); $('#vorschau').textContent=$('#wert').value.trim()===''?'':(v==null?'⚠ Keine gültige Zahl':'Wird gesendet als: '+fmt(v,T.frage&&T.frage.typ)); }
function updStatus(){ const c=$('#count'); if(c) c.textContent=T.phase==='frage'?rest(T.frage_ende)+' s':''; }
async function senden(){ const v=parseZahl($('#wert').value); if(v==null){ $('#err').textContent='Bitte eine gültige Zahl eingeben.'; return; }
  const jet=$('#jeton')&&$('#jeton').checked;
  try{ const r=await fetch('/api/team/antwort',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:CODE,wert:v,jeton:jet})}); const j=await r.json();
    if(!r.ok){ $('#err').textContent=j.fehler||'Fehler'; return; } document.activeElement.blur(); renderKey=''; laden(); }catch(e){ $('#err').textContent='Keine Verbindung – bitte nochmals senden.'; } }
function start(){ live('/events?code='+encodeURIComponent(CODE),laden); }
setInterval(()=>{ if(T) updStatus(); },250);
if(CODE) start(); else loginView();
</script></body></html>'''

LEINWAND_HTML = r'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Leinwand</title><style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:#1b1f24;background:#f4f6fa}
button{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:9px 14px;background:#1a5fb4;color:#fff}
button.sek{background:#e4e8ef;color:#1b1f24} button.rot{background:#c01c28} button.gruen{background:#1a7f37}
button:disabled{opacity:.45;cursor:not-allowed}
input,select{font:inherit;padding:8px;border:1px solid #c3c9d3;border-radius:6px;background:#fff}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #e1e5eb;vertical-align:top}
th{font-size:.85em;color:#555;background:#eef1f6;position:sticky;top:0}
.karte{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:14px}
.ok{color:#1a7f37;font-weight:600} .warn{color:#b35900;font-weight:600} .bad{color:#c01c28;font-weight:600} .muted{color:#6b7280}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#bbb;margin-right:6px} .dot.on{background:#2ec27e}
.live{position:fixed;right:10px;bottom:8px;font-size:12px;color:#888}

body{background:#0b1a3a;color:#fff;font-size:2.2vw;overflow:hidden}
.wrap{height:100vh;padding:4vh 5vw;display:flex;flex-direction:column}
.kopf{display:flex;justify-content:space-between;font-size:1.1em;opacity:.85}
h1{font-size:4.2em;margin:.2em 0} .frage{font-size:2.4em;font-weight:700;line-height:1.2;margin:1.2em 0 .4em}
.einheit{font-size:1.2em;opacity:.8} .count{font-size:3.5em;font-weight:800}
.stand{font-size:1.4em;margin-top:auto;opacity:.9}
.loesung{font-size:3.6em;font-weight:800;color:#ffd166;margin:.2em 0}
.info{font-size:1.05em;opacity:.85}
.liste{display:grid;grid-template-columns:repeat(3,1fr);gap:.4em 1.2em;font-size:1em;margin-top:.6em}
.liste div{background:rgba(255,255,255,.08);padding:.3em .6em;border-radius:.4em;display:flex;justify-content:space-between}
.rang{font-size:1.4em;max-width:70vw;margin:0 auto;width:100%} .rang td{border-color:rgba(255,255,255,.15);padding:.3em .5em;color:#fff}
.teams{display:flex;flex-wrap:wrap;gap:.5em;margin-top:1em;font-size:1em}
.teams span{background:rgba(255,255,255,.1);padding:.3em .7em;border-radius:2em}
svg text{fill:#fff}
</style></head><body><div class="wrap" id="app"></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let OFFSET=0;
function fmt(n,typ){ if(n==null||n==='') return '–'; if(typ==='Jahr') return String(Math.round(n)); return Number(n).toLocaleString('de-CH',{maximumFractionDigits:2}); }
function rest(ende){ if(!ende) return 0; return Math.max(0,Math.ceil((ende*1000-(Date.now()+OFFSET))/1000)); }
function setOffset(st){ if(st&&st.server_now) OFFSET=st.server_now*1000-Date.now(); }
function parseZahl(t){ t=String(t).trim().replace(/[\u2019'\s\u00a0\u202f]/g,'').replace(/,/g,'.'); if((t.match(/\./g)||[]).length>1) t=t.replace(/\./g,''); if(t===''||!/^-?\d*\.?\d+$/.test(t)) return null; return parseFloat(t); }
function live(url,cb){
  let ok=false; const el=document.createElement('div'); el.className='live'; document.body.appendChild(el);
  const show=()=>{el.textContent=ok?'● live':'○ polling';};
  try{ const es=new EventSource(url); es.onopen=()=>{ok=true;show()}; es.onmessage=()=>cb(); es.onerror=()=>{ok=false;show()}; }catch(e){}
  show(); cb(); setInterval(()=>{ if(!ok) cb(); },2000); setInterval(cb,10000);
}

let L=null, busy=false;
async function laden(){ if(busy) return; busy=true; try{ const r=await fetch('/api/state?rolle=leinwand'); L=await r.json(); setOffset(L); render(); }catch(e){} finally{busy=false;} }
function zahlenstrahl(f,tipps,R){
  const l=Number(f.loesung); const W=1600,H=260,P=60;
  let span = f.typ==='Jahr' ? Math.max(5,R.toleranz_jahr*1.3) : Math.max(Math.abs(l)*R.toleranz_zahl/100*1.3, 1e-9);
  let vals=tipps.map(t=>t.wert).concat([l]);
  let lo=Math.max(Math.min(...vals), l-span), hi=Math.min(Math.max(...vals), l+span);
  if(hi-lo<1e-9){ lo=l-span/4; hi=l+span/4; } const pad=(hi-lo)*0.06; lo-=pad; hi+=pad;
  const x=v=>P+(Math.max(lo,Math.min(hi,v))-lo)/(hi-lo)*(W-2*P);
  let s=`<svg viewBox="0 0 ${W} ${H}" width="100%"><line x1="${P}" y1="${H/2}" x2="${W-P}" y2="${H/2}" stroke="#8aa0c8" stroke-width="4"/>`;
  const sorted=[...tipps].sort((a,b)=>a.wert-b.wert);
  sorted.forEach((t,i)=>{ const xv=x(t.wert); const oben=i%2===0; const y=oben?H/2-30-(i%4>1?40:0):H/2+48+(i%4>1?40:0);
    const aus=t.wert<lo||t.wert>hi;
    s+=`<circle cx="${xv}" cy="${H/2}" r="12" fill="${t.punkte>0?'#2ec27e':'#e66'}"/><text x="${xv}" y="${y}" text-anchor="middle" font-size="26">${aus?(t.wert<lo?'« ':'')+'':''}${esc(t.team)}${aus&&t.wert>hi?' »':''}</text>`; });
  s+=`<polygon points="${x(l)},${H/2-26} ${x(l)-16},${H/2-56} ${x(l)+16},${H/2-56}" fill="#ffd166"/><line x1="${x(l)}" y1="${H/2-26}" x2="${x(l)}" y2="${H/2+26}" stroke="#ffd166" stroke-width="5"/>`;
  return s+'</svg>';
}
function render(){
  const f=L.frage; let h='';
  if(L.rangliste_an){
    h=`<h1>${L.phase==='ende'?'Rangliste':'Zwischenstand'}</h1><table class="rang">${L.rangliste.map(r=>`<tr><td style="width:3em">${r.rang}.</td><td>${esc(r.name)}</td><td style="text-align:right"><b>${r.total}</b></td></tr>`).join('')}</table>`;
  } else if(L.phase==='lobby'){
    h=`<h1>Schätz-Börse</h1><div class="frage" style="font-size:1.6em;font-weight:400">Gebt eine Zahl ein – je näher an der Lösung, desto mehr Punkte.<br>Jedes Team hat <b>${L.regeln.jetons} Jetons</b>: Ein Jeton bringt ×${L.regeln.jeton_faktor} Punkte.</div>
       <div class="teams">${L.teams.map(t=>`<span><span class="dot ${t.online?'on':''}"></span>${esc(t.name)}</span>`).join('')}</div>`;
  } else if(L.phase==='bereit'){
    h=`<div class="kopf"><div>Schätz-Börse</div></div><h1 style="margin-top:25vh">Frage ${L.idx+1} von ${L.n}</h1>`;
  } else if(L.phase==='ende'){
    h=`<h1>Schätz-Börse beendet</h1>`;
  } else if(f){
    h=`<div class="kopf"><div>Schätz-Börse · Frage ${L.idx+1} von ${L.n}</div><div class="count" id="count"></div></div>
       <div class="frage">${esc(f.frage)}</div>${f.einheit?`<div class="einheit">in ${esc(f.einheit)}</div>`:''}`;
    if(L.phase==='aufloesung'){
      const t=(L.tipps||[]).slice().sort((a,b)=>b.punkte-a.punkte||Math.abs(a.wert-f.loesung)-Math.abs(b.wert-f.loesung));
      h+=`<div class="loesung">${esc(f.anzeige||fmt(f.loesung,f.typ))}</div>${f.info?`<div class="info">${esc(f.info)}</div>`:''}
          ${zahlenstrahl(f,L.tipps||[],L.regeln)}
          <div class="liste">${t.map(x=>`<div><span>${esc(x.team)}: ${fmt(x.wert,f.typ)}${x.jeton?' 🪙':''}</span><b>+${x.punkte}</b></div>`).join('')}</div>`;
    } else if(L.phase==='geschlossen'){
      h+=`<div class="stand">Antworten geschlossen.</div>`;
    } else if(L.regeln.zeige_antwortstand){
      h+=`<div class="stand">${L.anz_antworten} von ${L.anz_teams} Teams haben geantwortet</div>`;
    }
  }
  $('#app').innerHTML=h; upd();
}
function upd(){ const c=$('#count'); if(c) c.textContent=L.phase==='frage'?rest(L.frage_ende):''; }
setInterval(()=>{ if(L) upd(); },250);
live('/events',laden);
</script></body></html>'''

REGIE_HTML = r'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Regie</title><style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:#1b1f24;background:#f4f6fa}
button{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:9px 14px;background:#1a5fb4;color:#fff}
button.sek{background:#e4e8ef;color:#1b1f24} button.rot{background:#c01c28} button.gruen{background:#1a7f37}
button:disabled{opacity:.45;cursor:not-allowed}
input,select{font:inherit;padding:8px;border:1px solid #c3c9d3;border-radius:6px;background:#fff}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #e1e5eb;vertical-align:top}
th{font-size:.85em;color:#555;background:#eef1f6;position:sticky;top:0}
.karte{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:14px}
.ok{color:#1a7f37;font-weight:600} .warn{color:#b35900;font-weight:600} .bad{color:#c01c28;font-weight:600} .muted{color:#6b7280}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#bbb;margin-right:6px} .dot.on{background:#2ec27e}
.live{position:fixed;right:10px;bottom:8px;font-size:12px;color:#888}

.top{background:#0f2147;color:#fff;padding:10px 18px;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.top b{margin-right:14px} .top button{background:transparent;color:#cfd8ea;padding:8px 12px} .top button.akt{background:#fff;color:#0f2147}
main{padding:16px 18px;max-width:1400px;margin:0 auto}
.banner{background:#fff3cd;border:1px solid #e0b84a;padding:12px 16px;border-radius:10px;margin-bottom:14px}
.grid2{display:grid;grid-template-columns:2fr 1fr;gap:14px} @media(max-width:900px){.grid2{grid-template-columns:1fr}}
.knopf{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}
.fragegross{font-size:1.35em;font-weight:600;margin:6px 0}
.lsg{font-size:1.6em;font-weight:800;color:#1a5fb4}
.plan{display:flex;gap:18px;flex-wrap:wrap;font-size:1.05em}
.plan div{background:#eef1f6;padding:8px 12px;border-radius:8px}
.liste li{margin:4px 0;display:flex;gap:6px;align-items:center} .liste li span{flex:1}
.liste button{padding:2px 8px} .scroll{max-height:62vh;overflow:auto}
.formgrid{display:grid;grid-template-columns:260px 140px 1fr;gap:8px 12px;align-items:center}
.code{font-family:ui-monospace,Consolas,monospace;font-size:1.15em;font-weight:700;letter-spacing:.1em}
tr.spielen{background:#e8f5ec} tr.reserve{background:#fff6e0}
</style></head><body>
<div class="top"><b>Regie</b><span id="tabs"></span></div>
<main><div id="banner"></div><div id="inhalt"></div></main>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let OFFSET=0;
function fmt(n,typ){ if(n==null||n==='') return '–'; if(typ==='Jahr') return String(Math.round(n)); return Number(n).toLocaleString('de-CH',{maximumFractionDigits:2}); }
function rest(ende){ if(!ende) return 0; return Math.max(0,Math.ceil((ende*1000-(Date.now()+OFFSET))/1000)); }
function setOffset(st){ if(st&&st.server_now) OFFSET=st.server_now*1000-Date.now(); }
function parseZahl(t){ t=String(t).trim().replace(/[\u2019'\s\u00a0\u202f]/g,'').replace(/,/g,'.'); if((t.match(/\./g)||[]).length>1) t=t.replace(/\./g,''); if(t===''||!/^-?\d*\.?\d+$/.test(t)) return null; return parseFloat(t); }
function live(url,cb){
  let ok=false; const el=document.createElement('div'); el.className='live'; document.body.appendChild(el);
  const show=()=>{el.textContent=ok?'● live':'○ polling';};
  try{ const es=new EventSource(url); es.onopen=()=>{ok=true;show()}; es.onmessage=()=>cb(); es.onerror=()=>{ok=false;show()}; }catch(e){}
  show(); cb(); setInterval(()=>{ if(!ok) cb(); },2000); setInterval(cb,10000);
}

const KEY=new URLSearchParams(location.search).get('key')||'';
const TABS=[['spiel','Spiel'],['vorb','Vorbereitung'],['teams','Teams'],['regeln','Regeln'],['punkte','Punkte'],['sich','Sicherung']];
let tab=localStorage.getItem('regieTab')||'vorb'; let S=null, F=[], FB={}, busy=false;
let filt={thema:'',schw:'',typ:'',q:'',nur:''}; let letzteSicherung=null;
async function api(p,b){ const opt={method:b===undefined?'GET':'POST',headers:{'X-Key':KEY,'Content-Type':'application/json'}}; if(b!==undefined) opt.body=JSON.stringify(b);
  const r=await fetch(p,opt); let j={}; try{ j=await r.json(); }catch(e){}
  if(r.status===403){ $('#inhalt').innerHTML='<div class="karte bad">Passwort fehlt oder ist falsch. Öffne die Regie mit /regie?key=DEINPASSWORT</div>'; throw new Error('403'); }
  if(!r.ok){ alert(j.fehler||'Fehler'); throw new Error(j.fehler); } return j; }
const akt=(a,b)=>api('/api/regie/'+a,b||{}).then(laden);
function tabs(){ $('#tabs').innerHTML=TABS.map(([k,n])=>`<button class="${k===tab?'akt':''}" onclick="setTab('${k}')">${n}</button>`).join(''); }
function setTab(k){ tab=k; localStorage.setItem('regieTab',k); tabs(); render(true); }
async function laden(){ if(busy) return; busy=true; try{ S=await api('/api/state?rolle=regie'); setOffset(S); sichern(); render(false); }catch(e){} finally{busy=false;} }
function sichern(){ if(!S) return; const alt=JSON.parse(localStorage.getItem('spielBackup')||'null');
  if(!S.pristine){ const st={}; ['boot_id','regeln','teams','auswahl','phase','idx','antworten','aufgeloest','manuell','leinwand_rangliste','pristine'].forEach(k=>st[k]=S[k]);
    localStorage.setItem('spielBackup',JSON.stringify({zeit:Date.now(),state:st})); letzteSicherung=Date.now(); $('#banner').innerHTML=''; }
  else if(alt && alt.state && alt.state.boot_id!==S.boot_id && !alt.state.pristine){
    $('#banner').innerHTML=`<div class="banner"><b>Der Server wurde neu gestartet.</b> Im Browser gibt es eine Sicherung vom ${new Date(alt.zeit).toLocaleString('de-CH')}. <button onclick="ausBrowser()">Spielstand wiederherstellen</button> <button class="sek" onclick="this.parentNode.remove()">Ignorieren</button></div>`; } }
async function ausBrowser(){ const alt=JSON.parse(localStorage.getItem('spielBackup')||'null'); if(!alt){alert('Keine Sicherung im Browser.');return;}
  if(!confirm('Spielstand vom '+new Date(alt.zeit).toLocaleString('de-CH')+' wiederherstellen?')) return; await akt('wiederherstellen',{state:alt.state}); $('#banner').innerHTML=''; }
function fokusIn(){ const a=document.activeElement; return a && $('#inhalt').contains(a) && (a.tagName==='INPUT'||a.tagName==='SELECT'||a.tagName==='TEXTAREA'); }
function render(force){ if(!S) return; if(!force && fokusIn()) return; ({spiel:rSpiel,vorb:rVorb,teams:rTeams,regeln:rRegeln,punkte:rPunkte,sich:rSich})[tab](); }
const PH={lobby:'Lobby (noch nicht gestartet)',bereit:'Bereit – Frage noch nicht gezeigt',frage:'Frage läuft',geschlossen:'Antworten geschlossen',aufloesung:'Aufgelöst',ende:'Spiel beendet'};
function teamName(id){ const t=S.teams.find(t=>t.id===id); return t?t.name:id; }
function plan(sp){ const R=S.regeln; const n=sp.length; const nz=sp.filter(i=>FB[i]&&FB[i].typ==='Zahl').length; const dauer=R.intro_min+n*R.min_pro_frage;
  const maxp=n*R.punkte_max+Math.min(R.jetons,n)*R.punkte_max*(R.jeton_faktor-1);
  return {n,nz,nj:n-nz,dauer,maxp,zuLang:dauer>R.max_minuten}; }
function planBox(){ const p=plan(S.auswahl.spielen); return `<div class="plan"><div><b>${p.n}</b> Fragen (${p.nz} Zahl · ${p.nj} Jahr)</div><div>Reserve: <b>${S.auswahl.reserve.length}</b></div>
  <div>Dauer ca. <b>${p.dauer.toLocaleString('de-CH')}</b> Min.</div><div>Max. Punkte: <b>${p.maxp}</b></div>
  <div class="${p.zuLang?'bad':'ok'}">${p.zuLang?'⚠ Länger als '+S.regeln.max_minuten+' Min.':'✓ Passt in '+S.regeln.max_minuten+' Min.'}</div></div>`; }

/* ---------- Spiel ---------- */
function rSpiel(){
  const sp=S.auswahl.spielen, f=S.frage, R=S.regeln; let h='';
  if(S.ohne_passwort) h+=`<div class="banner">⚠ Kein REGIE_KEY gesetzt – die Regie ist ohne Passwort erreichbar.</div>`;
  h+=`<div class="karte"><div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:10px"><div><b>Status:</b> ${PH[S.phase]} ${S.phase!=='lobby'&&S.phase!=='ende'?`· Frage ${S.idx+1} von ${sp.length}`:''}</div>
      <div>Teams online: <b>${S.teams.filter(t=>S.online[t.id]).length}</b> / ${S.teams.length}</div></div><div class="knopf">`;
  if(S.phase==='lobby') h+=`<button class="gruen" onclick="akt('start')" ${sp.length?'':'disabled'}>▶ Spiel starten</button>`;
  if(S.phase==='bereit') h+=`<button class="gruen" onclick="akt('zeigen')">▶ Frage zeigen (Timer ${R.antwortzeit} s)</button>`;
  if(S.phase==='frage') h+=`<button class="sek" onclick="akt('zeit',{sek:15})">+15 s</button><button class="rot" onclick="akt('schliessen')">■ Jetzt schliessen</button>`;
  if(S.phase==='geschlossen') h+=`<button class="gruen" onclick="akt('aufloesen')">★ Auflösen</button><button class="sek" onclick="akt('oeffnen',{sek:20})">Nochmals 20 s öffnen</button>`;
  if(S.phase==='aufloesung') h+= S.idx+1<sp.length?`<button class="gruen" onclick="akt('weiter')">→ Nächste Frage</button>`:`<button class="gruen" onclick="akt('weiter')">■ Spiel beenden</button>`;
  if(S.phase==='ende') h+=`<button class="sek" onclick="akt('lobby')">Zurück zur Lobby</button>`;
  h+=`<button class="sek" onclick="akt('rangliste',{an:${!S.leinwand_rangliste}})">${S.leinwand_rangliste?'Rangliste auf Leinwand ausblenden':'Rangliste auf Leinwand zeigen'}</button></div></div>`;
  if(f){
    h+=`<div class="grid2"><div class="karte"><div class="muted">${esc(f.thema)} · ${esc(f.typ)} · ${esc(f.schwierigkeit)}</div><div class="fragegross">${esc(f.frage)}</div>
        <div>Lösung: <span class="lsg">${esc(f.anzeige||fmt(f.loesung,f.typ))}</span> ${S.phase==='frage'?`<span style="font-size:1.6em;font-weight:800;float:right" id="count"></span>`:''}</div>
        ${f.info?`<p><b>Info für die Moderation:</b> ${esc(f.info)}</p>`:''}${f.pruefen?`<p class="warn">⚠ ${esc(f.pruefen)}</p>`:''}`;
    if(['bereit','frage','geschlossen'].includes(S.phase) && S.auswahl.reserve.length) h+=`<div class="knopf"><select id="ers">${S.auswahl.reserve.map(r=>`<option value="${r}">${esc(FB[r]?FB[r].frage:r)}</option>`).join('')}</select><button class="sek" onclick="ersetzen(${S.idx})">Frage durch Reserve ersetzen</button></div>`;
    h+=`</div><div class="karte"><b>Nächste Fragen</b><ol start="${S.idx+2}" class="muted">${sp.slice(S.idx+1).map(i=>`<li>${esc(FB[i]?FB[i].frage:i)}</li>`).join('')||'<span>– keine –</span>'}</ol></div></div>`;
    const ant=S.antworten[f.id]||{};
    h+=`<div class="karte"><b>Antworten (${Object.keys(ant).length} / ${S.teams.length})</b><table><tr><th>Team</th><th>Online</th><th>Antwort</th><th>Jeton</th><th>Jetons übrig</th><th>Punkte</th><th></th></tr>
      ${S.teams.map(t=>{ const a=ant[t.id]; return `<tr><td>${esc(t.name)}</td><td><span class="dot ${S.online[t.id]?'on':''}"></span></td><td>${a?'<b>'+fmt(a.wert,f.typ)+'</b>'+(a.regie?' <span class="muted">(Regie)</span>':''):'<span class="muted">–</span>'}</td>
        <td>${a&&a.jeton?'🪙':''}</td><td>${S.jetons_rest[t.id]}</td><td>${S.phase==='aufloesung'&&a?S.antwort_punkte[t.id]:''}</td>
        <td><button class="sek" onclick="korr('${t.id}')">Antwort eintragen</button></td></tr>`; }).join('')}</table></div>`;
  }
  h+=`<div class="karte"><b>Gesamtpunkte</b><table><tr><th>Rang</th><th>Team</th><th>Schätz-Börse</th>${S.kategorien.map(k=>`<th>${esc(k)}</th>`).join('')}<th>Total</th></tr>
     ${S.rangliste.map(r=>`<tr><td>${r.rang}.</td><td>${esc(r.name)}</td><td>${r['Schätz-Börse']}</td>${S.kategorien.map(k=>`<td>${r.manuell[k]}</td>`).join('')}<td><b>${r.total}</b></td></tr>`).join('')}</table></div>`;
  $('#inhalt').innerHTML=h; upd();
}
function ersetzen(pos){ const rid=$('#ers').value; if(confirm('Aktuelle Frage durch die Reservefrage ersetzen? Bereits gesendete Antworten zu dieser Frage werden gelöscht.')) akt('ersetzen',{pos,rid}); }
function korr(tid){ const f=S.frage; const a=(S.antworten[f.id]||{})[tid]; const v=prompt('Antwort für '+teamName(tid)+' (leer lassen = löschen):',a?a.wert:''); if(v===null) return;
  if(v.trim()===''){ akt('antwort',{qid:f.id,team:tid,wert:''}); return; } const z=parseZahl(v); if(z==null){alert('Keine gültige Zahl');return;}
  const jet=confirm('Jeton für diese Antwort setzen? (OK = ja, Abbrechen = nein)'); akt('antwort',{qid:f.id,team:tid,wert:z,jeton:jet}); }
function upd(){ const c=$('#count'); if(c&&S) c.textContent=rest(S.frage_ende)+' s'; }
setInterval(upd,250);

/* ---------- Vorbereitung ---------- */
function status(id){ return S.auswahl.spielen.includes(id)?'spielen':S.auswahl.reserve.includes(id)?'reserve':''; }
function setStatus(id,st){ let sp=S.auswahl.spielen.filter(x=>x!==id), rs=S.auswahl.reserve.filter(x=>x!==id);
  if(st==='spielen') sp.push(id); if(st==='reserve') rs.push(id); speichereAuswahl(sp,rs); }
function verschieben(liste,i,d){ const sp=[...S.auswahl.spielen], rs=[...S.auswahl.reserve]; const L=liste==='sp'?sp:rs; const j=i+d; if(j<0||j>=L.length) return; [L[i],L[j]]=[L[j],L[i]]; speichereAuswahl(sp,rs); }
function speichereAuswahl(sp,rs){ akt('auswahl',{spielen:sp,reserve:rs}).then(()=>render(true)); }
function rVorb(){
  const themen=[...new Set(F.map(f=>f.thema))];
  const sel=(id,opts,val)=>`<select onchange="filt.${id}=this.value;render(true)"><option value="">${{thema:'Alle Themen',schw:'Alle Schwierigkeiten',typ:'Zahl & Jahr',nur:'Alle Fragen'}[id]}</option>${opts.map(o=>`<option ${o[0]===val?'selected':''} value="${esc(o[0])}">${esc(o[1])}</option>`).join('')}</select>`;
  const liste=F.filter(f=>(!filt.thema||f.thema===filt.thema)&&(!filt.schw||f.schwierigkeit===filt.schw)&&(!filt.typ||f.typ===filt.typ)&&(!filt.nur||status(f.id)===(filt.nur==='keine'?'':filt.nur))&&(!filt.q||(f.frage+' '+f.anzeige).toLowerCase().includes(filt.q.toLowerCase())));
  const gesperrt=S.phase!=='lobby';
  let h=`<div class="karte">${planBox()}${gesperrt?'<p class="warn">Das Spiel läuft: Bereits gespielte Fragen und die aktuelle Frage bleiben fix.</p>':''}</div><div class="grid2"><div class="karte">
    <div class="knopf">${sel('thema',themen.map(t=>[t,t]),filt.thema)}${sel('schw',[['mittel','mittel'],['schwer','schwer']],filt.schw)}${sel('typ',[['Zahl','Zahl'],['Jahr','Jahr']],filt.typ)}${sel('nur',[['spielen','Nur «spielen»'],['reserve','Nur Reserve'],['keine','Nicht ausgewählt']],filt.nur)}
    <input placeholder="Suchen …" value="${esc(filt.q)}" oninput="filt.q=this.value;clearTimeout(window._st);window._st=setTimeout(()=>{render(true);const i=document.querySelector('#suche');if(i){i.focus();i.setSelectionRange(i.value.length,i.value.length)}},250)" id="suche"></div>
    <div class="scroll"><table><tr><th>Status</th><th>Typ</th><th>Thema</th><th>Schw.</th><th>Frage</th><th>Lösung</th></tr>
    ${liste.map(f=>{ const st=status(f.id); return `<tr class="${st}"><td><select onchange="setStatus('${f.id}',this.value)"><option value="" ${st===''?'selected':''}>–</option><option value="spielen" ${st==='spielen'?'selected':''}>Spielen</option><option value="reserve" ${st==='reserve'?'selected':''}>Reserve</option></select></td>
      <td>${esc(f.typ)}</td><td>${esc(f.thema)}</td><td>${esc(f.schwierigkeit)}</td><td>${esc(f.frage)}${f.info?`<div class="muted" style="font-size:.85em">${esc(f.info)}</div>`:''}${f.pruefen?`<div class="warn" style="font-size:.85em">⚠ ${esc(f.pruefen)}</div>`:''}</td><td><b>${esc(f.anzeige)}</b></td></tr>`; }).join('')}</table></div></div>
    <div><div class="karte"><b>Spielreihenfolge</b><ol class="liste">${S.auswahl.spielen.map((id,i)=>`<li><span>${esc(FB[id]?FB[id].frage:id)}</span><button class="sek" onclick="verschieben('sp',${i},-1)">↑</button><button class="sek" onclick="verschieben('sp',${i},1)">↓</button><button class="sek" onclick="setStatus('${id}','reserve')" title="In Reserve">R</button><button class="sek" onclick="setStatus('${id}','')">✕</button></li>`).join('')||'<p class="muted">Noch keine Fragen ausgewählt.</p>'}</ol></div>
    <div class="karte"><b>Reserve</b><ol class="liste">${S.auswahl.reserve.map((id,i)=>`<li><span>${esc(FB[id]?FB[id].frage:id)}</span><button class="sek" onclick="verschieben('rs',${i},-1)">↑</button><button class="sek" onclick="verschieben('rs',${i},1)">↓</button><button class="sek" onclick="setStatus('${id}','spielen')" title="Spielen">▶</button><button class="sek" onclick="setStatus('${id}','')">✕</button></li>`).join('')||'<p class="muted">Keine Reservefragen.</p>'}</ol></div></div></div>`;
  $('#inhalt').innerHTML=h;
}

/* ---------- Teams ---------- */
function rTeams(){
  const base=location.origin;
  let h=`<div class="karte"><b>Adressen</b><p>Captain-Laptops: <code>${base}/</code><br>Leinwand: <code>${base}/leinwand</code><br>Punkte-Eingabe (Handy Moderation): <code>${base}/punkte${KEY?'?key='+esc(KEY):''}</code></p></div>
    <div class="karte"><table><tr><th>Name</th><th>Team-Code</th><th>Online</th><th>Jetons übrig</th><th></th></tr>
    ${S.teams.map((t,i)=>`<tr><td><input class="tname" data-id="${t.id}" value="${esc(t.name)}" maxlength="40" style="width:100%"></td><td class="code">${S.codes[t.id]}</td><td><span class="dot ${S.online[t.id]?'on':''}"></span>${S.online[t.id]?'online':'offline'}</td><td>${S.jetons_rest[t.id]}</td><td><button class="sek" onclick="teamWeg('${t.id}')">Entfernen</button></td></tr>`).join('')}</table>
    <div class="knopf"><button onclick="teamsSpeichern()">Namen speichern</button><button class="sek" onclick="teamNeu()">+ Team hinzufügen</button><button class="sek" onclick="window.print()">Drucken</button></div>
    <p class="muted">Die Codes bleiben auch nach einem Server-Neustart gleich (sie hängen vom REGIE_KEY ab).</p></div>`;
  $('#inhalt').innerHTML=h;
}
function teamListe(){ return [...document.querySelectorAll('.tname')].map(i=>({id:i.dataset.id,name:i.value})); }
function teamsSpeichern(){ akt('teams',{teams:teamListe()}).then(()=>render(true)); }
function teamNeu(){ const l=teamListe(); l.push({id:'',name:'Team '+(l.length+1)}); akt('teams',{teams:l}).then(()=>render(true)); }
function teamWeg(id){ if(!confirm('Team «'+teamName(id)+'» entfernen? Seine Punkte werden nicht mehr gezählt.')) return; akt('teams',{teams:teamListe().filter(t=>t.id!==id)}).then(()=>render(true)); }

/* ---------- Regeln ---------- */
const RFELDER=[['punkte_max','Punkte pro Frage (Volltreffer)',''],['toleranz_zahl','Zahlen: 0 Punkte ab Abweichung von','%'],['toleranz_jahr','Jahre: 0 Punkte ab Abweichung von','Jahren'],
  ['jetons','Jetons pro Team',''],['jeton_faktor','Jeton-Faktor','×'],['antwortzeit','Antwortzeit pro Frage','Sekunden'],['min_pro_frage','Planung: Minuten pro Frage','Min.'],['intro_min','Planung: Einführung','Min.'],['max_minuten','Planung: Maximale Spieldauer','Min.']];
function stufen(R){ const pm=R.punkte_max; let z=[],j=[]; for(let p=pm;p>=1;p--){ const a=(p-0.5)/pm; z.push(`${p} P.: bis ${Math.round(R.toleranz_zahl*(1-a))} % daneben`); j.push(`${p} P.: bis ${Math.floor(R.toleranz_jahr*(1-a)+1e-9)} J. daneben`); } return {z,j}; }
function rRegeln(){ const R=S.regeln; const st=stufen(R);
  let h=`<div class="karte"><div class="formgrid">${RFELDER.map(([k,n,e])=>`<label for="r_${k}">${n}</label><input id="r_${k}" type="number" step="any" min="0" value="${R[k]}"><span class="muted">${e}</span>`).join('')}
    <label for="r_zeige">Leinwand: «x von y Teams haben geantwortet»</label><input id="r_zeige" type="checkbox" ${R.zeige_antwortstand?'checked':''} style="width:24px;height:24px"><span></span></div>
    <div class="knopf"><button onclick="regelnSpeichern()">Regeln speichern</button><button class="sek" onclick="regelnStandard()">Standardwerte</button></div>
    ${S.aufgeloest.length?'<p class="warn">Hinweis: Punkte bereits aufgelöster Fragen werden mit den neuen Regeln neu berechnet.</p>':''}</div>
    <div class="karte"><b>So werden Punkte vergeben</b> <span class="muted">(gerundet auf ganze Punkte, Jeton multipliziert)</span><div class="grid2" style="margin-top:8px"><div><b>Zahlen</b> (Abweichung in %)<ul>${st.z.map(x=>`<li>${x}</li>`).join('')}</ul></div><div><b>Jahre</b> (Abweichung in Jahren)<ul>${st.j.map(x=>`<li>${x}</li>`).join('')}</ul></div></div></div>`;
  $('#inhalt').innerHTML=h; }
function regelnSpeichern(){ const b={}; RFELDER.forEach(([k])=>b[k]=$('#r_'+k).value); b.zeige_antwortstand=$('#r_zeige').checked; akt('regeln',b).then(()=>render(true)); }
function regelnStandard(){ if(!confirm('Alle Regeln auf Standard zurücksetzen?')) return; akt('regeln',{punkte_max:3,toleranz_zahl:50,toleranz_jahr:30,jetons:3,jeton_faktor:2,antwortzeit:45,min_pro_frage:1.5,intro_min:1.5,max_minuten:15,zeige_antwortstand:true}).then(()=>render(true)); }

/* ---------- Punkte ---------- */
function rPunkte(){
  let h=`<div class="karte"><p class="muted">Schätz-Börse wird automatisch berechnet. Die anderen Spalten trägt die Moderation ein (auch auf dem Handy unter /punkte).</p><table><tr><th>Team</th><th>Schätz-Börse</th>${S.kategorien.map(k=>`<th>${esc(k)}</th>`).join('')}<th>Total</th></tr>
    ${S.punkte.map(r=>`<tr><td>${esc(r.name)}</td><td>${r['Schätz-Börse']}</td>${S.kategorien.map(k=>`<td><input type="number" step="1" style="width:80px" value="${r.manuell[k]}" onchange="akt('punkte',{kat:'${k}',team:'${r.id}',wert:this.value})"></td>`).join('')}<td><b>${r.total}</b></td></tr>`).join('')}</table></div>`;
  $('#inhalt').innerHTML=h; }

/* ---------- Sicherung ---------- */
function download(name,obj){ const a=document.createElement('a'); a.href=URL.createObjectURL(new Blob([JSON.stringify(obj,null,1)],{type:'application/json'})); a.download=name; a.click(); }
function stamp(){ return new Date().toISOString().slice(0,16).replace(/[:T]/g,'-'); }
function rSich(){
  const alt=JSON.parse(localStorage.getItem('spielBackup')||'null');
  let h=`<div class="karte"><b>Automatische Sicherung im Browser</b><p>${alt?'Letzte Sicherung: '+new Date(alt.zeit).toLocaleString('de-CH'):'Noch keine Sicherung.'} <span class="muted">Wird bei jeder Änderung aktualisiert, solange diese Regie-Seite offen ist.</span></p>
    <div class="knopf"><button class="sek" onclick="ausBrowser()">Aus Browser-Sicherung wiederherstellen</button></div></div>
    <div class="karte"><b>Dateien</b><div class="knopf"><button onclick="download('spielstand-'+stamp()+'.json',{typ:'spielstand',state:JSON.parse(localStorage.getItem('spielBackup')||'{}').state||S})">Spielstand exportieren</button>
    <button class="sek" onclick="download('auswahl-regeln-'+stamp()+'.json',{typ:'auswahl',auswahl:S.auswahl,regeln:S.regeln})">Fragenauswahl + Regeln exportieren</button>
    <label class="sek" style="background:#e4e8ef;padding:9px 14px;border-radius:8px;cursor:pointer">Datei importieren <input type="file" accept=".json" style="display:none" onchange="importieren(this.files[0])"></label></div></div>
    <div class="karte"><b>Zurücksetzen</b><div class="knopf"><button class="rot" onclick="if(confirm('Schätz-Börse zurücksetzen? Alle Antworten werden gelöscht, manuelle Punkte bleiben.'))akt('reset',{})">Schätz-Börse zurücksetzen</button>
    <button class="rot" onclick="if(confirm('Wirklich ALLES zurücksetzen, inkl. manueller Punkte?'))akt('reset',{alles:true})">Alles zurücksetzen</button></div><p class="muted">Tipp: Vor dem Abend nach dem Probelauf «Alles zurücksetzen» klicken.</p></div>`;
  $('#inhalt').innerHTML=h; }
function importieren(file){ if(!file) return; const r=new FileReader(); r.onload=()=>{ let j; try{ j=JSON.parse(r.result); }catch(e){ alert('Datei ist kein gültiges JSON.'); return; }
  if(j.typ==='spielstand'&&j.state){ if(confirm('Kompletten Spielstand aus der Datei wiederherstellen?')) akt('wiederherstellen',{state:j.state}); }
  else if(j.typ==='auswahl'){ if(confirm('Fragenauswahl und Regeln aus der Datei übernehmen?')) akt('import_auswahl',{auswahl:j.auswahl,regeln:j.regeln}); }
  else alert('Unbekanntes Dateiformat.'); }; r.readAsText(file); }

(async()=>{ tabs(); try{ F=await api('/api/fragen'); FB=Object.fromEntries(F.map(f=>[f.id,f])); live('/events',laden); }catch(e){} })();
</script></body></html>'''

PUNKTE_HTML = r'''<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Punkte</title><style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:#1b1f24;background:#f4f6fa}
button{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:9px 14px;background:#1a5fb4;color:#fff}
button.sek{background:#e4e8ef;color:#1b1f24} button.rot{background:#c01c28} button.gruen{background:#1a7f37}
button:disabled{opacity:.45;cursor:not-allowed}
input,select{font:inherit;padding:8px;border:1px solid #c3c9d3;border-radius:6px;background:#fff}
table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #e1e5eb;vertical-align:top}
th{font-size:.85em;color:#555;background:#eef1f6;position:sticky;top:0}
.karte{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 3px rgba(0,0,0,.08);margin-bottom:14px}
.ok{color:#1a7f37;font-weight:600} .warn{color:#b35900;font-weight:600} .bad{color:#c01c28;font-weight:600} .muted{color:#6b7280}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#bbb;margin-right:6px} .dot.on{background:#2ec27e}
.live{position:fixed;right:10px;bottom:8px;font-size:12px;color:#888}

body{font-size:18px} .wrap{padding:14px;max-width:560px;margin:0 auto}
.row{display:flex;align-items:center;gap:8px;background:#fff;border-radius:10px;padding:10px;margin-bottom:8px;box-shadow:0 1px 2px rgba(0,0,0,.06)}
.row span{flex:1;font-weight:600} .row input{width:70px;text-align:center;font-size:1.2em} .row button{padding:10px 14px;font-size:1.1em}
select{width:100%;font-size:1.1em;padding:10px;margin-bottom:12px}
</style></head><body><div class="wrap"><h2 style="margin:6px 0 12px">Punkte eintragen</h2><select id="kat" onchange="localStorage.setItem('pkat',this.value);render(true)"></select><div id="liste"></div><h3>Total</h3><div id="total"></div></div>
<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let OFFSET=0;
function fmt(n,typ){ if(n==null||n==='') return '–'; if(typ==='Jahr') return String(Math.round(n)); return Number(n).toLocaleString('de-CH',{maximumFractionDigits:2}); }
function rest(ende){ if(!ende) return 0; return Math.max(0,Math.ceil((ende*1000-(Date.now()+OFFSET))/1000)); }
function setOffset(st){ if(st&&st.server_now) OFFSET=st.server_now*1000-Date.now(); }
function parseZahl(t){ t=String(t).trim().replace(/[\u2019'\s\u00a0\u202f]/g,'').replace(/,/g,'.'); if((t.match(/\./g)||[]).length>1) t=t.replace(/\./g,''); if(t===''||!/^-?\d*\.?\d+$/.test(t)) return null; return parseFloat(t); }
function live(url,cb){
  let ok=false; const el=document.createElement('div'); el.className='live'; document.body.appendChild(el);
  const show=()=>{el.textContent=ok?'● live':'○ polling';};
  try{ const es=new EventSource(url); es.onopen=()=>{ok=true;show()}; es.onmessage=()=>cb(); es.onerror=()=>{ok=false;show()}; }catch(e){}
  show(); cb(); setInterval(()=>{ if(!ok) cb(); },2000); setInterval(cb,10000);
}

const KEY=new URLSearchParams(location.search).get('key')||''; let S=null, busy=false;
async function api(p,b){ const opt={method:b===undefined?'GET':'POST',headers:{'X-Key':KEY,'Content-Type':'application/json'}}; if(b!==undefined) opt.body=JSON.stringify(b);
  const r=await fetch(p,opt); const j=await r.json(); if(r.status===403){ document.body.innerHTML='<p class="bad" style="padding:20px">Passwort fehlt oder falsch. Adresse mit ?key=… öffnen.</p>'; throw 0; } if(!r.ok){ alert(j.fehler||'Fehler'); throw 0; } return j; }
async function laden(){ if(busy) return; busy=true; try{ S=await api('/api/state?rolle=regie'); render(false); }catch(e){} finally{busy=false;} }
function render(force){ if(!S) return; const ks=$('#kat'); if(!ks.options.length){ ks.innerHTML=S.kategorien.map(k=>`<option>${esc(k)}</option>`).join(''); ks.value=localStorage.getItem('pkat')||S.kategorien[1]; }
  const k=ks.value; const a=document.activeElement;
  if(force || !(a && a.tagName==='INPUT')) $('#liste').innerHTML=S.punkte.map(r=>`<div class="row"><span>${esc(r.name)}</span><button class="sek" onclick="plus('${r.id}',-1)">−</button><input type="number" value="${r.manuell[k]}" onchange="setze('${r.id}',this.value)"><button onclick="plus('${r.id}',1)">+</button></div>`).join('');
  $('#total').innerHTML=S.rangliste.map(r=>`<div>${r.rang}. ${esc(r.name)}: <b>${r.total}</b></div>`).join(''); }
function setze(id,v){ api('/api/regie/punkte',{kat:$('#kat').value,team:id,wert:v}).then(()=>{document.activeElement.blur();laden();}); }
function plus(id,d){ const r=S.punkte.find(r=>r.id===id); setze(id,(r.manuell[$('#kat').value]||0)+d); }
live('/events',laden);
</script></body></html>'''


class Handler(BaseHTTPRequestHandler):
    server_version = "Spiel/1.0"

    def log_message(self, fmt, *args):
        pass

    def send_body(self, code, body, ctype):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def json(self, obj, code=200):
        self.send_body(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def key_ok(self, q):
        if not REGIE_KEY:
            return True
        k = self.headers.get("X-Key") or q.get("key", [""])[0]
        return hmac.compare_digest(k.encode(), REGIE_KEY.encode())

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 3_000_000:
            raise Fehler("Zu gross.")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise Fehler("Ungültige Daten.")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path.rstrip("/") or "/"
        if p == "/":
            return self.send_body(200, TEAM_HTML, "text/html; charset=utf-8")
        if p == "/leinwand":
            return self.send_body(200, LEINWAND_HTML, "text/html; charset=utf-8")
        if p == "/regie":
            return self.send_body(200, REGIE_HTML, "text/html; charset=utf-8")
        if p == "/punkte":
            return self.send_body(200, PUNKTE_HTML, "text/html; charset=utf-8")
        if p == "/healthz":
            return self.send_body(200, "ok", "text/plain")
        if p == "/events":
            return self.sse(q)
        if p == "/api/fragen":
            if not self.key_ok(q):
                return self.json({"fehler": "Passwort fehlt oder falsch."}, 403)
            return self.json(FRAGEN)
        if p == "/api/state":
            rolle = q.get("rolle", [""])[0]
            with lock:
                if rolle == "regie":
                    if not self.key_ok(q):
                        return self.json({"fehler": "Passwort fehlt oder falsch."}, 403)
                    return self.json(sicht_regie())
                if rolle == "leinwand":
                    return self.json(sicht_leinwand())
                if rolle == "team":
                    t = team_by_code(q.get("code", [""])[0])
                    if not t:
                        return self.json({"fehler": "Unbekannter Team-Code."}, 404)
                    last_seen[t["id"]] = time.time()
                    return self.json(sicht_team(t))
            return self.json({"fehler": "Unbekannte Rolle."}, 400)
        self.send_body(404, "Nicht gefunden", "text/plain; charset=utf-8")

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path.rstrip("/")
        try:
            b = self.body()
            if p == "/api/team/login":
                with lock:
                    t = team_by_code(b.get("code"))
                    if not t:
                        return self.json({"fehler": "Unbekannter Team-Code."}, 404)
                    last_seen[t["id"]] = time.time()
                    return self.json({"ok": True, "team": t["name"]})
            if p == "/api/team/antwort":
                with lock:
                    t = team_by_code(b.get("code"))
                    if not t:
                        return self.json({"fehler": "Unbekannter Team-Code."}, 404)
                    last_seen[t["id"]] = time.time()
                    f = aktuelle_frage()
                    if not f or S["phase"] != "frage" or time.time() > (S["frage_ende"] or 0) + 1.5:
                        return self.json({"fehler": "Die Antwortzeit ist vorbei."}, 409)
                    try:
                        w = parse_zahl(b.get("wert"))
                    except (ValueError, TypeError):
                        return self.json({"fehler": "Bitte eine gültige Zahl eingeben."}, 400)
                    jet = bool(b.get("jeton"))
                    if jet and jetons_benutzt(t["id"], ausser=f["id"]) >= int(S["regeln"]["jetons"]):
                        return self.json({"fehler": "Ihr habt keine Jetons mehr."}, 409)
                    S["antworten"].setdefault(f["id"], {})[t["id"]] = {"wert": w, "jeton": jet, "t": time.time()}
                    bump()
                    return self.json({"ok": True})
            if p.startswith("/api/regie/"):
                if not self.key_ok(q):
                    return self.json({"fehler": "Passwort fehlt oder falsch."}, 403)
                with lock:
                    regie_aktion(p[len("/api/regie/"):], b)
                    bump()
                    return self.json({"ok": True})
            self.json({"fehler": "Nicht gefunden."}, 404)
        except Fehler as e:
            self.json({"fehler": str(e)}, 400)

    def sse(self, q):
        code = q.get("code", [""])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        last = -1
        try:
            while True:
                if code:
                    with lock:
                        t = team_by_code(code)
                        if t:
                            last_seen[t["id"]] = time.time()
                v = S["version"]
                if v != last:
                    self.wfile.write(("data: %d\n\n" % v).encode())
                    last = v
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                with cond:
                    if S["version"] == last:
                        cond.wait(timeout=12)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def main():
    threading.Thread(target=timer_thread, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print("Spiel laeuft auf Port %d" % PORT, flush=True)
    print("  Team:     http://localhost:%d/" % PORT)
    print("  Leinwand: http://localhost:%d/leinwand" % PORT)
    print("  Regie:    http://localhost:%d/regie%s" % (PORT, "?key=..." if REGIE_KEY else ""))
    if not REGIE_KEY:
        print("  WARNUNG: Kein REGIE_KEY gesetzt - Regie ist ohne Passwort erreichbar.")
    for t in S["teams"]:
        print("  %-12s Code %s" % (t["name"], team_code(t["id"])))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Beendet.")


if __name__ == "__main__":
    main()
