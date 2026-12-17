import { bindingsText, esc, maxMsHint, nowSec, sourceMetaText } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { paintFreshness } from './freshness.js';
import { applyAuth, logCardText, renderAuthBanner, renderAutoCard, renderCacheCard, renderStateBanner, renderStateWriteBanner, runCardText, runCardTitle } from './cards.js';
import { ipqHealthText } from './ipq.js';
import { loadNodes } from './nodes.js';
import { coreUsable } from './ports-view.js';
import { PAINTED_CORE, PORTENTRIES, loadPortEntries, paintPortTables } from './ports.js';
import { previewZoneSettingHint } from './settings.js';
import { reloadToastBad, reloadToastText } from './receipts.js';
import { loadSources } from './sources.js';
import { loadHistory } from './history.js';
import { buildApi } from './api-page.js';
import { LAST_FAIL, LAST_LOAD, STATUS, setLastFail, setLastLoad, setStatus } from './store.js';

// 进入面板前先验一次 token：输错了当场提示，而不是进去了满屏报错。
// 校验通过才把 token 落本地并隐藏登录层；面板所有请求都从这里取 token。
export async function doLogin(){
  const inp=$('#login-token'), msg=$('#login-msg'), btn=$('#login-btn');
  const val=(inp.value||'').trim();
  if(!val){msg.textContent='请输入 Token';return}
  btn.disabled=true; msg.textContent=''; msg.className='muted';
  try{
    const r=await fetch('/api/v1/auth',{headers:{'X-Token':val}});
    if(r.status===401){msg.className='err';msg.textContent='Token 错误，请检查 .env 里的 MPOOL_TOKEN';return}
    if(!r.ok){msg.className='err';msg.textContent='服务异常（HTTP '+r.status+'）';return}
    const d=await r.json().catch(()=>({}));
    localStorage.setItem('mpool_token',val);
    applyAuth(d);
    msg.className='ok'; msg.textContent='验证通过，正在进入…';
    await enterPanel();
  }catch(e){
    msg.className='err'; msg.textContent='连接失败：'+e.message;
  }finally{btn.disabled=false}
}
export function logout(){
  localStorage.removeItem('mpool_token');
  $('#login').style.display='flex';
  $('#login-token').value='';
  $('#login-msg').textContent='';
  $('#login-msg').className='err';
}
export async function enterPanel(){
  $('#login').style.display='none';
  // 只重画顶栏那行字（不发请求）：年龄要随时间自己变长，否则「数据取于 10:00
  // （30 秒前）」一小时后还写着「30 秒前」——那就是换了个地方继续说假话。
  // 10 秒一次足够：这行要回答的是「刚才的还是昨天的」，不是秒表。
  if(!enterPanel._tick)enterPanel._tick=setInterval(paintFreshness,10000);
  try{await refresh()}catch(e){}
  loadNodes().catch(()=>{});
}
// 顶栏那行可点（data-act="refresh-all"）：重新取一次。只重取当前页要的东西，
// **不做定时轮询**——/api/v1/portentries 会逐个端口做一次 SOCKS5 握手（整次 2 秒
// 预算）、/api/v1/status 每次都要探一次内核控制口；拿它们当轮询等于让面板自己
// 不停敲内核。想看新数就按一下（或按浏览器刷新）。
export async function refreshAll(){
  await refresh();
  const b=document.querySelector('#nav button.act');
  const p=b?(b.dataset.p||'home'):'home';
  if(p==='nodes'){loadSources();loadNodes().catch(e=>toast('节点列表没取到：'+e.message,1))}
  else if(p==='import'){loadHistory();loadSources()}
}
export async function refresh(opts){
  // 先只取 /status：它是整页的锚点，成败都记进那本账（顶栏那行与绿点只读它）。
  // 以前整段在一个 try 里，设置一失败，后面的 buildApi / loadPortEntries 全不跑了，
  // 而 catch 里只有一个 3.2 秒就消失的 toast——页面保持上一次的值，看不出旧。
  let d;
  try{d=await api('/api/v1/status')}
  catch(e){
    setLastFail({ts:nowSec(),msg:e.message});
    paintFreshness();
    toast('加载失败: '+e.message,1);
    return;
  }
  setLastLoad(nowSec());setLastFail(null);
  setStatus(d.status);const s=d.status;
  paintFreshness();
  renderStateBanner(s);
  renderStateWriteBanner(s);
  // 每次 refresh 都按服务端结论重画：横幅是这件事的结论，不是一次性的提示。
  renderAuthBanner(s.auth);
  // 「测通」的禁用条件跟着内核在不在走：refreshAfterPortsChange 是先画表后刷 status 的，
  // 这里用缓存条目补画一次（不重取 /portentries，那条会再逐口握手）。
  if(PORTENTRIES.length&&coreUsable()!==PAINTED_CORE)paintPortTables();
  $('#ver').textContent=s.mihomo_version?('mihomo '+s.mihomo_version):'';
  const pv=s.panel_version;
  $('#pver').textContent=pv&&(pv.commit||pv.date)?('面板 '+[pv.commit,pv.date].filter(Boolean).join(' · ')):'';
  // 内核没了和「还没导配置」要分开说：前者面板会自己拉回来，后者要人去导入。
  // 卡上的字与 title 都来自 runCardText / runCardTitle（只读 status.core_health，
  // 不在这里自己推断「重启了几次、为什么失败」）。
  const run=runCardText(s);
  // 「运行状态」卡下面那行小字是内核日志：只照抄 status.logs（服务端 logs_view 是
  // 唯一事实源），大小/次数/时点都不在面板重算。轮转失败时标红——`.card .v .sub.err`
  // 是单独一条规则，光在 span 上加 err 类名颜色不会变（sub 的选择器更重）。
  const logs=logCardText(s.logs,s);
  $('#c-run').innerHTML='<span class="'+(s.runtime_ok?'ok':'err')+'">'+esc(run.text)+'</span>'
    +'<span class="sub'+(logs.bad?' err':'')+'">'+esc(logs.text)+'</span>';
  // 卡上那行说「此刻为什么没在跑」；title 里再补「自动拉起过几次 / 拉起之后逐口核对
  // 的结果」——后者是历史证据，不冒充此刻（此刻的端口状态看「端口」页）。
  $('#c-run').title=[run.title,runCardTitle(s),logs.title].filter(Boolean).join('；');
  $('#c-nodes').textContent=s.node_count;
  // 条目数只是兜底：还没拿到 /portentries 之前先显示条数；拿到之后由
  // loadPortEntries 用同一份 listener 证据重画（这里再写一次会把 ⚠ 副行抹掉，
  // 每次轮询闪一下，反而看不出故障）。
  if(!PORTENTRIES.length)$('#c-entries').textContent=s.port_entries??0;
  renderCacheCard(s);
  const at=s.last_auto_test;
  // 同一份 status 里就有这条路的证据（连续失败几次 / 为什么 / 多久再试），
  // 与 last_auto_test 一起递进去：卡上两句话各说各的事，不在一处拼。
  renderAutoCard(at,s.auto_health);
  // 出口 IP / 纯度这条后台路：失败 / 部分源 / 关掉 / 全绿四种话术都来自
  // status.ipq_health（服务端判据），面板不自己数次数、不自己减时间。
  const ipqHint=$('#home-ipq-hint');
  if(ipqHint)ipqHint.textContent=ipqHealthText(s.ipq_health,s);
  if(s.source){$('#src-box').style.display='block';$('#src-info').textContent=sourceMetaText(s.source);}
  $('#src-err').textContent=s.last_error||'';
  // 设置是另一份回执：它取不到不该把已经拿到的状态一起判成失败。
  try{
    const st=await api('/api/v1/settings');const x=st.settings;
    if(STATUS&&STATUS.settings)Object.assign(STATUS.settings,x);
    $('#s-max-hint').textContent=maxMsHint();
    $('#s-nname').value=x.node_name||'';$('#s-max').value=x.max_ms;$('#s-kw').value=x.keywords;$('#s-ttl').value=x.ttl_s;$('#s-url').value=x.test_url;$('#s-auto').value=x.auto_test_s;$('#s-par').value=x.test_parallel??8;$('#s-ipq').value=String(x.ipq_enabled??1);
    $('#s-zones').value=String(x.country_zones??0);$('#s-zone-ms').value=x.country_threshold_ms??1000;
    previewZoneSettingHint();
    $('#s-zone-bind').value=bindingsText(x.country_bindings||{});
  }catch(e){toast('设置没取到：'+e.message,1)}
  const pr=s.port_range||{};
  $('#s-range').value=(pr.first&&pr.last)?(pr.first+'-'+pr.last):'';
  // 一次 refresh 只取一次 /portentries：它是整页最贵的请求（服务端逐个端口做一次 SOCKS5
  // 握手，整次 2 秒预算），而 buildApi 只是要挑一条示例端口。以前两处各 fetch 一遍，
  // 每按一次「刷新」就多打一轮握手。现在把 loadPortEntries 拿到的那份原样递过去；
  // 取不到就给 null —— buildApi 照实写「这次没取到」，既不自己再打一轮，也不退回写死的端口。
  // 刚改过条目的调用方（refreshAfterPortsChange）已经取过这一份了：那时跳过，别打第二遍。
  if(opts&&opts.skipPorts)return;
  loadPortEntries().then(d=>buildApi(d)).catch(e=>{toast('端口条目没取到：'+e.message,1);buildApi(null)});
}
// 一次「改条目」的动作（存 / 启停 / 删除）会建、删 listener：调用方既要立刻把端口表按
// **新的** listener 证据重画，又要整页刷新一次。以前写成 `loadPortEntries(); refresh()`，
// 两处各取一遍 /portentries——一次动作就是两轮逐口 SOCKS5 握手。
// 这里取一次、两处用：先画表（/status 抖一下也不影响这张表，而那正是用户刚按完「保存」
// 最想看的东西），再让 refresh 跳过这条请求。
export async function refreshAfterPortsChange(){
  let d=null;
  try{d=await loadPortEntries()}catch(e){toast('端口条目没取到：'+e.message,1)}
  buildApi(d);
  await refresh({skipPorts:true});
}
export async function doReload(){
  try{const d=await api('/api/v1/reload',{method:'POST',body:'{}'});
    toast(reloadToastText(d),reloadToastBad(d)?1:0);refresh()}catch(e){toast('重载失败: '+e.message,1)}
}

// 启动：URL 带 ?token= 就直接验（给「一键带 token 的链接」用），验过落本地并从地址栏抹掉；
// 其次用本地已存的 token 验一次，通过直接进；都不行则留在登录页。
export async function boot(){
  const urlToken=(new URLSearchParams(location.search).get('token')||'').trim();
  if(urlToken){
    try{
      const r=await fetch('/api/v1/auth',{headers:{'X-Token':urlToken}});
      if(r.ok){
        const d=await r.json().catch(()=>({}));
        localStorage.setItem('mpool_token',urlToken);
        try{history.replaceState(null,'',location.pathname+location.hash)}
        catch(e){}
        applyAuth(d);
        await enterPanel();return
      }
      if(r.status===401){
        $('#login-msg').textContent='链接里的 Token 已失效，请重新输入';
      }
    }catch(e){}
  }
  const saved=localStorage.getItem('mpool_token')||'';
  if(localStorage.getItem('mpool_fold')==='1')$('#shell').classList.add('collapsed');
  // 服务端不要求鉴权时，面板不该先要一个 token：没有 URL token、本机也没存 token 时，
  // 先不带 token 问一次 /api/v1/auth。200 且 auth_required 不为真 = 这里本来就不用
  // token（没设 MPOOL_TOKEN），直接进面板；401 才落到登录层。
  if(!urlToken&&!saved){
    try{
      const r=await fetch('/api/v1/auth');
      if(r.ok){
        const d=await r.json().catch(()=>({}));
        // 老服务端没 auth_required 字段时也按「已通过」进：它只在通过时才回 200。
        if(d.auth_required!==true){applyAuth(d);await enterPanel();return}
      }
    }catch(e){}
  }
  if(saved){
    $('#login-token').value=saved;
    try{
      const r=await fetch('/api/v1/auth',{headers:{'X-Token':saved}});
      if(r.ok){const d=await r.json().catch(()=>({}));applyAuth(d);await enterPanel();return}
      if(r.status===401){localStorage.removeItem('mpool_token');
        $('#login-msg').textContent='已保存的 Token 已失效，请重新输入';}
    }catch(e){}
  }
  $('#login').style.display='flex';
}

// 测试/热重载用：清掉顶栏年龄定时器，避免跨场景残留（浏览器里 boot 只跑一次，不调用）。
export function resetRuntime(){
  if(enterPanel._tick){clearInterval(enterPanel._tick);enterPanel._tick=null;}
}
