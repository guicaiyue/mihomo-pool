import { esc } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { renderEntryCard } from './cards.js';
import { CHAIN_PROBE_MAX_S, chainApplyLabel, chainEmptyText, chainHintText, chainProbeResultHtml, coreUsable, credsWarn, entryRows, modeText, portsHint, probeAccount, probeAccountNote, probeGate, zonePreviewLine, zonePreviewRows, zoneRows, zonesHint } from './ports-view.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText, writeReceiptBad } from './receipts.js';
import { refresh, refreshAfterPortsChange } from './app.js';

// ── 端口条目 ───────────────────────────────────────────────────────────────
// 端口是条目的身份：列表按端口排，编辑时端口不可改（要换端口就新建一条）。
// 成员、账号、via 都从服务端拿，前端只负责拼请求。
export let PORTENTRIES=[],PORTMETA={first:20000,last:20999,source:'default'},PORT_NODES=[],EDIT_PORT=null;
// 国家分区：国家清单来自 /api/v1/portentries 的 zones 块；自动条目是 PORTENTRIES 里 auto_country 非空的那几条。
export let ZONES=[],ZONE_ENABLED=false;
// 「测通」的行内状态：端口 → {running} 或 {ok,ip,ms,user,error}。刷新列表后这份会丢，
// 那时回落到服务端记在条目里的 probe（/_record_probe 只存最近一次）。
// PAINTED_CORE 是上次画条目表时 status 给的内核结论，用来发现「内核状态变了要重画」。
export let PROBE_UI={},PAINTED_CORE=null;
export let CHAIN_PROBE_LAST=null;
export let CHAIN_SUGGEST=[];
// 301 个节点塞进一个原生多选框根本没法用：加一层筛选，选择状态单独存，
// 筛选只影响「看得见哪些」，不影响「已经选了哪些」。
export let PE_SELECTED=new Set();
export function setChainProbeResult(d){
  CHAIN_PROBE_LAST=d||null;
  const box=$('#chain-probe-result');
  if(!box)return;
  box.className=(d&&d.status==='running')?'muted':'';
  box.innerHTML=chainProbeResultHtml(d);
}
export function renderChainProbeOptions(){
  const nodes=(PORT_NODES||[]).filter(n=>!n.disabled);
  const target=$('#chain-probe-target'), transit=$('#chain-probe-transit');
  if(!target||!transit)return;
  const text=n=>n.name+' · '+(n.delay_ms==null?'未测':(n.delay_ms+'ms'));
  const opts=nodes.map(n=>`<option value="${esc(n.name)}">${esc(text(n))}</option>`).join('');
  const keepT=target.value, keepV=transit.value;
  target.innerHTML=opts||'<option value="">没有未停用的节点</option>';
  transit.innerHTML=opts||'<option value="">没有未停用的节点</option>';
  if(keepT&&nodes.some(n=>n.name===keepT))target.value=keepT;
  if(keepV&&nodes.some(n=>n.name===keepV))transit.value=keepV;
  else if(nodes.length>1)transit.value=nodes[1].name;
}
export async function runChainProbe(target,transit){
  const tSel=$('#chain-probe-target'), vSel=$('#chain-probe-transit');
  const t=String(target||(tSel?tSel.value:'')||'').trim();
  const v=String(transit||(vSel?vSel.value:'')||'').trim();
  if(!t||!v){setChainProbeResult({status:'blocked',target:t,transit:v,reason:'先选目标节点和中转节点'});return}
  if(t===v){setChainProbeResult({status:'blocked',target:t,transit:v,reason:'目标和中转不能是同一个节点'});return}
  if(tSel)tSel.value=t;
  if(vSel)vSel.value=v;
  const btn=$('#chain-probe-btn');
  if(btn)btn.disabled=true;
  setChainProbeResult({status:'running',target:t,transit:v,max_s:CHAIN_PROBE_MAX_S});
  // 服务端有 30 秒预算；前端再加一道 35 秒兜底：服务端失联/杀进程时按钮也不会永远转。
  const ctl=('AbortController'in window)?new AbortController():null;
  const timer=ctl?setTimeout(()=>ctl.abort(),35000):null;
  try{
    const d=await api('/api/v1/chains/probe',{method:'POST',
      body:JSON.stringify({target:t,transit:v}),signal:ctl?ctl.signal:undefined});
    setChainProbeResult(d);
  }catch(e){
    const why=(e&&e.name==='AbortError')
      ?('35 秒没有回执，按失败处理（服务端上限 '+CHAIN_PROBE_MAX_S+' 秒）')
      :((e&&e.message)||'没给原因');
    setChainProbeResult({status:'blocked',target:t,transit:v,reason:why});
  }finally{
    if(timer)clearTimeout(timer);
    if(btn)btn.disabled=false;
  }
}
export async function loadChainSuggest(){
  try{
    const d=await api('/api/v1/chains/suggest?limit=12');
    CHAIN_SUGGEST=d.targets||[];
    const rows=CHAIN_SUGGEST.map((t,i)=>{
      const c0=t.candidates[0]||{};
      const rest=t.candidates.slice(1).map(c=>esc(c.transit)+' ≈'+c.est_ms+'ms').join(' · ')||'—';
      const kind=t.kind==='timeout'?'<span class="badge warn">超时</span>':'<span class="badge">慢 '+t.target_delay_ms+'ms</span>';
      const geo=esc((t.target_geo||[]).join(', '))+(t.geo_source&&t.geo_source.startsWith('region')?'（按名字估）':'');
      return `<tr><td class="name">${esc(t.target)}</td><td>${kind}</td><td class="geo">${geo}</td>`
        +`<td>${c0.transit?esc(c0.transit):'<span class="muted">无</span>'} <span class="muted">≈${c0.est_ms||'—'}ms</span></td>`
        +`<td class="muted" style="font-size:11px">${rest}</td>`
        +`<td class="act"><button class="btn mini gray" data-act="chain-probe-one" data-i="${i}" title="不建端口条目，直接实测这条链">实测这条</button>`
        +`<button class="btn mini gray" data-act="chain-one" data-i="${i}">建这条</button></td></tr>`;
    }).join('');
    $('#chain-body').innerHTML=rows||('<tr><td colspan="6" class="muted">'+chainEmptyText(d)+'</td></tr>');
    // 别写「活着的中转」：这里的 alive 是「有测速数值」的节点数，超门限的也在里面。
    $('#chain-hint').textContent=chainHintText(d);
    $('#chain-apply-all').textContent=chainApplyLabel(d);
  }catch(e){toast(e.message,1)}
}
export async function applyChainPlans(only){
  const plan=(only!=null?[only]:CHAIN_SUGGEST).filter(Boolean).map(t=>({target:t.target,candidates:(t.candidates||[]).map(c=>c.transit)}));
  if(!plan.length)return toast('先点「找中转」',1);
  toast('正在逐条建条目并实测，失败的会自动换候选…');
  try{
    const d=await api('/api/v1/chains/apply',{method:'POST',body:JSON.stringify({plans:plan,name_prefix:'链式',try_each:true})});
    const ok=(d.results||[]).filter(r=>r.ok);
    const bad=(d.results||[]).filter(r=>!r.ok);
    // 救不回的那几条本来就带着原因（端口被占 / 链路真不通 / 成员不在名单里），
    // 只说个数会让人以为是估算模型不准，于是再点一次「找中转」。
    const why=bad.length?('（'+bad[0].target+'：'+(bad[0].error||'没给原因')+(bad.length>1?' 等':'')+'）'):'';
    toast(`建成 ${ok.length} 条，救不回 ${bad.length} 条${why}`,bad.length?1:0);
    loadPortEntries();loadChainSuggest();
  }catch(e){toast(e.message,1)}
}
export async function loadPortEntries(){
  const d=await api('/api/v1/portentries');
  if(typeof window!=='undefined' && window.nodeGlobe)window.nodeGlobe.refresh(api,d.entries||[]);
  PORTENTRIES=d.entries||[];PORTMETA=d.range||PORTMETA;
  ZONES=d.zones||[];ZONE_ENABLED=!!d.zone_enabled;
  $('#port-range').textContent=PORTMETA.first+'-'+PORTMETA.last;
  $('#port-range-2').textContent=PORTMETA.first+'-'+PORTMETA.last;
  // 两块分开画：手写条目能编辑/删除，自动条目只能由同步维护，混在一张表里迟早有人点错。
  paintPortTables();
  $('#zones-body').innerHTML=zoneRows(ZONES,ZONE_ENABLED);
  const auto=PORTENTRIES.filter(e=>e.auto_country).length;
  $('#zones-hint').textContent=zonesHint(d,auto);
  $('#ports-hint').textContent=portsHint(PORTMETA);
  $('#home-entries-hint').textContent=PORTENTRIES.length?'成员列是「生效成员数/条目成员数」（成员还在节点名单里的个数，被删掉的节点不算），不是「可用性」；「自动分区 · 」开头的是国家分区自动维护的；chain 条目的状态是 可用 / 慢但可用 / 实测不通 三态。成员被订阅轮换掉时去「端口」页点「重挑成员」（只补缺的成员，sticky 账号映射跟着改）；内核没起来时成员列写「判不了」，那不是失效。':'还没有条目，去「端口」页建一条。';
  // 概览那张卡跟条目表用同一份证据重画：refresh() 先用 /status 的条数兜底，
  // 这里拿到 listener_state 之后才有资格说「有一条口上是别人的服务」。
  renderEntryCard(PORTENTRIES,PORTENTRIES.length);
  // 把这份 payload 交回去：API 页的示例端口要读同一份 listener 证据，而这条请求
  // 正是整页最贵的那个（逐口握手）。让调用方转手给 buildApi，就只打一遍。
  return d;
}
// 只重画两张条目表（不重取 /portentries——那条会逐口握手）：测通进行中/结果、
// 以及 status 的内核结论变化，都只影响行内状态。
export function paintPortTables(){
  const core=PAINTED_CORE=coreUsable();
  const manual=PORTENTRIES.filter(e=>!e.auto_country);
  $('#ports-body').innerHTML=entryRows(manual,true,
    PORTENTRIES.length?'手写条目还没有，自动分区在下面':'还没有端口条目，先在下面建一条',
    core,PROBE_UI);
  $('#home-entries').innerHTML=entryRows(PORTENTRIES,false,'',core,PROBE_UI);
}
// 「测通」：行内先转「测试中…」，返回后把结果留在这一行。接口与返回字段都不改。
export async function probeEntry(port){
  const e=PORTENTRIES.find(x=>x.port===port);
  if(!e){toast('没有端口 '+port+' 的条目',1);return}
  const gate=probeGate(e,coreUsable(),PROBE_UI[port]);
  if(gate.disabled){toast(gate.title,1);return}
  // 带账号的条目必须「用某个账号」测：listener 写了 users，不带账号只会 407。
  // 默认第一个账号（与「连接信息」列表同序）；多账号时结果里会写清用的是哪一个。
  const acct=probeAccount(e);
  PROBE_UI[port]={running:true};
  paintPortTables();
  toast('正在经 :'+port+' 打一次请求…'+(acct?('（账号 '+acct.user+'）'):''));
  try{
    const body={port};
    if(acct)body.user=acct.user;
    const r=await api('/api/v1/portentries/probe',{method:'POST',body:JSON.stringify(body)});
    PROBE_UI[port]={ok:!!r.ok,ip:r.ip||'',ms:(typeof r.ms==='number')?r.ms:null,
                    user:r.user||(acct?acct.user:''),error:r.error||''};
    const who=probeAccountNote(e,r.user||(acct?acct.user:''));
    toast(r.ok?('端口 '+port+' 通 · 出口 '+r.ip+' · '+r.ms+'ms'+who):('端口 '+port+' 不通：'+r.error),r.ok?0:1);
  }catch(err){
    // 服务端把「不通」也包成 ok:false，api() 会按失败抛出来；错误文案就是原因。
    PROBE_UI[port]={ok:false,error:err.message,user:acct?acct.user:''};
    toast((acct?('账号 '+acct.user+' · '):'')+err.message,1);
  }
  paintPortTables();
}
export async function previewZones(){
  const raw=($('#zone-preview-ms')?.value||'').trim();
  let body='{}';
  if(raw){
    const ms=Number(raw);
    if(!Number.isInteger(ms)){return toast('阈值要填整数毫秒（50-10000）',1)}
    if(ms<50||ms>10000){return toast('阈值需在 50-10000 之间',1)}
    body=JSON.stringify({threshold_ms:ms});
  }
  try{
    const d=await api('/api/v1/zones/preview',{method:'POST',body});
    toast(zonePreviewLine(d));
    $('#zone-preview-hint').textContent=zonePreviewRows(d);
  }catch(e){toast(e.message,1)}
}
export async function syncZones(){
  try{
    const d=await api('/api/v1/zones/sync',{method:'POST',body:'{}'});
    // 同步失败（端口段用满、绑定冲突、下发失败）服务端回 ok:false + error，而 HTTP 是 200。
    // 以前这里只看 zones/removed，于是失败被渲染成「国家分区已同步：0 个国家」——
    // 一句听起来最正常的话，后面是「一个分区也没建起来」。
    if(d.ok===false){
      toast('国家分区同步失败：'+(d.error||'服务端没给原因'),1);
      await refresh();return;
    }
    const removed=(d.removed||[]).length?('，停用 '+(d.removed||[]).join('、')):'';
    // 关闭状态同步只清条目：说「已同步 0 个国家」会被读成分区坏了，按实际语义写。
    const label=d.enabled===false
      ?('国家分区没开：同步只清掉自动条目（没建任何分区）'+removed+'；要看会分几个国家用「预览」')
      :('国家分区已同步：'+d.zones+' 个国家'+removed);
    toast(changeToastText(actionToastText(label,d),d.applied),
          actionToastBad(d,changeToastBad(d.applied))?1:0);
    await refresh();
  }catch(e){toast(actionToastText('同步国家分区',{error:e.message}),1)}
}
export function memberTagText(n){
  const t=(n.tags||[]).map(x=>({hosting:'机房',residential:'家宽',mobile:'移动',proxy:'代理',tor:'Tor'}[x]||x));
  return t.join('/');
}
export function memberOptionText(n){
  const delay=n.delay_ms==null?'未测':(n.delay_ms+'ms');
  const tag=memberTagText(n);
  return `${n.name}${n.disabled?'（已禁用）':''} · ${delay}${tag?' · '+tag:''}`;
}
export function visiblePortNodes(){
  const q=($('#pe-filter')?.value||'').trim().toLowerCase();
  if(!q)return PORT_NODES;
  // 按名字、标签（家宽/机房）、出口 IP 都能筛：301 个节点只按名字找太窄了。
  return PORT_NODES.filter(n=>{
    const hay=[n.name, memberTagText(n), n.ip||'', n.country||'', n.city||''].join(' ').toLowerCase();
    return hay.includes(q);
  });
}
export function renderMemberCount(){
  const cnt=$('#pe-selcount');
  if(!cnt)return;
  const rows=visiblePortNodes();
  cnt.textContent=`已选 ${PE_SELECTED.size} 个${rows.length!==PORT_NODES.length?` · 当前筛选 ${rows.length} 个`:''}`;
}
export function renderMemberOptions(){
  const sel=$('#pe-members');
  if(!sel)return;
  const rows=visiblePortNodes();
  sel.innerHTML=rows.map(n=>`<option value="${esc(n.name)}"${PE_SELECTED.has(n.name)?' selected':''}>${esc(memberOptionText(n))}</option>`).join('');
  renderMemberCount();
}
// 鼠标点选/取消 #pe-members 时 DOM 只含当前筛选出来的选项：只按可见行同步
// PE_SELECTED，被筛掉但已选的成员保留，别让筛选重绘顺手把隐藏选择清掉。
export function syncMemberSelection(){
  const sel=$('#pe-members');
  if(!sel)return;
  const picked=new Set([...(sel.selectedOptions||[])].map(o=>o.value));
  const valid=new Set(PORT_NODES.map(n=>n.name));
  for(const name of [...PE_SELECTED])if(!valid.has(name))PE_SELECTED.delete(name);
  visiblePortNodes().forEach(n=>{
    if(picked.has(n.name))PE_SELECTED.add(n.name);else PE_SELECTED.delete(n.name);
  });
  renderMemberCount();
}
export function selectVisibleMembers(){
  visiblePortNodes().forEach(n=>PE_SELECTED.add(n.name));
  renderMemberOptions();
}
export function resetMemberSelection(){
  PE_SELECTED=new Set();
  const f=$('#pe-filter'); if(f)f.value='';
  renderMemberOptions();
}
export function setMemberSelection(names){
  PE_SELECTED=new Set(names||[]);
  renderMemberOptions();
}
export async function loadPortNodes(){
  // 端口条目按真实节点名指派成员；合并视图的代表名会把别名吞掉，这里必须 dedupe=0。
  const d=await api('/api/v1/nodes?dedupe=0');
  PORT_NODES=d.nodes||[];
  renderMemberOptions();
  const via=$('#pe-via');const cur=via.value;
  via.innerHTML='<option value="">（自动：成员第二个）</option>'+PORT_NODES.filter(n=>!n.disabled).map(n=>`<option value="${esc(n.name)}">${esc(n.name)}</option>`).join('');
  via.value=cur;
  renderChainProbeOptions();
}
export function syncPortForm(){
  const m=$('#pe-mode').value;
  $('#pe-users-wrap').style.display=m==='sticky'?'flex':'none';
  $('#pe-via-wrap').style.display=m==='chain'?'flex':'none';
}
export function resetPortForm(){
  EDIT_PORT=null;
  $('#port-form-title').textContent='新建条目';
  $('#pe-port').value='';$('#pe-port').disabled=false;
  $('#pe-name').value='';$('#pe-note').value='';$('#pe-mode').value='random';
  resetMemberSelection();
  $('#pe-users').value='';$('#pe-via').value='';$('#pe-msg').textContent='';
  syncPortForm();
}
export function editPortEntry(port){
  const e=PORTENTRIES.find(x=>x.port===port);if(!e)return;
  EDIT_PORT=port;
  $('#port-form-title').textContent='编辑端口 '+port;
  $('#pe-port').value=String(port);$('#pe-port').disabled=true;
  $('#pe-name').value=e.name||'';$('#pe-note').value=e.note||'';$('#pe-mode').value=e.mode;
  const want=new Set(e.members||[]);
  setMemberSelection([...want]);
  $('#pe-users').value=Object.entries(e.users||{}).map(([a,n])=>n?(a+'='+n):a).join('\n');
  $('#pe-via').value=e.via||'';
  syncPortForm();
  $('#port-form-box').scrollIntoView({block:'start',behavior:'smooth'});
}
export function parsePortUsers(text){
  const out={};
  String(text||'').split(/\n+/).forEach(line=>{
    line=line.trim();if(!line)return;
    const i=line.indexOf('=');
    if(i<0){out[line]=''}else{const a=line.slice(0,i).trim(),n=line.slice(i+1).trim();if(a)out[a]=n;}
  });
  return out;
}
export async function savePortEntry(){
  const port=parseInt($('#pe-port').value,10);
  const members=PORT_NODES.filter(n=>PE_SELECTED.has(n.name)).map(n=>n.name);
  const mode=$('#pe-mode').value;
  if(!Number.isFinite(port))return toast('先填端口',1);
  if(!members.length)return toast('至少选一个成员节点',1);
  const cur=PORTENTRIES.find(e=>e.port===port);
  const body={port,name:$('#pe-name').value.trim(),mode,members,
              note:$('#pe-note').value.trim(),users:{},via:'',enabled:cur?cur.enabled:true};
  if(mode==='sticky')body.users=parsePortUsers($('#pe-users').value);
  if(mode==='chain')body.via=$('#pe-via').value;
  $('#pe-msg').textContent='保存中…';
  try{
    const d=await api('/api/v1/portentries/save',{method:'POST',body:JSON.stringify(body)});
    // applied 是 apply_port_entries() 的回执：{applied:false, reason:…} 表示条目存下了、
    // 但这一轮没往内核下发——那时候这个口上没有 listener，不能说「已保存」就完事。
    const savedLabel=writeReceiptBad(d)?('端口 '+port+' 已生效'):('已保存端口 '+port);
    toast(changeToastText(actionToastText(savedLabel,d),d.applied),
          actionToastBad(d,changeToastBad(d.applied))?1:0);
    $('#pe-msg').textContent='';
    resetPortForm();await refreshAfterPortsChange();
  }catch(e){$('#pe-msg').textContent='';toast(actionToastText('保存端口 '+port,{error:e.message}),1)}
}
export async function toggleEntry(port,enable){
  try{const d=await api('/api/v1/portentries/toggle',{method:'POST',body:JSON.stringify({port,enabled:!!enable})});
    toast(changeToastText(actionToastText((enable?'已启用端口 ':'已停用端口 ')+port,d),d.applied),
          actionToastBad(d,changeToastBad(d.applied))?1:0);
    await refreshAfterPortsChange()}catch(e){toast(actionToastText((enable?'启用端口 ':'停用端口 ')+port,{error:e.message}),1)}
}
export async function removeEntry(port,name){
  if(!confirm('删除端口 '+port+' 的条目「'+name+'」？\n删除后这条 listener 立即消失，正在连它的客户端会断。'))return;
  try{const d=await api('/api/v1/portentries/remove',{method:'POST',body:JSON.stringify({port})});
    // 删掉一条会重建其余全部 listener：别的条目可能因为这轮重建没生成，得一起说出来。
    toast(changeToastText(actionToastText('已删除端口 '+port,d),d.applied),
          actionToastBad(d,changeToastBad(d.applied))?1:0);
    if(EDIT_PORT===port)resetPortForm();await refreshAfterPortsChange()}catch(e){toast(actionToastText('删除端口 '+port,{error:e.message}),1)}
}
// 成员重挑（item 152）：订阅里的住宅节点换名后，条目的固定成员整条失效、listener 不生成。
// 这里是**显式动作**——不点就不改盘（自动换掉会让人下次看到一份自己没写过的成员表）：
// · 只补当前池里缺的那几个，还在池里的成员原地保留；
// · sticky 账号→节点映射跟着成员改，specify 的用户名随成员重算，回执里逐条列出；
// · 内核没起来 / 节点名单没建立时不重挑（服务端 409）——「判不了」不是「成员失效」。
export function repairPrompt(e){
  const miss=e.members_missing||[],stale=e.users_stale||[];
  const why=[];
  if(miss.length)why.push('成员已不在当前池里：'+miss.join('、'));
  if(stale.length)why.push('sticky 账号映射指向池外节点：'+stale.join('、'));
  const modeTip=e.mode==='sticky'
    ?'账号→节点映射会跟着成员改，回执里列出谁换成了谁。'
    :(e.mode==='specify'?'specify 的用户名由成员派生，会跟着重算，回执里列出改了哪个用户名。':'');
  const fill=miss.length
    ?`从当前池补 ${miss.length} 个成员（优先门限内可用节点，其次没测速/超门限的；选中的名字会列在回执里）。`
    :'成员都还在池里，只把账号映射重指到现有成员。';
  return `端口 ${e.port}（${modeText(e.mode)}）${why.join('；')}。\n`
    +fill+modeTip+'继续？';
}
export async function repairEntry(port){
  const e=PORTENTRIES.find(x=>x.port===port);
  if(!e){toast('没有端口 '+port+' 的条目',1);return}
  if(!confirm(repairPrompt(e)))return;
  try{
    const d=await api('/api/v1/portentries/repair',{method:'POST',body:JSON.stringify({port})});
    const rep=(d.replaced||[]).map(x=>x.from+'→'+x.to);
    const us=(d.users_changed||[]).map(x=>x.user+': '+x.from+'→'+x.to);
    const label=(d.changed===false)
      ?('端口 '+port+'：'+(d.reason||'不用重挑'))
      :((rep.length
          ?('已重挑端口 '+port+'：'+rep.length+' 个成员（'+rep.join('、')+'）')
          :('已修好端口 '+port+' 的账号映射'))
        +(us.length?('；账号映射 '+us.length+' 条（'+us.join('、')+'）'):''));
    // 回执留在表下面这一行：toast 3.2 秒就没了，而「谁换成了谁」是要照着改客户端凭据的。
    const hint=$('#ports-repair-hint');
    if(hint){
      if(d.changed===false)hint.textContent=label;
      else{
        hint.textContent=label+'。成员：'+(d.members_before||[]).join('、')+' → '
          +(d.members_after||[]).join('、')
          +((d.unfilled||[]).length?('；池里没有替补、未补：'+d.unfilled.join('、')):'')
          +'（这行只留到下次刷新）';
      }
    }
    toast(changeToastText(actionToastText(label,d),d.applied),
          actionToastBad(d,changeToastBad(d.applied))?1:0);
    await refreshAfterPortsChange();
  }catch(err){toast(actionToastText('重挑端口 '+port,{error:err.message}),1)}
}
export function credsText(e,host){
  const lines=[`# ${e.port} · ${e.name||''} · ${modeText(e.mode)}`];
  const warn=credsWarn(e);
  // 写成注释行：这段话跟着这段地址一起被复制出去，粘进客户端也还看得见。
  if(warn)lines.push('# ⚠ '+warn);
  // 判不了 / 没查：地址照给（不是故障，别用 ⚠ 报警），但复制出去的这一段不能读起来
  // 像已经确认过「这个口上就是本池在应答」。普通注释，与 apiSampleIntro 同一口径。
  // 没生成 listener（skip_reason）另有原因，不套这句「没查到」。
  if(e.enabled!==false&&!e.skip_reason&&(e.listener_state==='unknown'||e.listener_state==null)){
    const why=e.listener_state==='unknown'
      ?'连上了没回话 / 超时，没核清是谁在应答'
      :'内核没应答，或逐口核对的预算用完，这次没查到';
    lines.push(`# 注意：端口 ${e.port} ${why}——地址照给，但连之前别当成已经确认。`);
  }
  if(e.credentials&&e.credentials.length){
    e.credentials.forEach(c=>{lines.push(`http://${c.user}:${c.password}@${host}:${e.port}  # ${c.node||''}`)});
  }else{
    lines.push(`http://${host}:${e.port}  # 无需认证`);
  }
  if(e.via)lines.push(`# via: ${e.via}`);
  return lines.join('\n');
}
export function showCreds(port){
  const e=PORTENTRIES.find(x=>x.port===port);if(!e)return;
  const warn=credsWarn(e);
  $('#ports-creds-pre').textContent=credsText(e,location.hostname);
  $('#ports-creds-warn').textContent=warn;
  $('#ports-creds-warn').title=warn;
  $('#ports-creds-warn-row').style.display=warn?'':'none';
  $('#ports-creds').style.display='block';
  $('#ports-creds').scrollIntoView({block:'start',behavior:'smooth'});
}
