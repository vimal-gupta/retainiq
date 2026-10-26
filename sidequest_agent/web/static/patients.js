/* ---- Patients: search + profile ---- */
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e};
const rupees=p=>p==null?'—':'₹'+(p/100).toLocaleString('en-IN');
const badge=(text,cls)=>el('span','badge b-'+cls,text);
let ft;$('pfind').oninput=()=>{clearTimeout(ft);ft=setTimeout(async()=>{
  const v=$('pfind').value.trim();if(v.length<2){$('pfres').replaceChildren();return}
  try{const r=await fetch('/api/patients?q='+encodeURIComponent(v),{headers:hdr()});
    if(!r.ok){$('pfres').replaceChildren(el('div','err',errText(await r.json())));return}
    const rows=await r.json();
    $('pfres').replaceChildren(...(rows.length?rows.map(p=>{const x=el('button',null,pickLabel(p));x.type='button';x.onclick=()=>openProfile(p.patient_id);return x}):[el('div','empty','No patients found.')]))
  }catch{$('pfres').replaceChildren(el('div','err','Network error.'))}},250)};
$('pprof').onclick=()=>patient&&openProfile(patient.patient_id);

function section(title){const c=el('div','card');c.append(el('h2',null,title));return c}
function listOrEmpty(card,items,render,empty){if(!items.length){card.append(el('div','empty',empty));return}const l=el('div','list');items.forEach(i=>l.append(render(i)));card.append(l)}
function item(left,right){const d=el('div','item');d.append(left,right);return d}

async function openProfile(id,fromHash){
  showTab('patients');const box=$('profile');box.classList.remove('hidden');box.replaceChildren(el('div','msg','Loading…'));
  if(!fromHash)history.replaceState(null,'','#patient/'+id);
  let j;try{const r=await fetch('/api/patients/'+encodeURIComponent(id),{headers:hdr()});j=await r.json();
    if(!r.ok){box.replaceChildren(el('div','msg err',errText(j)));return}}catch{box.replaceChildren(el('div','msg err','Network error.'));return}
  renderProfile(j)}


/* ---- Consent update (staff record the patient's consent / opt-out) ---- */
const cdlg=$('cdlg');let cstate=null;
const closeDlg=d=>d.close?d.close():d.removeAttribute('open');
function cSync(){const g=$('cstatus').value==='granted';$('cattestlabel').classList.toggle('hidden',!g);
  $('cnote').placeholder=g&&cstate.current==='revoked'?'Required: why contact is being re-enabled':'Optional'}
function openConsent(P,current){
  cstate={P,current,key:uuid()};$('ctitle').textContent='Consent for '+P.name;$('ccur').textContent='Currently: '+current;
  $('cstatus').value=current==='granted'?'revoked':'granted';$('csource').selectedIndex=0;$('cnote').value='';$('cattest').checked=false;$('cerr').textContent='';
  cSync();cdlg.showModal?cdlg.showModal():cdlg.setAttribute('open','')}
$('cstatus').onchange=()=>cstate&&cSync();
$('ccancel').onclick=()=>{cstate=null;closeDlg(cdlg)};
$('csave').onclick=async()=>{if(!cstate)return;$('csave').disabled=true;$('cerr').textContent='';
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:cstate.key,kind:'consent',fields:{
      patient_id:cstate.P.patient_id,status:$('cstatus').value,source:$('csource').value,attested:$('cattest').checked,note:$('cnote').value.trim()||null}})});
    const j=await r.json();
    if(!r.ok){const d=j.detail,e=d&&d.errors?Object.values(d.errors).join('; '):'';$('cerr').textContent=errText(j)+(e?' '+e:'');return}
    const id=cstate.P.patient_id;cstate=null;closeDlg(cdlg);dash=null;openProfile(id,true)   // dashboard refetches: sendable rows change
  }catch{$('cerr').textContent='Network error. Saving again is safe.'}finally{$('csave').disabled=false}};

function renderProfile(j){const P=j.patient,box=$('profile'),parts=[];CLINIC_TODAY=j.today;
  const head=el('div','card');head.append(el('p','big',P.name||'(no name)'));
  head.append(el('div','sub2',[P.age!=null?P.age+' yrs':null,P.date_of_birth?'DOB '+P.date_of_birth:null,'registered '+P.registered].filter(Boolean).join(' · ')));
  const contact=el('div');
  if(P.phone){const a=el('a',null,P.phone);a.href='tel:'+P.phone.replace(/[^+\d]/g,'');contact.append(a)}
  if(P.email){contact.append(' · ');const a=el('a',null,P.email);a.href='mailto:'+P.email;contact.append(a)}
  contact.append(' · prefers '+P.preferred_channel);head.append(contact);
  const cs=el('div');cs.append('Consent: ',badge(j.consent.status,j.consent.status),j.consent.date?` since ${j.consent.date}`:'',j.consent.source?` (${j.consent.source})`:'');head.append(cs);
  const cbtn=el('button','ghost','Update consent');cbtn.type='button';cbtn.style.cssText='min-height:36px;padding:2px 10px;font-size:13px;margin-left:8px';
  cbtn.onclick=()=>openConsent(P,j.consent.status);if(can('consent.update'))cs.append(cbtn);
  if(j.consent.status!=='granted')head.append(el('div','warn','Do not send reminders or offers without consent.'));
  const act=el('div','actions');
  const book=el('button',null,'Book appointment'),fu=el('button','ghost','Add follow-up'),rec=el('button','ghost','Record visit'),st=el('button','ghost','Start treatment');
  book.onclick=()=>startEntry('appointment',P);fu.onclick=()=>startEntry('followup',P);rec.onclick=()=>startEntry('visit',P);st.onclick=()=>startEntry('episode',P);if(can('treatment.manage'))act.append(st);if(can('entry.create'))act.append(rec,fu,book);if(act.children.length)head.append(act);parts.push(head);

  if(j.health){const h=j.health,c=section('Retention health'),g=el('div','stats');
    const stat=(label,node)=>{const d=el('div','stat');d.append(el('small',null,label));if(typeof node==='string'){d.append(el('b',null,node))}else d.append(node);g.append(d)};
    stat('Lapse risk',badge(h.lapse_risk_v1,h.lapse_risk_v1));stat('Value tier',el('b',null,h.value_tier_v1));
    stat('Last visit',h.last_visit_date||'none');stat('Days since visit',h.days_since_last_visit==null?'—':String(h.days_since_last_visit));
    stat('Lifetime revenue',rupees(h.lifetime_revenue_paise));stat('In treatment',h.has_open_episode?'Yes':'No');
    c.append(g,el('div','meta','Measured as of '+h.as_of+'.'));parts.push(c)}

  const up=section('Upcoming');
  listOrEmpty(up,j.upcoming_visits,v=>{const r=el('span');r.append(badge('scheduled','unknown'),' ',outcomeBtn({...v,patient_id:P.patient_id},P.name,'profile','Cancel…'));return item(el('span',null,`${v.date}${v.time?' '+v.time:''} · ${v.treatment||v.title}`),r)},'No upcoming appointments.');
  const pend=j.reminders.filter(r=>r.status==='pending');
  if(pend.length){up.append(el('h2',null,'Reminders'));listOrEmpty(up,pend,r=>{const right=el('span');right.append(r.overdue?badge('overdue','overdue'):el('span','sub2','due '+r.due_date));if(r.type==='follow_up')right.append(' ',doneBtn(r,P.name,'profile',P.patient_id));return item(el('span',null,r.title),right)},'')}
  parts.push(up);

  const hist=section('Visit history');
  listOrEmpty(hist,j.past_visits,v=>{const right=el('span');right.append(badge(v.stale?'not updated':v.status,v.stale?'cancelled':v.status));if(v.revenue_paise)right.append(' '+rupees(v.revenue_paise));
    if(v.stale)right.append(' ',outcomeBtn({...v,patient_id:P.patient_id},P.name,'profile'));
    return item(el('span',null,`${v.date} · ${v.treatment||v.title}`),right)},'No past visits.');parts.push(hist);

  const ep=section('Treatment episodes');
  listOrEmpty(ep,j.episodes,e=>{const l=el('span',null,e.title+(e.next_follow_up?` · follow-up ${e.next_follow_up}`:''));
    const r=el('span');r.append(el('span','sub2',e.closed?`${e.status} · ${e.started} → ${e.closed}`:`${e.status} · since ${e.started}`));
    if(can('treatment.manage')&&['enquiry','contacted','booked'].includes(e.status)){const sb=el('button','ghost','Stage…');sb.type='button';sb.style.cssText='min-height:36px;padding:2px 10px;font-size:13px;margin-left:8px';sb.onclick=()=>openStage(e,P);r.append(sb)}
    if(can('treatment.manage')&&OPEN_EP.includes(e.status)){const b=el('button','ghost','Complete…');b.type='button';b.style.cssText='min-height:36px;padding:2px 10px;font-size:13px;margin-left:8px';b.onclick=()=>openEpisodeClose(e,P);r.append(b)}
    return item(l,r)},'No episodes.');parts.push(ep);

  if(j.consent.history.length){const ch=section('Consent history');
    listOrEmpty(ch,j.consent.history,c=>item(el('span',null,`${c.date} · ${c.channel}`),el('span','sub2',`${c.status} via ${c.source}`)),'');parts.push(ch)}
  if(P.notes){const n=section('Notes');n.append(el('div',null,P.notes));parts.push(n)}  // textContent only: notes are untrusted text
  box.replaceChildren(...parts);box.scrollIntoView({behavior:'smooth',block:'start'})}

function startEntry(k,P){showTab('entry');resetForm();$('kind').value=k;showKind();setPatient({patient_id:P.patient_id,name:P.name})}
function fromHash(){const m=location.hash.match(/^#patient\/([0-9a-f-]{36})$/);if(m&&ROLE)openProfile(m[1],true)}
addEventListener('hashchange',()=>{if(ROLE==='clinic')fromHash()});
