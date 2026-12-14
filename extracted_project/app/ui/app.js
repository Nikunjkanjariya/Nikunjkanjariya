"use strict";
const $=id=>document.getElementById(id);
const fmt=n=>Number(n).toLocaleString("en-IN");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const attr=esc;
const fromUtc=n=>n?new Date(n).toISOString().replace("T"," ").replace("Z"," UTC"):"—";
const shortTime=n=>n?new Date(n).toISOString().slice(11,23):"—";
const pages={annunciator:["OPERATIONS","Alarm inbox"],commands:["SIMULATED EQUIPMENT","Command desk"],pair:["STATION AVAILABILITY","Main and standby"],diagram:["STATION OVERVIEW","Single-line drawings"],points:["ENGINEERING","Point register"],alarms:["ENGINEERING","Alarm definitions"],events:["OPERATIONS","Event history"],server:["COMMUNICATIONS","Station server"]};
const ST={model:null,points:[],byId:new Map(),page:"diagram",draw:"Wnd-1.Mim-6",zoom:1,live:{watch:[],samples:{}},filter:"",ied:"",level:"",kind:"",pageNo:0,subset:null,point:null,bench:null,events:[],drawVersion:0,available:true};
const numRow=65;
async function api(path,body){
  const opts={cache:"no-store"};
  if(body!==undefined){opts.method="POST";opts.headers={"Content-Type":"application/json","X-Station-Session":ST.model.csrf};opts.body=JSON.stringify(body);}
  const r=await fetch(path,opts);const j=await r.json();
  if(!r.ok){if(r.status===401){ST.actor={role:"viewer"};accountButton();}throw Error(j.error||("HTTP "+r.status));}return j;
}
function note(s){$("message").hidden=!s;$("message").textContent=s||"";}
function button(id,title,cls=""){return '<button class="button '+cls+'" id="'+id+'">'+esc(title)+'</button>';}
function safeAction(fn){return async e=>{try{note("");await fn(e);}catch(err){note(err.message||String(err));}};}
function click(id,fn){const el=$(id);if(el)el.onclick=safeAction(fn);}
function pill(value,cls="neutral"){return '<span class="pill '+cls+'">'+esc(value)+'</span>';}
function options(vals,current,first){return '<option value="">'+esc(first)+'</option>'+vals.map(v=>'<option value="'+attr(v)+'" '+(v===current?"selected":"")+'>'+esc(v)+'</option>').join("");}
function table(headers,rows){return '<table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join("")+'</tr></thead><tbody>'+rows+'</tbody></table>';}
function pair(k,v,mono=false){return "<dt>"+esc(k)+'</dt><dd class="'+(mono?"ref":"")+'">'+esc(v||"—")+"</dd>";}
function confirmAct(title,text,action){$("confirmTitle").textContent=title;$("confirmBody").textContent=text;$("confirm").showModal();$("proceed").onclick=safeAction(async()=>{$("confirm").close();await action();});}
$("cancel").onclick=()=>$("confirm").close();
$("closeDetail").onclick=()=>$("detail").close();
$("detail").addEventListener("close",()=>ST.point=null);
function nav(k,keep=false){
  if(!pages[k])return;
  ST.page=k;note("");document.querySelectorAll(".nav").forEach(el=>el.classList.toggle("selected",el.dataset.page===k));
  $("eyebrow").textContent=pages[k][0];$("title").textContent=pages[k][1];$("headAction").innerHTML="";
  if(!keep){ST.filter="";ST.ied="";ST.level="";ST.kind="";ST.pageNo=0;ST.subset=null;}
  if(k==="annunciator")alarmInbox();if(k==="commands")commandDesk();if(k==="pair")pairPage();if(k==="diagram")diagram();if(k==="points"||k==="alarms")register();if(k==="server")server();if(k==="events")events();
}
document.querySelectorAll(".nav").forEach(el=>el.onclick=()=>nav(el.dataset.page));
function stat(n,label){return '<div class="kpi"><b>'+fmt(n)+'</b><span>'+esc(label)+'</span></div>';}
function stateBadge(){
 const live=ST.live;let text=ST.available?(live.running?"Acquiring · "+live.watch.length+" watched":"Acquisition stopped"):"Server disconnected";
 if(ST.available&&live.pair){const p=live.pair;text=(p.demo?"FAT · ":"")+p.role+" · "+p.state;}
 $("alarmCount").textContent=live.alarms?.unack?String(live.alarms.unack):"";
 $("status").textContent=text;$("dot").className="dot "+(!ST.available?"off":live.pair?.active?"on":"");
}
function selDrawing(){return ST.model.mimics.find(m=>m.id===ST.draw);}
function monitorLabel(p,s){
 if(!ST.available||!s||s.status!=="MMS read" || (s.q&3)!==0 || (s.q&128))return "Unknown";
 const k=p.read?.kind;
 if(k==="DPS")return ["Intermediate","OFF","ON","Bad state"][s.value]??String(s.value);
 if(k==="SPS")return s.value?"1 · Set":"0 · Reset";
 if(k==="MV")return Number(s.value).toLocaleString("en-IN",{maximumSignificantDigits:8});
 return String(s.value);
}
function clockLabel(flags){
 if(flags==null)return "—";
 const names=[];
 if(flags&64)names.push("clock failure");
 if(flags&32)names.push("not synchronized");
 if(!names.length)names.push("synchronization flag clear");
 return "0x"+flags.toString(16).padStart(2,"0")+" · "+names.join(" · ");
}
function qClass(s){return !s?"neutral":(s.q&3)||(s.q&128)?"bad":s.q?"pending":"";}
function setDrawScale(){
 const box=$("drawingbox"),svg=box?.querySelector("svg");if(!svg||!box.clientWidth||!box.clientHeight)return;
 const v=svg.viewBox.baseVal;const fit=Math.min(box.clientWidth/v.width,box.clientHeight/v.height);
 svg.style.width=(fit*v.width*ST.zoom)+"px";svg.style.height=(fit*v.height*ST.zoom)+"px";
 $("zoomval").textContent=Math.round(ST.zoom*100)+"%";
}
function overlay(){
 const box=$("drawingbox");if(!box)return;
 box.querySelectorAll("[data-marker]").forEach(g=>{
   const n=Number(g.dataset.point),p=ST.byId.get(n),s=ST.live.samples[n],text=g.querySelector("text"),circle=g.querySelector("circle");if(!text||!circle||!p)return;
   const fresh=ST.available&&s&&s.status==="MMS read"&&s.q===0&&["SPS","DPS"].includes(p.read?.kind);
   text.textContent=fresh?(p.read.kind==="SPS"?(s.value?"1":"0"):["~","0","1","!"][s.value]):"?";
   circle.setAttribute("fill",fresh?"#d5ece4":"#f8faf8");circle.setAttribute("stroke",fresh?"#167464":"#627886");
 });
}
function diagram(){
 const m=ST.model;
 $("body").innerHTML='<div class="kpis">'+stat(m.total,"PACiS points")+stat(m.mimics.length,"Archived screens")+stat(m.surveyCount,"Surveyed devices")+'</div>'+
 '<section class="panel"><div class="bar"><label><span class="smallcaps">DRAWING</span> <select id="drawingSel" aria-label="Select drawing">'+m.mimics.map(v=>'<option value="'+attr(v.id)+'" '+(v.id===ST.draw?"selected":"")+'>'+esc(v.title)+'</option>').join("")+'</select></label><div class="zoom"><button id="zoomout" class="iconbtn" aria-label="Zoom out">−</button><span id="zoomval">100%</span><button id="zoomin" class="iconbtn" aria-label="Zoom in">+</button>'+button("fit","Fit")+button("fullDiagram","Full screen")+'</div></div><div class="drawingbox" id="drawingbox" aria-label="Station drawing"></div><div class="viewnote"><span class="legend">?</span> Unknown status. Select a marked symbol to inspect its source. Drawing colours identify geometry.</div></section><div class="sectionhead"><div><strong id="viewtitle"></strong><div class="small" id="oldview"></div></div>'+button("viewPoints","View drawing points")+'</div>';
 $("drawingSel").onchange=e=>{ST.draw=e.target.value;ST.zoom=1;loadDrawing();};
 click("zoomout",()=>{ST.zoom=Math.max(.5,ST.zoom/1.35);setDrawScale();});click("zoomin",()=>{ST.zoom=Math.min(6,ST.zoom*1.35);setDrawScale();});
 click("fullDiagram",async()=>{const panel=$("drawingbox").closest(".panel");
   if(document.fullscreenElement)await document.exitFullscreen();
   else if(panel.requestFullscreen)await panel.requestFullscreen();
   else{panel.classList.toggle("largeDrawing");setDrawScale();}
 });
 click("fit",()=>{ST.zoom=1;setDrawScale();$("drawingbox").scrollTo(0,0);});
 click("viewPoints",()=>{ST.subset=new Set(selDrawing().refs);ST.filter="";ST.pageNo=0;nav("points",true);});
 loadDrawing();
}
async function loadDrawing(){
 const v=selDrawing(),version=++ST.drawVersion,box=$("drawingbox");$("viewtitle").textContent=v.title;
 $("oldview").textContent=(v.title!==v.old?"Archive label: "+v.old+" · ":"")+fmt(v.refs.length)+" linked point IDs";
 $("viewPoints").disabled=!v.refs.length;
 if(!v.geometry){box.innerHTML='<div class="empty">This archive page is a PACiS runtime component. Use the point register, alarm definitions or event history in the navigation.</div>';return;}
 try{
   const r=await fetch("/drawing/"+encodeURIComponent(v.id));if(!r.ok)throw Error("Drawing could not be opened");
   const doc=new DOMParser().parseFromString(await r.text(),"image/svg+xml");if(doc.querySelector("parsererror"))throw Error("Drawing conversion error");
   if(version!==ST.drawVersion||ST.page!=="diagram")return;box.replaceChildren(document.importNode(doc.documentElement,true));
   box.scrollTo(0,0);setDrawScale();overlay();
   box.onclick=e=>{const target=e.target.closest("[data-point]");if(target)showPoint(Number(target.dataset.point));};
 }catch(e){note(e.message);}
}
window.addEventListener("resize",setDrawScale);document.addEventListener("fullscreenchange",()=>{if($("fullDiagram"))$("fullDiagram").textContent=document.fullscreenElement?"Exit full screen":"Full screen";setDrawScale();});
function register(){
 const alarm=ST.page==="alarms";const m=ST.model;const vals=[...new Set(ST.points.map(p=>p.level))].sort();
 $("headAction").innerHTML=alarm?pill(fmt(m.ruleCount)+" archived rules",""):'<a class="button" href="/api/export/points" download>Export point CSV</a>';
 $("body").innerHTML='<section class="panel"><div class="filters"><input id="search" type="search" placeholder="Search label, bay, IED or IEC reference" aria-label="Search points" value="'+attr(ST.filter)+'"><select id="levelSel" aria-label="Voltage or area">'+options(vals,ST.level,"All station areas")+'</select><select id="iedSel" aria-label="IED">'+options(Object.keys(m.devices).sort(),ST.ied,"All IEDs")+'</select><select id="kindSel" aria-label="Point category">'+options(["Read mapping","Control reference","Unaddressed","Watch list"],ST.kind,"All point types")+'</select></div>'+ (ST.subset?'<div class="sourcefoot">Filtered to drawing · '+esc(selDrawing().title)+' <button class="pointbutton" id="clearSubset">Show all</button></div>':'')+'<div class="tablewrap" id="registerGrid"></div><div class="pagenav"><span id="resultCount"></span><div class="actions">'+button("prev","Previous")+button("next","Next")+'</div></div></section>';
 $("search").oninput=e=>{ST.filter=e.target.value;ST.pageNo=0;fillRegister();};
 [["levelSel","level"],["iedSel","ied"],["kindSel","kind"]].forEach(([id,key])=>{$(id).onchange=e=>{ST[key]=e.target.value;ST.pageNo=0;fillRegister();};});
 click("clearSubset",()=>{ST.subset=null;register();});click("prev",()=>{ST.pageNo--;fillRegister();});click("next",()=>{ST.pageNo++;fillRegister();});
 fillRegister();
}
function fillRegister(){
 const alarm=ST.page==="alarms",q=ST.filter.toLowerCase().trim().split(/\s+/).filter(Boolean);
 const res=ST.points.filter(p=>(!ST.subset||ST.subset.has(p.n))&&(!alarm||p.rules.length)&&(!ST.ied||p.ied===ST.ied)&&(!ST.level||p.level===ST.level)&&
 (!ST.kind||(ST.kind==="Read mapping"&&p.read)||(ST.kind==="Control reference"&&p.fc==="CO")||(ST.kind==="Unaddressed"&&!p.fc)||(ST.kind==="Watch list"&&ST.live.watch.includes(p.n)))&&q.every(word=>p.search.includes(word)));
 ST.pageNo=Math.min(Math.max(0,ST.pageNo),Math.max(0,Math.ceil(res.length/numRow)-1));const start=ST.pageNo*numRow;
 const html=res.slice(start,start+numRow).map(p=>{
  const s=ST.live.samples[p.n];const label='<td><button class="pointbutton">'+esc(p.label)+'</button><div class="rowsub">'+esc(p.level+" · "+p.bay)+'</div></td>';
  const info=alarm?'<td>'+p.rules.map(a=>esc(a.state||"Profile state")).join(", ")+'</td><td>'+p.rules.map(a=>esc(a.gravity||"—")).join(", ")+'</td><td>'+esc(p.profile)+'</td>':
     '<td>'+pill(p.fc||"—",p.fc==="CO"?"pending":"neutral")+'</td><td>'+esc(p.class)+'</td><td>'+esc(s?monitorLabel(p,s):p.read?"Unknown":"—")+(s?' <span>'+pill(ST.available?s.quality:"Disconnected",ST.available?qClass(s):"bad")+'</span>':'')+'</td>';
  return '<tr data-id="'+p.n+'">'+label+'<td>'+esc(p.ied)+'</td>'+info+'</tr>';
 }).join("");
 $("registerGrid").innerHTML=html?table(alarm?["Point / bay","IED","Alarm state","Gravity","Profile"]:["Point / bay","IED","FC","Source class","Value"],html):'<div class="empty">No points match these filters.</div>';
 $("resultCount").textContent=res.length?fmt(start+1)+"–"+fmt(Math.min(start+numRow,res.length))+" of "+fmt(res.length)+" points":"0 points";
 $("prev").disabled=ST.pageNo===0;$("next").disabled=start+numRow>=res.length;
 $("registerGrid").onclick=e=>{const tr=e.target.closest("tr[data-id]");if(tr)showPoint(Number(tr.dataset.id));};
}
function sampleBox(p){
 const s=ST.live.samples[p.n];if(!s)return '<b>Unknown</b><div class="small">No IED sample in this session.</div>';
 const retained=monitorLabel(p,s)==="Unknown"&&s.value!==null&&s.value!==undefined?' · Last received raw value '+esc(s.value):'';
 return '<b>'+esc(ST.available?monitorLabel(p,s):"Unknown")+'</b> '+pill(s.quality,qClass(s))+'<div class="small">'+esc(s.status)+retained+'<br>Source '+esc(fromUtc(s.sourceTime))+' · Clock flags '+esc(clockLabel(s.timeFlags))+'<br>Received '+esc(fromUtc(s.received))+'</div>';
}
function showPoint(n){
 const p=ST.byId.get(n);if(!p)return;ST.point=n;const s=p.read,watch=ST.live.watch.includes(n),device=ST.model.devices[p.ied];
 $("detailBody").innerHTML='<h2 class="detailtitle">'+esc(p.label)+'</h2><div class="small">'+esc(p.area)+'</div><div class="samplebox" id="sampleDetail">'+sampleBox(p)+'</div><dl class="dl">'+
 pair("Legacy label",p.old)+pair("IED",p.ied+" · "+(device.model||"PACiS project"))+pair("Address",p.address,true)+pair("Point class",p.class+" · "+p.kind)+
 (p.index!=="NotUsed"?pair("Source index",p.index):"")+(s?pair("Read attribute",s.ref+"."+s.leaf+" ["+s.fc+"]",true)+pair("Quality / time",s.q+" / "+s.t,true)+pair("Local mirror",p.mirror,true):"")+
 (p.unit?pair("PACiS display unit",p.unit):"")+pair("Report reference",p.report,true)+pair("Original point ID",p.id,true)+"</dl>"+
 (s?'<p class="small">Values are raw MMS readings. The PACiS unit is an engineering reference.</p>':'<p class="small">'+(p.fc==="CO"?"Archived control reference.":"Retained for engineering review.")+'</p>')+
 (p.rules.length?'<div class="rule"><h4>Archived alarm definitions</h4><dl class="dl">'+p.rules.map(a=>pair(a.state||"Profile","Gravity "+(a.gravity||"—")+" · delay "+(a.delay||"0")+" · "+a.profile)).join("")+'</dl></div>':'')+
 '<div class="actiongroup">'+(s?button("watchPoint",watch?"Remove from watch list":"Add to watch list","primary"):"")+button("pointHistory","Point history")+'</div>'+
 (s&&(!device.host||ST.live.running)?'<p class="small">'+esc(!device.host?"Endpoint missing or differs between sources. See Station server.":"Stop acquisition before editing the watch list.")+'</p>':"");
 if(p.command||ST.points.some(c=>c.command&&c.bay===p.bay)){
   const btn=document.createElement("button");btn.className="button";btn.textContent=p.command?"Open FAT command":"Show bay commands";
   btn.onclick=()=>{$("detail").close();nav("commands");if(p.command)openCommand(p.n);else{$("cmdSearch").value=p.bay;fillCommands();}};$("detailBody").querySelector(".actiongroup").append(btn);
 }
 if($("watchPoint")){$("watchPoint").disabled=ST.live.running||!device.host||!ST.live.pair?.active||ST.actor?.role!=="engineer";click("watchPoint",async()=>{ST.live=await api("/api/watch",{point:n,add:!watch});showPoint(n);});}
 click("pointHistory",()=>{$("detail").close();nav("events");loadEvents(n);});
 if(!$("detail").open)$("detail").showModal();
}
let eventGeneration=0;
function events(){
 $("headAction").innerHTML='<a class="button" href="/api/export/events" download>Export event CSV</a>';
 $("body").innerHTML='<section class="panel"><div class="panehead"><strong id="historyLabel">Recent events</strong><div class="actiongroup">'+button("allEvents","All events")+button("refreshEvents","Refresh")+'</div></div><div class="tablewrap" id="eventGrid"></div><div class="sourcefoot">Timestamps are UTC. History records changes observed by polling. A relay report or disturbance recorder is required to verify short transitions.</div></section>';
 let current=null;click("allEvents",()=>{current=null;loadEvents();});click("refreshEvents",()=>loadEvents(Number($("eventGrid").dataset.point)||current));loadEvents();
}
async function loadEvents(point=null){
 const run=++eventGeneration;
 try{
  const rows=await api("/api/events"+(point?"?point="+point:""));if(run!==eventGeneration||ST.page!=="events")return;
  $("eventGrid").dataset.point=point||"";$("historyLabel").textContent=point?ST.byId.get(point).label+" · Recent events":"Recent events · latest 250";
  $("eventGrid").innerHTML=rows.length?table(["Received UTC","Source UTC","Event","Point / detail","Value / quality"],rows.map(r=>
   '<tr><td>'+esc(fromUtc(r.received))+'</td><td>'+esc(fromUtc(r.sourceTime))+'</td><td>'+esc(r.category)+'</td><td><strong>'+esc(r.label)+'</strong><div>'+esc(r.detail)+'</div></td><td>'+esc(r.value??"—")+(r.q==null?"":" · 0x"+r.q.toString(16))+'</td></tr>').join("")):'<div class="empty">No events recorded for this point.</div>';
 }catch(e){note(e.message);}
}
function renderWatch(){
 if(!$("watchGrid"))return;const ids=ST.live.watch;
 $("watchGrid").innerHTML=ids.length?table(["Point","IED","Value","Quality / state"],ids.map(n=>{const p=ST.byId.get(n),s=ST.live.samples[n];return '<tr data-id="'+n+'"><td><button class="pointbutton">'+esc(p.label)+'</button></td><td>'+esc(p.ied)+'</td><td>'+esc(monitorLabel(p,s))+'</td><td>'+esc(s?s.quality+" · "+s.status:"Not acquired")+'</td></tr>';}).join("")):'<div class="empty">Add a point from the point register to monitor its IED.</div>';
 $("watchGrid").onclick=e=>{const tr=e.target.closest("tr[data-id]");if(tr)showPoint(Number(tr.dataset.id));};
}
function server(){
 const m=ST.model,l=ST.live;const mismatches=Object.entries(m.devices).filter(([,d])=>d.backupHost&&d.surveyHost&&d.backupHost!==d.surveyHost);
 $("body").innerHTML='<div class="servergrid"><section class="panel pad"><div class="panel-label">IEC 61850 / MMS</div><h2>Station data server</h2><p class="stateline">'+pill(l.mms?"Listening":"Unavailable",l.mms?"":"bad")+' <span class="ref">127.0.0.1:'+m.mmsPort+'</span></p><p>'+fmt(m.readable)+' typed monitoring objects in <code>KGSMONStation</code>. Values start with invalid and old-data quality. The separate <code>KGSMONBench</code> model supplies test signals.</p>'+
 (l.error?'<p class="warn">'+esc(l.error)+'</p>':'')+button("bench","Run MMS loopback test","primary")+'<div id="benchResult" class="benchresult"></div></section>'+
 '<section class="panel pad"><div class="panel-label">SOUTHBOUND READS</div><h2>IED acquisition</h2><p class="stateline">'+pill(l.running?"Polling":"Stopped",l.running?"":"pending")+' · '+l.watch.length+' watched</p><p>Only selected ST and MX objects are read. Each sample includes the IED value, quality and source timestamp. Source clock flags are retained.</p><div class="actiongroup">'+button("acquire",l.running?"Stop acquisition":"Start acquisition",l.running?"warn":"primary")+button("pick","Select points")+'</div></section>'+
 '<section class="panel full"><div class="panehead"><h3>Watched points</h3></div><div id="watchGrid" class="tablewrap"></div></section>'+
 '<section class="panel full pad"><div class="panel-label">PROJECT MIGRATION</div><h3>Source reconciliation</h3><dl class="dl">'+pair("Project backup",m.source,true)+pair("Addressed objects",fmt(m.counts.ST)+" ST · "+fmt(m.counts.MX)+" MX · "+fmt(m.counts.CO)+" CO")+pair("Unaddressed",fmt(m.counts.unaddressed)+" retained project entries")+pair("Legacy alarms",fmt(m.ruleCount)+" configured rules")+pair("Endpoint comparison",mismatches.length+" conflict"+(mismatches.length===1?"":"s")+" between PACiS and survey")+'</dl>'+
 (mismatches.length?table(["IED","PACiS endpoint","Survey endpoint","Acquisition"],mismatches.map(([k,d])=>'<tr><td>'+esc(k)+'</td><td>'+esc(d.backupHost)+'</td><td>'+esc(d.surveyHost)+'</td><td><select class="endpointChoice" aria-label="Verified endpoint for '+attr(k)+'" data-device="'+attr(k)+'" '+(l.running?"disabled":"")+'><option value="hold" '+(!d.host?"selected":"")+'>Hold for verification</option><option value="backup" '+(d.chosen==="backup"?"selected":"")+'>Verified PACiS endpoint</option><option value="survey" '+(d.chosen==="survey"?"selected":"")+'>Verified survey endpoint</option></select></td></tr>').join("")):"")+
 '<p class="small">The station drawing and point IDs come from the archived revision. The alarm inbox evaluates supported Boolean profiles. Command rehearsal uses virtual equipment. Buffered reports and IEC 104 integration remain engineering items.</p></section>'+
 '<section class="panel full pad"><div class="controlrow"><div><h3>Local server process</h3><div class="small">Closing the HMI window leaves the server running.</div></div>'+button("shutdown","Shut down local server","warn")+'</div></section></div>';
 document.querySelectorAll(".endpointChoice").forEach(select=>{select.disabled=l.running||!l.pair?.active||ST.actor?.role!=="engineer";select.onchange=()=>{
   const name=select.dataset.device,choice=select.value,d=m.devices[name];select.value=d.chosen||"hold";
   confirmAct("Update "+name+" endpoint?",choice==="hold"?"This clears the local endpoint choice and removes this IED from the watch list.":"Use the "+choice+" address "+d[choice+"Host"]+" after verifying it against the station record. The active configuration is included in the next station checkpoint.",async()=>{
     const out=await api("/api/endpoint",{ied:name,choice});d.host=out.host;d.chosen=out.chosen;ST.live=out.state;server();
   });
 };});
 $("bench").disabled=!l.mms;
 function benchRows(){if(ST.bench)$("benchResult").innerHTML=ST.bench.map(r=>'<div class="benchline"><span class="ref">'+esc(r.ref)+'</span><strong>'+esc(r.value)+' · TEST</strong></div>').join("");}benchRows();
 click("bench",async()=>{$("bench").disabled=true;try{ST.bench=await api("/api/bench",{});benchRows();}finally{$("bench").disabled=false;}});
 $("acquire").disabled=!l.running&&(!l.watch.length||!l.mms);click("acquire",()=>{const start=!ST.live.running;
   confirmAct(start?"Start IED polling?":"Stop IED polling?",start?"The station server will open read-only MMS associations to the configured endpoints for "+ST.live.watch.length+" selected points.":"Acquired points will be marked invalid and old. The local MMS server stays available.",async()=>{ST.live=await api("/api/acquire",{start});stateBadge();server();});});
 click("pick",()=>{nav("points");ST.kind="Read mapping";$("kindSel").value=ST.kind;fillRegister();});
 click("shutdown",()=>confirmAct("Shut down the local server?","Monitoring and the local HMI session will end. Open Kangsiyali_HMI.exe to start again.",async()=>{await api("/api/shutdown",{});ST.available=false;stateBadge();$("body").innerHTML='<section class="panel pad"><h2>Local server stopped</h2><p>You can close this window.</p></section>';}));
 if(l.service||ST.actor?.role!=="engineer")$("shutdown").disabled=true;
 if(l.pair?.demo||!l.pair?.active||ST.actor?.role!=="engineer")$("acquire").disabled=true;
 renderWatch();
}
async function refresh(){
 if(!ST.model)return;
 try{const before=ST.live;ST.live=await api("/api/state");if(ST.live.instance!==ST.model.csrf){window.location.reload();return;}
 const endpointChange=JSON.stringify(before.endpoints)!==JSON.stringify(ST.live.endpoints);
 for(const [key,values] of Object.entries(ST.live.endpoints||{})){if(ST.model.devices[key])Object.assign(ST.model.devices[key],values);}
 const was=ST.available;ST.available=true;stateBadge();
 if($("commandDialog").open && before.pair?.term!==ST.live.pair?.term){
   pendingSelection=null;$("commandDialog").close();note("The server role changed. Open a new selection on the active node.");
 }
 if(ST.page==="annunciator")await fillAlarms();if(ST.page==="pair")pairPage();if(ST.page==="commands")await commandHistory();if(ST.page==="diagram")overlay();
 if(ST.page==="server"&&$("watchGrid")){if(endpointChange||before.pair?.active!==ST.live.pair?.active||before.running!==ST.live.running||before.mms!==ST.live.mms||before.watch.join()!==ST.live.watch.join())server();else renderWatch();}
 if($("detail").open&&ST.point&&$("sampleDetail"))$("sampleDetail").innerHTML=sampleBox(ST.byId.get(ST.point));
 if(ST.page==="points"&&(ST.live.running||before.running!==ST.live.running||!was))fillRegister();
 }catch(e){ST.available=false;stateBadge();overlay();if($("detail").open&&ST.point&&$("sampleDetail"))$("sampleDetail").innerHTML='<b>Unknown</b><div class="small">HMI connection to the station server was lost.</div>';if(ST.page==="points")fillRegister();if(ST.page==="server")renderWatch();if(ST.page==="points"||ST.page==="server")note("Local server disconnected. Displayed samples are historical.");}
}
async function init(){
 try{const [m,p,l,user]=await Promise.all([api("/api/model"),api("/api/points"),api("/api/state"),api("/api/session")]);ST.actor=user;accountButton();ST.model=m;ST.points=p;ST.live=l;
 for(const r of p){r.search=[r.label,r.old,r.bay,r.oldBay,r.ied,r.address,r.id,r.area,r.class].join(" ").toLowerCase();ST.byId.set(r.n,r);}
 $("revision").textContent=m.revision;stateBadge();nav("diagram");setInterval(refresh,1800);
 }catch(e){note("Project could not be loaded. "+e.message);}
}
window.addEventListener("DOMContentLoaded",init);
