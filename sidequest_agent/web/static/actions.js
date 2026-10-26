/* ---- Follow-up reminders: prepare -> staff send from their own app -> record ---- */
const CH_LABEL={whatsapp:'Open WhatsApp',sms:'Open SMS',email:'Open email',phone:'Call'};
const rdlg=$('rdlg');let rstate=null;
async function prepareReminder(item,btn){
  btn.disabled=true;const old=btn.textContent;btn.textContent='Preparing…';
  try{const r=await fetch(`/api/reminders/${encodeURIComponent(item.reminder_id)}/prepare`,{method:'POST',headers:hdr()});const j=await r.json();
    if(!r.ok){alert(errText(j));return}
    rstate={item,prep:j,key:uuid(),opened:false};
    $('rtitle').textContent=`Remind ${j.patient_name}`;
    $('rsub').textContent=j.channel==='phone'?'Preferred channel: phone call':`Preferred channel: ${j.channel}. You can edit the message before sending.`;
    $('rmsglabel').classList.toggle('hidden',j.channel==='phone');$('rmsg').value=j.message||'';
    $('ropen').textContent=CH_LABEL[j.channel];$('rerr').textContent='';$('rsent').textContent=j.channel==='phone'?'I called':'I sent it';$('rsent').disabled=true;
    syncLink();rdlg.showModal?rdlg.showModal():rdlg.setAttribute('open','')
  }catch{alert('Network error.')}finally{btn.disabled=false;btn.textContent=old}}
function syncLink(){const p=rstate.prep;$('ropen').href=p.channel==='phone'?p.url:p.url_prefix+encodeURIComponent($('rmsg').value)}
$('rmsg').oninput=()=>{if(rstate){syncLink()}};
$('ropen').onclick=()=>{$('rsent').disabled=false};   // only offer "I sent it" after the link was opened
$('rcancel').onclick=()=>{rstate=null;rdlg.close?rdlg.close():rdlg.removeAttribute('open')};
$('rsent').onclick=async()=>{if(!rstate)return;$('rsent').disabled=true;
  try{const r=await fetch(`/api/reminders/${encodeURIComponent(rstate.item.reminder_id)}/sent`,{method:'POST',headers:hdr(),
        body:JSON.stringify({key:rstate.key,channel:rstate.prep.channel,message:rstate.prep.channel==='phone'?null:$('rmsg').value})});
    const j=await r.json();if(!r.ok){$('rerr').textContent=errText(j);$('rsent').disabled=false;return}
    rstate=null;rdlg.close?rdlg.close():rdlg.removeAttribute('open');loadDash()
  }catch{$('rerr').textContent='Network error. Saving again is safe.';$('rsent').disabled=false}};

let toastT;function toast(msg){const t=$('toast');t.textContent=msg;t.classList.remove('hidden');clearTimeout(toastT);toastT=setTimeout(()=>t.classList.add('hidden'),5000)}

/* ---- Visit outcome: close out a scheduled appointment ---- */
const vdlg=$('vdlg');let vstate=null;
const OUTCOMES=[['completed','Completed'],['no_show','Did not show up (no-show)'],['cancelled','Cancelled']];
function vSync(){const done=$('voutcome').value==='completed';$('vrevlabel').classList.toggle('hidden',!done);$('vlastlabel').classList.toggle('hidden',!done||!can('treatment.manage'))}
function openOutcome(v,name,from){
  const future=CLINIC_TODAY&&v.date>CLINIC_TODAY;  // a visit that has not happened yet can only be cancelled
  vstate={v,from,key:uuid()};$('vtitle').textContent='Record outcome — '+name;
  $('vsub').textContent=dowDate(v.date,v.time)+(v.treatment?' · '+v.treatment:'')+(future?' · upcoming: it can only be cancelled':'');
  $('voutcome').replaceChildren(...OUTCOMES.filter(([k])=>!future||k==='cancelled').map(([k,l])=>{const o=el('option',null,l);o.value=k;return o}));
  $('vrev').value='';$('vnotes').value='';$('vlast').checked=false;$('verr').textContent='';vSync();vdlg.showModal?vdlg.showModal():vdlg.setAttribute('open','')}
$('voutcome').onchange=vSync;
$('vcancel').onclick=()=>{vstate=null;closeDlg(vdlg)};
$('vsave').onclick=async()=>{if(!vstate)return;$('vsave').disabled=true;$('verr').textContent='';
  const oc=$('voutcome').value,rev=$('vrev').value.trim();
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:vstate.key,kind:'visit_outcome',fields:{
      visit_id:vstate.v.visit_id,outcome:oc,revenue:oc==='completed'&&rev?rev:null,notes:$('vnotes').value.trim()||null,complete_treatment:oc==='completed'&&$('vlast').checked}})});
    const j=await r.json();
    if(!r.ok){const d=j.detail,e=d&&d.errors?Object.entries(d.errors).map(([k,m])=>`${k}: ${m}`).join('; '):'';$('verr').textContent=errText(j)+(e?' '+e:'');return}
    const st=vstate;vstate=null;closeDlg(vdlg);dash=null;toast(j.summary);
    if(st.from==='profile')openProfile(st.v.patient_id,true);else loadDash()
  }catch{$('verr').textContent='Network error. Saving again is safe.'}finally{$('vsave').disabled=false}};
function outcomeBtn(v,name,from,label){if(!can('visit.outcome'))return document.createTextNode('');const b=el('button','ghost',label||'Record outcome');b.type='button';b.style.cssText='min-height:36px;padding:2px 10px;font-size:13px';b.onclick=()=>openOutcome(v,name,from);return b}

function awaitingCard(d){
  const a=d.awaiting_outcome,card=el('section','fig'),h=el('header');h.append(el('h2',null,'Appointments awaiting an outcome'));card.append(h);
  card.append(el('div','cap',a.total?`${a.total} past appointment${a.total>1?'s are':' is'} still marked as scheduled${a.total>a.items.length?` (showing the ${a.items.length} most recent)`:''}.`:''));
  if(!a.items.length){card.append(el('div','empty','Every past appointment has an outcome.'));return card}
  const box=el('div','rows');
  a.items.forEach(v=>{const row=el('div','fu'),who=el('div','who'),nm=el('button','lk',v.name);nm.type='button';nm.onclick=()=>openProfile(v.patient_id);
    who.append(nm,el('div','sub2',`${dowDate(v.date,v.time)} (${v.days_ago} day${v.days_ago>1?'s':''} ago)${v.treatment?' · '+v.treatment:''}`));
    const act=el('div','act');act.append(outcomeBtn(v,v.name,'dash'));row.append(who,act);box.append(row)});
  card.append(box);return card}

/* ---- Move a treatment to a later stage (enquiry -> contacted -> booked -> active) ---- */
const sgdlg=$('sgdlg');let sgstate=null;
const STAGE_LIST=[['contacted','Contacted'],['booked','Booked'],['active','Active (treatment under way)']],STAGE_ORDER=['enquiry','contacted','booked','active'];
function openStage(e,P){
  const later=STAGE_LIST.filter(([k])=>STAGE_ORDER.indexOf(k)>STAGE_ORDER.indexOf(e.status));if(!later.length)return;
  sgstate={e,P,key:uuid()};$('sgtitle').textContent='Update stage — '+P.name;$('sgsub').textContent=`${e.title} · currently ${e.status}`;
  $('sgstage').replaceChildren(...later.map(([k,l])=>{const o=el('option',null,l);o.value=k;return o}));$('sgerr').textContent='';
  sgdlg.showModal?sgdlg.showModal():sgdlg.setAttribute('open','')}
$('sgcancel').onclick=()=>{sgstate=null;closeDlg(sgdlg)};
$('sgsave').onclick=async()=>{if(!sgstate)return;$('sgsave').disabled=true;$('sgerr').textContent='';
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:sgstate.key,kind:'episode_stage',fields:{episode_id:sgstate.e.episode_id,stage:$('sgstage').value}})});
    const j=await r.json();if(!r.ok){$('sgerr').textContent=errText(j);return}
    const id=sgstate.P.patient_id;sgstate=null;closeDlg(sgdlg);dash=null;openProfile(id,true)
  }catch{$('sgerr').textContent='Network error. Saving again is safe.'}finally{$('sgsave').disabled=false}};

/* ---- Close a treatment episode (completed / lost) ---- */
const edlg=$('edlg');let estate=null;
function eSync(){const lost=$('eoutcome').value==='lost';$('ereq').textContent=lost?'(required)':'(optional)';$('ereason').placeholder=lost?'e.g. moved to another city':'e.g. final check done'}
function openEpisodeClose(e,P){
  estate={e,P,key:uuid()};$('etitle').textContent='Complete or close treatment — '+P.name;$('esub').textContent=`${e.title} · ${e.status} since ${e.started}`;
  $('eoutcome').value='completed';$('ereason').value='';$('eerr').textContent='';eSync();edlg.showModal?edlg.showModal():edlg.setAttribute('open','')}
$('eoutcome').onchange=()=>estate&&eSync();
$('ecancel').onclick=()=>{estate=null;closeDlg(edlg)};
$('esave').onclick=async()=>{if(!estate)return;$('esave').disabled=true;$('eerr').textContent='';
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:estate.key,kind:'episode_close',
      fields:{episode_id:estate.e.episode_id,outcome:$('eoutcome').value,reason:$('ereason').value.trim()||null}})});
    const j=await r.json();
    if(!r.ok){const d=j.detail,x=d&&d.errors?Object.values(d.errors).join('; '):'';$('eerr').textContent=errText(j)+(x?' '+x:'');return}
    const id=estate.P.patient_id;estate=null;closeDlg(edlg);dash=null;openProfile(id,true)   // health card + counts change
  }catch{$('eerr').textContent='Network error. Saving again is safe.'}finally{$('esave').disabled=false}};
const OPEN_EP=['enquiry','contacted','booked','active'];
const COMMIT_KIND={episode:'episode_start'};   // form type -> server command (the others share their name)

/* ---- Close a follow-up (done / no longer needed) ---- */
const fdlg=$('fdlg');let fstate=null;
function openFollowDone(item,name,from,pid){
  fstate={item,from,pid,key:uuid()};$('ftitle').textContent='Close follow-up — '+name;
  $('fsub').textContent=(item.reason||(item.title||'').replace(/^Follow up:\s*/,''))+(item.due_date?' · due '+dowDate(item.due_date):'');
  $('foutcome').value='completed';$('fnote').value='';$('ferr').textContent='';fdlg.showModal?fdlg.showModal():fdlg.setAttribute('open','')}
$('fcancel').onclick=()=>{fstate=null;closeDlg(fdlg)};
$('fsave').onclick=async()=>{if(!fstate)return;$('fsave').disabled=true;$('ferr').textContent='';
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:fstate.key,kind:'followup_done',
      fields:{reminder_id:fstate.item.reminder_id,outcome:$('foutcome').value,note:$('fnote').value.trim()||null}})});
    const j=await r.json();if(!r.ok){$('ferr').textContent=errText(j);return}
    const st=fstate;fstate=null;closeDlg(fdlg);dash=null;
    if(st.from==='profile')openProfile(st.pid,true);else loadDash()
  }catch{$('ferr').textContent='Network error. Saving again is safe.'}finally{$('fsave').disabled=false}};
function doneBtn(item,name,from,pid){if(!can('followup.manage'))return document.createTextNode('');const b=el('button','ghost','Mark done');b.type='button';b.style.cssText='min-height:36px;padding:2px 10px;font-size:13px';
  b.onclick=()=>openFollowDone(item,name,from,pid);return b}

function overdueCard(d){
  const k=d.kpis,card=el('section','fig'),h=el('header');h.append(el('h2',null,'Overdue follow-ups'));card.append(h);
  card.append(el('div','cap',k.overdue_followups?`${fmtN(k.overdue_followups)} pending and past their due date${k.overdue_followups>d.overdue.length?` (showing the ${d.overdue.length} most overdue)`:''}.`:''));
  if(!d.overdue.length){card.append(el('div','empty','No overdue follow-ups.'));return card}
  const box=el('div','rows');
  d.overdue.forEach(r=>{const row=el('div','fu'),who=el('div','who'),nm=el('button','lk',r.name);nm.type='button';nm.onclick=()=>openProfile(r.patient_id);
    who.append(nm,el('div','sub2',`${r.title} · ${dayDiff(d.today,r.due_date)} days late`));
    const act=el('div','act');act.append(doneBtn(r,r.name,'dash',r.patient_id));row.append(who,act);box.append(row)});
  card.append(box);return card}

function followupCard(d){
  const f=d.followups,card=el('section','fig'),h=el('header');h.append(el('h2',null,`Follow-ups due in the next ${f.window_days} days`));card.append(h);
  card.append(el('div','cap',f.total?`${f.total} due${f.total>f.items.length?` (showing ${f.items.length})`:''}. Reminders go only to patients who agreed to be contacted.`:''));
  if(!f.items.length){card.append(el('div','empty','No follow-ups are due in this window. Add one from New entry → Follow-up reminder.'));return card}
  const box=el('div','rows');
  f.items.forEach(i=>{const row=el('div','fu'),who=el('div','who'),nm=el('button','lk',i.name);nm.type='button';nm.onclick=()=>openProfile(i.patient_id);
    const when=i.days_until===0?'today':i.days_until===1?'tomorrow':`in ${i.days_until} days`;
    who.append(nm,el('div','sub2',`${i.reason||i.title.replace(/^Follow up:\s*/,'')} · due ${dowDate(i.due_date)} (${when})`));
    const act=el('div','act');
    if(i.last_sent)act.append(badge('Reminder sent '+(i.last_sent===d.today?'today':i.last_sent),'granted'));
    if(i.can_send&&can('reminders.send')){const b=el('button','ghost',i.last_sent?'Send again':'Send reminder');b.type='button';b.onclick=()=>prepareReminder(i,b);act.append(b)}
    else if(!i.can_send){act.append(el('span','sub2',i.blocked_reason));
      if(i.consent_status!=='granted'&&can('consent.update')){const b=el('button','ghost','Update consent');b.type='button';b.onclick=()=>openProfile(i.patient_id);act.append(b)}}
    act.append(doneBtn(i,i.name,'dash',i.patient_id));
    row.append(who,act);box.append(row)});
  card.append(box);return card}

function renderDash(){
  const d=dash,k=d.kpis,body=$('dbody');cards.length=0;
  $('dmeta').textContent=d.as_of===d.today?`All figures are as of today, ${d.today}.`:`Retention metrics are measured as of ${d.as_of} (pinned snapshot). Appointments and follow-ups use today, ${d.today}.`;
  const hvTotal=d.lapse_by_value.find(r=>r.tier==='high');const hvAll=hvTotal.low+hvTotal.medium+hvTotal.high;
  const tiles=el('div','kpis');
  tiles.append(tile('High-value patients at risk',fmtN(k.high_value_at_risk),`of ${fmtN(hvAll)} high-value patients · high lapse risk, still in treatment`,true),
    tile('In treatment',fmtN(k.in_treatment),`of ${fmtN(k.patients)} patient records`),
    tile('High lapse risk',fmtN(k.high_lapse_open),`in treatment, over ${d.definitions.lapse_high_days} days since last visit`),
    tile('Upcoming, next 7 days',fmtN(k.upcoming_7d),'scheduled appointments'),
    tile('Overdue follow-ups',fmtN(k.overdue_followups),'pending and past their due date'),
    tile('No-show rate',k.no_show_rate_90d==null?'—':(k.no_show_rate_90d*100).toFixed(1)+'%',`last 90 days · ${fmtN(k.visits_90d)} visits`));
  const charts=el('div','charts');
  const sliced=()=>d.monthly.slice(-range);
  const visits=figure({title:'Completed visits per month',caption:'Full calendar months before this one',
    render:h=>colChart(h,{items:sliced().map(m=>({month:m.month,value:m.completed,tip:fmtN(m.completed)+' visits'})),fmt:fmtN,unitLabel:'Visits'}),
    table:()=>({cols:['Month','Completed visits','No-shows'],rows:sliced().map(m=>[m.month,fmtN(m.completed),fmtN(m.no_show)])})});
  const revenue=figure({title:'Revenue per month',caption:'Completed visits, in rupees',
    render:h=>colChart(h,{items:sliced().map(m=>({month:m.month,value:m.revenue_paise,tip:rupees(m.revenue_paise)})),fmt:compactR,unitLabel:'Revenue'}),
    table:()=>({cols:['Month','Revenue'],rows:sliced().map(m=>[m.month,rupees(m.revenue_paise)])})});
  const stack=figure({title:'Patients by value tier and lapse risk',caption:'Where lapse risk sits across value tiers',cls:'wide',
    legend:RISK.map(([k_,c,,l])=>[c,l+' lapse risk']),
    render:h=>stackChart(h,{rows:d.lapse_by_value.map(r=>({...r,total:r.low+r.medium+r.high}))}),
    table:()=>({cols:['Value tier','Low','Medium','High','Total'],rows:d.lapse_by_value.map(r=>[TIER_LABEL[r.tier],r.low,r.medium,r.high,r.low+r.medium+r.high])})});
  charts.append(visits.el,revenue.el,stack.el);
  const lists=el('div','charts');
  lists.append(
    listCard('High-value patients to re-engage','High lapse risk, still in treatment, highest lifetime revenue first',d.attention,
      a=>[a.name,`${a.days_since_last_visit} days · ${rupees(a.lifetime_revenue_paise)}`],'No high-value patients at risk.'),
    listCard('Upcoming appointments',`Scheduled for the next 7 days: ${fmtN(k.upcoming_7d)}${k.upcoming_7d>d.upcoming.length?` (showing the next ${d.upcoming.length})`:''}`,d.upcoming,v=>[v.name,`${dowDate(v.date,v.time)} · ${v.treatment||''}`],'Nothing scheduled in the next 7 days.'),
    overdueCard(d));
  body.replaceChildren(tiles,followupCard(d),awaitingCard(d),charts,lists);cards.forEach(c=>c.draw())}

async function loadDash(){
  if(!ROLE||!can('dashboard.view'))return;
  const root=$('dash');root.classList.add('loading');  // hold the previous render, dimmed: no skeleton, no layout jump
  try{const r=await fetch('/api/dashboard',{headers:hdr()});const j=await r.json();
    if(!r.ok){$('dbody').replaceChildren(el('div','msg err',errText(j)));return}
    dash=j;dashAt=Date.now();CLINIC_TODAY=j.today;renderDash()}
  catch{$('dbody').replaceChildren(el('div','msg err','Network error.'))}
  finally{root.classList.remove('loading')}}
function maybeLoadDash(){if(!dash||Date.now()-dashAt>60000)loadDash()}
$('drefresh').onclick=loadDash;
for(const n of [6,12])$('r'+n).onclick=()=>{range=n;$('r6').classList.toggle('on',n===6);$('r12').classList.toggle('on',n===12);cards.forEach(c=>c.draw())};
let rs;addEventListener('resize',()=>{clearTimeout(rs);rs=setTimeout(()=>cards.forEach(c=>c.draw()),150)});
