import { chainPathText, esc } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { dedupeNoteText, ipqHealthText, nodesAgeText } from './ipq.js';
import { availCell, delayCellHtml, geoCellHtml, ipCellHtml, nodeAvailCellHtml, nodeChainStatusText, nodeChainTestError, nodeDelayCellHtml, nodeNames, nodeRowKey, nodeTestOutcome, nodeTestToastText, nodesCountText, orderNodeRows, scrollNearestDelta, sortValue, tdOuterToParts, testParallelValue, testProgressText, testQueueForRows, testSummaryText } from './nodes-view.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText } from './receipts.js';
import { refresh } from './app.js';
import { STATUS } from './store.js';

export let NSORT={k:'',dir:1};
export let NODE_ROWS=[];
export let NODE_CHAIN_EDIT='';
export let NODE_PAYLOAD=null;
export let NODE_SHOWN_ROWS=0;
// ── item 221：节点页测速状态机 / 行级 DOM / 动画 / 滚动跟随 ──
export let NTEST_STATE={};
export let NTEST_ACTIVE=false;
export let NTEST_SINGLE_ACTIVE=false;
export let NTEST_RUN=null;
export let NTEST_FOLLOW=true;
export let NODE_TEST_ORDER_LOCK=false;
export let NODE_TEST_FINAL_KEYS=null;
export let NODE_TEST_PROG_SCROLL=false;
export let NODE_TEST_PROG_UNTIL=0;
export let NODE_TEST_SCROLL_LAST=null;
export let NODE_TEST_ANIM={moved:0,entered:0,keys:[]};
export let NODE_TEST_ANIM_SEQ=0;
export let NODE_DOM={};
export let NODE_DOM_IDS={};
export let NODE_DOM_SEQ=0;
export let NODE_EXPANDED={};
// 两套缓存的复用窗口（服务端给；给不出就 null，文案里就不提窗口，绝不自己编一个数）。
export let IP_TTL=null;
export let IPQ_TTL=null;
export function releaseFinishedNodeTestState(keys){
  let changed=false;
  const list=(keys&&keys.length)?keys:Object.keys(NTEST_STATE);
  list.forEach(k=>{
    const st=NTEST_STATE[k];
    if(st&&st.status!=='testing'&&st.status!=='queued'){
      delete NTEST_STATE[k];
      changed=true;
    }
  });
  return changed;
}
export function nodeDomId(key){
  if(!NODE_DOM_IDS[key])NODE_DOM_IDS[key]=++NODE_DOM_SEQ;
  return NODE_DOM_IDS[key];
}
export function currentMaxMs(){
  return (STATUS&&STATUS.settings&&typeof STATUS.settings.max_ms==='number')?STATUS.settings.max_ms:500;
}
export function reducedMotion(){
  try{return typeof matchMedia==='function'&&matchMedia('(prefers-reduced-motion: reduce)').matches}catch(e){return false}
}
export function applyNodeRowOrder(rows){
  let out=(rows||[]).slice();
  if(NTEST_ACTIVE)return orderNodeRows(out, NTEST_STATE);
  if(NODE_TEST_ORDER_LOCK){
    const keys=NODE_TEST_FINAL_KEYS;
    if(keys&&keys.length){
      const pos={};
      keys.forEach((k,i)=>{pos[k]=i});
      return out.map((r,i)=>({r:r,i:i})).sort((a,b)=>{
        const ak=pos[nodeRowKey(a.r)],bk=pos[nodeRowKey(b.r)];
        if(ak!==undefined&&bk!==undefined)return ak-bk;
        if(ak!==undefined)return -1;
        if(bk!==undefined)return 1;
        return a.i-b.i;
      }).map(x=>x.r);
    }
    return orderNodeRows(out, NTEST_STATE);
  }
  return out;
}
export function nodeRowFullCells(n, idx, max, d, st, key){
  d=d||{};
  const names=nodeNames(n);
  const alias=n.aliases>1
    ?` <span class="badge plain alias-toggle" data-act="alias" data-i="${idx}" data-dom="${nodeDomId(key)}" data-rkey="${esc(key)}" title="${esc(names.join('、'))}">别名 ${n.aliases}</span>`
    :'';
  const nameCell=`<span class="nm" title="${esc(n.name)}">${esc(n.name)}</span>${alias}`
    +(n.disabled?' <span class="badge off">已禁用</span>':'');
  const multi=names.length>1;
  const toggleBtn=n.disabled
    ? `<button class="btn mini gray" data-act="node-toggle" data-i="${idx}" data-d="0"${multi?` title="启用该出口 IP 下的 ${names.length} 个节点"`:''}>启用</button>`
    : `<button class="btn mini plain col-toggle" data-act="node-toggle" data-i="${idx}" data-d="1"${multi?` title="禁用该出口 IP 下的 ${names.length} 个节点"`:''}>禁用</button>`;
  const testBtn=`<button class="btn mini gray" data-act="node-test" data-i="${idx}" title="测${n.chain&&n.chain.via?'这条链式路径':'该节点'}的端到端延迟">测速</button>`;
  const chainBtn=`<button class="btn mini gray" data-act="node-chain" data-i="${idx}" title="查看/配置该节点链式（目标 ← 中转）">链式</button>`;
  const delaySt=st?nodeDelayCellHtml(n, st, max):'';
  const delayFull=delaySt||`${delayCellHtml(n)}`;
  const availFull=st?nodeAvailCellHtml(n, st, max):`<td>${availCell(n,max)}</td>`;
  const geo=geoCellHtml(n,IPQ_TTL,d.ipq_health);
  const ip=ipCellHtml(n,IP_TTL,d.ipq_health);
  return [
    `<td class="seq">${idx+1}</td>`,
    `<td class="name">${nameCell}</td>`,
    delayFull,
    `<td class="ip">${ip}</td>`,
    `<td class="geo">${geo}</td>`,
    availFull,
    `<td class="act">${testBtn}${chainBtn}${toggleBtn}</td>`,
  ];
}
export function updateNodeRowDom(ent, fullCells){
  if(!ent.tr._ready||!ent.cells||ent.cells.length!==fullCells.length){
    ent.tr.innerHTML=fullCells.join('');
    ent.cells=Array.from(ent.tr.children||[]);
    ent.tr._ready=true;
    fullCells.forEach((f,i)=>{if(ent.cells[i])ent.cells[i]._html=f});
    return;
  }
  fullCells.forEach((f,i)=>{
    const cell=ent.cells[i];
    if(!cell||cell._html===f)return;
    const p=tdOuterToParts(f);
    const cm=/class="([^"]*)"/.exec(p.attrs);
    const tm=/title="([^"]*)"/.exec(p.attrs);
    cell.className=cm?cm[1]:'';
    cell.title=tm?tm[1]:'';
    cell.innerHTML=p.html;
    cell._html=f;
  });
}
export function removeDomNode(node){
  if(!node)return;
  if(node.parentNode&&typeof node.parentNode.removeChild==='function')node.parentNode.removeChild(node);
  else if(typeof node.remove==='function')node.remove();
}
export function renderNodesTable(rows, d, opts){
  opts=opts||{};
  const tbody=$('#nodes-body');
  if(!tbody)return;
  const list=(rows||[]).slice();
  const max=currentMaxMs();
  const seen={};
  const desired=[];
  for(let idx=0;idx<list.length;idx++){
    const n=list[idx];
    const key=nodeRowKey(n);
    seen[key]=true;
    const st=NTEST_STATE[key];
    let ent=NODE_DOM[key];
    const isNew=!ent;
    if(isNew){
      const tr=document.createElement('tr');
      ent={tr:tr,detail:null};
      NODE_DOM[key]=ent;
      if(typeof tr.setAttribute==='function')tr.setAttribute('data-rkey',key);
    }
    ent.tr.className='node-row'+(n.disabled?' node-disabled':'')+(st&&st.status==='testing'?' node-testing':'')+(st&&st.status==='success'?' node-success':'');
    if(isNew&&!reducedMotion()&&ent.tr.classList&&ent.tr.classList.add){
      ent.tr.classList.add('nt-enter');
      NODE_TEST_ANIM.entered++;
    }
    updateNodeRowDom(ent, nodeRowFullCells(n, idx, max, d, st, key));
    desired.push(ent.tr);
    const names=nodeNames(n);
    if(names.length>1){
      if(!ent.detail){
        ent.detail=document.createElement('tr');
      }
      const domId=nodeDomId(key);
      const detailHtml=`<td class="seq"></td><td colspan="6" class="muted">${names.map(nm=>esc(nm)).join(' · ')}</td>`;
      ent.detail.id='alias-'+domId;
      if(typeof ent.detail.setAttribute==='function')ent.detail.setAttribute('data-alias-for',key);
      ent.detail.className='alias-row'+(NODE_EXPANDED[key]?' open':'');
      if(!ent.detail._ready||ent.detail._html!==detailHtml){
        ent.detail.innerHTML=detailHtml;
        ent.detail._html=detailHtml;
        ent.detail._ready=true;
      }
      desired.push(ent.detail);
    }
  }
  for(const key of Object.keys(NODE_DOM)){
    if(seen[key])continue;
    const ent=NODE_DOM[key];
    removeDomNode(ent.tr);removeDomNode(ent.detail);
    delete NODE_DOM[key];
  }
  let empty=tbody._emptyRow||null;
  if(!list.length){
    if(!empty){empty=document.createElement('tr');empty.className='empty-row';tbody._emptyRow=empty;}
    empty.innerHTML='<td colspan="7" class="muted">'+((d&&Array.isArray(d.nodes)&&d.nodes.length)?'没有匹配的节点':'没有节点')+'</td>';
    desired.push(empty);
  }else if(empty){
    removeDomNode(empty);
  }
  // FLIP：先记旧位置，重排后按位移做 transform 动画（减弱动效/无布局能力时跳过）
  const before={};
  if(!reducedMotion()){
    for(const node of desired){
      if(node.parentNode!==tbody)continue;
      if(typeof node.getBoundingClientRect==='function'){
        const r=node.getBoundingClientRect();
        if(r&&typeof r.top==='number'){
          const aid=node.__animId||(node.__animId=++NODE_TEST_ANIM_SEQ);
          before[aid]=r.top;
        }
      }
    }
  }
  const keep=new Set(desired);
  const kids=Array.from(tbody.children||tbody.childNodes||[]);
  for(const child of kids){if(!keep.has(child))removeDomNode(child);}
  for(const node of desired)tbody.appendChild(node);
  NODE_TEST_ANIM.moved=0;
  if(!reducedMotion()){
    const raf=(typeof requestAnimationFrame==='function')?requestAnimationFrame:(fn=>setTimeout(fn,0));
    for(const node of desired){
      if(typeof node.getBoundingClientRect!=='function')continue;
      const aid=node.__animId;
      if(aid===undefined||before[aid]===undefined)continue;
      const r=node.getBoundingClientRect();
      if(!r||typeof r.top!=='number')continue;
      const dy=before[aid]-r.top;
      if(Math.abs(dy)>0.5&&node.style){
        NODE_TEST_ANIM.moved++;
        NODE_TEST_ANIM.keys.push(node.getAttribute?node.getAttribute('data-rkey')||'':'');
        node.style.transform='translateY('+dy+'px)';
        node.style.transition='none';
        if(node.classList&&node.classList.add)node.classList.add('nt-move');
        raf(()=>{
          node.style.transition='';
          node.style.transform='';
          if(node.classList&&node.classList.remove)node.classList.remove('nt-move');
        });
      }
    }
  }
}
export function renderNodeTestView(opts){
  opts=opts||{};
  let rows=(NODE_ROWS||[]).slice();
  rows=applyNodeRowOrder(rows);
  NODE_ROWS=rows;
  renderNodesHead();
  renderNodesTable(rows, NODE_PAYLOAD, opts);
  if(opts.followKey&&NTEST_FOLLOW){
    const ent=NODE_DOM[opts.followKey];
    if(ent&&ent.tr)followNodeRow(ent.tr, opts.followKey);
  }
}
export function followNodeRow(tr, key){
  const box=$('#nodes-scroll'); if(!box)return;
  let delta=0;
  if(typeof tr.getBoundingClientRect==='function'&&typeof box.getBoundingClientRect==='function'){
    const ib=box.getBoundingClientRect(),rb=tr.getBoundingClientRect();
    if(ib&&rb)delta=scrollNearestDelta(ib.top,ib.bottom,rb.top,rb.bottom);
  }else if(typeof tr.offsetTop==='number'){
    const top=tr.offsetTop,h=tr.offsetHeight||44,view=box.clientHeight||0;
    const st=Number(box.scrollTop||0);
    if(top<st)delta=top-st;
    else if(top+h>st+view)delta=top+h-(st+view);
  }
  if(delta!==0){
    NODE_TEST_PROG_SCROLL=true;
    NODE_TEST_PROG_UNTIL=Date.now()+800;
    const target=Number(box.scrollTop||0)+delta;
    if(!reducedMotion()&&typeof box.scrollTo==='function')box.scrollTo({top:target,behavior:'smooth'});
    else box.scrollTop=target;
    setTimeout(()=>{NODE_TEST_PROG_SCROLL=false;},800);
  }
  NODE_TEST_SCROLL_LAST={key:key||'',delta:delta};
}
export function setTestAllButtons(active,label){
  ['#btn-test-all','#btn-test-all-home'].forEach(sel=>{
    const b=$(sel);if(!b)return;
    b.disabled=!!active;
    if(label)b.textContent=label;
  });
}
export function paintTestStatus(text){
  const el=$('#nodes-test-status');
  if(el)el.textContent=text||'';
}
export function findNodeRowByNames(names){
  const want=(names||[]).filter(Boolean);
  if(!want.length)return null;
  for(const row of (NODE_ROWS||[])){
    const names0=nodeNames(row);
    if(want.every(n=>names0.includes(n)))return row;
  }
  return null;
}
export function findNodeChainRow(name){
  for(const row of (NODE_ROWS||[])){
    if(nodeNames(row).includes(name))return row;
  }
  return null;
}
export function renderNodeChainOptions(selected){
  const names=[],disabled={};
  for(const r of (NODE_ROWS||[])){
    for(const nm of nodeNames(r)){
      if(!nm)continue;
      if(!names.includes(nm)){names.push(nm);disabled[nm]=!!r.disabled}
    }
  }
  const nodeSel=$('#nc-node'), viaSel=$('#nc-via');
  if(nodeSel){
    nodeSel.innerHTML='<option value="">选择目标节点</option>'+names.map(nm=>
      `<option value="${esc(nm)}"${nm===selected?' selected':''}${disabled[nm]?' disabled':''}>${esc(nm)}${disabled[nm]?'（已禁用）':''}</option>`).join('');
    nodeSel.value=selected||'';
  }
  if(viaSel){
    viaSel.innerHTML='<option value="">不配置（清除链式）</option>'+names.filter(nm=>!disabled[nm]).map(nm=>
      `<option value="${esc(nm)}">${esc(nm)}</option>`).join('');
  }
}
export function updateNodeChainStatus(){
  const sel=$('#nc-node'); const name=sel?sel.value:'';
  const row=name?findNodeChainRow(name):null;
  const st=$('#nc-status');
  if(st)st.textContent=name?('当前：'+nodeChainStatusText(row?row.chain:null)):'还没有选择节点';
}
export function openNodeChain(btn){
  const row=NODE_ROWS[Number(btn.dataset.i)]; if(!row)return;
  const names=nodeNames(row);
  const target=names[0]||'';
  NODE_CHAIN_EDIT=target;
  renderNodeChainOptions(target);
  const viaSel=$('#nc-via');
  if(viaSel&&row.chain&&row.chain.via)viaSel.value=row.chain.via;
  updateNodeChainStatus();
  const box=$('#node-chain-box');
  if(box&&box.scrollIntoView)box.scrollIntoView({block:'start',behavior:'smooth'});
}
export async function runNodeTest(names, btn){
  const list=(names||[]).filter(Boolean);
  if(!list.length){toast('先选择节点',1);return}
  const row=findNodeRowByNames(list);
  if(row&&row.disabled){toast('该节点已停用：不参与测速',1);return}
  if(NTEST_ACTIVE){toast('测速全部正在进行中，等这一轮结束再测单个节点',1);return}
  if(NTEST_SINGLE_ACTIVE){toast('已有单个节点正在测速，等它结束',1);return}
  const key=row?nodeRowKey(row):null;
  if(row){
    NTEST_SINGLE_ACTIVE=true;
    NODE_TEST_ORDER_LOCK=true;NODE_TEST_FINAL_KEYS=null;
    NTEST_STATE[key]={status:'testing'};
    NTEST_FOLLOW=true;
    setTestAllButtons(true,'测速中…');
    renderNodeTestView({animate:true,followKey:key});
  }
  if(btn)btn.disabled=true;
  try{
    const body=list.length>1?{nodes:list}:{node:list[0]};
    const d=await api('/api/v1/nodes/test',{method:'POST',body:JSON.stringify(body)});
    const res=d.delays||{};
    const outcome=nodeTestOutcome(list, d);
    const chainErr=nodeChainTestError(list,d.chains||{});
    if(chainErr){
      toast(chainErr,1);
    }else if(list.length>1){
      const t=nodeTestToastText(list,d,outcome);
      toast(t.text,t.bad?1:0);
    }else{
      const first=list[0], chain=(d.chains||{})[first];
      const ms=res[first];
      if(typeof ms==='number'){
        const text=chain?('链式测速完成：'+first+' '+ms+'ms（路径 '+chainPathText(chain)+'，来源 '+(chain.path_source||'未知')+'）')
          :('测速完成：'+first+' '+ms+'ms');
        toast(text,0);
      }else{
        toast('测速完成，但没有测出延迟',1);
      }
    }
    if(row){
      NTEST_STATE[key]=Object.assign({queue:0}, outcome);
      NODE_TEST_FINAL_KEYS=orderNodeRows(NODE_ROWS, NTEST_STATE).map(nodeRowKey);
      renderNodeTestView({animate:true,followKey:key});
    }
    await loadNodes().then(()=>{
      if(releaseFinishedNodeTestState(row?[key]:[]))
        renderNodeTestView({animate:false});
    },()=>{});
    refresh();
  }catch(e){
    if(row){
      NTEST_STATE[key]={status:'fail',queue:0,error:(e&&e.message)||'请求失败',timeout:false,chain:false};
      NODE_TEST_FINAL_KEYS=orderNodeRows(NODE_ROWS, NTEST_STATE).map(nodeRowKey);
      renderNodeTestView({animate:true,followKey:key});
    }
    toast(e.message,1);
  }finally{
    NTEST_SINGLE_ACTIVE=false;
    if(btn)btn.disabled=false;
    setTestAllButtons(false,'测速全部');
  }
}
export function testNodeRow(btn){
  const row=NODE_ROWS[Number(btn.dataset.i)]; if(!row)return;
  return runNodeTest(nodeNames(row),btn);
}
export function testNodeChain(){
  const sel=$('#nc-node'); const name=sel?sel.value:'';
  if(!name){toast('先选择目标节点',1);return}
  return runNodeTest([name],null);
}
export async function saveNodeChain(){
  const node=($('#nc-node')&&$('#nc-node').value)||'';
  const via=($('#nc-via')&&$('#nc-via').value)||'';
  if(!node){toast('先选择目标节点',1);return}
  if(!via){return clearNodeChain()}
  try{
    const d=await api('/api/v1/nodes/chain',{method:'POST',body:JSON.stringify({node:node,via:via})});
    toast(actionToastText('已保存链式：'+node+' ← '+via,d),actionToastBad(d,d.reload)?1:0);
    await loadNodes();refresh();updateNodeChainStatus();
  }catch(e){toast(actionToastText('保存链式',{error:e.message}),1)}
}
export async function clearNodeChain(){
  const node=($('#nc-node')&&$('#nc-node').value)||'';
  if(!node){toast('先选择目标节点',1);return}
  try{
    const d=await api('/api/v1/nodes/chain',{method:'POST',body:JSON.stringify({node:node,via:'',clear:true})});
    toast(actionToastText('已清除链式',d),actionToastBad(d,d.reload)?1:0);
    await loadNodes();refresh();updateNodeChainStatus();
  }catch(e){toast(actionToastText('清除链式',{error:e.message}),1)}
}
export function setSort(k){
  if(NTEST_ACTIVE||NTEST_SINGLE_ACTIVE){toast('测速进行中，等结束后再改排序',1);return}
  if(NSORT.k===k)NSORT.dir=-NSORT.dir;else{NSORT.k=k;NSORT.dir=1}
  NODE_TEST_ORDER_LOCK=false;NODE_TEST_FINAL_KEYS=null;
  renderNodesHead();loadNodes().catch(()=>{});
}
export function renderNodesHead(){
  const map={name:'节点',delay_ms:'延迟',ip:'出口 IP',geo:'地理位置',available:'状态'};
  document.querySelectorAll('#nodes-head th').forEach(th=>{
    const k=th.dataset.k;if(!k)return;
    let t=map[k]||'';
    if(k===NSORT.k)t+=NSORT.dir===1?' ↑':' ↓';
    th.textContent=t;
  });
}
export function paintNodesCount(d,src,shown,srcErr){
  const el=$('#nodes-count');
  if(el)el.textContent=nodesCountText(d,src,shown,srcErr);
}
export async function loadNodes(){
  const kw=$('#kw').value.trim();
  const dedupe=!$('#dedupe')||$('#dedupe').checked;
  let url='/api/v1/nodes?dedupe='+(dedupe?1:0);
  if(kw)url+='&keywords='+encodeURIComponent(kw);
  let d;
  try{d=await api(url)}
  catch(e){
    const el=$('#nodes-count');
    if(el)el.textContent='节点数没取到：'+((e&&e.message)||'请求失败');
    throw e;
  }
  let src=null,srcErr='';
  try{src=await api('/api/v1/sources')}catch(e){srcErr=(e&&e.message)||'请求失败'}
  // 节点取数已成功：若当前没有进行中的测速，释放上一轮已完成的会话覆盖，
  // 让后续刷新显示服务端新值；进行中/排队状态由 helper 保留，取数失败则走不到这里。
  if(!NTEST_ACTIVE&&!NTEST_SINGLE_ACTIVE) releaseFinishedNodeTestState();
  IP_TTL=(typeof d.ip_ttl_s==='number')?d.ip_ttl_s:null;
  IPQ_TTL=(typeof d.ipq_ttl_s==='number')?d.ipq_ttl_s:null;
  const max=STATUS.settings?STATUS.settings.max_ms:500;
  const dedupeNote=$('#dedupe-note');
  if(dedupeNote){
    const t=dedupeNoteText(d);
    dedupeNote.textContent=t;
    dedupeNote.style.display=t?'':'none';
  }
  const kws=kw.toLowerCase().split(/[,，]/).map(s=>s.trim()).filter(Boolean);
  // 关键词要匹配合并行里的每个真实节点名，不能只看代表节点。
  let rows=d.nodes.filter(n=>!kws.length||nodeNames(n).some(nm=>kws.some(k=>nm.toLowerCase().includes(k))));
  // 「只看可用」也只用服务端的 `available`（`node_availability` 的唯一结论）。
  // 以前这里有一句按 `delay_ms<=max && !disabled` 重算的兜底——同一条判据的第三份
  // 实现，回执少了字段时它会替服务端把节点判成可用。判不了就不算可用。
  if($('#only-ok')&&$('#only-ok').checked)rows=rows.filter(n=>n.available===true);
  if(NSORT.k){
    rows=[...rows].sort((a,b)=>{
      const x=sortValue(a,NSORT.k),y=sortValue(b,NSORT.k);
      if(typeof x==='boolean'||typeof y==='boolean')return NSORT.dir*((x?1:0)-(y?1:0));
      if(NSORT.k==='name'||NSORT.k==='ip'||NSORT.k==='geo')
        return NSORT.dir*String(x||'').localeCompare(String(y||''));
      if(x==null)return 1;
      if(y==null)return -1;
      return NSORT.dir*(x-y);
    });
  }
  // 不排序时保持服务端顺序：可用 → 纯度 → 延迟，面板不再自己重排。
  // 测速进行中/完成后按测试态顺序渲染，刷新不冲掉测试结果也不闪回旧延迟。
  rows=applyNodeRowOrder(rows);
  NODE_ROWS=rows;
  NODE_PAYLOAD=d;
  NODE_SHOWN_ROWS=rows.length;
  renderNodesHead();
  paintNodesCount(d,src,rows.length,srcErr);
  const ageEl=$('#nodes-age');
  if(ageEl){const t=nodesAgeText(d);ageEl.textContent=t;ageEl.style.display=t?'':'none';}
  // 「出口 IP / 位置情报是哪一刻刷的、后来失败了几次」：与其它两套时间分开写一行，
  // 因为它说的是这条路自己的健康（失败原因 / 预算截断），不是单元格里的年龄。
  const ipqEl=$('#nodes-ipq');
  // /api/v1/nodes 回执不带 status.process；这条路上唯一的起点来源是最近一次
  // /status 的 STATUS（Pool 构造只发生一次，started_ts 不会变，所以它仍是同一个
  // 真相源）。这里显式把它当参数传进去，函数里不读全局 STATUS。
  if(ipqEl){const t=ipqHealthText(d.ipq_health,STATUS);ipqEl.textContent=t;ipqEl.style.display=t?'':'none';}
  renderNodesTable(rows, d, {animate:false});
}
// 行内启停：合并行作用到组内全部真实节点，走 bulk 一次请求、只 reload 一次。
export async function toggleNode(btn){
  const row=NODE_ROWS[Number(btn.dataset.i)];
  if(!row)return;
  const names=nodeNames(row), disable=btn.dataset.d==='1';
  const what=names.length>1?('该出口 IP 下的 '+names.length+' 个节点'):('节点「'+names[0]+'」');
  if(disable && !confirm('禁用'+what+'？\n禁用后它们不再是可选出口、也不属于任何端口条目，但配置里保留，随时可重新启用。'))return;
  btn.disabled=true;
  try{
    const d=await api('/api/v1/nodes/bulk',{method:'POST',body:JSON.stringify({nodes:names,disabled:disable})});
    toast(changeToastText(actionToastText((disable?'已禁用 ':'已启用 ')+names.length+' 个节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadNodes();refresh();
  }catch(e){toast(actionToastText(disable?'停用节点':'启用节点',{error:e.message}),1);btn.disabled=false}
}
// 「测速完成，成功 N 个」曾经数的是 `len(delays)`＝**有键的节点数**，测速超时一样在里面
// （超时记字符串 "x"），于是 301 个节点里只有 64 个测出数值时它也写「成功 301 个」。
// 两个口径由服务端给（与概览卡同一个 auto_test_counts），面板照抄，不自己再数一遍。
export async function testAll(){
  if(NTEST_ACTIVE){toast('测速全部正在进行中，请等这一轮结束',1);return}
  if(NTEST_SINGLE_ACTIVE){toast('已有单个节点正在测速，等它结束再测全部',1);return}
  const queue=testQueueForRows(NODE_ROWS);
  if(!queue.length){toast('当前没有可测速的节点行',1);return}
  const totalNodes=queue.reduce((s,q)=>s+q.node_count,0);
  NTEST_ACTIVE=true;NTEST_FOLLOW=true;
  NODE_TEST_ORDER_LOCK=true;NODE_TEST_FINAL_KEYS=null;
  NTEST_STATE={};
  queue.forEach((q,i)=>{NTEST_STATE[q.key]={status:'queued',queue:i}});
  const max=currentMaxMs();
  const run={queue:queue,next:0,started:0,running:0,done:0,ok:0,fail:0,
    total_rows:queue.length,total_nodes:totalNodes,
    measured_nodes:0,usable_nodes:0,fail_nodes:0,measured_names:[],
    limit:testParallelValue(STATUS&&STATUS.settings),max_ms:max,
    aborted:false,abort_reason:''};
  NTEST_RUN=run;
  setTestAllButtons(true,'测速中…');
  paintTestStatus(testProgressText(run));
  renderNodeTestView({animate:false});
  const measured=()=>run.measured_nodes;
  const usable=()=>run.usable_nodes;
  const finish=()=>{
    NTEST_ACTIVE=false;
    NTEST_RUN=null;
    const measuredCount=measured(),usableCount=usable();
    NODE_TEST_FINAL_KEYS=orderNodeRows(NODE_ROWS,NTEST_STATE).map(nodeRowKey);
    setTestAllButtons(false,'测速全部');
    const text=testSummaryText(run);
    const statusText=run.abort_reason?('测速被其他测速打断：'+run.abort_reason+' · '+text):text;
    paintTestStatus(statusText);
    toast(statusText,(run.abort_reason||(measuredCount===0&&run.fail>0))?1:0);
    const finishedKeys=Object.keys(NTEST_STATE);
    const refreshAfterTest=()=>loadNodes().then(()=>{
      if(releaseFinishedNodeTestState(finishedKeys))
        renderNodeTestView({animate:false});
    },()=>{});
    if(run.measured_names.length){
      api('/api/v1/nodes/test',{method:'POST',
        body:JSON.stringify({nodes:run.measured_names,analyze_only:true})})
        .catch(()=>{}).then(refreshAfterTest);
    }
    refreshAfterTest();
    refresh();
  };
  const startNext=()=>{
    while(run.running<run.limit&&run.next<run.queue.length&&!run.aborted){
      const item=run.queue[run.next++];
      item.queue=run.queue.indexOf(item);
      run.started++;run.running++;
      NTEST_STATE[item.key]={status:'testing',queue:item.queue};
      renderNodeTestView({animate:true,followKey:item.key});
      paintTestStatus(testProgressText(run));
      (async()=>{
        try{
          const body=item.names.length>1?{nodes:item.names}:{node:item.names[0]};
          const d=await api('/api/v1/nodes/test',{method:'POST',body:JSON.stringify(body)});
          const out=nodeTestOutcome(item.names,d);
          NTEST_STATE[item.key]=Object.assign({queue:item.queue},out);
          run.done++;
          if(out.status==='success'){
            run.ok++;
            run.measured_nodes+=out.measured.length;
            run.fail_nodes+=Math.max(0,item.node_count-out.measured.length);
            for(const nm of out.measured)if(!run.measured_names.includes(nm))run.measured_names.push(nm);
            let usableN=0;
            for(const nm of out.measured){
              const v=(d.delays||{})[nm];
              if(typeof v==='number'&&v<=run.max_ms)usableN++;
            }
            run.usable_nodes+=usableN;
          }else{
            run.fail++;
            run.fail_nodes+=item.node_count;
          }
          renderNodeTestView({animate:true,followKey:item.key});
        }catch(e){
          const msg=(e&&e.message)||'请求失败';
          run.done++;run.fail++;run.fail_nodes+=item.node_count;
          NTEST_STATE[item.key]={status:'fail',queue:item.queue,error:msg,timeout:false,chain:false};
          renderNodeTestView({animate:true,followKey:item.key});
          if(/测速正在进行中|并行上限/.test(msg)){
            run.aborted=true;run.abort_reason=msg;
          }
        }finally{
          run.running--;
          if(run.aborted){
            for(let i=run.next;i<run.queue.length;i++)delete NTEST_STATE[run.queue[i].key];
            run.next=run.queue.length;
          }
          paintTestStatus(testProgressText(run));
          if(run.running===0&&(run.next>=run.queue.length||run.aborted)){
            finish();
          }else{
            startNext();
          }
        }
      })();
    }
  };
  startNext();
}

// 节点表滚动跟随：用户手动滚动后暂停自动跟随，直到下次测速/新一轮（item 221）。
export function setNodeTestFollow(v){NTEST_FOLLOW=!!v;}
