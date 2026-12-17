import { ageText, delayStampTip, esc, maskUrl } from './format.js';

export function sourceDelayCells(s,maxMs,ageS){
  const measured=(typeof s.measured_count==='number')?s.measured_count
    :((typeof s.alive_count==='number')?s.alive_count:null);
  const usable=(typeof s.usable_count==='number')?s.usable_count:null;
  const limit=(typeof maxMs==='number'&&maxMs>0)?maxMs:500;
  const when=delayStampTip(ageS);
  const scope=' 个节点；按节点名匹配合并池测速记录（含其他来源的同名节点），不是本来源单独测速。';
  const mTip=measured+scope+'有测速结果（拿到延迟数值）的节点数，含超过门限的；测速超时的不算。这不是「可用」；'+when;
  const uTip=(usable===null?'':usable+scope)+'未停用且延迟 ≤ 门限 '+limit+'ms 的节点数，与节点页「状态」列同一判据；'+when;
  // 「测出延迟」不上绿色：64 个有测速结果不等于 64 个能用，绿色只会把误读再放大一次。
  // 来源文件读不到时 measured 是 null：写「—」，不许退回 0（0 会被读成「一个也没测出」）。
  const mMissingTip=(s.file_state&&s.file_state!=='ok')
    ?'来源文件读不到，不知道测出多少；不写 0。'
    :'服务端没给测出延迟数（不是 0）；'+when;
  const mCell=(measured===null)
    ?'<td class="muted" title="'+esc(mMissingTip)+'">—</td>'
    :'<td'+(measured?'':' class="muted"')+' title="'+esc(mTip)+'">'+measured+'</td>';
  const uCell=(usable===null)
    ? '<td class="muted" title="'+esc(uTip)+'">—</td>'
    : '<td class="'+(usable?'d-ok':'muted')+'" title="'+esc(uTip)+'">'+usable+'</td>';
  return mCell+uCell;
}
// 「节点」格只照服务端给的文件状态：ok 才给数字；missing/unreadable 一律「—」，
// 并把「导入记录还在，上次是几个」写清楚——读不到不是 0（item 161）。
export function sourceFileNote(s){
  const state=s.file_state||'ok';
  if(state==='ok')return '';
  const last=(typeof s.nodes==='number')
    ?('导入记录还在，'+s.nodes+' 个是上次的'):'导入记录还在';
  const fix=s.url?'点本行「重新导入」可修复':'在上面②重新填同一路径导入可修复';
  if(state==='missing')return '来源文件读不到（'+last+'）；'+fix;
  return '来源文件读不出来（'+(s.file_error||'服务端没给原因')+'；'+last+'）；'+fix;
}
export function sourceNodeCell(s){
  const state=s.file_state||'ok';
  if(state==='ok'){
    const n=(typeof s.node_count==='number')?s.node_count:null;
    return (n===null)
      ?'<td class="muted" title="服务端没给节点数（不是 0）">—</td>'
      :'<td title="来源文件里的节点数（这次真的读到了）">'+n+'</td>';
  }
  const last=(typeof s.nodes==='number')?('导入记录里上次是 '+s.nodes+' 个'):'导入记录还在';
  const why=state==='missing'
    ?('来源文件读不到（'+last+'）；这里不写 0——0 会被读成「文件里没有节点」')
    :('来源文件读不出来（'+(s.file_error||'服务端没给原因')+'；'+last+'）；这里不写 0');
  return '<td class="muted" title="'+esc(why)+'">—</td>';
}
// 「进配置」= 按 rebuild_source 的规则实际进了 source.yaml 的节点数；差额原因由
// 服务端 sources_view 算（内容指纹重复 / 同名 / 缺 type），面板只展示。
export function sourceMergeCell(s){
  const state=s.file_state||'ok';
  if(state!=='ok'){
    return '<td class="muted" title="'
      +esc('来源文件读不到，无法判断进了配置几个；这里不写 0')+'">—</td>';
  }
  if(s.enabled===false){
    return '<td class="muted" title="'
      +esc('来源已停用，不参与合并；启用后才会进配置')+'">未参与</td>';
  }
  const merged=(typeof s.merged_count==='number')?s.merged_count:null;
  if(merged===null)
    return '<td class="muted" title="服务端没给「进了配置几个」（不是 0）">—</td>';
  const skipped=(typeof s.skipped_count==='number')?s.skipped_count:0;
  const dup=(typeof s.duplicate_count==='number')?s.duplicate_count:0;
  const other=(typeof s.other_source_duplicate_count==='number')?s.other_source_duplicate_count:0;
  const sameName=(typeof s.name_conflict_count==='number')?s.name_conflict_count:0;
  const invalid=(typeof s.invalid_count==='number')?s.invalid_count:0;
  let tip='进了合并配置 '+merged+' 个';
  if(typeof s.node_count==='number')tip+='（文件里 '+s.node_count+' 个）';
  if(skipped>0){
    tip+='；没进 '+skipped+' 个：内容重复 '+dup+'、同名 '+sameName+'、缺 type '+invalid;
    if(s.skip_reason)tip+='；第一条：'+s.skip_reason;
  }else{
    tip+='；全部进了配置';
  }
  const sub=skipped>0
    ?'<div class="muted" style="font-size:11px">少 '+skipped
      +(other?'，与其他来源内容重复 '+other:'')
      +(dup>other?'，'+(typeof s.other_source_duplicate_count==='number'?'本来源内':'')+'内容重复 '+(dup-other):'')+'</div>':'';
  return '<td title="'+esc(tip)+'">'+merged+sub+'</td>';
}
export function sourceRowHtml(s,maxMs,ageS){
  const en=s.enabled!==false;
  // 完整地址里有 token：默认视图与任何 title 都不许出现；只有点「显示完整地址」
  // 才在紧跟的这一行展开，收起后回到脱敏形态。
  const url=s.url
    ?`<span class="muted" style="font-size:11px" title="已脱敏：只保留协议与主机，路径和参数都隐藏了">${esc(maskUrl(s.url))}</span>`
      +`<button class="btn mini gray url-btn" data-act="src-url" aria-expanded="false" title="显示完整订阅地址（含 token；确认周围没人看时再点）">显示完整地址</button>`
    :'<span class="muted">（本地导入）</span>';
  const fileNote=sourceFileNote(s);
  const repair=(s.file_state&&s.file_state!=='ok'&&s.url)
    ?`<button class="btn mini gray" data-act="src-refresh" data-id="${esc(s.id)}" title="重新拉取这条订阅；内容还是上次那份时服务端会更新同一条来源">重新导入</button>`
    :'';
  const main=`<tr class="${en?'':'node-disabled'}"><td class="name">${esc(s.name||s.id)}${en?'':' <span class="badge off">已停用</span>'}<div class="muted" style="font-size:11px;line-height:1.4">${esc(s.imported_at||'—')}</div>${fileNote?`<div class="err" style="font-size:11px;line-height:1.4">${esc(fileNote)}</div>`:''}</td>`
    +sourceNodeCell(s)+sourceMergeCell(s)+sourceDelayCells(s,maxMs,ageS)+sourceCronCell(s)
    +`<td class="url">${url}</td>`
    +`<td class="act">${repair}<button class="btn mini gray" data-act="src-toggle" data-id="${esc(s.id)}" data-en="${en?0:1}">${en?'停用':'启用'}</button>`
    +`<button class="btn mini gray" data-act="src-remove" data-id="${esc(s.id)}" data-name="${esc(s.name||s.id)}">删除</button></td></tr>`;
  if(!s.url)return main;
  return main
    +`<tr class="url-row" hidden><td colspan="8"><div class="url-full"><code>${esc(s.url)}</code>`
    +`<button class="btn mini gray" data-act="src-url-copy" title="把完整订阅地址复制到剪贴板">复制</button></div></td></tr>`;
}
// 来源行的定时刷新格：cron 输入/保存/清空 + 下次执行/上次尝试/结果/错误/diff 摘要。
// 空值照实写「未设置 / 未运行 / —」，不写 0 或假时刻；本地来源不支持定时。
export function sourceCronCell(s){
  if(!s||!s.url)
    return '<td class="cron muted" title="只有 URL 订阅来源支持定时刷新；本地文件/粘贴来源请手动重新导入">—</td>';
  const id=esc(s.id);
  const cron=(typeof s.cron==='string')?s.cron:'';
  const status=s.last_status||'never';
  const statusText=status==='ok'?'成功':status==='failed'?'失败'
    :status==='running'?'进行中':'未运行';
  const nextText=s.next_run_at?('下次 '+s.next_run_at)
    :(cron?'下次执行时间未知':'未设置定时');
  const lastText=s.last_attempt_at?('上次尝试 '+s.last_attempt_at):'未运行';
  const diff=(s.last_diff&&typeof s.last_diff==='object')?s.last_diff:null;
  let diffText='';
  if(diff){
    diffText='新增 '+(diff.added_count||0)+' / 删除 '+(diff.removed_count||0)
      +' / 未变 '+(diff.unchanged_count||0);
    const a=(diff.analysis&&typeof diff.analysis==='object')?diff.analysis:{};
    if(a.requested||a.analyzed||a.failed)
      diffText+='；分析 '+(a.analyzed||0)+'/'+(a.requested||0)
        +(a.failed?(' 失败 '+a.failed):'');
  }
  const errHtml=s.last_error
    ?('<div class="err" style="font-size:11px;line-height:1.4">'+esc(s.last_error)+'</div>')
    :'';
  return `<td class="cron"><div class="cron-row">`
    +`<input class="cron-input" id="cron-${id}" data-cron-id="${id}" value="${esc(cron)}" placeholder="分 时 日 月 周" aria-label="来源 ${esc(s.name||s.id)} 的 cron 定时表达式">`
    +`<button class="btn mini gray" data-act="src-cron-save" data-id="${id}" title="保存这条来源的 cron 定时刷新（5 段：分 时 日 月 周；按服务器本地时区）">保存</button>`
    +`<button class="btn mini gray" data-act="src-cron-clear" data-id="${id}" title="清空 cron：以后不再自动刷新（只清定时，不删来源）">清空</button></div>`
    +`<div class="cron-meta muted" style="font-size:11px;line-height:1.5">定时 ${cron?esc(cron):'未设置'} · ${esc(nextText)} · ${esc(lastText)} · ${statusText}</div>`
    +(diffText?`<div class="cron-meta muted" style="font-size:11px;line-height:1.5">刷新 ${esc(diffText)}</div>`:'')
    +errHtml+`</td>`;
}
export function sourcesHint(maxMs,ageS){
  const limit=(typeof maxMs==='number'&&maxMs>0)?maxMs:500;
  const when=(typeof ageS==='number')
    ? '两列都按 '+ageText(ageS)+'前那次测速算，不是此刻的事实。'
    : '两列都按上一次测速算，但不知道那次是多久以前（服务端没给测量时刻）。';
  return '「测出延迟」= 有测速结果（拿到延迟数值）的节点数，测速超时的不算；'
    +'「门限内可用」= 其中未停用且延迟 ≤ '+limit+'ms 的节点数，与节点页「状态」列同一判据。'
    +'「进配置」= 这条来源的节点里实际进了合并配置 source.yaml 的个数，差额（内容重复 / 同名 / 缺 type）看单元格 title。'
    +'来源文件读不到时「节点」与「进配置」都显示「—」而不是 0。'
    +when+'两列都不是「这个来源现在能不能用」的结论。';
}
