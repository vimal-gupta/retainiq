/* ---- Team (admin, owner): people, roles, access, temporary passwords ---- */
const MANAGE_ROLES=()=>ROLE==='owner'?['owner','admin','clinician','staff']:['admin','clinician','staff'];
function showTemp(name,pw){$('tdtitle').textContent='Temporary password for '+name;$('tdpass').textContent=pw;const d=$('tdlg');d.showModal?d.showModal():d.setAttribute('open','')}
$('tdclose').onclick=()=>{$('tdpass').textContent='';closeDlg($('tdlg'))};
$('tdcopy').onclick=async()=>{try{await navigator.clipboard.writeText($('tdpass').textContent);toast('Copied.')}catch{toast('Select the password and copy it.')}};
async function teamAct(path,body,okMsg,onFail){$('teamerr').textContent='';
  try{const r=await fetch(path,{method:'POST',headers:hdr(),body:body?JSON.stringify(body):undefined});const j=await r.json();
    if(!r.ok){$('teamerr').textContent=errText(j);onFail&&onFail();return null}
    if(okMsg)toast(okMsg);await loadTeam();return j}
  catch{$('teamerr').textContent='Network error.';onFail&&onFail();return null}}
async function loadTeam(){
  const card=$('teamcard');card.classList.toggle('hidden',!can('users.manage'));if(!can('users.manage'))return;
  try{const r=await fetch('/api/users',{headers:hdr()});const j=await r.json();if(!r.ok){$('teamerr').textContent=errText(j);return}
    $('teammeta').textContent=`${j.filter(u=>u.status==='active').length} active people in ${CLINIC?CLINIC.name:'this clinic'}.`;
    const box=$('teamlist');box.replaceChildren();
    j.forEach(u=>{const row=el('div','fu'),who=el('div','who'),act=el('div','act');
      who.append(el('span',null,u.name+(u.you?' (you)':'')),el('div','sub2',u.email+(u.must_change_password?' · temporary password':'')+(u.last_login_at?' · last sign-in '+u.last_login_at.slice(0,10):' · never signed in')));
      const manageable=MANAGE_ROLES().includes(u.role)&&!u.you,sel=el('select');sel.style.width='auto';sel.setAttribute('aria-label','Role of '+u.name);
      [...new Set([...MANAGE_ROLES(),u.role])].forEach(r=>{const o=el('option',null,ROLE_LABEL[r]);o.value=r;sel.append(o)});sel.value=u.role;sel.disabled=!manageable;
      sel.onchange=()=>teamAct(`/api/users/${u.user_id}/role`,{role:sel.value},'Role updated.',()=>{sel.value=u.role});act.append(sel);
      if(u.status==='disabled')act.append(badge('no access','overdue'));
      if(manageable){const tb=el('button','ghost',u.status==='active'?'Remove access':'Restore access'),rb=el('button','ghost','Reset password');tb.type=rb.type='button';
        tb.onclick=()=>teamAct(`/api/users/${u.user_id}/active`,{active:u.status!=='active'},u.status==='active'?'Access removed.':'Access restored.');
        rb.onclick=async()=>{if(!confirm(`Reset the password for ${u.name}? They are signed out everywhere and must choose a new one.`))return;
          const x=await teamAct(`/api/users/${u.user_id}/reset-password`,null,'Password reset.');if(x&&x.temp_password)showTemp(u.name,x.temp_password)};act.append(tb,rb)}
      row.append(who,act);box.append(row)});
    $('nurole').replaceChildren(...MANAGE_ROLES().map(r=>{const o=el('option',null,ROLE_LABEL[r]);o.value=r;return o}));$('nurole').value='staff'
  }catch{$('teamerr').textContent='Network error.'}}
$('nuadd').onclick=async()=>{const name=$('nuname').value.trim(),j=await teamAct('/api/users',{email:$('nuemail').value.trim(),name,role:$('nurole').value},null);
  if(j){$('nuemail').value=$('nuname').value='';if(j.temp_password)showTemp(name,j.temp_password);else toast('Added to the team. They already have an account and keep their password.')}};
