/* ---- Platform admin console: master data only; no clinic data is reachable with an admin code ---- */
async function adminApi(path,method,body){
  const r=await fetch(path,{method:method||'GET',headers:hdr(),body:body?JSON.stringify(body):undefined});const j=await r.json();
  if(!r.ok)throw new Error(typeof j.detail==='string'?j.detail:(j.detail&&j.detail.message)||'Something went wrong.');return j}
async function adminAct(path,body,okMsg){
  $('aderr')&&($('aderr').textContent='');
  try{const j=await adminApi(path,'POST',body);toast(typeof okMsg==='function'?okMsg(j):okMsg);await loadAdmin()}
  catch(e){const x=$('aderr');if(x)x.textContent=e.message}}
async function loadAdmin(){
  const box=$('adminbody');if(!ROLE||!can('platform.admin'))return;
  let ov,log;try{[ov,log]=await Promise.all([adminApi('/api/admin/overview'),adminApi('/api/admin/audit?limit=20')])}
  catch(e){box.replaceChildren(el('div','msg err',e.message));return}
  const parts=[];
  const cats=el('div','card');cats.append(el('h2',null,'Categories and master treatments'),
    el('div','meta','Changes apply to every clinic of the category straight away. Clinics can retire what they do not need. Retiring a master treatment does not remove it from clinics that already have it.'));
  ov.categories.forEach(k=>{const blk=el('div','sub');blk.append(el('b',null,`${k.label} (${k.key}) · ${k.clinics} clinic${k.clinics===1?'':'s'}`));
    const list=el('div','rows');
    k.treatments.forEach(t=>{const row=el('div','fu'),w=el('div','who');w.append(el('span',null,t.name));if(!t.active)w.append(' ',el('span','sub2','(retired)'));
      const act=el('div','act'),b=el('button','ghost',t.active?'Retire':'Restore');b.type='button';
      b.onclick=()=>t.active?adminAct('/api/admin/master-treatments/retire',{category:k.key,name:t.name},'Retired for new clinics.')
                            :adminAct('/api/admin/master-treatments',{category:k.key,name:t.name},j=>`Restored; offered to ${j.clinics_updated} clinic(s).`);
      const rb=el('button','ghost','Rename');rb.type='button';
      rb.onclick=()=>{const nn=prompt(`Rename "${t.name}" for every clinic that uses it to:`,t.name);if(nn&&nn.trim()&&nn.trim()!==t.name)
        adminAct('/api/admin/master-treatments/rename',{category:k.key,name:t.name,new_name:nn.trim()},j=>`Renamed: ${j.clinics_updated} clinic(s) updated${j.clinics_skipped?`, ${j.clinics_skipped} skipped (name already used)`:''}. Update the seed file too.`)};
      act.append(rb,b);row.append(w,act);list.append(row)});blk.append(list);
    const add=el('div','row'),lab=el('label',null,'Add a treatment'),inp=el('input');inp.maxLength=60;inp.placeholder='e.g. Night guard';lab.append(inp);
    const wrap=el('span');wrap.style.alignSelf='end';const ab=el('button',null,'Add');ab.type='button';wrap.append(ab);add.append(lab,wrap);
    const go=()=>{const n=inp.value.trim();if(n)adminAct('/api/admin/master-treatments',{category:k.key,name:n},j=>`Added; offered to ${j.clinics_updated} clinic(s).`)};
    ab.onclick=go;inp.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();go()}};blk.append(add);cats.append(blk)});
  const nk=el('div','row'),kl=el('label',null,'New category key'),ki=el('input');ki.maxLength=31;ki.placeholder='e.g. orthodontics';kl.append(ki);
  const ll=el('label',null,'Label'),li=el('input');li.maxLength=40;li.placeholder='e.g. Orthodontics';ll.append(li);nk.append(kl,ll);
  const nb=el('button','ghost','Add category');nb.type='button';nb.onclick=()=>{if(ki.value.trim()&&li.value.trim())adminAct('/api/admin/categories',{key:ki.value.trim(),label:li.value.trim()},'Category added.')};
  const werr=el('div','warn');werr.id='aderr';cats.append(nk,nb,werr);parts.push(cats);

  const cl=el('div','card');cl.append(el('h2',null,'Clinics'));const cbox=el('div','rows');
  ov.clinics.forEach(c=>{const row=el('div','fu'),w=el('div','who');w.append(el('span',null,c.name),el('div','sub2',`${c.slug} · ${c.active_treatments} active treatments`));
    const act=el('div','act'),sel=el('select');sel.style.width='auto';ov.categories.forEach(k=>{const o=el('option',null,k.label);o.value=k.key;sel.append(o)});sel.value=c.category;
    const b=el('button','ghost','Change');b.type='button';
    b.onclick=()=>{if(sel.value===c.category)return;if(confirm(`Move ${c.name} to ${sel.selectedOptions[0].text}? The new category's treatments are added; existing entries stay.`))
      adminAct(`/api/admin/clinics/${encodeURIComponent(c.slug)}/category`,{category:sel.value},j=>`${c.name}: ${j.from} → ${j.to}`);else sel.value=c.category};
    act.append(sel,b);row.append(w,act);cbox.append(row)});
  const nc=el('div','sub');nc.append(el('b',null,'Onboard a clinic'),el('div','meta','Creates the clinic with its category\'s treatments and its first owner, who gets a one-time temporary password. The clinic is usable straight away.'));
  const field=(label,ph,max,type)=>{const l=el('label',null,label),i=el('input');i.maxLength=max;i.placeholder=ph;i.autocomplete='off';if(type)i.type=type;l.append(i);return [l,i]};
  const [lSlug,iSlug]=field('Short name (slug)','e.g. brightsmile',40),[lName,iName]=field('Clinic name','e.g. Bright Smile Dental',100),
        [lMail,iMail]=field('Owner email','owner@clinic.example',254,'email'),[lOwn,iOwn]=field('Owner full name','e.g. Bea Owner',100),[lTz,iTz]=field('Time zone','Asia/Kolkata',60);iTz.value='Asia/Kolkata';
  const lCat=el('label',null,'Category'),sCat=el('select');ov.categories.forEach(k=>{const o=el('option',null,k.label);o.value=k.key;sCat.append(o)});lCat.append(sCat);
  const r1=el('div','row'),r2=el('div','row'),r3=el('div','row');r1.append(lSlug,lName);r2.append(lCat,lTz);r3.append(lMail,lOwn);
  const obtn=el('button',null,'Create clinic and owner');obtn.type='button';
  obtn.onclick=async()=>{const err=$('aderr');if(err)err.textContent='';obtn.disabled=true;
    try{const j=await adminApi('/api/admin/clinics','POST',{slug:iSlug.value.trim(),name:iName.value.trim(),category:sCat.value,owner_email:iMail.value.trim(),owner_name:iOwn.value.trim(),timezone:iTz.value.trim()||'Asia/Kolkata'});
      if(j.temp_password)showTemp(iOwn.value.trim()||j.owner_email,j.temp_password);else toast(`${j.name} created. ${j.owner_email} already has an account, so their password is unchanged.`);
      await loadAdmin()}catch(e){if(err)err.textContent=e.message}finally{obtn.disabled=false}};
  nc.append(r1,r2,r3,obtn);cl.append(cbox,nc);parts.push(cl);

  const au=el('div','card');au.append(el('h2',null,'Recent changes'));
  if(!log.length)au.append(el('div','empty','No changes yet.'));
  const lb=el('div','rows');log.forEach(e=>{const row=el('div','fu'),w=el('div','who');w.append(el('span',null,`${e.action} · ${e.target}`),
      el('div','sub2',Object.entries(e.detail||{}).map(([k,v])=>`${k}: ${v}`).join(' · ')));
    row.append(w,el('span','sub2',`${e.actor} · ${new Date(e.at*1000).toLocaleString()}`));lb.append(row)});au.append(lb);parts.push(au);
  box.replaceChildren(...parts)}
