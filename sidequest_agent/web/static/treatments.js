/* ---- Treatments: the clinic's own list drives every treatment dropdown ---- */
let TREAT=[];
async function loadTreatments(){
  if(!ROLE||!can('treatments.list'))return;
  try{const r=await fetch('/api/treatments',{headers:hdr()});if(!r.ok)return;const j=await r.json();
    TREAT=j.treatments;const sel=$('f-treatment'),cur=sel.value;     // [{id,name,...}]: the form works with ids, names are display only
    sel.replaceChildren(...[['','Choose a treatment…'],...TREAT.map(t=>[String(t.id),t.name])].map(([v,t])=>{const o=el('option',null,t);o.value=v;return o}));
    sel.value=TREAT.some(t=>String(t.id)===cur)?cur:'';$('tlabel').textContent='Treatment'+(j.label?' — '+j.label+' clinic':'')}catch{}}

async function loadSettings(){
  if(!ROLE)return;
  loadTeam();loadImportHistory();if(!can('clinic.catalog'))return;
  try{const r=await fetch('/api/treatments?all=true',{headers:hdr()});const j=await r.json();
    if(!r.ok){$('sterr').textContent=errText(j);return}
    $('sthead').textContent=`${j.label} clinic — treatments`;$('stmeta').textContent=`Category: ${j.label}. ${j.treatments.filter(t=>t.active).length} active.`;
    const box=$('treatlist');box.replaceChildren();
    j.treatments.forEach(t=>{const row=el('div','fu'),who=el('div','who');who.append(el('span',null,t.name));
      if(!t.active)who.append(' ',el('span','sub2','(retired)'));
      const act=el('div','act');act.append(el('span','sub2',{standard:'standard',default:'standard',existing:'in use',custom:'added by you'}[t.source]||t.source));
      const b=el('button','ghost',t.active?'Retire':'Restore');b.type='button';b.onclick=()=>treatmentChange(t.active?'treatment_retire':'treatment_add',t.name);act.append(b);
      row.append(who,act);box.append(row)});
    $('sterr').textContent=''}catch{$('sterr').textContent='Network error.'}}
async function treatmentChange(kind,name){
  $('sterr').textContent='';
  try{const r=await fetch('/api/commit',{method:'POST',headers:hdr(),body:JSON.stringify({proposal_id:uuid(),kind,fields:{name}})});const j=await r.json();
    if(!r.ok){const d=j.detail,e=d&&d.errors?Object.values(d.errors).join('; '):'';$('sterr').textContent=errText(j)+(e?' '+e:'');return}
    toast(j.summary);$('newtreat').value='';await loadSettings();loadTreatments()}
  catch{$('sterr').textContent='Network error. Saving again is safe.'}}
$('addtreat').onclick=()=>{const n=$('newtreat').value.trim();if(n)treatmentChange('treatment_add',n)};
$('newtreat').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();$('addtreat').click()}};
