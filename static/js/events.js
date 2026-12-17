// 事件委托：页面渲染出来的 HTML 只带 data-act / id，不拼内联 on*=。
// 绑定在 document 与 #nav / #nodes-scroll 上，由 main.js 启动时调用 bindDelegation()。
import { $, copyText, cycleScheme, toggleFold } from './dom.js';
import { doLogin, doReload, logout, refresh, refreshAll } from './app.js';
import {
  NODE_EXPANDED, NODE_TEST_PROG_SCROLL, NODE_TEST_PROG_UNTIL,
  NTEST_ACTIVE, NTEST_SINGLE_ACTIVE,
  clearNodeChain, loadNodes, openNodeChain, saveNodeChain, setNodeTestFollow, setSort,
  testAll, testNodeChain, testNodeRow, toggleNode, updateNodeChainStatus,
} from './nodes.js';
import {
  CHAIN_SUGGEST, applyChainPlans, editPortEntry, loadChainSuggest, loadPortEntries,
  loadPortNodes, previewZones, probeEntry, removeEntry, repairEntry, resetPortForm,
  runChainProbe, savePortEntry, showCreds, syncMemberSelection, syncPortForm,
  syncZones, toggleEntry, renderMemberOptions, selectVisibleMembers,
} from './ports.js';
import { loadSources, refreshSources, removeSource, saveSourceCron, clearSourceCron, toggleSource } from './sources.js';
import { loadHistory, restore } from './history.js';
import { impPath, impUrl } from './import.js';
import { previewZoneSettingHint, saveSettings } from './settings.js';
import { copyFullUrl, toggleFullUrl } from './api-page.js';

export async function onClick(e){
  const th=e.target&&e.target.closest&&e.target.closest('th[data-k]');
  if(th&&!e.target.closest('[data-act]')){setSort(th.dataset.k);return}
  const b=e.target&&e.target.closest&&e.target.closest('[data-act]');if(!b)return;
  const act=b.dataset.act;
  if(act==='refresh-all'){refreshAll();return}
  if(act==='login'){doLogin();return}
  if(act==='fold'){toggleFold();return}
  if(act==='scheme'){cycleScheme();return}
  if(act==='logout'){logout();return}
  if(act==='test-all'){testAll();return}
  if(act==='reload'){doReload();return}
  if(act==='refresh'){refresh();return}
  if(act==='load-nodes'){loadNodes();return}
  if(act==='node-toggle'){toggleNode(b);return}
  if(act==='node-test'){testNodeRow(b);return}
  if(act==='node-chain'){openNodeChain(b);return}
  if(act==='node-chain-save'){saveNodeChain();return}
  if(act==='node-chain-clear'){clearNodeChain();return}
  if(act==='node-chain-test'){testNodeChain();return}
  if(act==='sources-load'){loadSources();return}
  if(act==='sources-refresh-all'){refreshSources();return}
  if(act==='imp-url'){impUrl();return}
  if(act==='imp-path'){impPath();return}
  if(act==='sync-zones'){syncZones();return}
  if(act==='preview-zones'){previewZones();return}
  if(act==='chain-suggest'){loadChainSuggest();return}
  if(act==='chain-apply-all'){applyChainPlans();return}
  if(act==='chain-probe'){runChainProbe();return}
  if(act==='ports-creds-copy'){copyText($('#ports-creds-pre').textContent);return}
  if(act==='port-save'){savePortEntry();return}
  if(act==='port-reset'){resetPortForm();return}
  if(act==='settings-save'){saveSettings();return}
  if(act==='src-toggle')await toggleSource(b.dataset.id,b.dataset.en==='1');
  else if(act==='src-remove')removeSource(b.dataset.id,b.dataset.name);
  else if(act==='src-refresh')refreshSources(b.dataset.id);
  else if(act==='src-cron-save')saveSourceCron(b.dataset.id);
  else if(act==='src-cron-clear')clearSourceCron(b.dataset.id);
  else if(act==='src-url'){toggleFullUrl(b);return}
  else if(act==='src-url-copy'){copyFullUrl(b);return}
  else if(act==='hist-restore')restore(b.dataset.file);
  else if(act==='pe-edit')editPortEntry(Number(b.dataset.port));
  else if(act==='pe-toggle')toggleEntry(Number(b.dataset.port),b.dataset.en==='1');
  else if(act==='pe-remove')removeEntry(Number(b.dataset.port),b.dataset.name||'');
  else if(act==='chain-one'){
    const t=CHAIN_SUGGEST[+b.dataset.i];
    if(t)applyChainPlans(t);
    return;
  }
  else if(act==='chain-probe-one'){
    const t=CHAIN_SUGGEST[+b.dataset.i];
    const c=t&&t.candidates&&t.candidates[0];
    if(t&&c)runChainProbe(t.target,c.transit);
    return;
  }
  else if(act==='pe-probe')probeEntry(Number(b.dataset.port));
  else if(act==='pe-repair')repairEntry(Number(b.dataset.port));
  else if(act==='pe-creds')showCreds(Number(b.dataset.port));
  else if(act==='alias'){
    const tr=document.getElementById('alias-'+b.dataset.dom);
    const key=b.dataset.rkey;
    if(key)NODE_EXPANDED[key]=!NODE_EXPANDED[key];
    if(tr)tr.classList.toggle('open');
  }
}

export function onChange(e){
  const t=e.target;if(!t||!t.id)return;
  if(t.id==='dedupe'||t.id==='only-ok')loadNodes();
  else if(t.id==='nc-node')updateNodeChainStatus();
  else if(t.id==='pe-mode')syncPortForm();
  else if(t.id==='pe-members')syncMemberSelection();
  else if(t.id==='s-zone-ms')previewZoneSettingHint();
}

export function onInput(e){
  const t=e.target;if(t&&t.id==='pe-filter')renderMemberOptions();
}

export function onKeydown(e){
  const t=e.target;if(!t||!t.id||e.key!=='Enter')return;
  if(t.id==='login-token')doLogin();
  else if(t.id==='kw')loadNodes();
  else if(t.id==='pe-filter'){e.preventDefault();selectVisibleMembers();}
}

export function onNavClick(e){
  const b=e.target.closest('button');if(!b)return;
  document.querySelectorAll('#nav button').forEach(x=>x.classList.toggle('act',x===b));
  document.querySelectorAll('.page').forEach(p=>p.classList.toggle('act',p.id==='p-'+b.dataset.p));
  if(b.dataset.p==='nodes'){loadSources();loadNodes().catch(()=>{});}
  if(b.dataset.p==='import'){loadHistory();loadSources();}
  if(b.dataset.p==='ports'){loadPortNodes().then(()=>loadPortEntries()).catch(()=>{});}
}

export function onNodesScroll(){
  if(NODE_TEST_PROG_SCROLL||Date.now()<(NODE_TEST_PROG_UNTIL||0))return;
  if(NTEST_ACTIVE||NTEST_SINGLE_ACTIVE)setNodeTestFollow(false);
}

export function bindDelegation(doc){
  const d=doc||document;
  d.addEventListener('click',onClick);
  d.addEventListener('change',onChange);
  d.addEventListener('input',onInput);
  d.addEventListener('keydown',onKeydown);
  const nav=d.getElementById&&d.getElementById('nav');
  if(nav&&typeof nav.addEventListener==='function')nav.addEventListener('click',onNavClick);
  const box=d.getElementById&&d.getElementById('nodes-scroll');
  if(box&&typeof box.addEventListener==='function')box.addEventListener('scroll',onNodesScroll);
}
