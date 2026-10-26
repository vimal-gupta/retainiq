/* ---- New entry ---- */
const FIELDS={appointment:['date','time','treatment','notes'],followup:['due_date','reason'],lead:['name','phone','email','source','interest','notes'],patient:['date_of_birth','notes'],visit:['date','time','treatment','revenue','notes'],episode:['treatment','notes']};
const LABEL={patient_id:'Patient',date:'Date',time:'Time',treatment:'Treatment',notes:'Notes',due_date:'Follow-up date',reason:'Reason',name:'Name',phone:'Mobile',email:'Email',source:'Source',interest:'Interested in',date_of_birth:'Date of birth',revenue:'Amount (₹)',stage:'Stage',episode_id:'Treatment'};
let openEps=[], epChoice=null, CLINIC_TODAY=null, proposalId=uuid(), origin='manual', patient=null, draftSnapshot=null, newMode=false;
const PICK=['appointment','followup','visit','episode'], NP_KEYS=['name','phone','email','preferred_channel','consent_granted'];
const kind=()=>$('kind').value;

function showKind(){$('f-date').max=kind()==='visit'&&CLINIC_TODAY?CLINIC_TODAY:'';document.querySelectorAll('[data-for]').forEach(el=>el.classList.toggle('hidden',!el.dataset.for.split(' ').includes(kind())));clearErrors();render()}
function render(){const pick=PICK.includes(kind());
  $('psearch').parentElement.classList.toggle('hidden',!pick||!!patient||newMode);
  $('pchip').classList.toggle('hidden',!patient);if(patient)$('pname').textContent=patient.name;
  $('pnew').classList.toggle('hidden',!pick||!!patient||newMode);
  $('popts').classList.toggle('hidden',!pick||!!patient||newMode);
  $('pback').classList.toggle('hidden',!(pick&&newMode));
  $('npbox').classList.toggle('hidden',!(kind()==='patient'||(pick&&newMode)))}
function clearErrors(){document.querySelectorAll('#form label').forEach(l=>{l.classList.remove('bad');const s=l.querySelector('small');if(s)s.textContent=''});$('formerr').textContent='';document.querySelectorAll('#usex').forEach(e=>e.remove())}
function fieldError(name,msg){if(kind()==='patient'&&NP_KEYS.includes(name))name='new_patient.'+name;const l=document.querySelector(`#form label[data-f="${name}"]`);if(l){l.classList.add('bad');const s=l.querySelector('small');if(s)s.textContent=msg}else $('formerr').textContent+=`${LABEL[name]||name}: ${msg} `}
$('kind').onchange=()=>{newMode=false;setPatient(null);showKind()};

function setPatient(p){patient=p;if(p)newMode=false;$('popts').replaceChildren();$('psearch').value='';render();loadEpisodes()}

/* ---- Which treatment does this visit belong to? (so a typed treatment is never silently dropped) ---- */
const EPKINDS=['appointment','visit','followup'];
const selTreatmentId=()=>$('f-treatment').value, selTreatmentName=()=>($('f-treatment').selectedOptions[0]||{}).value?$('f-treatment').selectedOptions[0].textContent:'';
async function loadEpisodes(){
  openEps=[];epChoice=null;renderEpisodes();
  if(!patient||!EPKINDS.includes(kind()))return;
  const pid=patient.patient_id;
  try{const r=await fetch('/api/patients/'+encodeURIComponent(pid)+'/episodes',{headers:hdr()});
    if(!r.ok||!patient||patient.patient_id!==pid)return;
    openEps=await r.json();const typed=selTreatmentId()!=='';
    const match=openEps.find(e=>e.treatment_id!=null?String(e.treatment_id)===selTreatmentId():(e.treatment||e.title).toLowerCase()===selTreatmentName().toLowerCase());
    epChoice=kind()==='followup'?(openEps.length===1?openEps[0].episode_id:null)    // several open treatments: the person must say which
      :match?match.episode_id:(!typed&&openEps.length?openEps[0].episode_id:null);   // a different typed treatment stays undecided: the person must choose
    renderEpisodes()}catch{}}
function renderEpisodes(){
  const show=EPKINDS.includes(kind())&&patient&&openEps.length,box=$('epopts');
  $('epbox').classList.toggle('hidden',!show);box.replaceChildren();
  if(show){const opt=(value,text)=>{const l=el('label','check'),i=document.createElement('input');i.type='radio';i.name='ep';i.value=value;i.checked=epChoice===value;
      i.onchange=()=>{epChoice=value;syncTreatment();const sm=document.querySelector('#form label[data-f="episode"] small');if(sm)sm.textContent=''};l.append(i,' '+text);box.append(l)};
    openEps.forEach(e=>opt(e.episode_id,`${kind()==='followup'?'About':'Add to'}: ${e.title} (${e.status}, since ${e.started})`));if(kind()!=='followup')opt('new','Start a new treatment')}
  syncTreatment()}
function syncTreatment(){const lab=document.querySelector('#form label[data-f="treatment"]');
  lab.classList.toggle('ep-hide',!!(patient&&openEps.length&&epChoice&&epChoice!=='new'))}   // the treatment comes from the chosen episode
function startNew(name,phone){patient=null;newMode=true;if(name)$('np-name').value=name;if(phone)$('np-phone').value=phone;render();$('np-name').focus()}
$('pnew').onclick=()=>startNew($('psearch').value.trim());
$('pback').onclick=()=>{newMode=false;render()};
function npFields(){const o={name:$('np-name').value.trim(),phone:$('np-phone').value.trim(),preferred_channel:$('np-channel').value,consent_granted:$('np-consent').checked};
  const e=$('np-email').value.trim();if(e)o.email=e;return o}
$('pclear').onclick=()=>setPatient(null);
let st;$('psearch').oninput=()=>{clearTimeout(st);st=setTimeout(async()=>{
  const v=$('psearch').value.trim();if(v.length<2){$('popts').replaceChildren();return}
  try{const r=await fetch('/api/patients?q='+encodeURIComponent(v),{headers:hdr()});if(!r.ok){$('popts').replaceChildren();return}
    $('popts').replaceChildren(...(await r.json()).map(p=>{const x=document.createElement('button');x.type='button';x.textContent=pickLabel(p);x.onclick=()=>setPatient(p);return x}))}catch{}},250)};

function collect(){const k=kind(),f={};
  if(k==='patient')Object.assign(f,npFields());
  else if(PICK.includes(k)){if(newMode)f.new_patient=npFields();else if(patient)f.patient_id=patient.patient_id}
  for(const n of FIELDS[k]){if(n==='treatment')continue;const el=$('f-'+n),v=el.value.trim();if(v)f[n]=v}
  if(FIELDS[k].includes('treatment')&&selTreatmentId())f.treatment_id=Number(selTreatmentId());
  if(EPKINDS.includes(k)&&patient&&openEps.length){if(epChoice==='new')f.new_treatment=true;else if(epChoice){f.episode_id=epChoice;delete f.treatment_id}}
  if(k==='episode'){f.stage=$('f-stage').value;f.source=$('f-ep_source').value}
  if(k==='visit'&&$('f-last').checked)f.complete_treatment=true;
  return f}
function fill(k,d){$('kind').value=k;showKind();
  for(const n of FIELDS[k])if(n!=='treatment')$('f-'+n).value=d[n]||'';
  if(FIELDS[k].includes('treatment'))$('f-treatment').value=d.treatment_id!=null?String(d.treatment_id):'';   // a draft names the treatment by id
  setPatient(d.patient||null)}
function resetForm(){$('f-treatment').selectedIndex=0;proposalId=uuid();origin='manual';draftSnapshot=null;newMode=false;for(const id of ['np-name','np-phone','np-email'])$(id).value='';$('np-consent').checked=false;$('np-channel').selectedIndex=0;$('f-stage').selectedIndex=0;$('f-ep_source').selectedIndex=0;$('f-last').checked=false;for(const n of Object.values(FIELDS).flat())$('f-'+n).value='';setPatient(null);$('free').value='';$('warns').replaceChildren();$('draftmsg').textContent='';clearErrors()}
$('reset').onclick=resetForm;

$('draftbtn').onclick=async()=>{const text=$('free').value.trim();if(!text)return;
  $('draftbtn').disabled=true;$('draftmsg').textContent='Drafting…';$('warns').replaceChildren();
  try{
    const r=await fetch('/api/draft',{method:'POST',headers:hdr(),body:JSON.stringify({question:text})});const j=await r.json();
    if(!r.ok){$('draftmsg').textContent=errText(j);return}
    $('draftmsg').textContent=j.status==='unsupported'?'':`${j.tokens} tokens`;
    if(j.status==='unsupported'){j.warnings.forEach(w=>warn(w));return}
    proposalId=j.proposal_id;origin='ai';draftSnapshot=j.draft;fill(j.kind,j.draft);
    j.warnings.forEach(w=>warn(w));
    if(j.draft.new_patient){const x=document.createElement('button');x.type='button';x.className='ghost';
      x.textContent=`Register "${j.draft.new_patient.name}" as a new patient`;x.onclick=()=>{startNew(j.draft.new_patient.name,j.draft.new_patient.phone);x.remove()};$('warns').append(x)}
    if(j.candidates.length){const box=document.createElement('div');box.className='opts';
      j.candidates.forEach(c=>{const x=document.createElement('button');x.type='button';x.textContent=pickLabel(c);x.onclick=()=>{setPatient(c);box.remove()};box.append(x)});$('warns').append(box)}
    j.missing.forEach(m=>fieldError(m==='patient'?'patient_id':m==='due_date'?'due_date':m,'needed'));
  }catch{$('draftmsg').textContent='Network error.'}finally{$('draftbtn').disabled=false}};
function pickLabel(p){return p.name+'  —  '+p.detail+(p.consent_status!=='granted'?` · consent: ${p.consent_status}`:'')}
function warn(t){const d=document.createElement('div');d.className='warn';d.textContent='⚠ '+t;$('warns').append(d)}

$('review').onclick=()=>{clearErrors();const k=kind(),f=collect();let bad=false;
  const need={appointment:['date','time'],followup:['due_date','reason'],lead:['name','phone'],patient:[],visit:['date','time'],episode:[]}[k];
  for(const n of need)if(!f[n]){fieldError(n,'required');bad=true}
  if(PICK.includes(k)&&!f.patient_id&&!f.new_patient){fieldError('patient_id','choose a patient or add a new one');bad=true}
  if(EPKINDS.includes(k)&&patient&&openEps.length&&!epChoice){fieldError('episode','choose which treatment this is for');bad=true}
  const newEpisode=k==='episode'||(['appointment','visit'].includes(k)&&(newMode||(patient&&(!openEps.length||epChoice==='new'))));
  if(newEpisode&&!f.treatment_id){fieldError('treatment','choose a treatment');bad=true}   // every treatment episode has a treatment
  const np=k==='patient'?f:f.new_patient;
  if(np){if(!np.name){fieldError('new_patient.name','required');bad=true}if(!np.phone){fieldError('new_patient.phone','required');bad=true}}
  if(bad)return;
  const rows=[['Type',$('kind').selectedOptions[0].text]], consent=v=>v?'Patient agreed to be contacted':'Not recorded';
  for(const [n,v] of Object.entries(f)){
    if(n==='patient_id')rows.push(['Patient',patient.name]);
    else if(n==='new_patient'){rows.push(['New patient',v.name+' · '+v.phone]);if(v.email)rows.push(['Email',v.email]);rows.push(['Channel',v.preferred_channel]);rows.push(['Consent',consent(v.consent_granted)])}
    else if(n==='episode_id'){const e=openEps.find(x=>x.episode_id===v);rows.push(['Treatment',(k==='followup'?'About: ':'Add to: ')+(e?e.title:'selected treatment')])}
    else if(n==='complete_treatment')rows.push(['Also','Complete the treatment (final visit)']);
    else if(n==='new_treatment')continue;
    else if(n==='treatment_id')rows.push(['Treatment',selTreatmentName()+(f.new_treatment?' — new treatment':'')]);
    else if(n==='consent_granted')rows.push(['Consent',consent(v)]);
    else if(n==='preferred_channel')rows.push(['Channel',v]);
    else rows.push([LABEL[n]||n,v])}
  const dl=$('summary');dl.replaceChildren();
  for(const [a,v] of rows){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=a;dd.textContent=v;dl.append(dt,dd)}
  $('origin').textContent=origin==='ai'?'Drafted by AI from your text. Check every field before saving.':'Entered manually.';
  $('form').classList.add('hidden');$('confirm').classList.remove('hidden')};
$('back').onclick=()=>{$('confirm').classList.add('hidden');$('form').classList.remove('hidden')};

$('save').onclick=async()=>{$('save').disabled=true;
  try{
    const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:proposalId,kind:COMMIT_KIND[kind()]||kind(),fields:collect()})});const j=await r.json();
    if(!r.ok){$('back').click();const d=j.detail;
      if(d&&d.errors)for(const [n,m] of Object.entries(d.errors))fieldError(n,m);
      $('formerr').textContent=errText(j)+' '+$('formerr').textContent;
      if(d&&d.patient_id&&newMode){const x=document.createElement('button');x.type='button';x.className='ghost';x.id='usex';x.textContent='Use the existing patient';
        const nm=$('np-name').value.trim();x.onclick=()=>{x.remove();setPatient({patient_id:d.patient_id,name:nm});clearErrors()};$('formerr').after(x)}
      return}
    $('confirm').classList.add('hidden');$('done').classList.remove('hidden');
    $('donemsg').textContent='✓ '+j.summary+(j.already_committed?' (already saved earlier)':'')+'  ref '+j.entity_id.slice(0,8);
  }catch{$('back').click();$('formerr').textContent='Network error. Nothing was lost: saving again is safe.'}
  finally{$('save').disabled=false}};
$('another').onclick=()=>{$('done').classList.add('hidden');$('form').classList.remove('hidden');resetForm()};
