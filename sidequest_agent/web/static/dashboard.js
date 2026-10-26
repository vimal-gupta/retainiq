/* ---- Dashboard ---- */
const NS='http://www.w3.org/2000/svg', fmtN=n=>Number(n).toLocaleString('en-IN');
function svg(tag,attrs,parent){const e=document.createElementNS(NS,tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(parent)parent.append(e);return e}
const compactN=n=>n>=1e7?+(n/1e7).toFixed(1)+'Cr':n>=1e5?+(n/1e5).toFixed(1)+'L':n>=1e3?+(n/1e3).toFixed(1)+'K':String(n);
const compactR=p=>'₹'+compactN(Math.round(p/100));
const monthName=m=>new Date(Date.UTC(+m.slice(0,4),+m.slice(5,7)-1,1)).toLocaleString('en',{month:'short',timeZone:'UTC'});
let dash=null, dashAt=0, range=12; const cards=[];

/* tooltip: one element; values lead, labels follow; same content on hover and keyboard focus */
const tip=$('tip');
function showTip(lines,x,y){tip.replaceChildren();const b=el('b',null,lines[0]);tip.append(b);for(const l of lines.slice(1))tip.append(el('span',null,l),el('br'));
  tip.classList.remove('hidden');const r=tip.getBoundingClientRect();
  tip.style.left=Math.max(8,Math.min(x+12,innerWidth-r.width-8))+'px';tip.style.top=Math.max(8,Math.min(y+12,innerHeight-r.height-8))+'px'}
function hideTip(){tip.classList.add('hidden')}
function bindTip(hit,lift,lines){
  hit.addEventListener('pointermove',e=>{lift&&lift.classList.add('lift');showTip(lines,e.clientX,e.clientY)});
  hit.addEventListener('pointerleave',()=>{lift&&lift.classList.remove('lift');hideTip()});
  hit.addEventListener('focus',()=>{lift&&lift.classList.add('lift');const r=hit.getBoundingClientRect();showTip(lines,r.left+r.width/2,r.top)});
  hit.addEventListener('blur',()=>{lift&&lift.classList.remove('lift');hideTip()})}

/* chart card: title, caption, table-view twin. render(host) draws the chart; table() returns {cols,rows} */
function figure({title,caption,legend,render,table,cls}){
  const f=el('section','fig '+(cls||'')),h=el('header'),t=el('h2',null,title),tg=el('button','tg','Table');tg.type='button';tg.setAttribute('aria-pressed','false');
  h.append(t,tg);f.append(h);if(caption)f.append(el('div','cap',caption));
  let lg=null;if(legend){lg=el('div','legend');legend.forEach(([c,l])=>{const i=el('i');i.style.background=c;const s=el('span');s.append(i,l);lg.append(s)});f.append(lg)}
  const host=el('div');f.append(host);let asTable=false;
  const card={el:f,draw(){host.replaceChildren();hideTip();if(asTable){const {cols,rows}=table(),tb=el('table','dt'),th=el('thead'),tr=el('tr');
      cols.forEach(c=>tr.append(el('th',null,c)));th.append(tr);tb.append(th);const body=el('tbody');
      rows.forEach(r=>{const x=el('tr');r.forEach(c=>x.append(el('td',null,c)));body.append(x)});tb.append(body);host.append(tb)}else render(host)}};
  tg.onclick=()=>{asTable=!asTable;tg.textContent=asTable?'Chart':'Table';tg.setAttribute('aria-pressed',String(asTable));card.draw()};
  cards.push(card);return card}

/* column chart: <=24px bars, 4px rounded data-end, square at baseline, hairline solid grid, selective labels (peak + latest) */
function colChart(host,{items,fmt,unitLabel}){
  const W=Math.max(host.clientWidth,260),H=232,m={l:42,r:8,t:18,b:42},iw=W-m.l-m.r,ih=H-m.t-m.b,n=items.length;
  const top=Math.max(...items.map(i=>i.value),1),step=Math.pow(10,Math.floor(Math.log10(top/4))),nice=[1,2,2.5,5,10].map(k=>k*step).find(k=>k*4>=top)||step*10,max=nice*4;
  const root=svg('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':unitLabel+' by month'},host);
  for(let i=0;i<=4;i++){const y=m.t+ih-ih*i/4;svg('line',{x1:m.l,x2:W-m.r,y1:y,y2:y,stroke:i?'var(--grid)':'var(--axis)','stroke-width':1},root);
    const tx=svg('text',{x:m.l-6,y:y+4,'text-anchor':'end','font-size':11,fill:'var(--tick)'},root);tx.textContent=unitLabel==='Revenue'?compactR(max*i/4):compactN(max*i/4)}  // revenue values are paise
  const band=iw/n,bw=Math.min(24,band*.62),peak=items.reduce((a,b,i)=>b.value>items[a].value?i:a,0),skip=band<30?2:1;
  items.forEach((it,i)=>{const x=m.l+band*i+(band-bw)/2,hgt=it.value/max*ih,y=m.t+ih-hgt,r=Math.min(4,hgt/2),base=m.t+ih;
    const bar=svg('path',{d:hgt>0?`M${x},${base}V${y+r}Q${x},${y} ${x+r},${y}H${x+bw-r}Q${x+bw},${y} ${x+bw},${y+r}V${base}Z`:'',fill:'var(--series-1)'},root);
    if(it.value>0&&(i===peak||i===n-1)){const lb=svg('text',{x:x+bw/2,y:y-5,'text-anchor':i===n-1&&i!==peak&&band<30?'end':'middle','font-size':11,fill:'var(--fg)'},root);lb.textContent=fmt(it.value)}
    if(i%skip===(n-1)%skip){const mx=m.l+band*i+band/2,t1=svg('text',{x:mx,y:H-m.b+16,'text-anchor':'middle','font-size':11,fill:'var(--tick)'},root);t1.textContent=monthName(it.month);
      if(it.month.endsWith('-01')||i===0){const t2=svg('text',{x:mx,y:H-m.b+30,'text-anchor':'middle','font-size':11,fill:'var(--tick)'},root);t2.textContent=it.month.slice(0,4)}}
    const hit=svg('rect',{x:m.l+band*i,y:m.t,width:band,height:ih+2,class:'hit',fill:'transparent',tabindex:0,role:'img','aria-label':`${monthName(it.month)} ${it.month.slice(0,4)}: ${it.tip}`},root);
    bindTip(hit,bar,[it.tip,monthName(it.month)+' '+it.month.slice(0,4)])})}

/* stacked horizontal bar: ordinal ramp, 2px surface gaps, inline label only where it fits, value at the tip */
const RISK=[['low','var(--ord-low)','var(--ord-low-ink)','Low'],['medium','var(--ord-mid)','var(--ord-mid-ink)','Medium'],['high','var(--ord-high)','var(--ord-high-ink)','High']];
const TIER_LABEL={high:'High value',medium:'Medium value',low:'Low value'};
function stackChart(host,{rows}){
  const W=Math.max(host.clientWidth,280),narrow=W<420,lw=narrow?60:96,m={l:lw,r:40},rowH=40,H=rows.length*rowH+8,iw=W-m.l-m.r,max=Math.max(...rows.map(r=>r.total),1);
  const root=svg('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':'Patients by value tier and lapse risk'},host);
  svg('line',{x1:m.l,x2:m.l,y1:0,y2:H,stroke:'var(--axis)','stroke-width':1},root);
  rows.forEach((r,i)=>{const y=i*rowH+8,bh=24,lt=svg('text',{x:m.l-8,y:y+bh/2+4,'text-anchor':'end','font-size':12,fill:'var(--fg)'},root);lt.textContent=narrow?r.tier[0].toUpperCase()+r.tier.slice(1):TIER_LABEL[r.tier];  // short labels on phones; the title says "by value tier"
    const segs=RISK.map(([k,c,ink,lab])=>({k,c,ink,lab,v:r[k]})).filter(s=>s.v>0);let x=m.l;
    segs.forEach((sg,j)=>{const w=sg.v/max*iw,last=j===segs.length-1,gap=last?0:2,wd=Math.max(w-gap,1),rr=4;
      const bar=svg('path',{d:last?`M${x},${y}H${x+wd-rr}Q${x+wd},${y} ${x+wd},${y+rr}V${y+bh-rr}Q${x+wd},${y+bh} ${x+wd-rr},${y+bh}H${x}Z`:`M${x},${y}h${wd}v${bh}h${-wd}Z`,fill:sg.c},root);
      const txt=String(sg.v);if(wd>=txt.length*7+14){const tx=svg('text',{x:x+wd/2,y:y+bh/2+4,'text-anchor':'middle','font-size':11,fill:sg.ink},root);tx.textContent=txt}
      const hit=svg('rect',{x:x-(j?1:0),y:y-6,width:w+1,height:bh+12,class:'hit',fill:'transparent',tabindex:0,role:'img','aria-label':`${TIER_LABEL[r.tier]}, ${sg.lab} lapse risk: ${sg.v} patients`},root);
      bindTip(hit,bar,[`${fmtN(sg.v)} patients`,`${TIER_LABEL[r.tier]} · ${sg.lab.toLowerCase()} lapse risk`,`${Math.round(sg.v/r.total*100)}% of this tier`]);x+=w});
    const tot=svg('text',{x:x+6,y:y+bh/2+4,'font-size':12,fill:'var(--tick)'},root);tot.textContent=fmtN(r.total)})}

function tile(label,value,sub,hero){const t=el('div','tile'+(hero?' hero':''));t.append(el('div','l',label),el('div','v',value),el('div','s',sub));return t}
function listCard(title,caption,items,row,empty){const f=el('section','fig'),h=el('header');h.append(el('h2',null,title));f.append(h);if(caption)f.append(el('div','cap',caption));
  const box=el('div','rows');if(!items.length)box.append(el('div','empty',empty));
  items.forEach(i=>{const b=el('button','row');b.type='button';const [l,r]=row(i);b.append(el('span','n',l),el('span','r',r));b.onclick=()=>openProfile(i.patient_id);box.append(b)});f.append(box);return f}
const dayDiff=(a,b)=>Math.round((Date.UTC(...a.split('-').map((x,i)=>i==1?x-1:+x))-Date.UTC(...b.split('-').map((x,i)=>i==1?x-1:+x)))/864e5);
const dowDate=(d,t)=>{const dt=new Date(Date.UTC(+d.slice(0,4),+d.slice(5,7)-1,+d.slice(8,10)));return dt.toLocaleString('en',{weekday:'short',day:'numeric',month:'short',timeZone:'UTC'})+(t?' '+t:'')};
