import { ageText, chainPathText, esc } from './format.js';
import { ipqRowNote } from './ipq.js';

export function testParallelValue(settings){
  const v=settings&&settings.test_parallel;
  const n=(typeof v==='number')?v:Number(v);
  return (Number.isInteger(n)&&n>=1&&n<=64)?n:8;
}
export function nodeRowKey(n){
  const names=nodeNames(n).filter(Boolean).slice().sort();
  if(names.length>1)return 'g:'+JSON.stringify(names);
  return 'n:'+(names[0]||(n&&n.name)||'');
}
export function testQueueForRows(rows){
  const out=[];
  for(const n of (rows||[])){
    if(!n||n.disabled)continue;
    const names=nodeNames(n).filter(Boolean);
    if(!names.length)continue;
    out.push({key:nodeRowKey(n),names:names,node_count:names.length});
  }
  return out;
}
export function testReasonShort(s){
  const t=String(s==null?'':s).split(/\r?\n/)[0].replace(/\s+/g,' ').trim();
  return t.length>48?t.slice(0,48)+'…':t;
}
export function nodeDelayCellHtml(n, st, max){
  if(!st||n&&n.disabled)return delayCellHtml(n);
  const chainBadge=(st.chain||n&&n.chain&&n.chain.via)?'<span class="badge plain">链式</span> ':'';
  if(st.status==='testing')
    return '<td class="d-testing" title="正在测速，结果出来后按延迟重排"><span class="spinner" aria-hidden="true"></span>测速中</td>';
  if(st.status==='queued')
    return '<td class="muted" title="排队等待测速">待测</td>';
  if(st.status==='success'&&typeof st.delay_ms==='number'){
    const ms=st.delay_ms;
    const cls=(typeof max==='number'&&ms>max)?'d-bad':'d-ok';
    const tip='这一轮测出延迟 '+ms+'ms'+(st.chain?'（链式端到端）':'');
    return `<td class="${cls}" title="${esc(tip)}">${chainBadge}${ms}ms</td>`;
  }
  if(st.status==='fail'){
    const reason=testReasonShort(st.error||'测速超时');
    const head=st.chain?'失败':(/超时/.test(reason)?'超时':'失败');
    const text=(st.chain||st.error)?(head+'：'+reason):head;
    return `<td class="d-bad" title="${esc(st.error||'测速超时')}">${chainBadge}${esc(text)}</td>`;
  }
  return delayCellHtml(n);
}
export function nodeAvailCellHtml(n, st, max){
  if(!st||n&&n.disabled)return availCell(n,max);
  if(st.status==='testing')return '<td class="muted">测速中…</td>';
  if(st.status==='queued')return '<td class="muted">待测</td>';
  if(st.status==='success'&&typeof st.delay_ms==='number'){
    const ok=(typeof max!=='number'||st.delay_ms<=max);
    return ok?'<td><span class="badge on">可用</span></td>':'<td><span class="badge off">超时</span></td>';
  }
  if(st.status==='fail')return '<td><span class="badge off" title="'+esc(st.error||'测速超时')+'">失败</span></td>';
  return availCell(n,max);
}
export function nodeTestOutcome(names, d){
  const list=(names||[]).filter(Boolean);
  const delays=(d&&d.delays&&typeof d.delays==='object')?d.delays:{};
  const chains=(d&&d.chains&&typeof d.chains==='object')?d.chains:{};
  for(const nm of list){
    const c=chains[nm];
    if(c&&(c.error||c.status==='fail'||c.status==='invalid'||c.status==='disabled')){
      return {status:'fail',chain:true,error:String(c.error||'链式测速失败'),timeout:false,measured:[]};
    }
  }
  let best=null;
  const measured=[];
  for(const nm of list){
    const v=delays[nm];
    if(typeof v==='number'&&isFinite(v)){
      measured.push(nm);
      if(best===null||v<best)best=v;
    }
  }
  if(best!==null){
    const chain=list.some(nm=>chains[nm]&&chains[nm].status==='ok');
    return {status:'success',delay_ms:best,error:'',chain:chain,timeout:false,measured:measured};
  }
  let why='';
  for(const nm of list){
    const c=chains[nm];
    if(c&&c.error){why=String(c.error);break}
  }
  return {status:'fail',chain:false,error:why||'测速超时',timeout:!why,measured:[]};
}
// item 244：合并行（同出口多个别名）单行测速完成 toast 必须与行/排序同源（nodeTestOutcome 的最佳值），
// 不能取 list[0] 的延迟/名字；成功取最佳别名+最佳延迟，部分结果仍报最佳，链式成功带路径来源。
export function nodeTestToastText(names, d, outcome){
  const list=(names||[]).filter(Boolean);
  const out=outcome||nodeTestOutcome(list, d);
  const delays=(d&&d.delays&&typeof d.delays==='object')?d.delays:{};
  const chains=(d&&d.chains&&typeof d.chains==='object')?d.chains:{};
  if(out&&out.status==='success'&&typeof out.delay_ms==='number'){
    let name='', chainName='';
    for(const nm of list){
      const v=delays[nm];
      if(typeof v!=='number'||!isFinite(v)||v!==out.delay_ms)continue;
      if(!name)name=nm;
      if(!chainName&&chains[nm]&&chains[nm].status==='ok')chainName=nm;
    }
    if(!name)name=list[0]||'';
    // 链式文案的别名/延迟/路径必须同源：只有「最佳延迟本身」也是链式 ok 的别名才写链式结果；
    // 最快别名不是链式时走普通最佳 toast，不把别的别名的路径拼到最快别名上。
    if(out.chain&&chainName){
      const chain=chains[chainName];
      return {text:'链式测速完成：'+chainName+' '+out.delay_ms+'ms（路径 '+chainPathText(chain)+'，来源 '+(chain.path_source||'未知')+'）',bad:false};
    }
    return {text:'测速完成：'+name+' '+out.delay_ms+'ms',bad:false};
  }
  if(out&&out.status==='fail'&&out.chain){
    const name=list.find(nm=>{
      const c=chains[nm];
      return c&&(c.error||c.status==='fail'||c.status==='invalid'||c.status==='disabled');
    })||list[0]||'';
    return {text:'链式失败（'+name+'）：'+(out.error||'链式测速失败'),bad:true};
  }
  return {text:'测速完成，但没有测出延迟',bad:true};
}
export function orderNodeRows(rows, state){
  const list=(rows||[]).slice();
  const indexed=list.map((r,i)=>({r:r,i:i}));
  const rank=item=>{
    const r=item.r||{};
    const st=state&&state[nodeRowKey(r)];
    if(st){
      if(st.status==='success'&&typeof st.delay_ms==='number')return {g:0,v:st.delay_ms};
      if(st.status==='fail')return {g:2,q:item.i};
      return {g:1,q:(typeof st.queue==='number')?st.queue:item.i};
    }
    if(r.disabled)return {g:1,q:item.i};
    const chain=r.chain;
    const chainFail=!!(chain&&chain.via&&(chain.error||chain.status==='fail'||chain.status==='invalid'||chain.status==='disabled'));
    if(chainFail)return {g:2,q:item.i};
    if(typeof r.delay_ms==='number'&&isFinite(r.delay_ms))return {g:0,v:r.delay_ms};
    if(r.availability==='timeout')return {g:2,q:item.i};
    return {g:1,q:item.i};
  };
  return indexed.map(x=>({x:x,k:rank(x)})).sort((a,b)=>{
    if(a.k.g!==b.k.g)return a.k.g-b.k.g;
    if(a.k.g===0){
      if(a.k.v!==b.k.v)return a.k.v-b.k.v;
      return a.x.i-b.x.i;
    }
    if(a.k.g===1){
      if(a.k.q!==b.k.q)return a.k.q-b.k.q;
      return a.x.i-b.x.i;
    }
    return a.x.i-b.x.i;
  }).map(x=>x.x.r);
}
export function testProgressText(run){
  const total=run.total_rows||0;
  const remain=Math.max(0,total-(run.started||0));
  return '测速中：已完成 '+(run.done||0)+'/'+total+' 行（'+(run.total_nodes||0)
    +' 个节点） · 在测 '+(run.running||0)+' · 剩余 '+remain
    +' · 有延迟 '+(run.ok||0)+' · 超时/失败 '+(run.fail||0);
}
export function testSummaryText(run){
  const measured=(run&&typeof run.measured_nodes==='number')?run.measured_nodes:null;
  const usable=(run&&typeof run.usable_nodes==='number')?run.usable_nodes:null;
  if(measured===null||usable===null)
    return '测速完成：回执没给测出数值/门限内个数，不编数';
  const failed=(run&&typeof run.fail_nodes==='number')?run.fail_nodes:(run.fail||0);
  return '测速完成：'+(run.total_rows||0)+' 行（'+(run.total_nodes||0)
    +' 个节点），测出数值 '+measured+' 个，门限内 '+usable
    +' 个，超时/失败 '+failed+' 个节点';
}
export function scrollNearestDelta(containerTop, containerBottom, rowTop, rowBottom){
  if(rowTop<containerTop)return rowTop-containerTop;
  if(rowBottom>containerBottom)return rowBottom-containerBottom;
  return 0;
}
export function tdOuterToParts(full){
  const m=/^<td([^>]*)>([\s\S]*)<\/td>$/.exec(String(full||''));
  if(!m)return {attrs:'',html:String(full||'')};
  return {attrs:m[1],html:m[2]};
}
export function nodeNames(n){return (n&&n.names&&n.names.length)?n.names:[(n&&n.name)||'']}
// 「这份位置情报是哪一刻的」：国家/城市/经纬度来自出口 IP 的 IP 情报，情报 48 小时内复用，
// 复用来的和刚查的在格子里长得一样。给不出时间就说不知道，别写「刚刚」。
export function infoAgeNote(age,ttl){
  const win=(typeof ttl==='number'&&ttl>0)?('（'+ageText(ttl)+'内复用上一次的结果）'):'';
  if(typeof age!=='number')return '这条 IP 的情报不知道是什么时候查的';
  return '这条 IP 的情报是 '+ageText(age)+'前查的'+win;
}
// 出口 IP 单元格：地址本身不带时间，而它是 6 小时内复用来的——对「这条链出口到底落在哪」
// 就是证据。可见文字只放地址（390 窄屏放不下更多），测量时点进 title。
export function ipCellHtml(n,ttl,ipq){
  if(!n.ip)return '<span class="muted" title="'+esc(nodeProbeWhy(n,ipq))+'">—</span>';
  const age=(typeof n.ip_age_s==='number')?('出口 IP 于 '+ageText(n.ip_age_s)+'前测得'):'出口 IP 不知道是哪次测的';
  const win=(typeof ttl==='number'&&ttl>0)?('（'+ageText(ttl)+'内复用上一次的结果）'):'';
  return `<span title="${esc(age+win)}">${esc(n.ip)}</span>`;
}
// 经纬度优先认 /api/v1/nodes 行里顶层的实测 lat/lon（item 206 新增），
// 缺就回退到旧服务端的 quality.lat/lon；缺字段返回 null，不拿国家质心或
// 节点名去编一个坐标，也不把半个坐标当完整坐标展示。
export function geoCoords(n){
  const isNum=x=>typeof x==='number'&&isFinite(x);
  if(n&&isNum(n.lat)&&isNum(n.lon))return {lat:n.lat,lon:n.lon};
  const q=(n&&n.quality&&typeof n.quality==='object')?n.quality:null;
  const lat=(q&&isNum(q.lat))?q.lat:null;
  const lon=(q&&isNum(q.lon))?q.lon:null;
  return (lat===null||lon===null)?null:{lat,lon};
}
export function geoCoordText(n){
  const c=geoCoords(n);
  return c?(c.lat.toFixed(4)+', '+c.lon.toFixed(4)):'';
}
// item 206 追加修复：这一轮探出口 IP 失败的逐节点原因（ipq_health.geo.node_failures）。
// 按节点名/别名校验；没有就返回 null，由调用方回退到地理健康原因，不编造原因。
export function nodeProbeFailure(n,ipq){
  const g=(ipq&&ipq.geo_enabled===true&&ipq.geo&&typeof ipq.geo==='object')?ipq.geo:null;
  const fails=(g&&g.node_failures&&typeof g.node_failures==='object')?g.node_failures:null;
  if(!fails||!n)return null;
  const names=(Array.isArray(n.names)&&n.names.length)?n.names.slice():[];
  if(n.name&&names.indexOf(n.name)<0)names.push(n.name);
  for(const nm of names){
    if(!nm)continue;
    const f=fails[nm];
    if(f&&typeof f==='object'&&f.reason)return f;
  }
  return null;
}
export function nodeProbeWhy(n,ipq){
  const f=nodeProbeFailure(n,ipq);
  if(f){
    const reason=String(f.reason||'').trim();
    if(reason)return reason;
    const tried=Array.isArray(f.tried)?f.tried:[];
    if(tried.length)return '出口 IP 探测失败：'+tried.map(t=>String((t&&t.endpoint)||'')+' '+String((t&&t.error)||'')).join('；');
    return '出口 IP 探测失败';
  }
  return ipqRowNote(ipq);
}
// 地理同理：国家/城市/经纬度都是从同一份 IP 情报里来的，不是节点名里猜的。
export function geoCellHtml(n,ttl,ipq){
  const txt=[n.country,n.city].filter(Boolean).join(' · ');
  const c=geoCoords(n);
  const coord=c?(c.lat.toFixed(4)+', '+c.lon.toFixed(4)):'';
  const delayed=!!n&&(typeof n.delay_ms==='number'||n.availability==='timeout');
  if(!txt&&!c){
    const why=n.ip
      ?('出口 IP 已测到（'+n.ip+'），但这条 IP 没有地理/经纬度情报')
      :nodeProbeWhy(n,ipq);
    if(delayed)return '<span class="muted" title="'+esc('未定位原因：'+why)+'">未定位</span>';
    return '<span class="muted" title="'
      +esc(n.ip?why:('地理位置来自出口 IP 的探测结果：'+why))+'">—</span>';
  }
  const visible=(txt?esc(txt):'')
    +(coord?`<div class="muted" style="font-size:11px">${esc(coord)}</div>`
      :(txt?'<div class="muted" style="font-size:11px">未定位</div>':''));
  const tipBits=[txt||'', coord?('纬度 '+c.lat.toFixed(4)+' · 经度 '+c.lon.toFixed(4)):'未定位'];
  if(!coord&&txt)tipBits.push('未定位原因：这条 IP 没有可用的经纬度情报');
  if(!coord&&!txt)tipBits.push('未定位原因：'+nodeProbeWhy(n,ipq));
  if(n.ip)tipBits.push('出口 IP '+n.ip);
  tipBits.push(infoAgeNote(n.quality_age_s,ttl));
  return `<span title="${esc(tipBits.filter(Boolean).join(' · '))}">${visible}</span>`;
}
// 可用列只认服务端给出的判据：未禁用、延迟存在且 ≤ 门限（`node_availability`）。
// 这里以前还有一句兜底：拿 available / disabled / tested 三个字段自己拼出 availability,
// 也就是把同一条判据又抄了一份到面板里。正常回执里它永远走不到，等哪天真走到（老版本、
// 新端点、缓存回执少了字段）就会用一个不完全相同的规则替服务端下结论。没有判据就说
// 「未判」，别猜——「判不了」和「可用」是两件事。
// 延迟格：数字是测出来的事实，绿/红是**可用性判断**——判断只照抄服务端的
// `availability`，面板不再按 `delay_ms<=max` 自己算一次。那份「第二实现」会和
// 服务端在合并行上打脸：组里最快的别名已停用时整行的 `delay_ms` 是那个别名的旧数，
// 而 `available` 要求组里有未停用且达标的行，于是同一行「100ms 绿着 + 可用列写超时」。
// 数字与判断分开：有数字就照给，判不了就不上色——颜色本身就是一句结论。
export function delayCellHtml(n){
  const chain=n&&n.chain;
  if(chain&&chain.via){
    const tip=nodeChainStatusText(chain);
    const cms=(typeof chain.delay_ms==='number')?chain.delay_ms:null;
    if(chain.error||chain.status==='fail'||chain.status==='invalid'||chain.status==='disabled'){
      return `<td class="d-bad" title="${esc(tip)}"><span class="badge plain">链式</span> ${cms!=null?esc(cms+'ms'):'失败'}</td>`;
    }
    if(cms!=null){
      const cls=n.availability==='ok'?'d-ok':(n.availability==='timeout'?'d-bad':'muted');
      return `<td class="${cls}" title="${esc(tip)}"><span class="badge plain">链式</span> ${esc(cms+'ms')}</td>`;
    }
    return `<td class="muted" title="${esc(tip)}"><span class="badge plain">链式</span> 未测</td>`;
  }
  const a=n.availability;
  const ms=(typeof n.delay_ms==='number')?n.delay_ms:null;
  if(a==='disabled')return '<td class="muted" title="该节点已停用：不参与测速与选路">已禁用</td>';
  if(a==='ok')return ms==null
    ?'<td class="muted" title="服务端说可用，但没给延迟数值">—</td>'
    :'<td class="d-ok" title="服务端判为可用：未停用且延迟在门限内">'+ms+'ms</td>';
  if(a==='timeout')return ms==null
    ?'<td class="d-bad" title="测速超时，没有延迟数据">超时</td>'
    :'<td class="d-bad" title="延迟 '+ms+'ms 超过门限（有延迟数值，但不算门限内可用）">'+ms+'ms</td>';
  if(a==='untested')return '<td class="muted" title="这一轮还没测过速">未测</td>';
  if(ms!=null)return '<td class="muted" title="服务端没给可用性判据：这个数字不代表可用">'+ms+'ms</td>';
  return '<td class="muted" title="服务端没给可用性判据">'+(n.tested?'超时':'未测')+'</td>';
}
export function nodeChainStatusText(chain){
  if(!chain||!chain.via)return '未配置链式（直连）';
  const via=chain.via;
  const p=chainPathText(chain);
  const src=String(chain.path_source||'');
  if(src&&src!=='kernel'&&src!=='')return '链式失败：'+(p||('← '+via))+' · '+(chain.error||src);
  if(chain.effective===false||chain.status==='invalid'||chain.status==='disabled')
    return '链式不可用：'+via+(chain.error?(' · '+chain.error):'');
  const parts=[p?('链式 '+p):('链式 ← '+via)];
  if(src==='kernel')parts.push('路径来自内核');
  if(typeof chain.delay_ms==='number')parts.push('端到端 '+chain.delay_ms+'ms');
  else if(chain.status==='fail')parts.push('失败'+(chain.error?('：'+chain.error):''));
  else if(chain.status==='untested')parts.push('尚未测速');
  else if(chain.error)parts.push('失败：'+chain.error);
  return parts.join(' · ');
}
export function nodeChainTestError(names, chains){
  const rows=(chains&&typeof chains==='object')?chains:{};
  for(const nm of (names||[])){
    const c=rows[nm];
    if(c&&(c.error||c.status==='fail')){
      return '链式失败（'+nm+'）：'+(c.error||'没有延迟');
    }
  }
  return '';
}
export function availCell(n,max){
  const a=n.availability;
  if(a==='ok')return '<span class="badge on">可用</span>';
  if(a==='disabled')return '<span class="badge plain">已停用</span>';
  if(a==='timeout'){
    const tip=typeof n.delay_ms==='number'?('延迟 '+n.delay_ms+'ms，超过门限 '+max+'ms（有延迟数值，不是测速超时）'):'测速超时，没有延迟数据';
    return `<span class="badge off" title="${tip}">超时</span>`;
  }
  if(a==='untested')return '<span class="badge plain">未测</span>';
  return '<span class="badge plain" title="服务端没给可用性判据（这不等于可用）">未判</span>';
}
export function sortValue(n,k){
  if(k==='geo')return (n.country||'')+' '+(n.city||'')+' '+geoCoordText(n);
  if(k==='available')return !!n.available;
  return n[k];
}
// 节点页的「真实节点数」与来源页「进配置」合计同源：只数启用且文件可读的来源的
// merged_count（= 合并配置 source.yaml 里的真实节点数）。任何启用来源缺这个字段
// 就返回 unknown，由调用方写「未知」，绝不拿 0 冒充。
export function sourcesRealNodeTotal(src){
  if(!src||!Array.isArray(src.sources))return {known:false,why:'missing'};
  const rows=src.sources;
  if(!rows.length)return {known:true,total:0,noSources:true};
  let total=0,active=0;
  for(const s of rows){
    if(!s||s.enabled===false)continue;
    if(s.file_state&&s.file_state!=='ok')return {known:false,why:'unreadable'};
    if(typeof s.merged_count!=='number')return {known:false,why:'missing'};
    total+=s.merged_count;active++;
  }
  if(!active)return {known:true,total:0,noSources:false};
  return {known:true,total:total};
}
// 节点页总节点数只认运行时实际可操作的节点数（/api/v1/nodes 的 node_count，
// 与 dedupe=0 行数 / status.node_count 同源）；来源页「进配置」合计只用来核对，
// 不一致时明确写出差异，绝不把未合并进 source.yaml 的来源合计当成节点数展示。
export function runtimeNodeTotal(d){
  if(!d||typeof d.node_count!=='number'||!Number.isFinite(d.node_count))return null;
  return d.node_count;
}
// 节点页计数文案：N 行 = /api/v1/nodes 返回的（合并后）表格行数；
// M 个节点 = 运行时实际可操作数。失败/缺字段/空都不写 0。
export function nodesCountText(d,src,shown,srcErr){
  if(!d||!Array.isArray(d.nodes))return '节点列表没取到（服务端没给节点数组）';
  const totalRows=d.nodes.length;
  const filtered=(typeof shown==='number'&&shown!==totalRows);
  const rowsPart=totalRows
    ?(filtered?('过滤后 '+shown+' / '+totalRows+' 行'):('共 '+totalRows+' 行'))
    :'';
  const runtime=runtimeNodeTotal(d);
  if(runtime===null){
    const why='节点数未知（服务端没给运行时节点数）';
    return (rowsPart?rowsPart+' · ':'')+why;
  }
  const runtimePart=runtime+' 个节点';
  if(srcErr){
    return (rowsPart?rowsPart+' · ':'')+runtimePart+' · 来源页：节点数没取到：'+srcErr;
  }
  const real=sourcesRealNodeTotal(src);
  if(!real.known){
    const why=real.why==='unreadable'
      ?'来源进配置数未知（有启用来源文件读不到）'
      :'来源进配置数未知（来源页没给进配置合计）';
    return (rowsPart?rowsPart+' · ':'')+runtimePart+' · '+why;
  }
  if(!totalRows&&runtime===0&&real.total===0)
    return real.noSources?'还没有来源，也还没有节点':'还没有节点';
  const diff=real.total-runtime;
  const diffText=diff>0
    ?('来源进配置合计 '+real.total+'（差异 '+diff+'，未进运行时）')
    :('来源进配置合计 '+real.total+'（差异 '+diff+'，运行时比来源合计多 '+Math.abs(diff)+'）');
  if(!totalRows){
    if(diff===0)return '当前没有可显示的节点行 · 来源页共 '+real.total+' 个节点';
    return '当前没有可显示的节点行 · 运行时 '+runtimePart+' · '+diffText;
  }
  if(diff!==0)return rowsPart+' · '+runtimePart+' · '+diffText;
  return rowsPart+' · '+runtimePart;
}
