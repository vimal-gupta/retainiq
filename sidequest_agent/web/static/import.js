/* ---- Data import (admin, owner): preview -> confirm -> undo ---- */
const IMP_KINDS=['patients','treatments','visits'];let impHash=null;
const textB64=t=>{const b=new TextEncoder().encode(t);let s='';for(let i=0;i<b.length;i+=0x8000)s+=String.fromCharCode.apply(null,b.subarray(i,i+0x8000));return btoa(s)};
const fileB64=file=>new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(String(r.result).split(',')[1]||'');r.onerror=()=>rej(r.error);r.readAsDataURL(file)});
async function impPayload(){const p={names:{},create_missing_treatments:$('imp-create').checked};
  for(const k of IMP_KINDS){const g=$('impg-'+k).value;const f=$('imp-'+k).files&&$('imp-'+k).files[0];
    if(g.trim()){p[k]=textB64(g);p.names[k]=k+' (from notes).csv'}else if(f){p[k]=await fileB64(f);p.names[k]=f.name}}return p}
document.querySelectorAll('[data-tpl]').forEach(b=>b.onclick=async()=>{
  try{const r=await fetch('/api/import/templates/'+b.dataset.tpl,{headers:hdr()});if(!r.ok){$('imperr').textContent=errText(await r.json());return}
    const a=document.createElement('a');a.href=URL.createObjectURL(await r.blob());a.download=b.dataset.tpl+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}
  catch{$('imperr').textContent='Network error.'}});
function impReset(){impHash=null;$('imp-commit').classList.add('hidden');$('imprep').replaceChildren()}
IMP_KINDS.forEach(k=>{$('imp-'+k).onchange=impReset;$('impg-'+k).oninput=impReset});
$('imp-notesfile').onchange=async()=>{const f=$('imp-notesfile').files[0];if(!f)return;if(f.size>200000){$('imperr').textContent='That file is too large for one conversion; split it.';return}$('imp-notes').value=await f.text()};
$('imp-convert').onclick=async()=>{$('imperr').textContent='';impReset();$('impwarn').replaceChildren();
  const text=$('imp-notes').value;if(!text.trim()){$('imperr').textContent='Paste or choose some text first.';return}
  if(!$('imp-ack').checked){$('imperr').textContent='Tick the box to confirm the text may be sent to the AI provider.';return}
  $('imp-convert').disabled=true;$('imp-convert').textContent='Converting…';
  try{const r=await fetch('/api/import/convert',{method:'POST',headers:hdr(),body:JSON.stringify({text,acknowledged:true})});const j=await r.json();
    if(!r.ok){$('imperr').textContent=errText(j);return}
    IMP_KINDS.forEach(k=>{$('impg-'+k).value=j.csvs[k];$('imp-'+k).value=''});$('impgen').classList.remove('hidden');
    const c=j.counts;$('impwarn').append(el('div','ok',`Found ${c.patients} patients, ${c.treatments} treatments, ${c.visits} visits. Review the tables below, then Preview.`));
    j.warnings.forEach(w=>$('impwarn').append(el('div','warn',w)))}
  catch{$('imperr').textContent='Network error.'}finally{$('imp-convert').disabled=false;$('imp-convert').textContent='Convert to CSV'}};$('imp-create').onchange=impReset;
function renderImpReport(rep){
  const box=$('imprep'),s=rep.summary,rows=[
    ['Patients',`${s.patients_new} new · ${s.patients_already_imported} already imported · ${s.patients_matched_existing} matched an existing patient`],
    ['Treatments',`${s.episodes_new} new · ${s.episodes_already_imported} already imported`+(rep.new_treatments.length?` · adding to the clinic's list: ${rep.new_treatments.join(', ')}`:'')],
    ['Visits',`${s.visits_new} new · ${s.visits_already_imported} already imported · revenue ${rupees(s.revenue_paise)}`+(s.visit_first?` · ${s.visit_first} to ${s.visit_last}`:'')],
    ['Consent',`${s.consent_granted} granted (with evidence) · ${s.consent_revoked} revoked · ${s.consent_unknown} unknown`+(s.consent_downgraded?` · ${s.consent_downgraded} marked "granted" without a date and source, imported as unknown`:'')]];
  const dl=el('dl');rows.forEach(([a,b])=>{dl.append(el('dt',null,a),el('dd',null,b))});box.replaceChildren(dl);
  const pc=rep.problem_counts;
  box.append(el('div',pc.error?'warn':'ok',pc.error?`${pc.error} error${pc.error>1?'s':''} (nothing will be imported until they are fixed) · ${pc.warning} warning${pc.warning===1?'':'s'}`:`No errors · ${pc.warning} warning${pc.warning===1?'':'s'}`));
  if(rep.problems.length){const l=el('div','list');rep.problems.forEach(p=>{const d=el('div','item'),w=el('span');w.append(badge(p.severity,p.severity==='error'?'overdue':'unknown'),` ${p.file} · line ${p.line||'–'}${p.field?' · '+p.field:''}`);d.append(w,el('span','sub2',p.message));l.append(d)});box.append(l);
    if(rep.problems_truncated)box.append(el('div','meta',`…and ${rep.problems_truncated} more.`))}
  if(Object.keys(rep.unknown_treatments).length)box.append(el('div','warn','Treatments not in this clinic\'s list: '+Object.entries(rep.unknown_treatments).map(([n,c])=>`${n} (${c})`).join(', ')+'. Add them in the list above, or tick "Add treatments that are not in this clinic\'s list".'));
  if(rep.nothing_new)box.append(el('div','ok','Nothing new to import: everything in these files is already in the clinic.'));
  impHash=rep.can_commit?rep.hash:null;
  const n=s.patients_new+s.episodes_new+s.visits_new;$('imp-commit').textContent=`Import ${n.toLocaleString('en-IN')} record${n===1?'':'s'}`;$('imp-commit').classList.toggle('hidden',!rep.can_commit)}
$('imp-preview').onclick=async()=>{$('imperr').textContent='';impReset();
  const p=await impPayload();if(!IMP_KINDS.some(k=>p[k])){$('imperr').textContent='Choose at least one file.';return}
  $('imp-preview').disabled=true;
  try{const r=await fetch('/api/import/preview',{method:'POST',headers:hdr(),body:JSON.stringify(p)});const j=await r.json();
    if(!r.ok){$('imperr').textContent=errText(j);return}renderImpReport(j)}
  catch{$('imperr').textContent='Network error.'}finally{$('imp-preview').disabled=false}};
$('imp-commit').onclick=async()=>{if(!impHash)return;$('imperr').textContent='';$('imp-commit').disabled=true;
  try{const p=await impPayload();const r=await fetch('/api/import/commit',{method:'POST',headers:hdr(),body:JSON.stringify({...p,hash:impHash})});const j=await r.json();
    if(!r.ok){$('imperr').textContent=errText(j);if(r.status===409)impReset();return}
    toast(`Imported ${j.patients_new} patients, ${j.episodes_new} treatments and ${j.visits_new} visits.`);impReset();
    IMP_KINDS.forEach(k=>{$('imp-'+k).value=''});dash=null;loadImportHistory();IMP_KINDS.forEach(k=>{$('impg-'+k).value=''});$('impgen').classList.add('hidden');$('imp-notes').value=''}
  catch{$('imperr').textContent='Network error. Nothing was lost: preview again before importing.'}finally{$('imp-commit').disabled=false}};
async function loadImportHistory(){
  const card=$('importcard');card.classList.toggle('hidden',!can('import.run'));if(!can('import.run'))return;
  try{const r=await fetch('/api/import/batches',{headers:hdr()});const j=await r.json();if(!r.ok){$('imperr').textContent=errText(j);return}
    const box=$('imphist');box.replaceChildren();if(!j.length)box.append(el('div','empty','No imports yet.'));
    j.forEach(b=>{const row=el('div','fu'),who=el('div','who'),act=el('div','act');
      who.append(el('span',null,`${b.created_at.slice(0,10)} · ${b.counts.patients} patients, ${b.counts.treatments} treatments, ${b.counts.visits} visits`),
        el('div','sub2',`${b.by} · ${b.files.join(', ')}${b.status==='undone'?' · undone '+(b.undone_at||'').slice(0,10):''}`));
      if(b.status==='undone')act.append(badge('undone','unknown'));
      else if(b.can_undo){const u=el('button','ghost','Undo');u.type='button';u.onclick=async()=>{
          if(!confirm('Undo this import? The patients, treatments and visits it created are removed. This only works while nothing has been added to them.'))return;
          const x=await fetch(`/api/import/batches/${b.batch_id}/undo`,{method:'POST',headers:hdr()});const jj=await x.json();
          if(!x.ok){$('imperr').textContent=errText(jj);return}toast('Import undone.');dash=null;loadImportHistory()};act.append(u)}
      else act.append(el('span','sub2','Cannot undo: '+Object.entries(b.blockers).map(([k,n])=>`${n} ${k}`).join(', ')+' added since'));
      row.append(who,act);box.append(row)})}
  catch{$('imperr').textContent='Network error.'}}
