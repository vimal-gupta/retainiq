/* ---- Session: sign-in, role and permissions. The server decides; the page only hides what a role cannot do. ---- */
let ROLE=null, CLINIC=null, ME=null, MEMB=[], PERMS=new Set(), DEMO=false, FORCED_PW=false;
const can=p=>PERMS.has(p);
const ROLE_LABEL={staff:'Staff',clinician:'Clinician',admin:'Admin',owner:'Owner',platform_admin:'Platform admin',demo:'Demo access',none:''};
const TAB_PERM={dash:'dashboard.view',ask:'agent.ask',entry:'entry.create',patients:'patients.view'};
const tabAllowed=t=>t==='settings'?(can('clinic.catalog')||can('users.manage')):t==='admin'?can('platform.admin'):can(TAB_PERM[t]);
function applyRole(){
  document.body.classList.toggle('noauth',!ROLE||FORCED_PW);   // nothing of the app shows until a forced password change is done
  for(const t of TABS)$('t-'+t).classList.toggle('hidden',!tabAllowed(t));
  $('usermenu').classList.toggle('hidden',!ROLE||ROLE==='demo');
  $('apptitle').textContent=can('platform.admin')?'Platform administration':CLINIC?CLINIC.name:'RetainIQ Assistant';
  $('whoami').textContent=ME?`${ME.name} · ${ROLE_LABEL[ROLE]||ROLE}`:'';
  const sel=$('clinicsel');sel.classList.toggle('hidden',MEMB.length<2);
  if(MEMB.length>1){sel.replaceChildren(...[...(CLINIC?[]:[['','Choose clinic…']]),...MEMB.map(m=>[m.slug,m.name])].map(([v,t])=>{const o=el('option',null,t);o.value=v;return o}));sel.value=CLINIC?CLINIC.slug:''}
  const ep=[...$('kind').options].find(o=>o.value==='episode');if(ep){ep.hidden=!can('treatment.manage');ep.disabled=!can('treatment.manage')}
  const fl=document.querySelector('label[data-f="complete_treatment"]');if(fl)fl.classList.toggle('ep-hide',!can('treatment.manage'));
  $('trcard').classList.toggle('hidden',!can('clinic.catalog'))}
function wipe(){for(const id of ['dbody','profile','adminbody','teamlist','treatlist','pfres','popts','summary'])$(id)&&$(id).replaceChildren();dash=null;$('profile').classList.add('hidden')}
function showLogin(msg){ROLE=null;PERMS=new Set();CSRF=null;wipe();applyRole();$('chooser').classList.add('hidden');$('login').classList.remove('hidden');$('lerr').textContent=msg||'';$('lemail').focus()}
async function initSession(){
  ROLE=null;CLINIC=null;ME=null;MEMB=[];PERMS=new Set();CSRF=null;dash=null;FORCED_PW=false;applyRole();
  try{const cfg=await(await fetch('/api/config')).json();DEMO=!!cfg.demo_codes;code.classList.toggle('hidden',!DEMO)}catch{}
  let r;try{r=await fetch('/api/me',{headers:hdr()})}catch{showLogin('Network error.');return}
  if(!r.ok){showLogin();return}
  startSession(await r.json())}
function startSession(j){
  FORCED_PW=!!j.must_change_password;
  ROLE=j.role;CLINIC=j.clinic||null;ME=j.user;MEMB=j.memberships||[];PERMS=new Set(FORCED_PW?[]:(j.permissions||[]));if(j.csrf)CSRF=j.csrf;dash=null;
  $('login').classList.add('hidden');applyRole();
  if(FORCED_PW){openPwDialog(true);return}
  if(j.needs_clinic){showChooser();return}
  const first=TABS.find(tabAllowed);if(first)showTab(first);
  if(can('treatments.list'))loadTreatments();
  if(can('patients.view'))fromHash()}
$('loginform').onsubmit=async e=>{e.preventDefault();$('lbtn').disabled=true;$('lerr').textContent='';
  try{const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:$('lemail').value,password:$('lpass').value})});
    const j=await r.json();$('lpass').value='';
    if(!r.ok){$('lerr').textContent=errText(j);return}
    startSession(j)}catch{$('lerr').textContent='Network error.'}finally{$('lbtn').disabled=false}};
$('outbtn').onclick=async()=>{try{await fetch('/api/auth/logout',{method:'POST',headers:hdr()})}catch{};location.reload()};   // reload: no data survives in memory
// A session that ends (idle timeout, signed out elsewhere, disabled) returns to the sign-in screen.
const _fetch=window.fetch.bind(window);
window.fetch=async(u,o)=>{const r=await _fetch(u,o);
  if(r.status===401&&ROLE&&ROLE!=='demo'&&!String(u).startsWith('/api/auth/login'))showLogin('Your session ended. Please sign in again.');return r};

/* ---- password change (also the forced first-sign-in screen) ---- */
const pwdlg=$('pwdlg');
function openPwDialog(forced){FORCED_PW=forced;$('pwtitle').textContent=forced?'Choose your own password':'Change password';
  $('pwsub').textContent=forced?'You signed in with a temporary password. Choose a new one to continue.':'';
  $('pwcancel').classList.toggle('hidden',forced);$('pwcur').value=$('pwnew').value=$('pwnew2').value='';$('pwerr').textContent='';
  pwdlg.showModal?pwdlg.showModal():pwdlg.setAttribute('open','');$('pwcur').focus()}
pwdlg.addEventListener('cancel',e=>{if(FORCED_PW)e.preventDefault()});
$('pwbtn').onclick=()=>openPwDialog(false);$('pwcancel').onclick=()=>closeDlg(pwdlg);
$('pwform').onsubmit=async e=>{e.preventDefault();$('pwerr').textContent='';
  if($('pwnew').value!==$('pwnew2').value){$('pwerr').textContent='The two new passwords do not match.';return}
  $('pwsave').disabled=true;
  try{const r=await fetch('/api/auth/change-password',{method:'POST',headers:hdr(),body:JSON.stringify({current:$('pwcur').value,new:$('pwnew').value})});const j=await r.json();
    if(!r.ok){$('pwerr').textContent=errText(j);return}
    closeDlg(pwdlg);if(FORCED_PW){initSession()}else toast('Password changed. Your other devices were signed out.')
  }catch{$('pwerr').textContent='Network error.'}finally{$('pwsave').disabled=false}};

/* ---- several clinics: choose, and switch ---- */
function showChooser(){$('chooserlist').replaceChildren(...MEMB.map(m=>{const b=el('button',null,`${m.name} — ${ROLE_LABEL[m.role]||m.role}`);b.type='button';b.onclick=()=>switchClinic(m.slug);return b}));
  $('chooser').classList.remove('hidden')}
async function switchClinic(slug){
  try{const r=await fetch('/api/auth/switch-clinic',{method:'POST',headers:hdr(),body:JSON.stringify({slug})});const j=await r.json();
    if(!r.ok){toast(errText(j));applyRole();return}
    $('chooser').classList.add('hidden');wipe();startSession(j)}catch{toast('Network error.')}}
$('clinicsel').onchange=()=>{if($('clinicsel').value)switchClinic($('clinicsel').value)};
