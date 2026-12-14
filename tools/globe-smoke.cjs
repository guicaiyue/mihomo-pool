// Run from repository root with playwright-core and Chrome. All HTTP responses are local fixtures.
const {chromium}=require('playwright-core');
const path=require('node:path'), assert=require('node:assert/strict');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME_BIN || '/opt/google/chrome/chrome',headless:true});
try{
const page=await b.newPage({viewport:{width:1360,height:960}});
const errors=[];
page.on('pageerror',e=>{errors.push(e.message);console.log(e.message)});
const nodes=[['东京',35,139],['新加坡',1,104],['法兰克福',50,8],['悉尼',-34,151],['孟买',19,73],['首尔',37,127],['香港',22,114],['洛杉矶',34,-118],['迪拜',25,55],['未知']].map(([name,x,y],i)=>({name,geo:x===undefined?null:[x,y],path:i===2?[name,'新加坡','东京']:[]}));
await page.route('**/*',r=>{
const u=new URL(r.request().url());
if(u.pathname.startsWith('/api/'))return r.fulfill({json:{ok:true,nodes,status:{settings:{},node_count:nodes.length},settings:{},entries:[]}});
return r.fulfill({path:path.resolve('.'+(u.pathname==='/'?'/index.html':u.pathname))});
});
await page.goto('http://localhost/');
await page.waitForSelector('#orbit-node option',{state:'attached',timeout:4000});
await page.locator('#globe canvas').hover();
assert.equal(await page.locator('#globe canvas').getAttribute('title'),'东京');
await page.click('#orbit-place');
await page.locator('#globe canvas').click({position:{x:252,y:209}});
assert.equal(await page.getAttribute('#orbit-place','aria-pressed'),'false');
await page.fill('#orbit-origin input','31.23,121.47');await page.click('#orbit-origin button');
const text=id=>page.locator('#orbit-'+id).innerText();
await page.waitForTimeout(400);
console.log('globe-smoke route: '+await text('route')+' · '+await text('phase'));
await page.waitForFunction(()=>document.querySelector('#orbit-phase').textContent==='已返回机器');assert.equal(await text('phase'),'已返回机器');
await page.selectOption('#orbit-node','法兰克福');
assert.match(await text('route'),/东京 → 新加坡 → 法兰克福/);
await page.waitForFunction(()=>document.querySelector('#orbit-phase').textContent==='返程');assert.equal(await text('phase'),'返程');
await page.waitForFunction(()=>document.querySelector('#orbit-phase').textContent==='已返回机器');assert.equal(await text('phase'),'已返回机器');
await page.evaluate(nodes=>window.nodeGlobe.refresh(async()=>({nodes}),[{mode:'chain',enabled:true,members_active:['香港'],via:'东京',port:20005}]),nodes);
await page.selectOption('#orbit-node','香港');
assert.match(await text('route'),/东京 → 香港/);
await page.selectOption('#orbit-node','未知');assert(await page.isDisabled('#orbit-play'));
await page.setViewportSize({width:390,height:850});await page.selectOption('#orbit-node','香港');
assert(await page.evaluate(()=>document.querySelector('#globe').getBoundingClientRect().right<=innerWidth));
assert.deepEqual(errors,[]);
// 成功标记与真渲染结果一起打印：脚本被掏空成一句 OK、或者没走页面，run_all 会露馅。
console.log('globe-smoke: OK '+await page.locator('#orbit-count').innerText()+' · '+await text('route')+' · '+await text('phase'));
}finally{await b.close()}
})();
