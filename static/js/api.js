import { $ } from './dom.js';

export function token(){return localStorage.getItem('mpool_token')||''}
// Token 失效（服务端换了 MPOOL_TOKEN、或这台机器上存的是旧的）不是「加载失败」：
// 那一刻页面上的数全是失效之前那份，继续留在页面上的人会以为自己在看现况。
// 回登录层并说清是 token 的事——否则用户看到的只是满屏「HTTP 401」。
export function tokenExpired(){
  localStorage.removeItem('mpool_token');
  const lg=$('#login'), msg=$('#login-msg');
  if(lg)lg.style.display='flex';
  if(msg){
    msg.className='err';
    msg.textContent='Token 已失效（服务端换了 MPOOL_TOKEN，或本机保存的已过期），请重新输入';
  }
}
export async function api(path,opt={}){
  const r=await fetch(path,{...opt,headers:{'Content-Type':'application/json','X-Token':token(),...(opt.headers||{})}});
  let d={};try{d=await r.json()}catch(e){}
  if(r.status===401){tokenExpired();throw new Error('Token 已失效（HTTP 401）')}
  if(!r.ok||d.ok===false)throw new Error(d.error||('HTTP '+r.status));
  return d;
}
