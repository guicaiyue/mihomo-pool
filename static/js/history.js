import { esc } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { loadNodes } from './nodes.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText } from './receipts.js';
import { loadSources } from './sources.js';
import { refresh } from './app.js';

// 历史版目录的用量：只照抄服务端 history_usage（数字与时刻出自同一次扫描）。
// 「查过、确实是空」和「读不出来」必须是两句话——count 是 null 时绝不写 0 份。
export function histHintText(usage){
  const u=(usage&&typeof usage==='object')?usage:null;
  const restore='「恢复」一次也会新增一份留档。';
  const cap=(u&&typeof u.max_files==='number')
    ?('上限 '+u.max_files+' 份'+(u.max_bytes>0&&u.max_bytes_text?(' / '+u.max_bytes_text):''))
    :'上限未知';
  if(!u)return '不知道 configs/history 现在占多少（服务端没给用量）；'+restore;
  if(u.error)return 'configs/history 读不出来：'+u.error+'（不知道现在有几份、占多少）；'+cap+'，超过会先删最老的；'+restore;
  const n=(typeof u.count==='number')?u.count:null;
  if(n===null)return 'configs/history 没查成（服务端没给条数）；'+cap+'，超过会先删最老的；'+restore;
  if(n===0)return 'configs/history 还没有留档。'+cap+'，超过会先删最老的；'+restore;
  let out='configs/history 现在 '+n+' 份';
  if(typeof u.bytes==='number')out+=' / '+(u.bytes_text||(u.bytes+' B'));
  if(u.oldest_age_text)out+='（最老一份 '+u.oldest_age_text+'）';
  out+='；'+cap+'，超过会先删最老的';
  if(u.last_prune&&typeof u.last_prune.ts==='number'&&u.last_prune.age_text){
    out+='；最近一次清理 '+u.last_prune.age_text;
    if(typeof u.last_prune.pruned==='number')out+='删了 '+u.last_prune.pruned+' 份';
    if(u.last_prune.pruned_bytes_text)out+=' / '+u.last_prune.pruned_bytes_text;
    if(u.last_prune.failed>0)out+='，另有 '+u.last_prune.failed+' 个没删成';
  }else if(u.last_prune_error){
    out+='；'+u.last_prune_error;
  }
  if(typeof u.list_limit==='number'&&u.list_limit>0&&n>u.list_limit)
    out+='；表里只列最近 '+u.list_limit+' 份';
  return out+'。'+restore;
}
// 表体：目录读不出来时也要说「读不出来」，不许写成「还没有历史」（两件事）。
export function histRowsHtml(d){
  const u=(d&&d.history_usage)||null;
  if(u&&(u.error||u.count===null))
    return '<tr><td colspan="3" class="muted">读不出来：'+esc(u.error||'服务端没给原因')+'</td></tr>';
  const rows=(d&&Array.isArray(d.history))?d.history:[];
  if(!rows.length)return '<tr><td colspan="3" class="muted">还没有历史</td></tr>';
  return rows.map(h=>`<tr><td>${esc(h.file)}</td><td>${h.size}B</td><td class="act"><button class="btn mini gray" data-act="hist-restore" data-file="${esc(h.file)}">恢复</button></td></tr>`).join('');
}
export async function loadHistory(){
  try{const d=await api('/api/v1/config');
    $('#hist-hint').textContent=histHintText(d.history_usage);
    $('#hist-body').innerHTML=histRowsHtml(d);
  }catch(e){
    $('#hist-hint').textContent='历史版本这次没取到：'+e.message;
    $('#hist-body').innerHTML='<tr><td colspan="3" class="muted">这次没取到（不是「没有历史」）</td></tr>';
  }
}
export async function restore(f){
  try{const d=await api('/api/v1/history/restore',{method:'POST',body:JSON.stringify({file:f})});
    toast(changeToastText(actionToastText('已恢复：'+d.reload.nodes+' 节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadHistory();loadSources();loadNodes();refresh()}catch(e){toast(actionToastText('恢复历史',{error:e.message}),1)}
}
