import { ageText, delaysStampText, esc } from './format.js';
import { STATUS } from './store.js';

// ── 手动链路实测（item 162） ────────────────────────────────────────────────
// 用户要的是「选目标 + 选中转，打一次实测，看真实路径与延迟」，而不是又建一条端口
// 条目。结果写进 #chain-probe-result 并留在页面上（可回看），不是 toast。路径只认
// 服务端从内核 /proxies 读回的 dialer-proxy：内核没给就写「内核没给路径」，面板不
// 拿下拉框里的中转自己拼一条。
export const CHAIN_PROBE_MAX_S=30;
export function modeText(m){return ({random:'random · 轮询',sticky:'sticky · 账号粘性',specify:'specify · 用户名指定',chain:'chain · 链式'})[m]||m}
// chain 条目有三态（可用 / 慢但可用 / 实测不通）：测速不达标只算「慢但可用」，
// 出口路径没变；只有「测通」明确失败才是「实测不通」。原因可能很长，限宽省略、全文进 title。
// 「未生成」只是「这一轮没生成」；listener_ok 只是「内核把配置收下了」——内核遇到
// 被占的端口照样回 204、只在日志里打一行 listen err。到底是不是本池在应答，看
// listener_state（服务端真去那个口上做一次 SOCKS5 握手）：ok=我们、foreign=别人的
// 服务占着、none=没人听（listener 没建成）、null/unknown=没查清。foreign 与 none
// 都是证据确凿的故障，这时绝不能说「运行中」。
// unknown / null 是第三种：「判不了 / 没查」——不是故障，不许挂红报警；也不是
// 「运行中」，那是对「本池 listener 在应答」的确认。给中性短徽标「未核清」，
// 依据与原因进 title。unknown 不报警 ≠ unknown 说在跑。
export function entryState(e){
  if(!e.enabled)return '<span class="badge off">已停用</span>';
  if(e.skip_reason)return '<span class="badge warn clip" title="'+esc(e.skip_reason)+'">'+esc(e.skip_reason)+'</span>';
  if(!e.listener_ok)return '<span class="badge plain">未生成</span>';
  if(e.listener_state==='foreign'||e.listener_state==='none'){
    const label=e.listener_state==='foreign'?'端口被别的服务占着':'端口没在监听';
    return '<span class="badge off clip" title="'+esc(e.bind_note||label)+'">'+label+'</span>';
  }
  if(e.state==='dead'||e.state==='degraded'){
    const txt=(e.state_label?e.state_label+' · ':'')+(e.warn_reason||e.state_label||'');
    return '<span class="badge '+(e.state==='dead'?'off':'warn')+' clip" title="'+esc(txt)+'">'+esc(txt)+'</span>';
  }
  if(e.listener_state==='unknown'||e.listener_state==null){
    const why=e.listener_state==='unknown'
      ?'连上了却没回话 / 超时，或回话不是本池的 SOCKS5 握手'
      :'这一轮没轮到查这个口（内核没应答，或逐口核对的预算用完）';
    const tip='内核收下了配置（listener_ok），但口上是谁在应答没核清：'+why
      +'。不是故障，也不等于本池 listener 在跑。'+(e.bind_note?('（'+e.bind_note+'）'):'');
    return '<span class="badge plain" title="'+esc(tip)+'">未核清</span>';
  }
  const tip='这个口由本池内核的 listener 应答（SOCKS5 握手有回应）';
  return '<span class="badge on" title="'+esc(tip)+'">运行中</span>';
}
// 内核现在能不能测：status.core_alive 是权威；老服务端只给 runtime_ok 时退回它。
// 两个都没有（还没取到 /status）时返回 null——判不了就不禁用，别把「没取到」当成「内核没了」。
export function coreUsable(){
  const s=STATUS||{};
  if(typeof s.core_alive==='boolean')return s.core_alive;
  if(typeof s.runtime_ok==='boolean')return s.runtime_ok;
  return null;
}
// 「测通」用哪个账号：条目带账号（sticky / specify）时默认用第一个，random / chain
// 本来就不带账号。账号列表与「连接信息」同源（后端 view 的 credentials），不在这里
// 自己拼密码；老服务端没有 credentials 时，sticky 退回 users 的键（密码由后端派生）。
export function probeAccount(e){
  const list=(e&&Array.isArray(e.credentials))?e.credentials.filter(c=>c&&c.user):[];
  if(list.length)return list[0];
  if(e&&e.mode==='sticky'&&e.users){
    const acct=Object.keys(e.users)[0];
    if(acct)return {user:acct};
  }
  return null;
}
// 行内结果的账号后缀：带账号写清是谁；random / chain 没有账号，明确写「本条目不区分账号」，
// 别让结果里空一截看起来像漏了。sticky / specify 却一个可用账号都没有时也不能冒充 random。
export function probeAccountNote(e,user){
  if(user)return ' · 账号 '+user;
  if(e&&(e.mode==='random'||e.mode==='chain'))return ' · 本条目不区分账号';
  return ' · 本次未带账号';
}
// 「测通」按钮为什么不能点：已停用 / 内核不可用 / 这一轮没生成。后端对前两种会回 409，
// 第三种会拿一个没有 listener 的口去打；行里先禁用并把前提写进 title。
export function probeGate(e,coreUp,ui){
  const port=(e&&e.port)||'';
  if(ui&&ui.running)return {disabled:true,label:'测试中…',
    title:'正在经 :'+port+' 打一次请求（最长 12 秒），结果会留在这一行'};
  if(e&&e.enabled===false)return {disabled:true,label:'测通',
    title:'条目已停用：先在右侧点「启用」，这个口上有 listener 才测得通'};
  if(coreUp===false)return {disabled:true,label:'测通',
    title:'内核不可用（status.core_alive=false）：先让内核起来，再测这条端口'};
  if(e&&e.listener_ok===false){
    const why=e.skip_reason?('这一轮没生成：'+e.skip_reason):'这一轮没生成（内核没收下这条 listener）';
    return {disabled:true,label:'测通',
      title:why+'；没有 listener 就没有可测的端口，先看「状态」列与概览的运行状态'};
  }
  const acct=probeAccount(e);
  const acctCount=(e&&Array.isArray(e.credentials))
    ?e.credentials.filter(c=>c&&c.user).length:0;
  const acctTip=acct
    ?('；用账号 '+acct.user+(acctCount>1?('（共 '+acctCount+' 个账号，默认第一个）'):''))
    :((e&&(e.mode==='random'||e.mode==='chain'))?'；本条目不区分账号':'');
  return {disabled:false,label:'测通',
    title:'经 :'+port+' 打一次 HTTPS 请求：通就回出口 IP、耗时与账号，不通回原因（最长 12 秒）'
      +acctTip+'；结果会留在这一行'};
}
// 失败原因可能多行：行内只放首行（限长），全文进 title。
export function probeReasonLine(s){
  // 先按换行切首行，再把这一行里的空白压成单空格（别把第二行接上来）。
  const first=String(s==null?'':s).split(/\r?\n/)[0];
  const t=first.replace(/\s+/g,' ').trim()||'没给原因';
  return t.length>120?t.slice(0,120)+'…':t;
}
// 「测通」的行内状态：进行中 / 这次的结果 / 服务端记的上一次结果 / 还没测过。
// 结果不能只靠 toast（3.2 秒后消失）：刷新列表后还能从条目自带的 probe 回看。
export function probeInline(e,ui){
  const port=(e&&e.port)||'';
  if(ui&&ui.running)return {cls:'',
    text:'测试中…（经 :'+port+' 打一次请求，最长 12 秒）',
    tip:'请求已经发出，结果会替换这一行'};
  if(ui&&typeof ui.ok==='boolean'){
    if(ui.ok)return {cls:'ok',
      text:'通 · 出口 '+(ui.ip||'—')+' · '+(ui.ms??'—')+'ms'+probeAccountNote(e,ui.user),
      tip:'这次测通的结果：出口 IP、耗时与账号；留在这里可回看'};
    return {cls:'err',text:'不通 · '+(ui.user?('账号 '+ui.user+' · '):'')+probeReasonLine(ui.error),
      tip:'这次测通失败的原因全文：'+String(ui.error||'没给原因')};
  }
  const p=e&&e.probe;
  if(p&&p.ts){
    const when=(typeof p.age_s==='number')?(' · '+ageText(p.age_s)+'前'):'';
    if(p.ok)return {cls:'ok',
      text:'上次测通 · 出口 '+(p.ip||'—')+' · '+(p.ms??'—')+'ms'+probeAccountNote(e,p.user)+when,
      tip:'服务端记下的上一次测通结果'+(typeof p.age_s==='number'?('（'+ageText(p.age_s)+'前）'):'')};
    return {cls:'err',text:'上次不通 · '+(p.user?('账号 '+p.user+' · '):'')+probeReasonLine(p.error)+when,
      tip:'服务端记下的上一次失败原因：'+String(p.error||'没给原因')};
  }
  return {cls:'muted',text:'还没测过',tip:'点「测通」经这条端口打一次请求，结果会留在这里'};
}
// 链式推荐下方的提示：中转是从「有延迟的节点」里挑的、排序也按那批延迟，
// 所以得说清是哪一次测速的数字（换订阅/重启之后可能是几小时前的）。
// 别写「活着的中转」：alive 是「有测速数值」的节点数，超门限的也在里面。
// 三个数以前都读起来像「全部」：alive 不等于中转数（真正当候选的只有最快的
// transits_used 个）；needing 是截断前的条数；shown 才是这次真列出来的条数。
export function chainHintText(d){
  d=d||{};
  const isNum=v=>typeof v==='number';
  const num=v=>isNum(v)?v:0;
  const alive=num(d.alive), used=num(d.transits_used), needing=num(d.needing),
        shown=num(d.shown), skipped=num(d.skipped_no_geo);
  const noCand=num(d.no_candidates), notImp=num(d.not_improved);
  // 受 limit 截断 = 需要救的 - 三种没进 targets 的原因 - 这次列出几条。
  // 五项缺一就算不出：宁可不写，也不拿 0 顶替、更不把原因混回一个差。
  let cut=null;
  if(isNum(d.needing)&&isNum(d.shown)&&isNum(d.skipped_no_geo)
     &&isNum(d.no_candidates)&&isNum(d.not_improved)){
    const rest=needing-noCand-notImp-skipped-shown;
    if(rest>=0)cut=rest;
  }
  const parts=[];
  // 每个数只在回执真的给了它的时候说：缺字段就少说一句，别拿 0 顶替——
  // 「需要救的 0 个（全部在门限内）」是这轮要修的那句假话，缺数时更编不得。
  if(isNum(d.alive)){
    if(alive<=0){
      parts.push('有测速数值的节点 0 个，没有可用的中转');
    }else if(!isNum(d.transits_used)){
      parts.push('有测速数值的节点 '+alive+' 个');
    }else if(alive===used){
      parts.push('有测速数值的节点 '+alive+' 个，都当中转');
    }else{
      parts.push('有测速数值的节点 '+alive+' 个，按延迟取最快的 '+used+' 个当中转');
    }
  }
  if(isNum(d.needing)){
    if(needing<=0){
      parts.push('需要救的 0 个（全部在门限内）');
    }else if(!isNum(d.shown)){
      parts.push('需要救的 '+needing+' 个');
    }else if(shown>0){
      parts.push('需要救的 '+needing+' 个，这次列出前 '+shown+' 个');
    }else{
      parts.push('需要救的 '+needing+' 个，这次一条也没列出');
    }
    // 没列出的按原因分开说；受 limit 截断只报相减算得出的那个数。
    if(isNum(d.no_candidates)&&noCand>0)parts.push('另有 '+noCand+' 个排不出候选，没法救');
    if(isNum(d.not_improved)&&notImp>0)parts.push('另有 '+notImp+' 个链式只会更慢，没法救');
    if(cut!==null&&cut>0)parts.push('另有 '+cut+' 个受 limit 截断，没列出');
  }
  // 候选数报这次每行的实际值（min/max）；不再拿常量 3 当「每条都给 3 个」。
  if(isNum(d.candidates_min)&&isNum(d.candidates_max)&&d.candidates_max>0){
    parts.push(d.candidates_min===d.candidates_max
      ?'每条给 '+d.candidates_min+' 个候选'
      :'每条给 '+d.candidates_min+'–'+d.candidates_max+' 个候选');
  }
  if(isNum(d.skipped_no_geo)&&skipped>0)parts.push('另有 '+skipped+' 个猜不出位置，没法救');
  const stamp=delaysStampText(d);
  parts.push(stamp?('中转按 '+stamp+'的延迟选，估算值只做排序，建成前会实测')
                  :'估算值只做排序，建成前会实测');
  return parts.join('；')+'。';
}
// 空表时的那句话：真没有待救才说「全部在门限内」；有节点待救但全被跳过时，
// 必须说清是哪一种没法救（猜不出位置 / 排不出候选 / 链式更慢 / 受 limit 截断），
// 不许再写「全部在门限内」。
export function chainEmptyText(d){
  d=d||{};
  const isNum=v=>typeof v==='number';
  const num=v=>isNum(v)?v:0;
  if(!isNum(d.needing)){
    // 回执没给待救数时，「表是空的」什么都证明不了：不许说 0，更不许说全部在门限内。
    return '回执没给待救数，看不出哪些节点需要救（重试一次「找中转」）';
  }
  const needing=num(d.needing), skipped=num(d.skipped_no_geo);
  if(needing<=0)return '没有需要救的节点（全部在门限内）';
  if(skipped>=needing)return needing+' 个超门限节点都猜不出位置，没法救';
  if(isNum(d.alive)&&d.alive<=0)
    return '需要救的 '+needing+' 个，但有测速数值的节点 0 个，凑不出中转';
  // 表空但有待救：把「为什么一条都没列出」按原因分开说，别再说成
  // 「其余没算出可用的中转」——链式更慢和被 limit 截断都不是没算出候选。
  const reasons=[];
  if(skipped>0)reasons.push(skipped+' 个猜不出位置');
  if(isNum(d.no_candidates)&&num(d.no_candidates)>0)
    reasons.push(num(d.no_candidates)+' 个排不出候选');
  if(isNum(d.not_improved)&&num(d.not_improved)>0)
    reasons.push(num(d.not_improved)+' 个链式只会更慢');
  // 五项缺一就算不出：skipped_no_geo 缺失时不能拿 0 顶替，再把差额推给 limit。
  if(isNum(d.shown)&&isNum(d.skipped_no_geo)&&isNum(d.no_candidates)
     &&isNum(d.not_improved)){
    const cut=needing-num(d.no_candidates)-num(d.not_improved)-skipped-num(d.shown);
    if(cut>0)reasons.push(cut+' 个受 limit 截断');
  }
  if(reasons.length)return '需要救的 '+needing+' 个，其中 '+reasons.join('，')+'，没列出';
  return '需要救的 '+needing+' 个，这次没列出';
}
// 按钮只说这次真会建几条：以前叫「全部自动试并建条目」，而「全部」只是表里那一段。
export function chainApplyLabel(d){
  const n=(d&&typeof d.shown==='number')?d.shown:0;
  return n>0?'自动试建列出的 '+n+' 条':'自动试建列出的条目';
}
export function chainProbeFirstLine(s){
  const t=String(s==null?'':s).trim();
  return t?t.split(/\r?\n/)[0]:'';
}
export function chainProbeResultHtml(d){
  d=d||{};
  if(d.status==='running'){
    const max=(typeof d.max_s==='number')?d.max_s:CHAIN_PROBE_MAX_S;
    return '<span class="badge info">实测中</span> <span class="muted" style="font-size:12px">'
      +'正在临时建链并实测（最长 '+max+' 秒），结果会留在这里</span>';
  }
  const target=esc(d.target||'—'), transit=esc(d.transit||'—');
  const where=target+' <span class="muted">→</span> '+transit;
  const note=(d.temp&&d.temp.note)
    ?'<div class="muted" style="font-size:11px;margin-top:4px">'+esc(d.temp.note)+'</div>':'';
  if(d.status==='ok'&&d.reachable){
    const ms=(typeof d.latency_ms==='number')?(d.latency_ms+'ms'):'没给延迟';
    let path;
    if(Array.isArray(d.path)&&d.path.length>1){
      path='<span>实际路径 '+esc(d.path.join(' → '))+'</span>'
        +'<span class="muted" style="font-size:11px">（内核 /proxies 的 dialer-proxy）</span>';
    }else{
      path='<span class="warn">'+esc(d.path_note||'内核没给路径')+'</span>';
    }
    const diff=(d.path_note&&Array.isArray(d.path)&&d.path.length>1)
      ?' <span class="muted" style="font-size:11px">'+esc(d.path_note)+'</span>':'';
    return '<div><span class="badge on">通</span> <b>'+where+'</b> · 实测延迟 '+ms+'</div>'
      +'<div style="font-size:12px;margin-top:4px">'+path+diff+'</div>'+note;
  }
  if(d.status==='fail'||d.reachable===false){
    const reason=chainProbeFirstLine(d.reason)||'没给原因';
    const tip=d.detail?(' title="'+esc(d.detail)+'"'):'';
    return '<div><span class="badge off">不通</span> <b>'+where+'</b> · '
      +'<span class="err"'+tip+'>'+esc(reason)+'</span></div>'+note;
  }
  const reason=chainProbeFirstLine(d.reason)||'没给原因';
  return '<div><span class="badge warn">测不了</span> <span class="err">'+esc(reason)+'</span></div>';
}
// 成员列 = 生效成员数/条目成员数：「生效」只表示这个成员还在节点名单里（被删掉的节点进
// dropped_members，不再参与）。它既不是门限内「可用」，也不是接口的 alive（成员里有测速
// 数值的个数）——那两者都在状态列/接口里，别把「3 个成员生效 2 个」读成「2 个能用」。
export function entryRows(list,withAct,emptyText,coreUp,probeUi){
  const MEMBERS_TIP='生效成员数/条目成员数：还在节点名单里的成员（被删掉的节点记在 dropped_members，不算）。这不是「可用性」——门限内可用看节点页「状态」列，成员有无测速数值看接口的 alive。';
  if(!list.length)return '<tr><td colspan="'+(withAct?6:5)+'" class="muted">'+(emptyText||'还没有端口条目，先在下面建一条')+'</td></tr>';
  return list.map(e=>{
    // 成员格两种口径分开：正常给「生效成员/条目成员」；内核没就绪 / 名单还没建立时
    // 只能写「判不了」——那时条目里的名字看起来全不在池里，那只是没加载，不是失效。
    const totalMembers=(e.members||[]).length;
    const activeMembers=(e.members_active||[]).length;
    const members=e.members_state==='unknown'
      ?'<span class="muted" title="内核还没就绪 / 节点名单还没建立：这一轮判不了成员是否失效，不当作失效，也不给重挑">判不了</span>'
      :(activeMembers+'/'+totalMembers);
    let act='';
    if(withAct){
      const ui=probeUi?probeUi[e.port]:null;
      const gate=probeGate(e,coreUp,ui);
      const line=probeInline(e,ui);
      // 显式动作（item 152）：成员被订阅轮换掉 / sticky 账号映射指着池外节点时才出现。
      // 点了才从当前池补，不在合成配置时自动改盘；回执里会写清谁换成了谁。
      const miss=(e.members_missing||[]).length;
      const repairLabel=e.members_state==='dead'?'重挑成员':(miss?'补成员':'修账号映射');
      const repairTip='成员已不在当前池里（或 sticky 账号映射指着池外节点）：从当前池补缺的成员并重建 listener；'
        +'sticky 账号映射会跟着成员改、回执里列明谁换成了谁；specify 的用户名随成员重算。';
      const repair=e.repair_available
        ?`<button class="btn mini" data-act="pe-repair" data-port="${e.port}" title="${esc(repairTip)}">${repairLabel}</button>`
        :'';
      act=`<td class="act">${repair}<button class="btn mini gray" data-act="pe-edit" data-port="${e.port}">编辑</button>`
        +`<button class="btn mini gray" data-act="pe-creds" data-port="${e.port}">连接</button>`
        +`<button class="btn mini gray" data-act="pe-probe" data-port="${e.port}" title="${esc(gate.title)}" aria-label="测试端口 ${e.port} 是否通"${gate.disabled?' disabled':''}>${esc(gate.label)}</button>`
        +`<button class="btn mini gray" data-act="pe-toggle" data-port="${e.port}" data-en="${e.enabled?0:1}">${e.enabled?'停用':'启用'}</button>`
        +`<button class="btn mini gray" data-act="pe-remove" data-port="${e.port}" data-name="${esc(e.name||e.port)}">删除</button>`
        +`<div class="probe-state${line.cls?' '+line.cls:''}" data-probe-port="${e.port}" title="${esc(line.tip)}">${esc(line.text)}</div></td>`;
    }
    return `<tr class="${e.enabled?'':'node-disabled'}"><td>${e.port}</td><td class="name">${esc(e.name||'—')}${e.note?`<div class="muted" style="font-size:11px">${esc(e.note)}</div>`:''}</td><td class="col-mode">${esc(modeText(e.mode))}</td><td class="col-members" title="${esc(MEMBERS_TIP)}">${members}</td><td>${entryState(e)}</td>${act}</tr>`;
  }).join('');
}
// 国家分区表：国家、阈值内节点数/该国家节点总数、阈值、端口（没分配就写「未分配」）。
// 「没在跑」有三种不同原因，别都写成「阈值内没有可用节点」：zones_view 不看
// country_zones 开关，关闭时也照样按阈值算出 members/total（那只是预算，不会建条目）；
// 开关开着但还没同步出条目时，阈值内明明有节点。关闭状态另在端口格给一个行内标记，
// 否则「5/8 + 未分配」只能靠 hover 的 title 才看得懂。
// 第四种「没在跑」是端口条目那条线已经查过的事：口上有别人在应答 / 根本没人听。
// listener_state 与 listen_note 由服务端从 port_entries_view 顺过来（同一轮只探一次），
// foreign / none 是证据确凿的故障，端口格必须写出来；ok / unknown / 没查（null）不报警
// ——unknown 是「判不了」，把内核重建 listener 的那几秒报成故障等于天天假报警。
export function zoneRows(list,enabled){
  if(!list.length)return '<tr><td colspan="4" class="muted">'+(enabled?'还没有国家分区：等下一轮自动测速，或点「立即同步」':'国家分区没开：设置页打开后每轮自动测速完会同步')+'</td></tr>';
  return list.map(z=>{
    const port=z.port?String(z.port):'<span class="muted">未分配</span>';
    let why='';
    let flag='';
    if(z.active){
      why='';
    }else if(!enabled){
      why='country_zones 开关没开：这张表只是按当前阈值算的预算，去「设置」页打开 country_zones 才会建条目、生成 listener';
      flag=' <span class="muted" style="font-size:11px">分区关闭</span>';
    }else if(z.members>0){
      why='开关已开，这条分区还没生成条目：等下一轮自动测速跑完，或点上面的「立即同步」';
    }else{
      why='阈值内没有可用节点，这条分区当前不生成 listener';
    }
    let listen='';
    if(z.listener_state==='foreign'||z.listener_state==='none'){
      const label=z.listener_state==='foreign'?'端口被别的服务占着':'端口没在监听';
      const note=z.listen_note||label;
      listen=' <span class="badge off clip" title="'+esc(note)+'">'+label+'</span>';
      // 故障在前，原来那句「为什么没在跑」跟在后（开关关着时两件事同时成立）。
      why=why?note+' '+why:note;
    }
    return '<tr class="'+(z.active?'':'node-disabled')+'" title="'+esc(why)+'">'
      +'<td class="name">'+esc(z.label)+' <span class="muted" style="font-size:11px">'+esc(z.code)+'</span></td>'
      +'<td>'+z.members+'<span class="muted">/'+z.total+'</span></td>'
      +'<td>'+z.threshold_ms+'</td><td>'+port+flag+listen+'</td></tr>';
  }).join('');
}
// 端口页那行提示：范围、三态各自的判据、以及「这些提示是按哪一轮测速判的」。
// 以前只写「测速超门限、timeout、没测过」，读起来像此刻的事实；现在徽标里自带时刻
// （服务端把「按 N 分钟前那次测速 / 不知道是哪次测的」写进原因文字），这里说清去哪看，
// 不在这里再算一次年龄——同一个数在两处算，两处迟早会互相打脸。
export function portsHint(meta){
  const first=(meta&&meta.first)||'', last=(meta&&meta.last)||'';
  const src=(meta&&meta.source==='file')?'文件':'默认';
  return '端口范围来自 configs/ports.conf 的 range（'+first+'-'+last+'，'+src+'）；越界保存会被拒绝。'
    +'chain 条目的状态看三态：可用 / 慢但可用（测速超门限、timeout、没测过——出口不变，只写提示）/ 实测不通（「测通」明确失败）；手写的 via 不会被改写。'
    +'「偏慢 / timeout / 未测速」是某一轮测速的结论，徽标里写着它是按哪一次测的（服务端给不出时刻就明写「不知道是哪次测的」），不是此刻的探测。';
}
// 关闭状态那句提示以前让人去点「立即同步」看预算——那条路径（sync_country_zones）在关闭时
// wanted 恒空，只会把已有自动条目清掉并回「0 个国家」，一个预算数都给不出来。现在写实话：
// 表已经按当前阈值算好（阈值内/总数），预算要用上面的「预览」，它只读、不写入。
export function zonesHint(d,autoCount){
  const thr=(d&&d.zone_threshold_ms)??1000;
  // 「阈值内有几个节点」是按某一次测速算的：把那次的时间说出来，别当成此刻的事实。
  const stamp=delaysStampText(d);
  const basis=stamp?('（成员数是按 '+stamp+'的延迟算的）'):'';
  if(d&&d.zone_enabled){
    return '阈值 '+thr+'ms：延迟 ≤ 阈值的节点收进分区，超阈值 / 超时 / 禁用自动移出；一个国家为零个节点就删条目、把端口还回去。当前 '+autoCount+' 个国家有端口'+basis+'。';
  }
  return '阈值 '+thr+'ms：下表已按这个阈值算好每个国家阈值内有几个节点（阈值内/总数）'+basis+'，打开「设置」页的 country_zones 才会真的建条目。'
    +'关闭状态下「立即同步」只清掉已有自动条目、不给预算——要看会分几个国家，用上面的「预览」（只读，不写入）。';
}
// 预览 toast 的正文（验收口径原话）；逐国明细放在下面的 zonePreviewRows 里。
export function zonePreviewLine(d){
  const rows=(d&&d.zones)||[];
  const stamp=delaysStampText(d);
  return '按阈值 '+d.threshold_ms+'ms 会分 '+rows.length+' 个国家（预览，未写入'+(stamp?('；按 '+stamp+'的测速算'):'')+'）';
}
export function zonePreviewRows(d){
  const rows=(d&&d.zones)||[];
  if(!rows.length)return '这个阈值下没有任何国家有节点：不会建自动条目。';
  return rows.map(z=>z.label+'（'+z.code+'） '+z.members+'/'+z.total+' 个节点 → '+(z.port?'端口 '+z.port:'端口未分配')).join('；');
}
// 设置页分区阈值旁的提示：同阈值会分几个国家。写清「关闭时只是预算」，别让人以为已经建了。
export function zoneSettingHint(d){
  const rows=(d&&d.zones)||[];
  const stamp=delaysStampText(d);
  return '按这个阈值会分 '+rows.length+' 个国家'
    +(d&&d.enabled?'（开启中，每轮自动测速完会同步）':'（country_zones 关闭：只是预算，打开才会真的建条目）')
    +(stamp?('；按 '+stamp+'的测速算的'):'');
}
// 「连接」对话框给出去的是「怎么连」，所以它也必须回答「这个口现在是谁在应答」——
// 这是同一条线上第四个「用户的动作」：条目表挂了红徽标、测通也会先问一句，但用户真正
// 会照做的是把这段地址粘进客户端；粘进一个别人占着的口，流量进的是对方的服务。
// （NAS 上 Home Assistant 占着端口就是这种形态：面板照样给出一串能粘的地址。）
// 判据与条目表 / 测通同源（服务端 listener_state）：foreign 与 none 是证据确凿的故障，
// unknown 与没查一律不报警——别把内核重建 listener 的那几秒报成故障。
export function credsWarn(e){
  if(!e)return '';
  if(e.enabled===false){
    return '这条条目已停用：这个口上没有 listener，现在连它一定失败——先在列表里点「启用」。';
  }
  if(e.listener_state==='foreign'){
    return `端口 ${e.port} 上是别人的服务在应答（回话不是本池内核的 SOCKS5 握手）：内核这条 listener 没建成。`
      +'现在把下面这段粘进客户端，流量进的是对方的服务，不是本池的出口；'
      +'先停掉占着这个口的服务，再点「重载」重建 listener；或给这条条目换一个端口。';
  }
  if(e.listener_state==='none'){
    return `端口 ${e.port} 上没有任何进程在监听：内核这条 listener 没建成`
      +'（看 runtime/mihomo.log 里的 listen err），现在连它一定失败。点「重载」重建 listener，或给这条条目换一个端口。';
  }
  return '';
}
