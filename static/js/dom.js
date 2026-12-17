export const $=s=>document.querySelector(s);
export function toast(msg,bad){const t=$('#toast');t.textContent=msg;t.style.borderColor=bad?'var(--danger)':'var(--line-strong)';t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',3200)}
// 外观：auto → light → dark 循环；存本地，首帧脚本已按它定过色。
export function cycleScheme(){
  const order=['auto','light','dark'];
  const cur=document.documentElement.getAttribute('data-scheme-pref')||'auto';
  const next=order[(order.indexOf(cur)+1)%order.length];
  applyScheme(next);
  toast(next==='auto'?'外观：跟随系统':(next==='dark'?'外观：暗色':'外观：亮色'));
}
export function applyScheme(pref){
  localStorage.setItem('mpool_scheme',pref);
  const dark=pref==='dark'||(pref==='auto'&&window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.setAttribute('data-scheme',dark?'dark':'light');
  document.documentElement.setAttribute('data-scheme-pref',pref);
}
export function toggleFold(){
  const el=$('#shell'),on=el.classList.toggle('collapsed');
  localStorage.setItem('mpool_fold',on?'1':'0');
}
export function copyText(t){navigator.clipboard.writeText(t).then(()=>toast('已复制')).catch(()=>toast('复制失败',1))}

// 跟随系统外观：只在用户选「跟随系统」时随时间切换（首帧由 index.html 的主题 bootstrap 先定）。
export function bindThemeMedia(){
  if(typeof window!=='undefined'&&window.matchMedia&&typeof matchMedia==='function'){
    try{matchMedia('(prefers-color-scheme: dark)').addEventListener('change',()=>{
      const pref=document.documentElement.getAttribute('data-scheme-pref')||'auto';
      if(pref==='auto')applyScheme('auto');
    })}catch(e){}
  }
}
