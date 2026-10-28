/* ---- Ask ---- */
const log=$('log'),q=$('q'),b=$('b');
function add(text,cls){const d=document.createElement('div');d.className='msg '+(cls||'');d.textContent=text;log.append(d);log.scrollTop=log.scrollHeight;return d}
$('askform').onsubmit=async e=>{e.preventDefault();const text=q.value.trim();if(!text)return;
  add(text,'user');q.value='';b.disabled=true;const pending=add('Thinking…');
  try{
    const r=await fetch('/api/chat',{method:'POST',headers:hdr(),body:JSON.stringify({question:text})});
    const j=await r.json();
    if(!r.ok){pending.textContent=errText(j);pending.classList.add('err');return}
    pending.textContent=j.answer;
    const m=document.createElement('div');m.className='meta';m.textContent=`${j.steps} steps · ${j.tokens} tokens · ref ${j.request_id}`;pending.append(m);
    if(j.patients&&j.patients.length){const w=document.createElement('div');w.className='opts';w.style.marginTop='8px';
      const t=document.createElement('div');t.className='meta';t.textContent='Patient profiles';w.append(t);
      j.patients.forEach(p=>{const x=document.createElement('button');x.type='button';x.textContent=pickLabel(p)+'  →';x.onclick=()=>openProfile(p.patient_id);w.append(x)});pending.append(w)}
    if(j.queries.length){const d=document.createElement('details');d.innerHTML='<summary>How I got this</summary>';
      j.queries.forEach(x=>{const p=document.createElement('pre');p.textContent=`${x.sql}\n-- ${x.ok?x.rows+' rows':'refused: '+x.refusal}`;d.append(p)});pending.append(d)}
  }catch{pending.textContent='Network error.';pending.classList.add('err')}
  finally{b.disabled=false;q.focus()}};
