import { esc } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { NODE_PAYLOAD, NODE_SHOWN_ROWS, loadNodes, paintNodesCount } from './nodes.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText, writeReceiptBad } from './receipts.js';
import { sourceRowHtml, sourcesHint } from './sources-view.js';
import { refresh } from './app.js';
import { STATUS } from './store.js';

// 来源管理：每个订阅/配置文件是一条独立来源，导入只更新自己那条，
// 合并后的节点在节点页按「[来源] 名称」分组，可整组启停。
export async function loadSources(){
  let d;
  try{d=await api('/api/v1/sources');}catch(e){
    $('#src-list').innerHTML=`<tr><td colspan="8" class="err">${esc(e.message)}</td></tr>`;
    if(NODE_PAYLOAD)paintNodesCount(NODE_PAYLOAD,null,NODE_SHOWN_ROWS,e.message||'请求失败');
    return;
  }
  const list=d.sources||[];
  const maxMs=(STATUS.settings&&STATUS.settings.max_ms)||500;
  // 这批数字是哪次测速的：服务端连数字一起给，别在这里按下发时刻现算。
  const ageS=(typeof d.delays_age_s==='number')?d.delays_age_s:null;
  $('#src-list').innerHTML=list.length?list.map(s=>sourceRowHtml(s,maxMs,ageS)).join(''):'<tr><td colspan="8" class="muted">还没有来源，用下面的方式导入一个</td></tr>';
  const hint=$('#src-hint');if(hint)hint.textContent=sourcesHint(maxMs,ageS);
  // 节点页的节点数与来源页「进配置」合计同源：来源回执一到就重画（隐藏页也同步）。
  if(NODE_PAYLOAD)paintNodesCount(NODE_PAYLOAD,d,NODE_SHOWN_ROWS,'');
}
export async function toggleSource(id,enable){
  try{const d=await api('/api/v1/sources/toggle',{method:'POST',body:JSON.stringify({id,enabled:!!enable})});
    // 停用来源最容易被当成「只是不测速了」，而它的节点同时会从端口条目成员里消失——
    // 成员全没了的条目这一轮根本不生成 listener，那个口直接连不上。所以结果照实说。
    toast(changeToastText(actionToastText((enable?'已启用来源：':'已停用来源：')+d.reload.nodes+' 节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadSources();loadNodes();refresh()}catch(e){
    toast(actionToastText((enable?'启用':'停用')+'来源',{error:e.message}),1);
    await loadSources();
  }
}
export async function removeSource(id,name){
  if(!confirm('删除来源「'+name+'」？\n该来源的节点会从合并配置里移除。历史版本里仍留有备份。'))return;
  try{const d=await api('/api/v1/sources/remove',{method:'POST',body:JSON.stringify({id})});
    toast(changeToastText(actionToastText('已删除来源：'+d.reload.nodes+' 节点',d),d.reload),
          actionToastBad(d,changeToastBad(d.reload))?1:0);
    loadSources();loadNodes();refresh()}catch(e){toast(actionToastText('删除来源',{error:e.message}),1)}
}
export async function refreshSources(id){
  toast(id?'正在重新导入这条订阅…':'正在刷新订阅…');
  try{const d=await api('/api/v1/sources/refresh',{method:'POST',body:JSON.stringify(id?{id}:{})});
    const rs=d.results||[];const bad=rs.filter(r=>!r.ok);
    // 订阅拉下来了、重载却失败：服务端回 ok:false + error，而运行中的配置与 listener
    // 还是上一版。这句不能并进「刷新完成」里——那等于把「什么都没换上去」说成完成。
    if(d.ok===false){
      toast('来源拉取完成，但重载失败：'+(d.error||'服务端没给原因')+'（运行中的配置没变）',1);
      loadSources();loadNodes();refresh();return;
    }
    let label=(bad.length
      ?('刷新完成：'+(rs.length-bad.length)+' 个来源，'+bad.length+' 个失败（'+bad[0].id+'：'
        +(bad[0].error||'没给原因')+(bad.length>1?' 等':'')+'）')
      :('刷新完成：'+rs.length+' 个来源'));
    const firstOk=rs.find(r=>r&&r.ok);
    if(firstOk&&firstOk.diff){
      const dff=firstOk.diff;
      let extra='新增 '+(dff.added_count||0)+' / 删除 '+(dff.removed_count||0)
        +' / 未变 '+(dff.unchanged_count||0);
      const a=(dff.analysis&&typeof dff.analysis==='object')?dff.analysis:{};
      if(a.requested||a.analyzed||a.failed)
        extra+='；分析 '+(a.analyzed||0)+'/'+(a.requested||0)
          +(a.failed?(' 失败 '+a.failed):'');
      label+='（'+extra+'）';
    }
    toast(changeToastText(actionToastText(label,d),d.reload),
          actionToastBad(d,bad.length||changeToastBad(d.reload))?1:0);
    loadSources();loadNodes();refresh()}catch(e){toast(actionToastText('刷新订阅',{error:e.message}),1)}
}
export async function saveSourceCron(id){
  const el=document.getElementById('cron-'+id);
  const cron=el?String(el.value||'').trim():'';
  const failLabel=(cron?('保存定时：'+cron):'清空定时');
  const okLabel=(cron?('已保存定时：'+cron):'已清空定时');
  try{
    const d=await api('/api/v1/sources/cron',{method:'POST',body:JSON.stringify({id:id,cron:cron})});
    if(d.saved===false){
      toast(actionToastText(failLabel,d),1);
      loadSources();
      return;
    }
    const when=d.next_run_at?('，下次执行 '+d.next_run_at)
      :(cron?'，下次执行时间未知':'，不再定时刷新');
    toast(actionToastText(okLabel+when,d), actionToastBad(d,writeReceiptBad(d))?1:0);
    loadSources();
  }catch(e){
    // 保存失败不把页面显示成已保存：输入保留用户刚才写的值，只给可读错误。
    toast(actionToastText(failLabel,{error:e.message}),1);
  }
}
export async function clearSourceCron(id){
  try{
    const d=await api('/api/v1/sources/cron',{method:'POST',body:JSON.stringify({id:id,cron:''})});
    if(d.saved===false){
      toast(actionToastText('清空定时',d),1);
      loadSources();
      return;
    }
    toast(actionToastText('已清空定时：不再自动刷新',d),
          actionToastBad(d,writeReceiptBad(d))?1:0);
    loadSources();
  }catch(e){toast(actionToastText('清空定时',{error:e.message}),1)}
}
