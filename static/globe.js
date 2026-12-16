// Orthographic globe. Coordinates in API order [latitude, longitude].
(() => {
  const el = id => document.getElementById('orbit-' + id);
  const canvas = document.querySelector('#globe canvas');
  const ctx = canvas.getContext('2d');
  const node = el('node'), port = el('port'), play = el('play');
  const input = el('origin').querySelector('input');
  const rad = Math.PI / 180;
  const {cos, sin, sqrt, hypot, atan2, abs} = Math;
  const valid = p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite)
    && abs(p[0]) <= 90 && abs(p[1]) <= 180;
  const xyz = ([lat, lon]) => [cos(lat*rad)*sin(lon*rad), sin(lat*rad), cos(lat*rad)*cos(lon*rad)];
  const isNum = x => typeof x === 'number' && Number.isFinite(x);
  // 实测坐标优先（item 206 顶层 lat/lon 或 geo_source=measured）；只有缺实测
  // 才退回地区质心并标「估算」，不把质心当实测、不拿 0/0 当位置。
  function positionOf(n) {
    if (isNum(n.lat) && isNum(n.lon) && valid([n.lat, n.lon])) {
      return {v: xyz([n.lat, n.lon]), est: false};
    }
    if (n.geo_source === 'measured' && valid(n.geo)) {
      return {v: xyz(n.geo), est: false};
    }
    if (valid(n.geo)) {
      return {v: xyz(n.geo), est: String(n.geo_source || '').startsWith('region:')};
    }
    return {v: null, est: false};
  }
  const land = (window.landDots || []).map(([x,y]) => xyz([y,x]));
  let origin, nodes = [], entries = [], byName = new Map(), paths = [];
  let yaw = 108*rad, pitch = 24*rad, radius, cx, cy, hits = [], route = [];
  let frame, hovered, started, drag, generation = 0;
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const focus = ([x,y,z]) => {yaw = atan2(x,z); pitch = atan2(y,hypot(x,z))};
  const unit = v => v.map(x => x / hypot(...v));

  // Great circle with a stable perpendicular for antipodes and a visible lift at shared locations.
  function arc(a,b,t) {
    const dot = a.reduce((s,x,i) => s+x*b[i],0);
    let tangent = b.map((x,i) => x-dot*a[i]);
    if (hypot(...tangent)<1e-7) tangent = abs(a[0])<0.9 ? [0,a[2],-a[1]] : [-a[2],0,a[0]];
    const side = unit(tangent), angle = Math.acos(Math.max(-1,Math.min(1,dot)))*t;
    return a.map((x,i) => (x*cos(angle)+side[i]*sin(angle))*(1+0.14*sin(Math.PI*t)));
  }

  function draw(progress) {
    if (!radius) return;
    const style = getComputedStyle(canvas);
    const color = k => style.getPropertyValue('--'+k).trim();
    const ink = color('ink'), sea = color('surface'), accent = color('info');
    const sy=sin(yaw), cyaw=cos(yaw), sp=sin(pitch), cp=cos(pitch);
    function project([x,y,z]) {
      const depth=x*sy+z*cyaw;
      return [cx+radius*(x*cyaw-z*sy),cy-radius*(y*cp-depth*sp),depth*cp+y*sp];
    }
    function circle([x,y],r,fill) {
      ctx.beginPath(); ctx.arc(x,y,r,0,2*Math.PI);
      ctx.fillStyle=fill; ctx.fill();
    }
    ctx.clearRect(0,0,cx*2,cy*2);
    const shade = ctx.createRadialGradient(cx-radius*.32,cy-radius*.45,0,cx,cy,radius);
    shade.addColorStop(0,sea); shade.addColorStop(.82,color('surface-2')); shade.addColorStop(1,color('line'));
    circle([cx,cy],radius,shade);
    ctx.strokeStyle=color('line-strong'); ctx.lineWidth=1; ctx.stroke();
    ctx.fillStyle=ink;
    for (const v of land) {
      const [x,y,z]=project(v);
      if(z<=0) continue;
      const size=radius*.009;
      ctx.globalAlpha=.16+.36*z;
      ctx.fillRect(x-size/2,y-size/2,size,size);
    }
    ctx.globalAlpha=1;
    hits=[];
    for (const n of nodes) {
      if(!n.v) continue;
      const p=project(n.v);
      if(p[2]<0) continue;
      hits.push({p,n});
      circle(p,4,sea); circle(p,2.6,ink);
    }
    const last=route.length-1;
    for (let i=0;i<last;i++) {
      ctx.beginPath();
      let visible=false;
      for(let j=0;j<=64;j++){
        const [x,y,z]=project(arc(route[i],route[i+1],j/64));
        if(z<0 && hypot(x-cx,y-cy)<radius){visible=false;continue}
        if(visible) ctx.lineTo(x,y); else ctx.moveTo(x,y);
        visible=true;
      }
      ctx.strokeStyle=accent; ctx.lineWidth=1.8; ctx.stroke();
    }
    for(const v of [origin && xyz(origin),...route,nodes[node.selectedIndex]?.v]){
      if(!v) continue;
      const p=project(v);
      if(p[2]<0) continue;
      circle(p,6,accent);circle(p,3,sea);
    }
    if(origin){
      const [x,y,z]=project(xyz(origin));
      if(z>=0){
        ctx.fillStyle=accent;
        ctx.fillRect(x-5,y-5,10,10);
        ctx.font='bold 12px sans-serif';
        ctx.lineWidth=3; ctx.strokeStyle=sea;
        ctx.strokeText('机器',x-12,y+22);
        ctx.fillText('机器',x-12,y+22);
      }
    }
    if(progress!=null && last>0){
      const i=Math.min(last-1,Math.floor(progress));
      const p=project(arc(route[i],route[i+1],progress-i));
      ctx.globalAlpha=.25; circle(p,13,accent); ctx.globalAlpha=1;
      circle(p,6,sea); circle(p,4,accent);
    }
  }

  function stop(){
    cancelAnimationFrame(frame);
    el('phase').textContent='';
  }
  function animate(now){
    const last=route.length-1;
    const time=Math.max(0,Math.min(2*last,(now-started)/1150));
    const pos=last-abs(time-last);
    const i=Math.min(last-1,Math.floor(pos));
    const v=unit(arc(route[i],route[i+1],pos-i));
    // Follow long routes across the horizon; keep short hops in a fixed view.
    const middle=route[0].map((_,k)=>route.reduce((sum,p)=>sum+p[k],0)/route.length);
    // Bias the camera towards the route centre so the pulse moves across the screen.
    focus(unit(v.map((x,k)=>x+middle[k]*.85)));
    draw(pos);
    el('phase').textContent=time===2*last?'已返回机器':time<last?'去程':'返程';
    if(time<2*last) frame=requestAnimationFrame(animate);
  }
  function preview(auto=true){
    stop();
    route=[];
    const n=nodes[node.selectedIndex];
    play.disabled=true;
    if(!n){el('route').textContent='';draw();return}
    const names=paths[port.selectedIndex].names;
    const missing=names.filter(k=>!byName.get(k)?.v);
    const label=k=>k+((byName.get(k)?.est||byName.get(k)?.geo_source?.startsWith('region:'))?'（估）':'');
    el('route').textContent=['机器',...names.map(label)].join(' → ')+
      (missing.length?' · 缺少位置：'+missing.join('、'):' · 原路返回');
    if(n.v && !auto) focus(n.v);
    if(!missing.length && origin){
      route=[xyz(origin),...names.map(k=>byName.get(k).v)];
      play.disabled=false;
      if(auto && !reduced.matches){
        started=performance.now();
        frame=requestAnimationFrame(animate);
      }
    }
    draw();
  }
  function select(auto=true){
    const n=nodes[node.selectedIndex];
    paths=[];
    if(n){
      const base=n.path?.length ? n.path.slice() : [n.name];
      for(const e of entries){
        if(e.mode!=='chain'||!e.enabled||e.skip_reason||e.members_active?.[0]!==n.name) continue;
        const via=e.via||e.members_active[1];
        if(!via) continue;
        const names=base.includes(via)?base.slice():base.concat(via);
        paths.push({label:'链式端口 '+e.port,names:names.reverse()});
      }
      paths.push({label:base.length>1?'自动链路':'直连',names:base.reverse()});
    }
    port.replaceChildren(...paths.map(p=>new Option(p.label)));
    port.hidden=paths.length<2;
    preview(auto);
  }
  function setOrigin(p){
    if(!valid(p)) return;
    origin=p; input.value=p.join(', ');
    el('note').textContent='机器起点已设置 · 仅保存在此浏览器';
    focus(xyz(p));
  }
  try{setOrigin(JSON.parse(localStorage.getItem('mpool_origin')))}catch{}
  el('origin').onsubmit=e=>{
    e.preventDefault();
    const pair=input.value.split(/[,，]/).map(s=>s.trim()?Number(s):NaN);
    if(!valid(pair)){el('note').textContent='请输入纬度 −90 至 90，经度 −180 至 180';return}
    el('place').setAttribute('aria-pressed','false');
    setOrigin(pair);
    try{localStorage.setItem('mpool_origin',JSON.stringify(pair))}catch{el('note').textContent='本次有效，浏览器未保存'}
    preview();
  };
  el('place').onclick=()=>{
    stop();
    const placing=el('place').getAttribute('aria-pressed')!=='true';
    el('place').setAttribute('aria-pressed',String(placing));
    el('note').textContent=placing?'请在球面点选机器所在位置，可先拖动旋转。':'也可以直接填写机器坐标。';
  };
  node.onchange=()=>{if(nodes[node.selectedIndex]?.v)focus(nodes[node.selectedIndex].v);select()};
  port.onchange=play.onclick=()=>preview();
  function nearest(e){
    const box=canvas.getBoundingClientRect();
    let best=12, found;
    for(const {p,n} of hits){
      const d=hypot(e.clientX-box.left-p[0],e.clientY-box.top-p[1]);
      if(d<best){found=n;best=d}
    }
    return found;
  }
  function pick(e,click){
    const n=nearest(e);
    canvas.title=n?.name||'拖动旋转';
    canvas.style.cursor=n?'pointer':'grab';
    if(!click && hovered===n)return;
    hovered=n;
    if(!n)return;
    node.selectedIndex=n.index; select();
  }
  canvas.onpointerleave=()=>{hovered=null};
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,yaw,pitch};
  };
  canvas.onpointermove=e=>{
    if(!drag){
      if(el('place').getAttribute('aria-pressed')==='true'){canvas.style.cursor='crosshair';return}
      if(e.pointerType==='mouse')pick(e,false);
      return;
    }
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if(hypot(dx,dy)<4 && !drag.moved)return;
    drag.moved=true; stop();
    yaw=drag.yaw-dx/radius; pitch=Math.max(-1.55,Math.min(1.55,drag.pitch+dy/radius));draw();
  };
  canvas.onpointerup=e=>{
    if(drag && !drag.moved){
      if(el('place').getAttribute('aria-pressed')==='true'){
        const box=canvas.getBoundingClientRect();
        const x=(e.clientX-box.left-cx)/radius, y=(cy-e.clientY+box.top)/radius;
        if(hypot(x,y)<=1){
          const z=sqrt(Math.max(0,1-x*x-y*y));
          const lat=Math.asin(Math.max(-1,Math.min(1,y*cos(pitch)+z*sin(pitch))))/rad;
          const lon=(atan2(x,z*cos(pitch)-y*sin(pitch))+yaw)/rad;
          input.value=lat.toFixed(2)+', '+(((lon%360+540)%360)-180).toFixed(2);
          el('origin').requestSubmit();
        }
      }else pick(e,true);
    }
    drag=null;
  };
  canvas.onpointercancel=()=>{drag=null};
  new ResizeObserver(()=>{
    const scale=Math.min(devicePixelRatio,2);
    cx=canvas.clientWidth/2;cy=canvas.clientHeight/2;radius=Math.min(cx,cy)*.84;
    canvas.width=2*cx*scale;canvas.height=2*cy*scale;ctx.scale(scale,scale);draw();
  }).observe(canvas);
  new MutationObserver(()=>draw()).observe(document.documentElement,{attributes:true,attributeFilter:['data-scheme']});
  window.nodeGlobe={async refresh(api,ports){
    const id=++generation;
    try{
      const data=await api('/api/v1/nodes?dedupe=0');
      if(id!==generation)return;
      const previous=node.value;
      entries=ports;
      nodes=data.nodes.map((n,index)=>{
        const pos=positionOf(n);
        return {...n,index,v:pos.v,est:pos.est};
      });
      byName=new Map(nodes.map(n=>[n.name,n]));
      const count=nodes.filter(n=>n.v).length;
      const estimates=nodes.filter(n=>n.v&&n.est).length;
      const measured=count-estimates;
      el('count').textContent='已定位 '+count+' / '+nodes.length
        +(estimates>0?('（实测 '+measured+' · 按地区估算 '+estimates+'）'):'')
        +' · 未定位 '+(nodes.length-count);
      node.replaceChildren(...nodes.map(n=>new Option(n.name
        +(n.disabled?' · 停用':'')+(n.v?(n.est?' · 估算':''):' · 未定位'),n.name)));
      if(byName.has(previous))node.value=previous;
      else node.selectedIndex=nodes.findIndex(n=>n.v);
      if(node.selectedIndex<0 && nodes.length)node.selectedIndex=0;
      select(false);
    }catch{
      if(id===generation)el('count').textContent='节点读取失败 · 请刷新，已有位置可能过期';
    }
  }};
})();
