import { ageText, clockText, nowSec, processStart, statusReceipt } from './format.js';

// 节点页页头那句话：这一页的数各自是什么时候的。
// 延迟 = 某一轮测速（delays_age_s）；出口 IP / 位置情报 = 各自的探测时点（逐行给），
// 两套缓存都复用，所以「最旧的那一行」才是这一页真正的年龄。
// 一个时间都不知道就整句不写：写「刚刚」比不写更坏。
export function nodesAgeText(d){
  if(!d)return '';
  const rows=Array.isArray(d.nodes)?d.nodes:[];
  const pick=k=>rows.filter(r=>r&&r[k]!=null).map(r=>r[k]);
  const oldest=arr=>arr.length?Math.max.apply(null,arr):null;
  const bits=[];
  if(typeof d.delays_age_s==='number')bits.push('延迟按 '+ageText(d.delays_age_s)+'前那次测速');
  const ipAges=pick('ip_age_s');
  const ipMissing=rows.filter(r=>r&&r.ip&&typeof r.ip_age_s!=='number').length;
  if(ipAges.length)bits.push('出口 IP 最旧 '+ageText(oldest(ipAges))+'前测得');
  if(ipMissing)bits.push(ipMissing+' 行不知道出口 IP 是哪次测的');
  const qAges=pick('quality_age_s');
  if(qAges.length)bits.push('位置情报最旧 '+ageText(oldest(qAges))+'前查的');
  return bits.join(' · ');
}
// ── 出口 IP / 纯度这条后台路：这一栏是哪一刻刷的、后来失败了几次、为什么 ──
// 以前这条路失败时面板一个字都没有：status 里没有 ipq 字段，check_ip_quality() 的
// 回执被 refresh_delays() 丢掉，唯一痕迹是 service.log 里一行 traceback。判据全部
// 来自 status.ipq_health（服务端 ipq_health_view），这里不自己数次数、不自己减时间：
//   · 时点/年龄给不出 → 说「不知道是哪次刷的」，绝不写 0（0 读起来是「刚刚」）；
//   · enabled=false → 「关掉了」，不是「没有数据」；
//   · auto_test_s=0 → 只有手动测速才会重试，不假装有个定时器。
// 节点页每一行空着的「出口 IP / 地理位置」也用同一份判据（ipqRowNote）：
// 关闭就是关闭，不能画成「还没测」；失败要照抄服务端的 last_fail.reason。
// item 206：出口 IP / 地理分析已从纯度开关解耦（geo_enabled=true）。
// 读地理健康（h.geo）；老服务端没有这两个字段时回落到旧口径（h 本体）。
export function geoHealth(h){
  if(!h||h.geo_enabled!==true)return null;
  return (h.geo&&typeof h.geo==='object')?h.geo:h;
}
export function ipqExportState(h){
  if(!h||typeof h.enabled!=='boolean')return 'unknown';
  const g=(h.geo_enabled===true)?((h.geo&&typeof h.geo==='object')?h.geo:h):null;
  const src=g||h;
  if(g&&g.enabled===false)return 'off';
  if(!g&&!h.enabled)return 'off';
  const last=(src.last_run&&typeof src.last_run==='object')?src.last_run:null;
  const srcs=(src.sources&&typeof src.sources==='object')?src.sources:{};
  const asked=Object.keys(srcs).reduce((sum,k)=>sum+Number((srcs[k]&&srcs[k].asked)||0),0);
  if(!last&&asked===0)return 'not_run';
  const st=String(src.last_status||'');
  if(st==='fail'||st==='partial')return 'failed';
  return last?'ok':'not_run';
}
export function ipqRecoveryText(){
  return '恢复：到 设置 → IP 质量检测 开启；下一轮测速会顺带探测出口 IP（要等下一轮，不会立刻补）';
}
export function ipqRowNote(h){
  const state=ipqExportState(h);
  const g=(h&&h.geo_enabled===true)?((h.geo&&typeof h.geo==='object')?h.geo:h):null;
  const src=g||h;
  if(state==='unknown'){
    return '服务端没给出口 IP / 纯度这条后台路的健康信息，不知道这一行为什么没有出口 IP';
  }
  if(state==='off'){
    return 'IP 质量检测已关闭，所以这一行没有出口 IP / 地理位置；'+ipqRecoveryText();
  }
  if(state==='not_run'){
    const skip=(src&&src.last_skip&&src.last_skip.reason)
      ?('（最近一次没跑：'+src.last_skip.reason+'）'):'';
    return (g?'出口 IP / 地理位置':'IP 质量检测')+'还没跑过这一轮，所以还没有出口 IP'+skip;
  }
  if(state==='failed'){
    const why=(src&&src.last_fail&&src.last_fail.reason)
      ?String(src.last_fail.reason):'服务端没记下失败原因';
    const srcName=(src&&src.last_fail&&src.last_fail.source)?('（'+src.last_fail.source+'）'):'';
    return '上一次出口 IP 探测失败'+srcName+'：'+why+'；所以这一行没有出口 IP';
  }
  const run=(src&&src.last_run&&typeof src.last_run==='object')?src.last_run:null;
  const probed=(run&&typeof run.probed==='number')?run.probed:null;
  const budget=(src&&typeof src.skipped_budget==='number')?src.skipped_budget:0;
  const cap=(src&&typeof src.skipped_cap==='number')?src.skipped_cap:0;
  let out=probed===null
    ?'这一轮探测过出口 IP，但没探到这一条'
    :('这一轮探到 '+probed+' 个出口 IP，没探到这一条');
  if(budget>0||cap>0){
    const bits=[];
    if(budget>0)bits.push('预算截掉 '+budget+' 个节点');
    if(cap>0)bits.push('上限截掉 '+cap+' 个 IP');
    out+='（'+bits.join('、')+'，这些节点这一轮没轮到）';
  }else{
    out+='（可能这一轮没测出延迟，或探测还没有轮到它）';
  }
  return out;
}
// 「按出口 IP 合并」在一条出口 IP 都没有时，勾选前后行数不变，读起来像开关坏了。
// 判据只取回执：nodes 里有没有 ip、ipq_health 是哪一态；不读全局设置，也不猜。
export function dedupeNoteText(d){
  const rows=(d&&Array.isArray(d.nodes))?d.nodes:[];
  if(!rows.length)return '';
  if(rows.some(n=>n&&n.ip))return '';
  const state=ipqExportState(d&&d.ipq_health);
  const dhh=(d&&d.ipq_health)||null;
  const g=(dhh&&dhh.geo_enabled===true)?((dhh.geo&&typeof dhh.geo==='object')?dhh.geo:dhh):null;
  let why='现在没有出口 IP，按出口合并不会生效';
  if(state==='off'){
    why+='（IP 质量检测已关闭；'+ipqRecoveryText()+'）';
  }else if(state==='not_run'){
    why+='（'+(g?'出口 IP / 地理位置还没跑过':'IP 质量检测还没跑过')+'，等下一轮测速）';
  }else if(state==='failed'){
    const hs=g||(d&&d.ipq_health);
    const reason=(hs&&hs.last_fail&&hs.last_fail.reason)
      ?('：'+hs.last_fail.reason):'';
    why+='（上一轮出口 IP 探测失败'+reason+'）';
  }
  return why;
}
export function ipqHealthText(h,st){
  if(!h||typeof h.enabled!=='boolean'){
    return '出口 IP / 纯度这条后台路的健康信息没拿到（服务端与面板版本不一致）：不知道这一栏是哪一刻刷的';
  }
  // item 206：纯度开关关掉时，出口 IP / 地理位置仍由独立子路径更新。
  const geoOn=(h.geo_enabled===true)?((h.geo&&typeof h.geo==='object')?h.geo:h):null;
  if(geoOn&&!h.enabled){
    const parts=['纯度检测已关闭（只影响四源纯度评分；出口 IP / 地理位置仍会更新）'];
    const gRunAge=(typeof geoOn.last_run_age_s==='number')?geoOn.last_run_age_s:null;
    const gLast=(geoOn.last_run&&typeof geoOn.last_run==='object')?geoOn.last_run:null;
    const gst=String(geoOn.last_status||'none');
    const autoS=(typeof h.auto_test_s==='number')?h.auto_test_s:0;
    if(gRunAge!==null){
      if(gst==='ok'){
        const probed=(gLast&&typeof gLast.probed==='number')?gLast.probed:null;
        parts.push('出口 IP / 地理位置按 '+ageText(gRunAge)+'前那次刷新（这一轮探到 '
          +(probed===null?'几个不知道':probed+' 个')+' 出口 IP）');
      }else if(gst==='fail'){
        const why=(geoOn.last_fail&&geoOn.last_fail.reason)
          ?String(geoOn.last_fail.reason):'原因没记下来';
        parts.push('上一次出口 IP / 地理位置刷新（'+ageText(gRunAge)+'前）失败：'+why);
        if(geoOn.has_data){
          parts.push('旧的位置记录保留着（'+(typeof geoOn.records==='number'?geoOn.records+' 条':'有记录')+'）');
        }else{
          parts.push('还没有任何位置记录');
        }
        if((geoOn.failures||0)>0)parts.push('已连续失败 '+geoOn.failures+' 次');
        parts.push(autoS>0?('约每 '+ageText(autoS)+'一轮自动测速，届时会重试'):'自动测速是关的：只有手动测速才会重试');
      }else if(gst==='skip'){
        const why=(geoOn.last_skip&&geoOn.last_skip.reason)?String(geoOn.last_skip.reason):'这一轮没有可分析的节点';
        parts.push('出口 IP / 地理位置这一轮没跑：'+why);
      }else{
        const why=(geoOn.last_fail&&geoOn.last_fail.reason)?('：'+geoOn.last_fail.reason):'';
        parts.push('出口 IP / 地理位置按 '+ageText(gRunAge)+'前那次刷新（部分成功'+why+'）');
      }
      const budget=(typeof geoOn.skipped_budget==='number')?geoOn.skipped_budget:0;
      const cap=(typeof geoOn.skipped_cap==='number')?geoOn.skipped_cap:0;
      if(budget>0||cap>0){
        const bits=[];
        if(budget>0)bits.push('预算截掉 '+budget+' 个节点');
        if(cap>0)bits.push('上限截掉 '+cap+' 个 IP');
        parts.push('上一轮'+bits.join('、')+'，这些节点这一轮没轮到');
      }
      return parts.join('；');
    }
    if(geoOn.has_data){
      parts.push('这一轮还没跑；现存 '+(typeof geoOn.records==='number'?geoOn.records+' 条':'有')+' 位置记录，不知道是哪次查的');
    }else{
      parts.push('出口 IP / 地理位置还没跑过（下一轮测速会探测）');
    }
    if(geoOn.last_skip&&geoOn.last_skip.reason)parts.push('最近一次没跑：'+geoOn.last_skip.reason);
    return parts.join('；');
  }
  // 面板的 STATUS 初值是 {}（不是 null）：还没取到过 /status 时 loadNodes() 传进来的
  // 就是空回执。空对象与 null 同义——那是面板自己的缺失，不是服务端没给字段；判据
  // 必须落在这份回执「有没有取到过」，不能只判 st == null（真界面永远走不到）。
  const receipt=statusReceipt(st);
  const srcs=(h.sources&&typeof h.sources==='object')?h.sources:{};
  const total=Object.keys(srcs).length||4;
  const runAge=(typeof h.last_run_age_s==='number')?h.last_run_age_s:null;
  const okAge=(typeof h.last_ok_age_s==='number')?h.last_ok_age_s:null;
  const fails=(typeof h.failures==='number')?h.failures:0;
  const autoS=(typeof h.auto_test_s==='number')?h.auto_test_s:0;
  const retry=autoS>0
    ?('约每 '+ageText(autoS)+'一轮自动测速，届时会重试')
    :'自动测速是关的：只有手动测速才会重试';
  const failReason=(h.last_fail&&h.last_fail.reason)?String(h.last_fail.reason):'';
  // 四个源里答上来几个：只有 answered>0 才算答上来（item 129）。
  //   · 问过、但没拿到情报 = asked>0 且 answered=0 且 failed=0 —— 源没坏，只是这个 IP
  //     没情报（ip-api 的 bogon、proxycheck 响应缺行），check_ip_quality 回的是
  //     asked+1/answered+0/failed+0，ok 与 last_status 照样是 ok。这不是「答上来了」。
  //   · asked=0 = 这一轮压根没问过（例如批量源挂了就不再打三个逐 IP 源）：不知道，
  //     也不是「没答上来」。
  const srcNames=Object.keys(srcs);
  const known=srcNames.length>0;
  const askedOf=k=>Number((srcs[k]&&srcs[k].asked)||0);
  const ansOf=k=>Number((srcs[k]&&srcs[k].answered)||0);
  const failedOf=k=>Number((srcs[k]&&srcs[k].failed)||0);
  const asked=srcNames.filter(k=>askedOf(k)>0);
  const answeredNames=srcNames.filter(k=>ansOf(k)>0);
  const failedNames=asked.filter(k=>failedOf(k)>0);
  // 问过、但这个 IP 没拿到情报（源本身没失败）
  const dryNames=asked.filter(k=>ansOf(k)===0&&failedOf(k)===0);
  // 这一轮没问过（清单都拿不到时这里自然是空的，文案里也点不到名）
  const neverNames=srcNames.filter(k=>askedOf(k)===0);
  const whyOf=k=>((srcs[k]&&srcs[k].reason)?('（'+srcs[k].reason+'）'):'');
  const failedWhy=failedNames.map(k=>k+whyOf(k)).join('、');
  const dryWhy=dryNames.map(k=>k+whyOf(k)).join('、');
  const cover=known?(answeredNames.length+'/'+total):'';
  const parts=[];
  if(!h.enabled){
    parts.push('IP 质量检测已关闭：出口 IP / 地理位置 / 纯度这几栏不会更新——这是关掉了，不是没有数据');
    parts.push(ipqRecoveryText());
    if(h.has_data){
      parts.push(okAge!==null
        ?('现存的分数是关掉之前刷的，最后一次全绿在 '+ageText(okAge)+'前')
        :'现存的分数是关掉之前刷的，不知道是哪次刷的');
    }else{
      parts.push('也还没有任何纯度记录');
    }
    return parts.join('；');
  }
  if(runAge!==null){
    const st=String(h.last_status||'');
    if(st==='ok'){
      const probed=(h.last_run&&typeof h.last_run.probed==='number')?h.last_run.probed:null;
      parts.push('出口 IP / 地理位置这一轮探到 '
        +(probed===null?'几个不知道（回执没给探测数）':probed+' 个'));
      // ok 只说明「这一轮没有源失败」，不等于每个源都答上来了：按各源 answered 数。
      parts.push('纯度这一栏按 '+ageText(runAge)+'前那次刷新（'
        +(known?(cover+' 个源'+(answeredNames.length===total?'都':'')+'答上来了')
               :'源清单没拿到，不知道有几个源答上来')
        +'）');
      if(dryNames.length)parts.push('问到但没有可用情报：'+dryWhy);
      if(neverNames.length)parts.push('这一轮没问过的源：'+neverNames.join('、'));
    }else if(st==='fail'){
      parts.push('上一次刷新（'+ageText(runAge)+'前）失败'+(failReason?('：'+failReason):'，原因没记下来'));
      parts.push(h.has_data
        ?(okAge!==null?('纯度还是更早那次（'+ageText(okAge)+'前）的数')
                       :'纯度还是更早那次的数，不知道是哪次刷的')
        :'还没有成功刷新过，所以纯度这一栏是空的');
      if(fails>0)parts.push('已连续失败 '+fails+' 次');
      parts.push(retry);
    }else{
      parts.push('纯度这一栏按 '+ageText(runAge)+'前那次刷新，这一轮'
        +(known?('只有 '+cover+' 个源答上来'):'不是所有源都答上来')
        +(failedWhy?('（'+failedWhy+'）'):'')
        +(known?(answeredNames.length
            ?('：分数是这几个源的平均，'+cover+' 个源的 100 不等于全量判据')
            :'：一个源都没答上来，分数只能沿用上一次的情报，不是全量判据')
          :'（源清单没拿到，不知道有几个）：这样的分数不等于全量判据'));
      // 「问过没情报」与「没问过」是两件事，不许折成同一句「没答上来」。
      if(dryNames.length)parts.push('问到但没有可用情报：'+dryWhy);
      if(neverNames.length)parts.push('这一轮没问过的源（不是没答上来）：'+neverNames.join('、'));
      if(fails>0)parts.push('此后已连续失败 '+fails+' 次（没全绿）');
      parts.push(retry);
    }
    if(h.last_run&&h.last_run.probed>0&&h.last_run.quality_updated===false){
      parts.push('这一轮探到的出口 IP 已经写盘，但纯度没有更新');
    }
    const budget=(typeof h.skipped_budget==='number')?h.skipped_budget:0;
    const cap=(typeof h.skipped_cap==='number')?h.skipped_cap:0;
    if(budget>0||cap>0){
      const bits=[];
      if(budget>0)bits.push('预算截掉 '+budget+' 个节点');
      if(cap>0)bits.push('上限截掉 '+cap+' 个 IP');
      const window=(typeof h.budget_s==='number'&&typeof h.max_ips==='number')
        ?('（预算 '+h.budget_s+' 秒 / 上限 '+h.max_ips+' 个）'):'';
      parts.push('上一轮'+bits.join('、')+window+'，这些节点这一轮没轮到');
    }
    return parts.join('；');
  }
  // 这个进程还没跑过一轮。
  if(h.has_data){
    // 这句话说的是「比这次进程启动更早」，所以必须给出这次启动是哪一刻（item 140 的
    // status.process）。四种形态分开说，都不编时间：
    //   · 起点可用 → 早于 <时刻> 这次启动（<年龄>）刷的；
    //   · 空回执（{}，面板还没取到过 /status）→ 面板自己的缺失，不是服务端的毛病；
    //   · 取到过回执但没有 process 字段（老服务端）→ 这个服务端没给进程起点；
    //   · started_ts 为 null → 服务端不知道这次进程是哪一刻起的。
    const p=processStart(receipt);
    if(p.known){
      const age=Math.max(0,nowSec()-p.ts);
      parts.push('这一轮还没跑；纯度这一栏是早于 '+clockText(p.ts)+' 这次启动（'+ageText(age)
        +'前）刷的，不知道是哪次刷的（重启后只能读回旧记录）');
    }else if(receipt==null){
      parts.push('这一轮还没跑；纯度这一栏是这个进程启动前刷的，不知道是哪次刷的（重启后只能读回旧记录）'
        +'；面板还没取到状态回执，所以不知道这次进程是哪一刻起的（刷新后再看）');
    }else{
      parts.push('这一轮还没跑；纯度这一栏是这个进程启动前刷的，不知道是哪次刷的（重启后只能读回旧记录）'
        +(p.why==='unknown'?'；服务端不知道这次进程是哪一刻起的':'；这个服务端没给进程起点'));
    }
  }else{
    parts.push('还没有刷新过（这一轮还没跑）');
  }
  if(h.last_skip&&h.last_skip.reason){
    parts.push('最近一次没跑：'+h.last_skip.reason);
  }else if(!h.has_data){
    parts.push('下一轮测速会顺带探测出口 IP');
  }
  return parts.join('；');
}
