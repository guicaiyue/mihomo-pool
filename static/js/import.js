import { $, toast } from './dom.js';
import { api } from './api.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText } from './receipts.js';
import { loadSources } from './sources.js';
import { loadHistory } from './history.js';
import { refresh } from './app.js';

// 导入是唯一一个点下去要等几十秒的写动作（远端订阅最长 30 秒、10MB）。以前请求
// 期间按钮没有变化、可以连点，结果只在屏底 toast 里停 3.2 秒；现在开始就锁住两个
// 导入入口，结果和失败原因都留在这个导入区的回执里。
export let IMP_BUSY=false;
export function setImportBusy(busy,kind){
  IMP_BUSY=!!busy;
  if(busy){
    const receipt=$('#imp-'+kind+'-receipt');
    if(receipt)receipt.textContent='';
    const previous=$('#toast');
    clearTimeout(previous._h);
    previous.style.display='none';
    previous.textContent='';
  }
  ['imp-url','imp-cron','imp-path','imp-url-btn','imp-path-btn'].forEach(id=>{
    const el=$('#'+id);if(el)el.disabled=!!busy;
  });
  const urlNote=$('#imp-url-busy'),pathNote=$('#imp-path-busy');
  if(urlNote)urlNote.textContent=(busy&&kind==='url')
    ?'正在拉取订阅…（最长 30 秒 / 10MB）':'';
  if(pathNote)pathNote.textContent=(busy&&kind==='path')
    ?'正在读取文件…（最长 30 秒 / 10MB）':'';
}
export function showImportReceipt(kind,text,bad){
  const el=$('#'+(kind==='path'?'imp-path-receipt':'imp-url-receipt'));
  if(!el)return;
  el.textContent=text;
  el.className='hint'+(bad?' err':'');
  // 回执就在按钮下面；用户若刚好滚到别处，把它带进视口——不靠屏底 toast。
  if(typeof el.scrollIntoView==='function')el.scrollIntoView({block:'nearest'});
}
export function importReceiptText(d){
  const src=(d&&d.source&&typeof d.source==='object')?d.source:{};
  const name=src.name||src.id||'（服务端没给来源名）';
  const action=(d&&d.action==='updated')?'已更新来源':'已新增来源';
  const fileNodes=(typeof src.nodes==='number')
    ?('文件里 '+src.nodes+' 个节点'):'节点数没拿到';
  const merged=(d&&d.reload&&typeof d.reload.nodes==='number')
    ?('合并后 '+d.reload.nodes+' 个节点'):'';
  let text=action+'：'+name+'（'+fileNodes+(merged?('，'+merged):'')+'）';
  text=changeToastText(actionToastText(text,d&&d.reload),d&&d.reload);
  // 同一条来源重导、内容一个字节都没变：这不是「这次改了 0 个节点」，
  // 是「文件还是上次那份，节点数是文件里的」。
  if(d&&d.same_content){
    text+='；这次内容与上次相同（同一 sha256）；'
      +'节点数是文件里的，不是这次的改动数';
  }
  if(d&&d.action==='updated'){
    if(typeof d.name_changed==='boolean')text+=d.name_changed?'；名称已更新':'；名称未变';
    if(typeof d.url_changed==='boolean')text+=d.url_changed?'；订阅地址已更新':'；订阅地址未变';
  }
  if(src.cron){
    text+='；定时 '+src.cron
      +(src.next_run_at?('（下次 '+src.next_run_at+'）'):'（下次执行时间未知）');
  }
  return text;
}
export function importErrorText(e,label){
  const raw=String((e&&e.message)||e||'服务端没给原因');
  const reason=raw.split('\n')[0];
  return actionToastText(label,{error:reason})
    +'；检查订阅地址或文件后，点上面的导入按钮重试';
}
export async function impUrl(){
  if(IMP_BUSY)return;
  setImportBusy(true,'url');
  const cronEl=$('#imp-cron');
  const body={url:$('#imp-url').value.trim()};
  if(cronEl&&String(cronEl.value||'').trim())body.cron=String(cronEl.value||'').trim();
  try{const d=await api('/api/v1/config/import_url',{method:'POST',body:JSON.stringify(body)});
    showImportReceipt('url',importReceiptText(d),false);
    toast(changeToastText(actionToastText((d.action==='updated'?'已更新来源：':'已新增来源：')+d.reload.nodes+' 节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadHistory();loadSources();refresh()}
  catch(e){
    showImportReceipt('url',importErrorText(e,'导入订阅'),true);
    toast(actionToastText('导入订阅',{error:e.message}),1)}
  finally{setImportBusy(false,'url')}
}
export async function impPath(){
  if(IMP_BUSY)return;
  setImportBusy(true,'path');
  try{const d=await api('/api/v1/config/import_path',{method:'POST',body:JSON.stringify({path:$('#imp-path').value.trim()})});
    showImportReceipt('path',importReceiptText(d),false);
    toast(changeToastText(actionToastText((d.action==='updated'?'已更新来源：':'已新增来源：')+d.reload.nodes+' 节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadHistory();loadSources();refresh()}
  catch(e){
    showImportReceipt('path',importErrorText(e,'导入配置文件'),true);
    toast(actionToastText('导入配置文件',{error:e.message}),1)}
  finally{setImportBusy(false,'path')}
}
