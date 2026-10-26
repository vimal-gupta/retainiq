// Shared helpers, request headers and tab switching. Plain scripts share one global scope and load in the order listed in index.html.
const $=id=>document.getElementById(id), code=$('code');
let CSRF=null;
code.onchange=()=>initSession();                       // demo mode only: the shared-code box
// Cookies ride along automatically; state-changing requests also carry the per-session CSRF token.
const hdr=()=>{const h={'Content-Type':'application/json'};if(CSRF)h['X-CSRF-Token']=CSRF;if(code.value)h['X-Access-Code']=code.value;return h};
const uuid=()=>crypto.randomUUID?crypto.randomUUID():'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,c=>{const r=crypto.getRandomValues(new Uint8Array(1))[0]&15;return (c=='x'?r:(r&3|8)).toString(16)});
function errText(j){const d=j&&j.detail;return typeof d==='string'?d:(d&&d.message)||'Something went wrong.'}

/* tabs */
const TABS=['dash','ask','entry','patients','settings','admin'], CLINIC_TABS=['dash','ask','entry','patients','settings'];
function showTab(t){for(const u of TABS){$('t-'+u).classList.toggle('on',u===t);$('s-'+u).classList.toggle('on',u===t)}if(t==='dash')maybeLoadDash();if(t==='settings')loadSettings();if(t==='admin')loadAdmin();if(t==='entry')loadTreatments();hideTip()}
for(const t of TABS)$('t-'+t).onclick=()=>showTab(t);
