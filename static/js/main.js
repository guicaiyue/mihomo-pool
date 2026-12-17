// 入口：只在这里注入页面骨架、加委托监听并发起启动。
// 浏览器里自动 boot；Node 测试先设 globalThis.__MPOOL_MANUAL_BOOT__ = true 再 import，
// 自己控制全局 document / fetch / localStorage 后调用 start()。
import { SHELL_HTML } from './templates.js';
import { $, bindThemeMedia } from './dom.js';
import { bindDelegation } from './events.js';
import { boot } from './app.js';
import { syncPortForm } from './ports.js';
import { loadHistory } from './history.js';

export function initStatic(){
  const app=$('#app');
  if(app)app.innerHTML=SHELL_HTML;
  bindThemeMedia();
  syncPortForm();
  if(localStorage.getItem('mpool_token'))loadHistory();
}

export function start(){
  initStatic();
  bindDelegation();
  return boot();
}

if(typeof document!=='undefined'&&!globalThis.__MPOOL_MANUAL_BOOT__)start();
