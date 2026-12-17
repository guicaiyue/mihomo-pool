import { ageText, clockText, esc, processScopeText, processSincePhrase, processStart, processStartClockBrief, processStartClockPhrase, processStartPhrase } from './format.js';
import { $ } from './dom.js';
import { STATUS } from './store.js';

// 「上次测速」卡：以前失败时整块换成一句「上次出错: …」，同时丢了三件事——
// 上一次**成功**是哪一刻、那时测出多少个数（页面上每一处「按 N 分钟前那次测速」
// 用的正是那批数）、以及这是第几次失败、多久再试。现在失败走 status.auto_health，
// last_auto_test 永远是上一次成功的那轮，两件事分开说：
//   主行 = 那次成功的数（带钟点）  副行 = 「此后自动测速一直在失败」+ 次数 + 最近一次 + 多久重试
// 判据全在服务端（auto_health_view），这里不自己数次数、不自己算退避。
export function autoCardText(at,h){
  h=h||{};
  const fails=Number(h.failures||0)||0;
  const measured=typeof at.measured==='number'?at.measured:at.ok;
  const usable=typeof at.usable==='number'?at.usable:null;
  const when='上次 '+(typeof at.ts==='number'?clockText(at.ts):'—');
  const main=(usable===null)?(when+' · '+measured+'/'+at.total+' 测出数值'):(when+' · '+usable+'/'+at.total+' 可用');
  const counts=(usable===null)?'':(measured+' 个测出数值');
  if(!fails)return {html:esc(main),sub:counts};
  // 失败这条路。时点与退避给不出就整段不写——「0 秒前」「马上重试」比不写更坏。
  const why=h.last_fail?runClip(String(h.last_fail),60):'';
  const ago=(typeof h.last_fail_age_s==='number')?('最近一次在 '+ageText(h.last_fail_age_s)+'前'):'';
  const retry=(typeof h.retry_in_s==='number')?(h.retry_in_s>0?('约 '+h.retry_in_s+' 秒后重试'):'正在重试'):'';
  const bits=[ago,why?'原因：'+why:'',retry].filter(Boolean).join('，');
  const sub=(counts?counts+'；':'')+'自动测速已连续失败 '+fails+' 次'+(bits?('（'+bits+'）'):'');
  const title='这张卡上面的数是上一次成功那轮的（'+when+'）；此后自动测速一直在失败，'
    +'已连续 '+fails+' 次'+(bits?('（'+bits+'）'):'')
    +'。这一页其它地方的延迟也还是那次成功测出来的——每处自己写着是哪一刻的。';
  return {html:esc(main),sub:sub,subBad:true,title:title};
}
// 一次都没成功过时的正文：这时候写「等待首轮…」是假话——它已经试过很多次了。
// 与 autoCardText 分开是因为两者说的不是同一件事（一个说「数是旧的」，一个说「还没有数」）。
export function autoCardEmptyText(h){
  h=h||{};
  const fails=Number(h.failures||0)||0;
  const why=h.last_fail?runClip(String(h.last_fail),60):'';
  const ago=(typeof h.last_fail_age_s==='number')?('，最近一次在 '+ageText(h.last_fail_age_s)+'前'):'';
  const retry=(typeof h.retry_in_s==='number')?(h.retry_in_s>0?('，约 '+h.retry_in_s+' 秒后重试'):'，正在重试'):'';
  return {
    text:'自动测速一直没成功过（已连续失败 '+fails+' 次'+ago+'）'
      +(why?('：'+why):'')+retry,
    title:'自动测速在服务器后台运行，与本网页是否打开无关；它一次都没成功过，'
      +'所以现在没有任何延迟数字可用（不是「刚测过、全部超时」）。原因：'+(why||'服务端没给'),
  };
}
// 卡片正文 = 主行 + 副行；两张概览卡共用，别各拼各的（拼法不一致时副行样式会走样）。
// subBad 只是给副行换个颜色——形状不变的那句话也要看得见（与绿点同一套做法）。
export function cardLine(t){return t.html+(t.sub?('<span class="sub'+(t.subBad?' err':'')+'">'+t.sub+'</span>'):'')}
// 「端口条目」卡：以前只数条数（来自 /status.port_entries），于是「运行中 · 3」在
// 一条 listener 被宿主上别的服务占走时照样这么写——条目表挂红徽标是后面才有的
// （listener_state），可是概览才是先看的那一页。判据与 port_entries_view 同源：
// 只读 /portentries 已经带回来的证据，不在这里自己探测（一个口一轮只握手一次）。
// 三种「这条端口不存在」分开说，别混成一句「异常」：
// · 口上是别人的服务（foreign）/ 没在监听（none）：listener 没建成，配置却被收下了；
// · 没生成（skip_reason，除了「已停用」）：成员没了 / 端口越界，这条口根本不在内核里。
// unknown 与 null（没查 / 停用 / 内核没应答）一律不报警：那是「判不了」，内核重建
// listener 的那几秒天天有，拿它报警就是假故障。
export function entryCardText(entries,fallback){
  const base='条数来自 /status；口上是谁在应答要看「端口」页';
  const title='口上是别人的服务 / 没在监听 = 内核没建成这条 listener（配置仍被收下）；'
    +'没生成 = 成员没了或端口越界。明细见「端口」页';
  if(!Array.isArray(entries)){
    const n=(typeof fallback==='number'&&fallback>=0)?fallback:0;
    return {html:esc(String(n)),sub:'',title:base};
  }
  const live=e=>e.enabled!==false;
  const foreign=entries.filter(e=>live(e)&&e.listener_state==='foreign');
  const none=entries.filter(e=>live(e)&&e.listener_state==='none');
  const missing=entries.filter(e=>live(e)&&e.listener_state!=='foreign'&&e.listener_state!=='none'
    &&!!e.skip_reason&&e.skip_reason!=='已停用');
  // 成员被订阅轮换掉、但条目这一轮还在（partial）或账号映射失效时，状态列不会报红；
  // 概览这一行得先把「有条目要重挑」说出来，否则只有翻到端口页才发现。
  const repairable=entries.filter(e=>live(e)&&e.repair_available);
  const parts=[];
  if(foreign.length)parts.push(foreign.length+' 条口上是别人的服务');
  if(none.length)parts.push(none.length+' 条端口没在监听');
  if(missing.length)parts.push(missing.length+' 条没生成');
  if(repairable.length)parts.push(repairable.length+' 条成员失效可重挑');
  const html=esc(String(entries.length));
  if(!parts.length)return {html,sub:'',title};
  const detail=[].concat(
    foreign.map(e=>e.port+' 口上是别人的服务'),
    none.map(e=>e.port+' 没在监听'),
    missing.map(e=>e.port+' 没生成'+(e.skip_reason?('（'+e.skip_reason+'）'):'')),
    repairable.map(e=>e.port+' 成员可重挑')
  ).join('；');
  // 副行走 innerHTML（要转义）；title 走 el.title 属性赋值，那里的文本不再解码，
  // 转义了反而会把 &quot; 这类实体原样显示在 tooltip 里。
  return {html,sub:'<span class="err">⚠ '+esc(parts.join(' · '))+'</span>',title:title+'：'+detail};
}
// 缓存卡：正文只认 cache_usable（未停用且 ≤ 门限），分母是节点总数（与「上次测速」卡一致）。
// cache_fresh 是老的「有测速记录数」——线上 301 条记录里真正可用的只有 2，
// 把它当可用数写就是这张卡以前和「2/301 可用」互相打脸的原因。
// cache_measured 是其中真拿到延迟数值的（超时记 "x" 不算），放在副行。
// 「缓存」这个限定词必须落在副行：390 窄屏下主行（30px）"2/301 可用" 已经正好占满
// 256px，再塞「（缓存）」会横向溢出 6px（实测），副行本来就是放次级口径的地方。
//
// 多久以前测的（cache_age_s）也要落在副行：「2/301 可用」本身不带时间，而这个数
// 可能是上一个进程写下的（重启 = 每次上线都会出现），也可能是几天前的。只说
// 「缓存」不够——看的人分不清「刚才没测」和「三天前测的」，那就等于把旧数字
// 当成此刻的事实。服务端给不出时间（cache_age_s 不是数字）时宁可不写时间，
// 也不要写「0 秒前」。
// cache_stale = 缓存里还留着、但已经不在节点名单里的记录（换订阅之后有一批），
// 它们不进上面两个数，只在这里说一句，别让人以为缓存里只有看得到的这些。
export function cacheCardText(st){
  const measured=typeof st.cache_measured==='number'?st.cache_measured:(st.cache_fresh||0);
  const total=(typeof st.node_count==='number'&&st.node_count>0)?st.node_count:measured;
  const usable=typeof st.cache_usable==='number'?st.cache_usable:null;
  const age=(typeof st.cache_age_s==='number')?st.cache_age_s:null;
  const stale=(typeof st.cache_stale==='number')?st.cache_stale:0;
  const title='来自缓存（最近一次测速）的结果，可能已过期；点『立即测速』刷新。可用 = 未停用且延迟 ≤ 门限；'
    +'有测速记录 = 缓存里拿到延迟数值的节点数（超时不计）'
    +(stale>0?('；另有 '+stale+' 条记录属于已不在节点名单里的节点，不计入'):'');
  const bits=['缓存'];
  if(age!==null)bits.push(ageText(age)+'前测的');
  bits.push(measured+' 个有测速记录');
  if(stale>0)bits.push('另有 '+stale+' 条已不在名单');
  const sub=bits.join(' · ');
  // 一条测速记录都没有（还没测过、也没有落盘结果）：别写「0/0 可用」给一个看起来
  // 正常的数，直接说没有——0/0 那种「全绿」的观感正是这一族以前骗人的方式。
  if(usable===null||(measured===0&&total===0))return {html:esc('—'),sub:'还没有测速记录',title};
  return {html:esc(usable+'/'+total+' 可用'),sub,title};
}
export function renderCacheCard(st){
  const el=$('#c-fresh');
  const t=cacheCardText(st||{});
  el.title=t.title;
  el.innerHTML=cardLine(t);
}
// 概览「端口条目」卡：拿到 /portentries 之后按同一份 listener 证据重画（探不了的不报警）。
export function renderEntryCard(entries,fallback){
  const el=$('#c-entries');
  if(!el)return;
  const t=entryCardText(entries,fallback);
  el.title=t.title;
  el.innerHTML=cardLine(t);
}
export function renderAutoCard(at,h){
  const el=$('#c-auto');
  const head='可用 = 未停用且延迟 ≤ 门限；测出数值 = 本轮拿到延迟数字的节点数（超时不计）。自动测速在服务器后台运行，与本网页是否打开无关';
  el.title=head;
  h=h||{};
  // 老服务端的回执（失败时 last_auto_test 就是 {ts,error}）：照实说，并说清这时
  // 「上一次成功是什么时候」它没给——那也是不知道，不许编一个。
  if(at&&at.error){
    el.innerHTML='<span class="err">'+esc('上次测速出错：'+at.error)+'</span>';
    el.title=head+'；这张回执没说上一次成功是哪一刻，所以面板不知道这页上的旧延迟有多旧——看各处的时刻';
    return;
  }
  const off=(h.enabled===false)||(h.enabled===undefined&&!!(STATUS.settings&&STATUS.settings.auto_test_s===0));
  if(at&&typeof at==='object'&&typeof at.ts==='number'){
    const t=autoCardText(at,h);
    el.innerHTML=cardLine(t);
    if(t.title)el.title=head+'；'+t.title;
    return;
  }
  if(off){el.textContent='已关闭（设置里可开）';return;}
  const fails=Number(h.failures||0)||0;
  if(fails){
    const t=autoCardEmptyText(h);
    el.innerHTML='<span class="err">'+esc(t.text)+'</span>';
    el.title=head+'；'+t.title;
    return;
  }
  el.textContent='等待首轮…';
}
// ── 「运行状态」卡：内核自动重启这条路上，以前面板只会说三个字 ──
// 内核退出后面板会自己把它拉回来，卡上写「内核已退出·自动重启中」——听着像在好转，
// 可是**试了几次、为什么起不来、多久再试、拉起来之后那些端口还在不在**，四件事
// 全在服务器日志里（runtime/service.log），面板一个字都不说。用户唯一能看到的
// 「跑得好好的」和「一直在失败」在这张卡上长得一模一样。
// 现在四件事全部照抄 status.core_health（见 core_health_view），这里不自己推断：
// 「重启了几次」「核对过没有」这类结论在两处各算一遍，迟早会互相打脸。
export function runHealth(s){
  const h=(s&&typeof s.core_health==='object'&&s.core_health)?s.core_health:{};
  return h;
}
export function runClip(t,n){
  // 卡片只有一行：把「内核启动即退出(code=1)：…」这类长原因截断，完整原因在 title 里。
  const s=String(t??'');
  return s.length>n?(s.slice(0,n-1)+'…'):s;
}
export function runCardText(s){
  s=s||{};
  const base=s.last_error?String(s.last_error):'';
  if(s.runtime_ok)return {text:'运行中',title:base||'内核在应答；端口上是谁在应答看「端口」页'};
  if(s.core_alive===false){
    const h=runHealth(s);
    const fails=Number(h.failures||0);
    // 内核已经退出、但**还没失败过**：服务器还没轮到它试（或者正在试），这句不算谎。
    if(!fails)return {text:'内核已退出·自动重启中',title:[base,'尚未记录到重启失败（后台每 5 秒探一次）'].filter(Boolean).join('；')};
    const why=h.last_fail?runClip(h.last_fail,60):'';
    const retry=(typeof h.retry_in_s==='number')
      ?(h.retry_in_s>0?('；约 '+h.retry_in_s+' 秒后重试'):'；马上重试'):'';
    const when=(typeof h.last_fail_age_s==='number')?('（最近一次失败在 '+ageText(h.last_fail_age_s)+'前）'):'';
    return {
      text:'内核已退出·自动重启中：已连续失败 '+fails+' 次'+(why?('（'+why+'）'):'')+retry,
      title:[base,'已连续失败 '+fails+' 次'+when+(why?('：'+h.last_fail):''),
             '自动重启是面板自己做的（后台每 5 秒探一次，失败按 10s→5min 退避）；内核起不来时端口一个都不会在']
        .filter(Boolean).join('；')
    };
  }
  return {text:'未就绪',title:base||'还没导入配置：内核本来就不该在'};
}
export function runCardTitle(s){
  s=s||{};
  const h=runHealth(s);
  const bits=[];
  // 重启次数是**进程内**计数：没有起点就只能读成「累计」，而 3 次/10 分钟（内核在
  // 崩溃循环里）与 3 次/5 天（偶发）在卡上一模一样。起点可用时把这句话挂在这次
  // 启动上；不可用时照实说不知道——两者都不许编一个时刻。
  if(typeof h.restarts==='number'&&h.restarts>0){
    const when=(typeof h.last_restart_age_s==='number')?('最近一次在 '+ageText(h.last_restart_age_s)+'前'):'不知道是多久以前';
    if(processStart(s).known){
      bits.push(processStartPhrase(s)+'，自那以来面板自动拉起过内核 '+h.restarts+' 次，'+when);
    }else{
      bits.push('面板自动拉起过内核 '+h.restarts+' 次（'+processStartPhrase(s)+'），'+when);
    }
  }else if(h.restarts===0){
    // 「这次起来还没坏过」与「从来没坏过」以前在卡上完全一样（这句只在 restarts>0
    // 时出现，面板一重启就消失）。起点可用时明确写成「自那一刻以来没重启过」。
    const since=processSincePhrase(s);
    if(since)bits.push(since+'，面板没自动重启过内核');
  }
  // 自动重建 listener 之后有没有逐口核对过：checked=false 是「没核对」，
  // checked=true 且 problems 为空才是「查了，都由本池应答」。这两件事必须分开说。
  const where=(h.check_kind==='startup')?'开机那次重载':'自动拉起内核之后';
  if(h.checked===true){
    const probs=Array.isArray(h.listener_problems)?h.listener_problems:[];
    const un=Array.isArray(h.listener_unchecked)?h.listener_unchecked:[];
    // 「确认是本池在应答」的口数只照抄服务端 listeners_ok（服务端口径：只数 state==ok），
    // 不在面板里拿 listeners_count 去减 unchecked.length 再算一遍——同一件事两处算，
    // 迟早打脸（3 个口里 1 个没查到，以前这里写「3 个口都还是本池在应答」）。
    const okN=(typeof h.listeners_ok==='number')?h.listeners_ok:null;
    // 「判不了」（连上不回话 / 超时 / 回的字节不认识）与「没查到」是两件事，服务端
    // 分开给。老服务端没有这个字段时是 null：只说「这个服务端没给」，既不印 undefined，
    // 也不把剩下的口推成「确认」——判不了就是判不了。
    const unk=Array.isArray(h.listener_unknown)?h.listener_unknown:null;
    const when=(typeof h.listeners_age_s==='number')?(ageText(h.listeners_age_s)+'前'):'不知道哪一次';
    const head=when+'的'+where+'逐口核对：';
    if(probs.length){
      bits.push(head+probs.length+' 个口上不是本池在应答（'
        +probs.map(x=>(x.port+'='+(x.state==='foreign'?'别人的服务在应答':(x.state==='none'?'没人听':x.state)))).join('、')
        +'）。这是那次核对的结论，此刻的状态看「端口」页');
    }else if(okN===null){
      bits.push(head+'这个服务端没给「确认是本池在应答」的口数'
        +'（面板与服务端版本不一致）：到底几个口确认了，面板不知道');
    }else if(okN>0){
      // 三类分开说：确认照抄 okN；没查到（un）、判不了（unk）各占一个从句，
      // 谁也不许并进「确认」那个数里。
      const after=[];
      if(un.length)after.push('另有 '+un.length+' 个口没查到（不算核对过）');
      if(unk===null)after.push('「判不了」的口数这个服务端没给：上面那 '+okN
        +' 个确认里有没有判不了的口，面板不知道');
      else if(unk.length)after.push('另有 '+unk.length+' 个口判不了（连上不回话 / 超时，不算确认）');
      bits.push(head+okN+' 个口确认是本池在应答'+(after.length?('；'+after.join('；')):''));
    }else if(un.length||(unk&&unk.length)){
      // 一个口都没确认：不许出现「0 个口都…」/「0 个口确认」，那是比证据强的结论。
      // 没查到几个、判不了几个，分开数着一起说。冒号后面平铺着接（item 139）：
      // 以前整句外面再套一层括号，成了「…没核到（2 个口判不了（连上不回话 / 超时））」，
      // 同一句两层括号读起来拗口；判不了的那层括号保留，外面那层去掉。
      const why=[];
      if(un.length)why.push(un.length+' 个口没查到');
      if(unk&&unk.length)why.push(unk.length+' 个口判不了（连上不回话 / 超时）');
      bits.push(head+'这一轮一个口都没核到：'+why.join('、'));
    }else{
      // 一个端口条目都没有：也就没什么可核对的。
      bits.push(head+'没有端口条目，没什么可核对的');
    }
  }else if(h.check_error){
    bits.push(where+'没能核对端口（'+runClip(h.check_error,80)+'）：那时口上是谁在应答，面板不知道');
  }
  return bits.join('；');
}
// ── 内核日志那一行：多大、上限多少、轮转过没有 ──
// runtime/mihomo.log 是内核 stdout/stderr，面板只管追写、从来不会删——盘写满之后
// 第一件坏的事是所有状态写盘（条目/设置存不进去）。服务端现在自己轮转（超过上限先
// 把尾部另存为 mihomo.log.1，再把原文件截成 0），这里只照抄 status.logs 的结论，
// 不自己再算一遍大小/次数/时点：同一件事在两处各算一次，迟早会互相打脸。
//
// 必须分得开的几种话（以前这些在面板上都不存在，旧服务端更是连字段都没有）：
//   · 没有 logs 字段 → 不知道多大（绝不是「0 MB」）；
//   · 大小读不出来 → 说读不出来 + 原因；
//   · 从没轮转过（也没 .1）→ 还没轮转过；
//   · 本进程轮转过 → 次数 + 最近一次多久前 + 从日志文件上截掉多少；
//   · 本进程没轮转过但盘上有 .1 → 进程重启前轮转过（不许说「还没轮转过」）；
//   · 有 .1 → 追加「mihomo.log.1 留着最近一次轮转的尾部 Z（W 前）」；
//   · 轮转失败 → 标红 + 原因。
// 注意「截掉」的语义：truncated_bytes 是本进程从 mihomo.log 上截掉的字节，其中最多
// 1 MiB 就在 .1 里（而 .1 每轮被覆盖，更早的尾部已经不在了）——所以这里不写「丢」，
// 「截掉」不等于「还能查到」，也不是「从盘上消失了多少」。
export function logCardText(logs,st){
  const head='内核 stdout/stderr 都写在 runtime/mihomo.log：超过上限时先把尾部 1 MB 另存为 '
    +'mihomo.log.1（只留完整行），成功之后才把原文件截成 0——copytruncate，轮转那一瞬间'
    +'正在写的那一行可能被截掉；mihomo.log.1 每次轮转都会被覆盖，更早的尾部已经不在了，'
    +'「截掉」不等于「还能查到」；GET /api/v1/status 只读，取数时从不动这些文件';
  const t=(logs&&typeof logs==='object')?logs:null;
  const m=(t&&t.mihomo&&typeof t.mihomo==='object')?t.mihomo:null;
  if(!m){
    return {text:'不知道内核日志多大',bad:false,
      title:head+'；这个服务端没有 logs 字段（服务端与面板版本不一致）：日志多大、轮转过没有，面板都不知道'};
  }
  if(m.exists===false){
    return {text:'内核日志还没有（内核还没启动过）',bad:false,title:head};
  }
  if(typeof m.size_bytes!=='number'){
    const why=m.error?('：'+m.error):'';
    return {text:'内核日志多大读不出来'+why,bad:true,
      title:[head,m.error].filter(Boolean).join('；')};
  }
  // 轮转这件事：本进程的计数重启会归零，但盘上的 .1 是上一轮的证据——
  // 那时说「还没轮转过」就是假话（本仓库的规矩：证据不因重启消失）。
  // 「本进程」是哪一刻起的由 status.process 给，三处状态横幅（logs / state_write /
  // state_errors）都指向同一个起点；给不出时照实说不知道，绝不编一个时刻。
  // 可见文字只给时刻（年龄在 title 里）：这句话后面紧跟着「最近 N 分钟前」。
  const startNote='（'+processStartClockPhrase(st)+'）';
  let rot;
  if(m.last_rotate_source==='process'){
    const when=(typeof m.last_rotate_age_s==='number')
      ?('最近 '+ageText(m.last_rotate_age_s)+'前'):'最近一次时刻不明';
    rot='本进程轮转过 '+(Number(m.rotations)||0)+' 次'+startNote+'，'+when
      +'，从日志文件上截掉 '
      +((typeof m.truncated_text==='string'&&m.truncated_text)?m.truncated_text:'不知道多少字节');
  }else if(m.last_rotate_source==='file'){
    rot='进程重启前轮转过'+startNote;
  }else{
    rot='还没轮转过'+startNote;
  }
  // .1 的这句两个分支都要有（以前只有 file 分支说）：它才回答「还能查到多少」。
  let keptNote='';
  const rf=(m.rotated_file&&typeof m.rotated_file==='object')?m.rotated_file:null;
  if(rf){
    const name=rf.name||'mihomo.log.1';
    const when=(typeof rf.age_s==='number')?(ageText(rf.age_s)+'前'):'时刻不明';
    const howbig=(typeof rf.bytes_text==='string'&&rf.bytes_text)
      ?(rf.bytes_text+'（'+when+'）'):('（'+when+'）');
    keptNote='；'+name+' 留着最近一次轮转的尾部 '+howbig;
  }
  let text='内核日志 '+m.size_text+' / 上限 '+(m.cap_text||'不知道')+'（'+rot+'）'+keptNote;
  let bad=false;
  if(m.error){
    // 轮转失败（权限 / 盘满）：原文件没动，所以这里必须标红并写上原因。
    text+='；'+m.error;
    bad=true;
  }else if(typeof m.cap_bytes==='number'&&m.size_bytes>m.cap_bytes){
    // 刚过上限、还没轮到 60 秒那次检查：照实说「超了」，但不冒充「已经处理」。
    text+='；已超过上限，后台检查时会轮转';
  }
  return {text:text,bad:bad,title:head+'；'+processScopeText(st)+'；'
    +'从日志文件上截掉的字节包括随后写进 .1 的那段（最多 1 MiB），不是「从盘上消失了'
    +'多少」，也不是「还能查到多少」；.1 每次轮转都被覆盖，更早的尾部已经不在了'};
}
// ── 状态文件读不出来：坏文件被按「空状态」启动，和「本来就没有」必须分得开 ──
// 服务端把两件事分开给：state_errors 属于**这一次启动**（读不出来 → 已经按空状态起来了），
// state_history 是**盘上留着的证据**（*.broken-* 文件）。前者说清丢了什么、代价是什么；
// 后者说这事发生过、原文件还在——重启会清掉前者，清不掉后者。
export function stateErrorRows(st){
  const out=[];
  const errors=(st&&Array.isArray(st.state_errors))?st.state_errors:[];
  const hist=(st&&Array.isArray(st.state_history))?st.state_history:[];
  errors.forEach(raw=>{
    const e=raw||{};
    const file=e.file||'（服务端没说哪份文件）';
    const why=e.reason?('（'+e.reason+'）'):'';
    const cost=e.consequence?('：'+e.consequence):'';
    let kept;
    if(e.kept)kept='。原文件已另存为 '+e.kept;
    else if(e.kept_moved===false)kept='。原文件没能挪走，仍在原处——先手工备份它';
    else kept='。原文件没能另存';
    // 「这一次启动」到底是哪一刻：起点由 status.process 给（与 logs / state_write
    // 同一处）；可见文字只给时刻（后面常跟「N 分钟前」这类年龄），年龄进 title；
    // 给不出就说不知道，绝不写「刚启动」。
    out.push({
      text:file+' 读不出来'+why+'，这次按空的状态启动，'+processStartClockBrief(st)+cost+kept,
      title:processStartPhrase(st),
    });
  });
  hist.forEach(raw=>{
    const h=raw||{};
    const file=h.file||'（未知文件）';
    const when=h.age_text||'时刻不明';
    out.push({text:'以前有一次启动时 '+file+' 读不出来（'+when+'）——那是当时留下的原文件，处理完可以删掉',
              title:''});
  });
  return out;
}
export function stateErrorLines(st){
  return stateErrorRows(st).map(row=>row.text);
}
// 与 stateErrorLines 逐行对齐的 title：可见行只给起点时刻，年龄在这里。
export function stateErrorTitles(st){
  return stateErrorRows(st).map(row=>row.title);
}
// ── 写盘失败：和上面「读不出来」是两件事，各自一条横幅 ──
// 服务端在 status.state_write 里给：本进程失败次数 + 最后一次的 file/reason/age_s/
// consequence。年龄由服务端算；这里只照抄，不再减一次时间。age_s 为 null 时写
// 「时刻不明」——写成 0 会被读成「刚失败的」。
export function stateWriteParts(st){
  const w=(st&&typeof st.state_write==='object'&&st.state_write)?st.state_write:null;
  if(!w)return {text:'',title:''};
  if(w.last==null){
    if(typeof w.failures!=='number')return {
      text:'写盘失败记录不可用：不知道这个进程有没有写盘失败',title:''};
    return {text:'',title:''};
  }
  const e=w.last||{};
  const file=e.file||'（服务端没说哪份文件）';
  const why=e.reason?String(e.reason):'服务端没给原因';
  const age=(typeof e.age_s==='number')?('，'+ageText(e.age_s)+'前'):'，时刻不明';
  const cost=e.consequence?String(e.consequence):'服务端没给后果';
  let line='上一次写盘没成功：'+file+'（'+why+age+'），后果：'+cost;
  if(typeof w.failures==='number'&&w.failures>1)line+='；本进程已累计 '+w.failures+' 次';
  // 失败次数是进程内计数：起点由 status.process 给，与 logs / state_errors 同一处；
  // 可见文字只给时刻（这行前面已经有「最近一次 N 分钟前」的年龄），年龄进 title；
  // 不知道起点时写「不知道」，绝不把它说成「刚启动」。
  line+='；'+processStartClockBrief(st);
  return {text:line,title:processScopeText(st)};
}
export function stateWriteLine(st){
  return stateWriteParts(st).text;
}
export function stateWriteTitle(st){
  return stateWriteParts(st).title;
}
export function renderStateWriteBanner(st){
  const box=$('#state-write');
  if(!box)return;
  const line=stateWriteLine(st);
  box.textContent='';
  if(!line){box.style.display='none';return}
  box.style.display='block';
  const row=document.createElement('div');
  row.textContent='⚠ '+line;
  row.title=stateWriteTitle(st);
  box.appendChild(row);
}
export function renderStateBanner(st){
  const box=$('#state-errors');
  if(!box)return;
  const lines=stateErrorLines(st);
  const titles=stateErrorTitles(st);
  box.textContent='';
  if(!lines.length){box.style.display='none';return}
  box.style.display='block';
  lines.forEach((line,i)=>{
    const row=document.createElement('div');
    // 纯文本：这句话里没有 Markdown，塞进来的永远是字面量（文件名/异常串）
    row.textContent='⚠ '+line;
    // 起点年龄在这里（可见行只给时刻，避免和后面的「N 分钟前」串成两个年龄）。
    if(titles[i])row.title=titles[i];
    box.appendChild(row);
  });
}
// 鉴权横幅（item 112）：服务端说「没设 MPOOL_TOKEN」或「还在用示例值」时，进去之后
// 必须一直看得见——它说的是「同网段谁都能改端口条目 / 设置 / 重载 / 导入订阅」，
// 不是 3 秒就消失的 toast。weak 由服务端判（auth_state 一处判据），面板不重判，
// 只把 reason 摆出来；没有 auth 段（老服务端）时一个字都不画。
export function authBannerText(auth){
  if(!auth||auth.weak!==true)return '';
  return String(auth.reason||'').trim()
    ||'面板的鉴权等于没有：同网段内任何人都能改端口条目、设置、重载配置、导入订阅。';
}
export function renderAuthBanner(auth){
  const box=$('#auth-banner');
  if(!box)return;
  const text=authBannerText(auth);
  box.textContent=text?'⚠ '+text:'';
  box.style.display=text?'block':'none';
}
// 登录/启动时拿到的 auth 回执先画一次，别等 refresh：refresh 失败时也不至于一条不剩。
export function applyAuth(auth){
  renderAuthBanner(auth||null);
}
