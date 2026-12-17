// 下面这一族说的是同一件事：**每一次「改一下」都会把全部 listener 拆了重建**（导入订阅、
// 恢复历史、启停来源、启停节点、存/启停/删条目、分区同步、保存设置、重载），而重建的结果
// 只有「重载」那个按钮之前会报出来。服务端每条回执里本来就有这份证据：
//   reload()            → skipped_entries（这一轮没生成几条、为什么）+ listeners（每个口上是谁在应答）
//   apply_port_entries() → skipped_entries + applied/reason（这一轮到底下发没下发）
// 别的动作的 toast 只说「已启用 / 已保存」，等于把「有个口现在没有 listener」藏起来。
// 线上会怎么踩：停掉一个来源 → 某条条目的成员全没了 → 这条 listener 根本不生成 →
// 客户端连那个口直接连不上，而面板只留下「已停用来源」四个字。所以渲染器只做一件事：
// 把「动作做了什么」和「这一轮重建的结果」拼成一句，别的地方不再各写一份。
// 三条边界：停用条目是用户的选择，不算失败；foreign/none 才算故障，unknown 与没查
// （state 为 null，预算用完）一律不报警——别把重载窗口里的正常现象报成故障。
export function changeSkipped(rec){
  const rows=(rec&&Array.isArray(rec.skipped_entries))?rec.skipped_entries:[];
  return rows.filter(x=>x&&x.reason&&x.reason!=='已停用');
}
export function changeListenerProblems(rec){
  const rows=(rec&&Array.isArray(rec.listeners))?rec.listeners:[];
  return rows.filter(x=>x&&(x.state==='foreign'||x.state==='none'));
}
// apply_port_entries 会回 {applied:false, reason:…}：条目已经存下了，但这一轮压根没往内核
// 下发（运行时未就绪 / 配置没生成）。这时候说「已启用端口」是把「这个口上没有 listener」
// 说成了成功——用户下一步就是复制地址去连。
export function changeNotApplied(rec){
  if(!rec||rec.applied!==false)return '';
  return rec.reason||'服务端没给原因';
}
// 写盘回执的三种形态，只在这一个函数里说：
//   saved:true            → 动作自己那句话（已保存/已停用）
//   saved:false + write   → 「已生效，但没写进盘（原因）；后果：…」
//   error                 → 「失败：原因；后果：这次改动没有生效」
// 后两种都带原因与后果，且和成功那句一定不同；动作的 toast 不再各写一份。
export function writeReceiptProblems(rec){
  const out=[];
  if(!rec)return out;
  if(rec.error)out.push({kind:'error', reason:String(rec.error)});
  const w=(rec.write&&typeof rec.write==='object')?rec.write:null;
  if(rec.saved===false){
    out.push({kind:'write',
      reason:(w&&w.reason)?String(w.reason):'服务端没给原因',
      consequence:(w&&w.consequence)?String(w.consequence):'只在内存里生效：重启后会退回上一份'});
  }
  if(rec.file_removed===false){
    out.push({kind:'file',
      reason:rec.file_reason?String(rec.file_reason):'服务端没给原因',
      consequence:rec.file_consequence?String(rec.file_consequence):'盘上留下一个孤儿文件'});
  }
  return out;
}
export function writeReceiptText(rec){
  const probs=writeReceiptProblems(rec);
  if(!probs.length)return '';
  let out='';
  probs.forEach((p,i)=>{
    const lead=i?'；':'，';
    if(p.kind==='error')out+=lead+'失败：'+p.reason+'；后果：这次改动没有确认生效，刷新后以服务端状态为准';
    else if(p.kind==='file')out+=lead+'来源文件没删掉（'+p.reason+'）；后果：'+p.consequence;
    else out+=lead+'但没写进盘（'+p.reason+'）；后果：'+p.consequence;
  });
  return out;
}
export function writeReceiptBad(rec){return writeReceiptProblems(rec).length>0}
export function actionToastText(label,rec){return label+writeReceiptText(rec)}
export function actionToastBad(rec,otherBad){return writeReceiptBad(rec)||!!otherBad}
// 一次「改一下」的结果：动作自己那句话 + 这一轮重建 listener 的结果。
export function changeToastText(label,rec){
  const skipped=changeSkipped(rec),bad=changeListenerProblems(rec),na=changeNotApplied(rec);
  let out=label;
  if(na)out+=`，但这一轮没有下发（${na}）：这个口上现在可能没有 listener`;
  if(skipped.length)out+=`，另有 ${skipped.length} 条没生成（${skipped[0].port}：${skipped[0].reason}${skipped.length>1?' 等':''}）`;
  if(bad.length){
    const why=bad[0].state==='foreign'?'别人的服务占着':'没人在听';
    out+=`，但 ${bad.length} 条端口上不是本池在应答（${bad[0].port}：${why}${bad.length>1?' 等':''}）`;
  }
  return out;
}
export function changeToastBad(rec){
  return (changeSkipped(rec).length+changeListenerProblems(rec).length)>0||!!changeNotApplied(rec);
}
// 重载那一句保留自己的口径（节点数 / 条目数），只是不再自己拼证据。
export function reloadToastText(d){
  const nodes=(d&&typeof d.nodes==='number')?d.nodes:0;
  const entries=(d&&typeof d.port_entries==='number')?d.port_entries:0;
  // 有话要说就别开头再写一句「重载成功」。
  const head=changeToastBad(d)?'重载完成':'重载成功';
  return changeToastText(`${head}：${nodes} 节点 / ${entries} 个端口条目`,d);
}
export function reloadToastBad(d){return changeToastBad(d)}
