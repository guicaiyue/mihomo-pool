// esc 用于 HTML 文本与属性两种上下文，所以五个字符都要转：
// 少转单引号时，把值拼进 onclick 的字符串参数里，一个 ' 就能闭合引号并注入。
export function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
// 「可用」只认服务端的 usable（未停用且延迟 ≤ 门限）。ok 是老字段，语义其实是
// measured（本轮测出数值的节点数，超时记 "x" 不算）——线上两者差 32 倍，
// 把 measured 当可用数读就是那张卡以前说错话的原因。
// 「多久以前」用中文写清楚：秒 / 分钟 / 小时 / 天，不显示小数——这里要回答的是
// 「这是刚才的还是昨天的」，不是精确到毫秒。
// **口径不是这里定的**：服务端 `Pool._age_text` 才是权威，它已经把同一个年龄写进了
// 条目徽标、重载回执和日志。同一个年龄在两处算，两处必须逐值相等——以前这里是
// `Math.round` + 60 秒切分钟，服务端是 `int()` 向下取整 + 90 秒切分钟，于是同一屏上
// 同一批测速被说成两种年龄（90 秒：徽标「1 分钟前」、分区提示「2 分钟前」；
// 5400 秒：徽标「1 小时前」、提示「2 小时」）。用例 `TestAgeTextMatchesServer`
// 逐个值比这两份实现，任何一边单独改都会红。
export function ageText(sec){
  const n=Number(sec);
  if(!isFinite(n))return '';
  const s=Math.max(0,Math.trunc(n));   // 与 Python 的 int() 一致：截断，不四舍五入
  if(s<90)return s+' 秒';
  if(s<3600)return Math.floor(s/60)+' 分钟';
  if(s<86400)return Math.floor(s/3600)+' 小时';
  return Math.floor(s/86400)+' 天';
}
export function nowSec(){return Math.floor(Date.now()/1000)}
// 「这些数是按哪次测速算的」：分区预算、链式推荐都读同一批延迟，它们不是此刻的事实。
// 服务端给不出年龄就返回空串——不知道时间就别编一句「刚测的」。
export function delaysStampText(d){
  const age=(d&&typeof d.delays_age_s==='number')?d.delays_age_s:null;
  return age===null?'':(ageText(age)+'前');
}
// 时刻：同一天只写时分，不是同一天补上月/日。
// 以前一律 toLocaleTimeString()，于是「上次 03:41:12」在三天后看着还像今天早上。
export function clockText(ts){
  const d=new Date(ts*1000), now=new Date();
  const hh=String(d.getHours()).padStart(2,'0'), mm=String(d.getMinutes()).padStart(2,'0');
  if(d.toDateString()===now.toDateString())return hh+':'+mm;
  return (d.getMonth()+1)+'/'+d.getDate()+' '+hh+':'+mm;
}
// ── 这次进程是哪一刻起的：面板上所有「本进程 / 这一次启动」的唯一落点 ──
// `status.process = {started_ts, started_age_s}` 由服务端在 Pool 构造时取一次。
// 三种情况必须分开说，而且**一律不编时间**：
//   · 字段在且 started_ts 是数字 → 说起点（时刻 + 年龄）；
//   · 字段在但 started_ts 不是数字 → 「服务端不知道这次进程是哪一刻起的」；
//   · 字段整个没有（老服务端） → 「这个服务端没给进程起点」。
// 绝不写「0 秒前 / 刚启动」：那是「起点就在此刻」的假话。
// 年龄由 started_ts + 当前时刻现算（不是照抄 started_age_s 那个快照），所以
// paintFreshness 每 10 秒重画一次时它会跟着浏览器开着的时间自己变长。
export function processStart(st){
  const p=(st&&typeof st.process==='object'&&st.process)?st.process:null;
  if(!p)return {known:false,why:'missing'};
  const ts=p.started_ts;
  if(typeof ts!=='number'||!isFinite(ts))return {known:false,why:'unknown'};
  return {known:true,ts:ts};
}
// 「面板到底有没有取到过状态回执」：STATUS 的初值是 {}（不是 null），一次都没取到
//  /status 时传进来的就是空对象。null / undefined / 空对象都算没有回执——这是面板
//  自己的缺失，不是服务端没给字段；空对象若不归一，判 st==null 的分支永远走不到。
export function statusReceipt(st){
  if(st==null||typeof st!=='object')return null;
  return Object.keys(st).length?st:null;
}
export function processStartPhrase(st,now){
  const p=processStart(st);
  if(!p.known)return p.why==='unknown'
    ?'服务端不知道这次进程是哪一刻起的'
    :'这个服务端没给进程起点';
  const nowS=(typeof now==='number')?now:nowSec();
  const age=Math.max(0,nowS-p.ts);
  return '这次启动于 '+clockText(p.ts)+'（'+ageText(age)+'前）';
}
// 可见文字里只给时刻、不给年龄：日志 / 状态横幅后面常跟着「最近 N 分钟前」这类年龄，
// 两个年龄挨在一起既像重复又读不出哪个修饰哪个。年龄放 title 里（见 processScopeText
// 与 processStartPhrase），那里不挤。
export function processStartClockPhrase(st){
  const p=processStart(st);
  if(!p.known)return processStartPhrase(st);
  return '自 '+clockText(p.ts)+' 这次启动起';
}
export function processStartClockBrief(st){
  const p=processStart(st);
  if(!p.known)return processStartPhrase(st);
  return '起点是 '+clockText(p.ts);
}
// 「自 <时刻> 这次启动以来」：只在起点可用时给；给不出时返回 false，调用方自己
// 决定不说这句话，而不是拼一句没有落点的「自那以来」。
export function processSincePhrase(st,now){
  const p=processStart(st);
  if(!p.known)return '';
  return '自 '+clockText(p.ts)+' 这次启动以来';
}
// 「这些计数只算本进程」这类句子：logs / state_write / state_errors 三处共用，
// 三种情况三句不同的话，绝不把「不知道起点」写成「刚启动」。
export function processScopeText(st,now){
  const p=processStart(st);
  if(p.known){
    const nowS=(typeof now==='number')?now:nowSec();
    const age=Math.max(0,nowS-p.ts);
    return '这些计数只算这次进程（起点 '+clockText(p.ts)+'，'+ageText(age)+'前），重启就归零';
  }
  return processStartPhrase(st,now)+'，所以这些计数只算本进程、重启就归零，但边界在哪不知道';
}
// 顶栏那行：数据是几时取的 / 这次没取到。三种状态必须分开说：
// · 还没成功过 —— 「还没有取到数据」。不写「0 秒前」：那读起来正是「此刻」，最坏；
// · 这次失败、以前成功过 —— 先说失败，再说上次成功的时刻与年龄，否则这行会被
//   读成「刚取过」（旧数冒充此刻就是这一族修了十几轮的那个错）；
// · 成功 —— 时刻 + 年龄。年龄随时间自己变长（paintFreshness 每 10 秒只重画文字、
//   不发请求），否则一小时后这行还写着「30 秒前」，等于换了个地方继续说假话。
export function freshnessText(loadedAt, failure, now){
  const nowS=(typeof now==='number')?now:nowSec();
  // 「刚取的」就照实说「刚刚」（十秒以内）；其余按服务端那把尺（ageText）写年龄。
  // 反过来也成立：**不知道**时才最不能写「刚刚」，下面三种状态都先从「取到没有」说起。
  const ago=s=>{const n=Math.max(0,Math.round(nowS-s));return n<10?'刚刚':ageText(n)+'前'};
  const why=(failure&&failure.msg)?String(failure.msg):'服务端没给原因';
  const retry='点一下重新取一次；';
  if(failure&&typeof loadedAt!=='number'){
    return {text:'这次没取到数据：'+why, bad:true,
            title:retry+'在这之前页面上没有任何可用的数（不是「刚取过」，是没取到）。'};
  }
  if(failure){
    return {text:'这次没取到数据（上次成功 '+clockText(loadedAt)+'，'+ago(loadedAt)+'）：'+why,
            bad:true,
            title:retry+'页面上的数还是上次成功取到的那一份，离开那次已经 '+ago(loadedAt)+'。'};
  }
  if(typeof loadedAt!=='number'){
    return {text:'还没有取到数据', bad:true, title:retry};
  }
  return {text:'数据取于 '+clockText(loadedAt)+'（'+ago(loadedAt)+'）', bad:false,
          title:'整页的数都是这一刻取的（面板不会自动刷新，只在进面板和每次动作之后取一次）。'
            +retry+'这次离开那次已经 '+ago(loadedAt)+'。'};
}
// 绿点 = 「此刻内核在应答」这个结论，判据只有两条：这一次取到了状态、服务端说
// runtime_ok。取数失败时不许亮：那时它是上一次的结论，而 panel 上「没事」的观感
// 比「不知道」贵得多。
export function dotClass(runtimeOk, failure){
  if(failure)return 'dot stale';
  return 'dot'+(runtimeOk?' on':'');
}
// 「来源」那行的时间：**「文件现在长什么样」与「这份东西什么时候进来的」是两件事**。
// size/sha 由服务端按当前文件重算，时间只认 status.source 给的证据——
// imported_ts（epoch）/ imported_at（字符串）与 ts_source 标明的来源：
//   record = 导入/合并成功时落盘的记录；file = 文件 mtime（没有记录时的退路）。
// 服务端给不出时刻（imported_ts / imported_age_s 都是 null，比如 mtime 读不出来）
// 就是**不明**：绝不写「刚刚」，也不给一个看起来精确的时刻。
export function sourceWhenText(m){
  const at=(typeof m.imported_at==='string'&&m.imported_at.trim())?m.imported_at.trim():'';
  const ts=(typeof m.imported_ts==='number'&&isFinite(m.imported_ts))?m.imported_ts:null;
  if(!at&&ts===null){
    return '导入时间不明'+(m.ts_source==='file'
      ?'（文件时间也读不出来）'
      :'（没有导入记录，文件时间也读不出来）');
  }
  const bits=[];
  if(m.ts_source==='file')bits.push('按文件时间');
  else if(m.ts_source==='record')bits.push('按导入记录');
  const age=(typeof m.imported_age_s==='number'&&isFinite(m.imported_age_s))
    ?Math.max(0,Math.trunc(m.imported_age_s)):null;
  // 「刚刚」只在**有据**时才说（十秒以内，与顶栏那句同一把尺）；不知道时刻时上面
  // 已经返回「不明」了——那时写「刚刚」正是这轮要修的那句假话。
  if(age!==null)bits.push(age<10?'刚刚':ageText(age)+'前');
  return '导入于 '+(at||clockText(ts))+(bits.length?('（'+bits.join('，')+'）'):'');
}
// 整行：名字 · size · sha · 导入于 …。名字来自记录（「合并 3 个来源」/上传时的文件名），
// 不是每次都退回 os.path.basename；旧记录（只有 imported_at 字符串）照样渲染。
export function sourceMetaText(m){
  if(!m)return '';
  const bits=[String(m.name||'(未命名来源)')];
  if(typeof m.size==='number')bits.push(m.size+'B');
  if(m.sha256)bits.push('sha:'+m.sha256);
  bits.push(sourceWhenText(m));
  return bits.join(' · ');
}
// 设置页「门限」提示：只写实现事实（门限影响什么、不影响什么）。
// 2026-12-12 之前这行把「pick 认门限」「端口条目存活统计认门限」两句都写了上去，两件事都不成立：
// pick() 从 v2 起按端口条目成员选、压根不看门限；端口条目成员也不按延迟筛（item 43/47 的既定设计）。
export function maxMsHint(){
  return '门限只决定「可用」：未停用且延迟 ≤ 门限 = 节点页「状态」列 / 「只看可用」、'
    +'自动链式取路（给超时或偏慢节点找中转）、链式推荐的默认目标延迟。'
    +'端口条目的成员由你选的节点决定、不看门限；「有测速数值」≠「可用」。';
}
// 来源页两列的口径：测出延迟 = 拿到延迟数值的节点数（测速超时不算）；门限内可用 = 其中
// 未停用且 ≤ 门限的节点数。「存活」这个列名会被读成「可用」（线上 307 个节点里测出 64 个、
// 门限 500ms 下真可用只有 2），所以两个数分开给、名字也换掉。
// 这两个数都是「某一轮测速」的结果，不是此刻的事实：线上每次上线都重启，重启后到
// 首轮测速之间用的还是上一个进程落盘的那批数——那时「64 个测出延迟」与节点页同一列
// 说的是两件事。测量时刻由服务端连同数字一起给（/api/v1/sources 的 delays_age_s），
// 给不出就明写「不知道是哪次测的」：拿页面刷新时刻冒充，比不给时间更坏。
export function delayStampTip(ageS){
  return (typeof ageS==='number')
    ? '这批数字是 '+ageText(ageS)+'前那次测速的，不是此刻的事实'
    : '不知道这批数字是哪次测的（服务端给不出测量时刻）';
}
// 订阅地址默认只给脱敏形态：scheme+host 留着（认得出是哪家订阅），路径 / query / hash
// 一律掩掉。不是标准 URL 的整串写「地址已隐藏」——宁可认不出，也不把 token 带出来。
export function maskUrl(u){
  const s=String(u==null?'':u).trim();
  if(!s)return '';
  let p=null;
  try{p=new URL(s)}catch(e){}
  if(!p||!p.host)return '（地址已隐藏）';
  const creds=(p.username||p.password)?'***@':'';
  const path=(p.pathname&&p.pathname!=='/')?'/…':'/';
  const query=p.search?'?***':'';
  const hash=p.hash?'#***':'';
  return p.protocol+'//'+creds+p.host+path+query+hash;
}
// 绑定表按行写 JP=20010：解析坏行不静默丢，交给后端报错（少一条绑定比报错更难查）。
export function bindingsText(b){
  return Object.keys(b||{}).sort().map(k=>k+'='+b[k]).join('\n');
}
export function parseBindings(text){
  const out={};
  String(text||'').split(/\n+/).forEach(line=>{
    line=line.trim();
    if(!line)return;
    const m=line.match(/^([A-Za-z]{2})\s*[=: ]\s*(\d{4,5})$/);
    if(m)out[m[1].toUpperCase()]=+m[2];
    else out[line]=0; // 坏行原样留下当键，后端校验会把它指出来
  });
  return out;
}
// 节点级链式（item 207）：状态文案只读服务端行里的 chain 字段（路径/来源必须来自
// 内核 /proxies 读回；失败原因明确写，不把直连成功当链式成功）。
export function chainPathText(chain){
  const p=(chain&&Array.isArray(chain.path))?chain.path:[];
  return p.length?p.join(' ← '):'';
}
