import { parseBindings } from './format.js';
import { $, toast } from './dom.js';
import { api } from './api.js';
import { zoneSettingHint } from './ports-view.js';
import { actionToastBad, actionToastText, changeToastBad, changeToastText, writeReceiptBad } from './receipts.js';
import { refresh } from './app.js';

export async function saveSettings(){
  try{
    const d=await api('/api/v1/settings',{method:'POST',body:JSON.stringify({node_name:$('#s-nname').value,max_ms:+$('#s-max').value,test_parallel:+$('#s-par').value,keywords:$('#s-kw').value,ttl_s:+$('#s-ttl').value,test_url:$('#s-url').value.trim(),auto_test_s:+$('#s-auto').value,ipq_enabled:+$('#s-ipq').value,country_zones:+$('#s-zones').value,country_threshold_ms:+$('#s-zone-ms').value,country_bindings:parseBindings($('#s-zone-bind').value)})});
    // 三个分区设置一动，服务端就当场重算自动条目（开/关开关、改阈值、改绑定）——
    // 这一步会建/删 listener，失败也只写服务端 last_error。以前 toast 只有「已保存」，
    // 于是「打开 country_zones 却一个分区都没建起来」在面板上看起来是保存成功。
    const z=d.zone_sync;
    const savedWord=writeReceiptBad(d)?'设置已生效':'设置已保存';
    let label=writeReceiptBad(d)?'设置已生效':'已保存';
    let red=false;
    if(z){
      const removed=(z.removed||[]).length?('，停用 '+(z.removed||[]).join('、')):'';
      if(z.ok===false){label=savedWord+'，但国家分区同步失败：'+(z.error||'服务端没给原因');red=true}
      else label=savedWord+'，国家分区同步：'+(z.zones??0)+' 个国家'+removed+(removed?'':'（阈值内没有节点）');
    }
    const rec=(z&&z.applied&&typeof z.applied==='object')?z.applied:null;
    toast(changeToastText(actionToastText(label,d),rec),
          actionToastBad(d,red||(rec&&changeToastBad(rec)))?1:0);
    refresh()}catch(e){toast(actionToastText('保存设置',{error:e.message}),1)}
}
export async function loadZoneSettingHint(ms){
  try{
    const body=(ms==null||ms==='')?'{}':JSON.stringify({threshold_ms:+ms});
    const d=await api('/api/v1/zones/preview',{method:'POST',body});
    $('#s-zone-ms-hint').textContent=zoneSettingHint(d);
  }catch(e){$('#s-zone-ms-hint').textContent='预览不可用：'+e.message}
}
// 设置页：按输入框里当前这个阈值算一次预算（不保存也能看）。越界只写提示，不发请求。
export function previewZoneSettingHint(){
  const raw=($('#s-zone-ms')?.value||'').trim();
  const ms=raw===''?null:Number(raw);
  if(ms!==null&&(!Number.isInteger(ms)||ms<50||ms>10000)){
    $('#s-zone-ms-hint').textContent='阈值需在 50-10000 之间';
    return;
  }
  loadZoneSettingHint(ms);
}
