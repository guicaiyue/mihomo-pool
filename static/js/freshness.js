import { dotClass, freshnessText, statusReceipt } from './format.js';
import { $ } from './dom.js';
import { logCardText, renderStateBanner, renderStateWriteBanner, runCardText, runCardTitle } from './cards.js';
import { LAST_FAIL, LAST_LOAD, STATUS } from './store.js';

// 把那一行与绿点画出来。两处都只读同一本账（LAST_LOAD / LAST_FAIL + STATUS），
// 不各算一遍年龄——同一个年龄在两处算，两处迟早互相打脸（item 83 的教训）。
export function paintFreshness(){
  const t=freshnessText(LAST_LOAD,LAST_FAIL);
  const el=$('#fresh');
  if(el){
    el.textContent=t.text;
    el.className='ver'+(t.bad?' err':'');
    el.title=t.title;
  }
  const dot=$('#dot');
  if(dot){
    dot.className=dotClass(STATUS&&STATUS.runtime_ok,LAST_FAIL);
    dot.title=(STATUS&&STATUS.runtime_ok?'上一次取数时内核在应答':'上一次取数时内核不在应答')
      +'；'+t.title;
  }
  // 「这次启动于 14:32（3 小时前）」里的年龄要跟着浏览器开着的时间变长：复用这一个
  // 10 秒的 tick（item 93），不另起定时器、也不重发请求。
  paintProcessOrigins();
}
// 起点那几处（运行状态卡 title / 内核日志那行 / 两条状态横幅）由 STATUS 现算重画。
// 只在有 STATUS 时动手；没有新数据时也绝不编时间。
export function paintProcessOrigins(){
  const s=statusReceipt(STATUS);
  if(!s)return;
  const el=$('#c-run');
  const logs=logCardText(s.logs,s);
  if(el){
    el.title=[runCardText(s).title,runCardTitle(s),logs.title].filter(Boolean).join('；');
    const sub=$('#c-run .sub');
    if(sub){
      sub.textContent=logs.text;
      sub.className='sub'+(logs.bad?' err':'');
    }
  }
  renderStateBanner(s);
  renderStateWriteBanner(s);
}
