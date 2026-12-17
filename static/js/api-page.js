import { $, copyText } from './dom.js';
import { token } from './api.js';
import { apiSampleEntry, apiSnippetsText } from './api-snippets.js';

// 订阅地址的显式动作：只认主行后面那个 url-row（别把整页地址都展开），
// 复制也只读展开块里的 <code>——完整地址不在任何 title / data-* 属性里再存一份。
export function toggleFullUrl(b){
  const tr=b.closest('tr');
  const full=tr&&tr.nextElementSibling;
  if(!full||!full.classList.contains('url-row'))return;
  const open=full.hidden;
  full.hidden=!open;
  b.setAttribute('aria-expanded',open?'true':'false');
  b.textContent=open?'收起完整地址':'显示完整地址';
}
export function copyFullUrl(b){
  const code=b.closest('.url-full')?.querySelector('code');
  if(code)copyText(code.textContent);
}
export async function buildApi(portentries){
  const b=location.origin,t=token()||'<token>';
  let ip=location.hostname;
  try{const r=await fetch('/api/v1/local',{headers:{'X-Token':token()}});if(r.ok){const l=await r.json();if(l.local&&l.local.public_ip)ip=l.local.public_ip}}catch(e){}
  // 示例端口要问「这个口上是谁在应答」，读的是 /portentries 的 listener 证据（与条目表 /
  // 连接信息 / 测通同一份，服务端一轮只握手一次）。那份由 loadPortEntries 取好传进来——
  // 这里不再自己 fetch：一次 refresh 打两遍等于多打一轮逐口握手。
  // 没拿到 payload 只可能是那一次失败了：照实说「这次没取到」（注释行跟着示例一起被复制走），
  // 不为了补一张示例再打一轮，也不退回一个写死的端口号冒充示例。
  const got=!!(portentries&&Array.isArray(portentries.entries));
  const sample=apiSampleEntry(got?portentries.entries:null,!got);
  $('#api-snippets').textContent=apiSnippetsText({base:b,token:t,ip:ip,host:location.hostname,sample:sample});
}
