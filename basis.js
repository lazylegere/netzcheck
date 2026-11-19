
const $=s=>document.querySelector(s);
const $$=s=>Array.from(document.querySelectorAll(s));
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function fmt(n){ if(n==null||n===''||isNaN(n)) return '–'; return Number(n).toLocaleString('de-CH',{maximumFractionDigits:3}); }
function fmtWert(n,typ){ if(n==null) return '–'; return typ==='jahr'?String(Math.round(n)):fmt(n); }
function fmtAbw(abw,typ){ if(abw==null) return '–'; if(abw===0) return 'genau'; return typ==='jahr'?(fmt(Math.round(abw*10)/10)+' J.'):(fmt(Math.round(abw*10)/10)+' %'); }
function parseZahl(s){ s=String(s==null?'':s).trim().replace(/[\s'’`]/g,''); if(!s) return null; s=s.replace(',','.'); if(!/^-?(\d+\.?\d*|\.\d+)$/.test(s)) return null; const v=parseFloat(s); return isFinite(v)?v:null; }
const BST='ABCD';
function live(laden){
  let sseZeit=0, letzteV=-1, letzterLoad=0;
  const los=async()=>{ letzterLoad=Date.now(); try{ await laden(); }catch(e){} };
  try{ const es=new EventSource('/api/events'); es.onmessage=e=>{ sseZeit=Date.now(); const v=+e.data; if(v!==letzteV){ letzteV=v; los(); } }; }catch(e){}
  setInterval(()=>{ const ok=Date.now()-sseZeit<6000; if(Date.now()-letzterLoad>(ok?3000:1500)) los(); },500);
  los();
}
/* Neu zeichnen ohne Flackern: Ändert sich nur Inhalt mit data-live, wird nur dieser ersetzt. */
function zeichne(ziel,html,key){
  if(ziel._key!==key){ ziel._key=key; ziel.innerHTML=html; return true; }
  const tmp=document.createElement('div'); tmp.innerHTML=html;
  tmp.querySelectorAll('[data-live]').forEach(n=>{ const o=n.id&&document.getElementById(n.id); if(o){ if(o.innerHTML!==n.innerHTML) o.innerHTML=n.innerHTML; if(o.className!==n.className) o.className=n.className; } });
  return false;
}
/* Countdown-Ring */
function ringHTML(id,klasse){ const r=44, u=2*Math.PI*r; return `<div class="ring ${klasse||''}" id="${id}"><svg viewBox="0 0 100 100"><circle class="spur" cx="50" cy="50" r="${r}"/><circle class="lauf" cx="50" cy="50" r="${r}" stroke-dasharray="${u}" stroke-dashoffset="0"/></svg><div class="wert"></div></div>`; }
function ringSetzen(el,rest,total){ if(!el) return; const r=44,u=2*Math.PI*r; const s=Math.max(0,Math.ceil(rest)); const anteil=total>0?Math.max(0,Math.min(1,rest/total)):0;
  const c=el.querySelector('.lauf'); if(c) c.style.strokeDashoffset=String(u*(1-anteil)); const w=el.querySelector('.wert'); if(w) w.textContent=s; el.classList.toggle('knapp',s<=10); }
