// 跨模块共享的只读状态（由 app.js 的 refresh / boot 写入）。
// 其它模块只 import 读取；写通过 setXxx，避免模块间直接改别人的绑定。
export let STATUS = {};
// 秒，与 clockText / ageText 的入参同一单位
export let LAST_LOAD = null;
// {ts, msg}
export let LAST_FAIL = null;

export function setStatus(v) { STATUS = v; }
export function setLastLoad(v) { LAST_LOAD = v; }
export function setLastFail(v) { LAST_FAIL = v; }
export function resetStore() {
  STATUS = {};
  LAST_LOAD = null;
  LAST_FAIL = null;
}
