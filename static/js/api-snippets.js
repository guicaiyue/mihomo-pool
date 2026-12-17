import { credsWarn } from './ports-view.js';

// API 页的示例命令也是「把地址递给程序」——这一族前面几轮修的都是接口和对话框：
// /api/v1/pick 在口上应答的不是本池时会 409、不递地址；「连接信息」对话框在地址前插
// 一行 `# ⚠` 注释；条目表 / 分区表 / 重载 toast 都挂状态。而这页以前直接拿「第一个
// 启用的条目」的端口拼 `curl -x http://…`，压根不看 listener_state / skip_reason：
// 口上是别人的服务时，示例照样被复制进终端，流量进的是对方的服务（NAS 上 21063 被
// Home Assistant 占着就是这种形态）。一个条目都没有、或这次没拿到列表时，它还退回
// 写死的 20001——一个可能从来没存在过的端口，连「这不是真端口」都不说。
// 所以示例先挑一个「照这段能跑通」的条目（跳过没生成 / foreign / none），全都不可用
// 时退回第一条并把这个事实写成 `# ⚠` 注释行：注释行跟着命令一起被复制出去，
// 粘进终端也还看得见。unknown 与没查（state 为 null）不报警——内核重建 listener
// 的那几秒天天有，拿它报警就是假故障。
export function apiSampleWarn(e){
  if(!e)return '';
  // 这一轮压根没生成 listener 的条目（成员没了 / 端口越界 / 已停用以外的一切原因）。
  if(e.skip_reason&&e.skip_reason!=='已停用'){
    return `端口 ${e.port} 这条条目这一轮没生成 listener（${e.skip_reason}）：照着下面的示例连，连不上。`;
  }
  const w=credsWarn(e);   // foreign / none 的措辞与「连接信息」对话框同一份，别写第二套
  return w?w:'';
}
export function apiSampleEntry(entries,fetchFailed){
  const list=Array.isArray(entries)?entries.filter(Boolean):[];
  if(!list.length){
    return {port:'<port>',entry:null,warn:fetchFailed
      ?'这次没拿到端口条目列表（/api/v1/portentries 请求失败），下面示例里的端口是占位符，不是某个真实条目；照着连之前先去「端口」页确认端口。'
      :'还没有端口条目：下面示例里的端口是占位符，不是某个真实端口；先在「端口」页建一条，再按它的端口改。'};
  }
  const live=list.filter(e=>e.enabled!==false);
  if(!live.length){
    return {port:'<port>',entry:null,warn:
      '端口条目都停用了：下面示例里的端口是占位符，现在没有任何口子上有本池的 listener。'};
  }
  const bad=e=>!!(e.skip_reason&&e.skip_reason!=='已停用')
    ||e.listener_state==='foreign'||e.listener_state==='none';
  const good=live.find(e=>!bad(e));
  if(good)return {port:good.port,entry:good,warn:''};
  const e=live[0];
  return {port:e.port,entry:e,warn:apiSampleWarn(e)};
}
// 示例端口是哪一条、这个口现在是谁在应答：给不出证据就说给不出，不替服务端下结论。
export function apiSampleIntro(e){
  if(!e)return '';
  const head=`# 示例端口 ${e.port} · 条目「${e.name||''}」 · `;
  if(e.listener_state==='ok')return head+'这个口由本池内核的 listener 应答（SOCKS5 握手有回应）\n';
  if(e.listener_state==='foreign'||e.listener_state==='none'){
    return head+'这个口上没有本池的 listener（原因见下面那行 ⚠）\n';
  }
  return head+'这次没查到谁在应答（不是故障：重载 / 内核重建 listener 的那几秒会这样）\n';
}
export function apiSnippetsText(ctx){
  const b=ctx.base,t=ctx.token,ip=ctx.ip,host=ctx.host;
  const sample=ctx.sample;
  const port=sample.port;
  const intro=apiSampleIntro(sample.entry);
  const warn=sample.warn?('# ⚠ '+sample.warn+'\n'):'';
  return `# 端口条目：列表 + 范围（一个端口一条 listener）
curl "${b}/api/v1/portentries" -H "X-Token: ${t}"

# 取一个随机出口（不给 port 时用第一个可用条目；成员由条目决定，v2 起不接受 keywords/max_ms，传了会 400）
curl "${b}/api/v1/pick" -H "X-Token: ${t}"
# -> （示例回执：port 与下面示例一致，node / user 是占位符）{"ok":true,"port":${port},"node":"<节点名>","user":"","proxy_url":"http://${host}:${port}"}
# 口上应答的不是本池内核（别人的服务占着 / listener 没建成）时这条会 409 并说清原因，
# 不会给你一个连不通的地址——地址递出去就是让程序把流量交给对方

# 指定端口 + 账号（sticky 条目：同一账号恒定同一节点；返回带凭据的 proxy_url）
curl "${b}/api/v1/pick?port=${port}&key=account-42" -H "X-Token: ${t}"

# 全部节点 + 延迟
curl "${b}/api/v1/nodes" -H "X-Token: ${t}"
# 立即测速
curl -X POST "${b}/api/v1/nodes/test" -H "X-Token: ${t}" -d '{}'
# 改设置
curl -X POST "${b}/api/v1/settings" -H "X-Token: ${t}" -d '{"max_ms":500,"keywords":"香港,家庭","auto_test_s":300}'

# 端口条目：新建/改一条（端口就是身份，越界 409）、停用、删除
curl -X POST "${b}/api/v1/portentries/save" -H "X-Token: ${t}" \
  -d '{"port":${port},"name":"香港池","mode":"random","members":["节点A","节点B"]}'
curl -X POST "${b}/api/v1/portentries/toggle" -H "X-Token: ${t}" -d '{"port":${port},"enabled":false}'
curl -X POST "${b}/api/v1/portentries/remove" -H "X-Token: ${t}" -d '{"port":${port}}'

━━ 出口端口用法（${ip} 是本服务器地址；下面示例用端口 ${port}）━━
${intro}${warn}# curl 走代理（仅服务器本机/同机服务可用；公网原始端口被平台封锁，家里请用本机 CF 节点，/local-node.yaml 公开下载仍保留）
curl -x http://${ip}:${port} https://api.ipify.org
# 带账号的条目（sticky / specify）：用 pick 返回的 user:password
curl -x "http://账号:密码@${ip}:${port}" https://api.ipify.org
# python requests
requests.get("https://api.ipify.org", proxies={"http":"http://${ip}:${port}","https":"http://${ip}:${port}"})
# 环境变量（git / pip / npm 等命令行工具通用）
export http_proxy=http://${ip}:${port} https_proxy=http://${ip}:${port}`;
}
