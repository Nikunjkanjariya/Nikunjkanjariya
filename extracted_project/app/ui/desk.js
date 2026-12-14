"use strict";
let pendingSelection=null, chosenPoint=null, commandPage=0, alarmRequest=0;
function accountButton(){const u=ST.actor||{};$("userAccount").textContent=u.name||"Sign in";}
function canOperate(){return ST.available&&ST.live.pair?.active&&["operator","engineer"].includes(ST.actor?.role);}
$("userAccount").onclick=()=>{
  const active=ST.actor?.name;
  if(active&&!ST.live.pair?.demo){
    confirmAct("Sign out of the HMI?",ST.actor.name,async()=>{await api("/api/logout",{});ST.actor={role:"viewer"};accountButton();nav(ST.page,true);});return;
  }
  if(ST.live.pair?.demo){note("This isolated session uses the FAT operator account.");return;}
  $("signStatus").textContent="Accounts are provisioned with Station Administration on this PC.";$("identity").showModal();
};
$("closeIdentity").onclick=()=>$("identity").close();
$("signForm").onsubmit=async e=>{
  e.preventDefault();
  try{ST.actor=await api("/api/login",{name:$("userName").value,password:$("userPass").value});$("userPass").value="";$("identity").close();accountButton();nav(ST.page,true);}
  catch(err){$("signStatus").textContent=err.message;$("userPass").value="";}
};
function alarmInbox(){
  $("body").innerHTML='<section class="panel"><div class="panehead"><div><h3>Annunciations</h3><div class="small" id="alarmSummary"></div></div><div class="actiongroup"><label><input type="checkbox" id="showCleared"> Include cleared</label>'+button("testAlarmSet","Set FAT contact")+button("testAlarmReset","Reset FAT contact")+'</div></div><div class="tablewrap" id="alarmGrid"></div><div class="sourcefoot">Station alarms use monitored inputs with good quality. The FAT contact is recorded separately. Acknowledgement and manual clear are recorded with the operator identity.</div></section>';
  $("showCleared").onchange=fillAlarms;
  for(const [id,on] of [["testAlarmSet",true],["testAlarmReset",false]]){click(id,async()=>{await api("/api/alarm/training",{on});await fillAlarms();});}
  fillAlarms();
}
async function fillAlarms(){
  if(!$("alarmGrid"))return;
  const generation=++alarmRequest;
  try{
    const items=await api("/api/alarms?history="+($("showCleared").checked?"1":"0"));
    if(ST.page!=="annunciator"||!$("alarmGrid")||generation!==alarmRequest)return;
    $("alarmSummary").textContent=fmt(ST.model.alarmEnabled)+" supported Boolean rules · latest 750 occurrences";
    $("testAlarmSet").disabled=$("testAlarmReset").disabled=!canOperate();
    $("alarmGrid").innerHTML=items.length?table(["Source","Point","State","Appearance UTC","Acknowledgement","Action"],items.map(a=>{
      const stage=a.cleared?"Cleared":a.returned?"Returned":a.acked?"Active · acknowledged":"Active · unacknowledged";
      const mode=a.cleared?null:!a.acked?"ack":a.returned?"clear":null;
      const btn=mode?'<button class="button" data-alarm="'+a.seq+'" data-mode="'+mode+'" '+(!canOperate()?"disabled":"")+'>'+(mode==="ack"?"Acknowledge":"Clear")+'</button>':"";
      return '<tr><td>'+pill(a.source,a.source==="FAT"?"pending":"")+'<div class="rowsub">'+esc(a.inputQuality)+'</div></td><td><strong>'+esc(a.label)+'</strong><div class="rowsub">'+esc(a.state)+'</div></td><td>'+pill(stage,a.returned?"neutral":"pending")+'</td><td>'+esc(fromUtc(a.first_source||a.appeared))+'</td><td>'+esc(a.ack_by||"—")+'</td><td>'+btn+'</td></tr>';
    }).join("")):'<div class="empty">No alarm occurrences in this view.</div>';
    $("alarmGrid").onclick=safeAction(async e=>{const b=e.target.closest("[data-alarm]");if(!b)return;await api("/api/alarm/action",{id:Number(b.dataset.alarm),action:b.dataset.mode});await fillAlarms();});
  }catch(e){if(ST.page==="annunciator")note(e.message);}
}
function commandDesk(){
  commandPage=0;
  $("headAction").innerHTML='<a class="button" href="/api/export/commands" download>Export command worksheet</a>';
  $("body").innerHTML='<div class="fatnotice"><strong>FAT command rehearsal</strong><span>Feedback comes from virtual equipment. Station telemetry is shown separately on the single-line drawings.</span></div><section class="panel"><div class="filters"><input id="cmdSearch" type="search" aria-label="Find a command" placeholder="Find breaker, bay, IED or auxiliary command"><select id="cmdGroup" aria-label="Command group"><option value="">All commands</option><option>Open / close</option><option>Raise / lower</option><option>Other commands</option></select></div><div class="tablewrap" id="cmdGrid"></div><div class="pagenav"><span id="cmdCount"></span><div class="actiongroup">'+button("cmdPrev","Previous")+button("cmdNext","Next")+'</div></div></section><section class="panel marginblock"><div class="panehead"><h3>Recent FAT command history</h3></div><div class="tablewrap" id="cmdHistory"></div></section>';
  $("cmdSearch").oninput=$("cmdGroup").onchange=()=>{commandPage=0;fillCommands();};
  click("cmdPrev",()=>{commandPage--;fillCommands();});click("cmdNext",()=>{commandPage++;fillCommands();});
  fillCommands();commandHistory();
}
function fillCommands(){
  const term=$("cmdSearch").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const group=$("cmdGroup").value;
  const found=ST.points.filter(p=>{if(!p.command)return false;const actions=p.command.actions.map(x=>x.label);
    const kind=actions.includes("OPEN")||actions.includes("CLOSE")?"Open / close":actions.includes("RAISE")||actions.includes("LOWER")?"Raise / lower":"Other commands";
    const hay=p.search+" "+actions.join(" ").toLowerCase();return (!group||group===kind)&&term.every(w=>hay.includes(w));});
  commandPage=Math.min(Math.max(commandPage,0),Math.max(0,Math.ceil(found.length/28)-1));
  const a=commandPage*28, subset=found.slice(a,a+28);
  $("cmdGrid").innerHTML=subset.length?table(["Equipment","Bay","IED","PACiS class","Operations"],subset.map(p=>'<tr data-command="'+p.n+'"><td><button class="pointbutton">'+esc(p.label)+'</button></td><td>'+esc(p.bay)+'</td><td>'+esc(p.ied)+'</td><td>'+esc(p.kind)+'</td><td>'+esc(p.command.actions.map(x=>x.label).join(" / "))+'</td></tr>').join("")):'<div class="empty">No matching command points.</div>';
  $("cmdCount").textContent=found.length?fmt(a+1)+"–"+fmt(a+subset.length)+" of "+fmt(found.length)+" configured points":"0 points";
  $("cmdPrev").disabled=!a;$("cmdNext").disabled=a+subset.length>=found.length;
  $("cmdGrid").onclick=e=>{const r=e.target.closest("[data-command]");if(r)openCommand(Number(r.dataset.command));};
}
const scenarios={"normal":"Ready · normal feedback","local":"Local mode","interlocked":"Interlock denied","bad-quality":"Invalid feedback quality","no-feedback":"Withhold feedback","negative-feedback":"Reject operation"};
function openCommand(n){
  const p=ST.byId.get(n);if(!p?.command)return;chosenPoint=n;pendingSelection=null;$("commandError").textContent="";
  $("commandBody").innerHTML='<h2>'+esc(p.label)+'</h2><div class="small">'+esc(p.level+" · "+p.bay+" · "+p.ied)+'</div><dl class="dl">'+
    pair("Archive point",p.id,true)+pair("Configured checks",p.command.checks.join(", ")||"No control-box link in this export")+'</dl><label class="formrow">Operation<select id="cmdAction">'+p.command.actions.map(a=>'<option>'+esc(a.label)+'</option>').join("")+'</select></label><label class="formrow">Test equipment condition<select id="cmdScenario">'+Object.entries(scenarios).map(([v,t])=>'<option value="'+v+'">'+esc(t)+'</option>').join("")+'</select></label><div id="selectArea" class="actiongroup">'+button("cmdSelect","Select FAT command","primary")+'</div>';
  $("cmdSelect").disabled=!canOperate();
  if(!canOperate())$("commandError").textContent=ST.live.pair?.active?"Sign in as an operator to select.":"Standby is view-only. Use the active node.";
  $("cmdSelect").onclick=async()=>{
    $("cmdSelect").disabled=true;$("commandError").textContent="";
    try{
      const r=await api("/api/command/select",{point:n,action:$("cmdAction").value,scenario:$("cmdScenario").value});pendingSelection=r;
      $("cmdAction").disabled=$("cmdScenario").disabled=true;
      $("selectArea").innerHTML='<div><strong>'+esc(r.action)+" · "+esc(r.label)+'</strong><div class="small">Selection expires '+esc(shortTime(r.expires))+' UTC</div></div>'+button("cmdConfirm","Confirm FAT operation","primary")+button("cmdCancel","Cancel selection");
      $("cmdConfirm").onclick=()=>commandDecision(true);$("cmdCancel").onclick=()=>commandDecision(false);
    }catch(e){$("commandError").textContent=e.message;if($("cmdSelect"))$("cmdSelect").disabled=!canOperate();}
  };
  if(!$("commandDialog").open)$("commandDialog").showModal();
}
async function commandDecision(confirm){
  if(!pendingSelection)return;
  const r=pendingSelection;pendingSelection=null;
  try{
    const out=await api("/api/command/"+(confirm?"confirm":"cancel"),{ref:r.ref});
    $("commandDialog").close();note(out.status+" · "+r.action+" · "+r.label);await commandHistory();
  }catch(e){$("commandError").textContent=e.message;$("selectArea").innerHTML=button("cmdReopen","Open fresh selection");click("cmdReopen",()=>openCommand(chosenPoint));}
}
$("closeCommand").onclick=()=>$("commandDialog").close();
$("commandDialog").addEventListener("close",()=>{if(pendingSelection){const r=pendingSelection;pendingSelection=null;api("/api/command/cancel",{ref:r.ref}).catch(e=>note(e.message));}});
async function commandHistory(){
  const items=await api("/api/commands");if(!$("cmdHistory"))return;
  $("cmdHistory").innerHTML=items.length?table(["UTC","Equipment","Action","Result","Operator"],items.map(r=>'<tr><td>'+esc(shortTime(r.created))+'</td><td>'+esc(r.label)+'</td><td>'+esc(r.action)+'</td><td>'+pill(r.status,r.status.includes("confirmed")?"":"pending")+'</td><td>'+esc(r.who)+'</td></tr>').join("")):'<div class="empty">No FAT command selections recorded.</div>';
}
function pairPage(){
 const p=ST.live.pair||{},l=ST.live;
 $("body").innerHTML='<div class="servergrid"><section class="panel pad"><div class="panel-label">THIS WORKSTATION</div><h2>'+esc(p.role)+'</h2><p class="stateline">'+pill(p.state,p.active?"":"pending")+'</p><dl class="dl">'+pair("Deployment",l.service?"Windows station service":p.demo?"Two-node FAT":"Desktop server")+
 pair("Active node",p.owner||"Waiting")+pair("Acquisition",l.running?"Polling":"Stopped")+'</dl></section><section class="panel pad"><div class="panel-label">REPLICATION</div><h2>'+esc(p.peer||"Single workstation")+'</h2><p class="stateline">'+pill(p.peerOnline?"Peer heartbeat current":p.peer?"Awaiting peer heartbeat":"Standalone",p.peerOnline?"":"pending")+'</p><dl class="dl">'+
 pair("Last checkpoint",fromUtc(p.checkpoint))+pair("Replication interval",String(p.interval||5)+" seconds when changed")+pair("Observed quality",p.stale?"Stale / awaiting verified source":"Current server image")+'</dl></section>'+
 '<section class="panel pad full"><h3>Role transfer</h3><p>The standby uses the latest complete database checkpoint. It can acquire authority after the active server releases its exclusive lock. Pending test commands are retired when a new server term begins.</p>'+
 (p.detail?'<p class="warn">'+esc(p.detail)+'</p>':"")+button("pairTransfer","Transfer active role","primary")+'</section><section class="panel pad full"><h3>Acquisition after takeover</h3><p>Resume the configured IED watch list when this station becomes active. The dedicated FAT pair uses virtual equipment throughout.</p>'+
 '<label><input type="checkbox" id="resumeIed" '+(l.resume?"checked":"")+'> Resume read-only acquisition on activation</label></section></div>';
 $("pairTransfer").disabled=!p.active||!p.peerOnline||ST.actor?.role!=="engineer";
 click("pairTransfer",()=>confirmAct("Transfer active role to "+p.peer+"?","The active node will publish a final checkpoint and release ownership. Verify the role on both operator screens.",async()=>{await api("/api/transfer",{});await refresh();}));
 $("resumeIed").disabled=!p.active||p.demo||ST.actor?.role!=="engineer";$("resumeIed").onchange=safeAction(async e=>{ST.live=await api("/api/resume",{enable:e.target.checked});pairPage();});
}
