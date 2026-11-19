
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
