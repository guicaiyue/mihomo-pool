// 页面骨架与各页静态结构。只导出 HTML 字符串，不含内联事件处理器：
// 所有动作走 data-act / id，由 events.js 在 document 上委托。
export const SHELL_HTML = `
<div id="login">
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="login-title">
    <div class="lg"><span class="mark"></span><b id="login-title">mihomo-pool</b></div>
    <div class="ss">输入 API Token 进入面板</div>
    <input id="login-token" type="password" placeholder="API Token" autocomplete="current-password"
          >
    <div id="login-msg" class="err"></div>
    <button class="btn" id="login-btn" data-act="login">进入面板</button>
    <div class="foot">Token 见服务器 .env 的 MPOOL_TOKEN</div>
  </div>
</div>

<div id="shell">
  <aside id="side">
    <div class="brand"><span class="mark"></span><span class="nm">mihomo-pool</span></div>
    <nav id="nav">
      <button data-p="home" class="act" title="概览">
        <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>
        <span>概览</span>
      </button>
      <button data-p="nodes" title="节点">
        <svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8.5 6h7M6 8.5v7M18 8.5v7M8.5 18h7"/></svg>
        <span>节点</span>
      </button>
      <button data-p="import" title="导入">
        <svg viewBox="0 0 24 24"><path d="M12 3v11"/><path d="M8 10.5l4 4 4-4"/><path d="M4 17v2.5A1.5 1.5 0 0 0 5.5 21h13A1.5 1.5 0 0 0 20 19.5V17"/></svg>
        <span>导入</span>
      </button>
      <button data-p="ports" title="端口">
        <svg viewBox="0 0 24 24"><path d="M9 3v6M15 3v6"/><path d="M6 9h12v3a6 6 0 0 1-12 0V9z"/><path d="M12 18v3"/></svg>
        <span>端口</span>
      </button>
      <button data-p="settings" title="设置">
        <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 3.5v2M12 18.5v2M3.5 12h2M18.5 12h2M6 6l1.4 1.4M16.6 16.6L18 18M18 6l-1.4 1.4M7.4 16.6L6 18"/></svg>
        <span>设置</span>
      </button>
      <button data-p="api" title="API">
        <svg viewBox="0 0 24 24"><path d="M9 8l-4 4 4 4M15 8l4 4-4 4"/></svg>
        <span>API</span>
      </button>
    </nav>
    <span class="grow"></span>
    <button id="fold" data-act="fold" title="折叠 / 展开侧栏" aria-label="折叠侧栏">
      <svg viewBox="0 0 24 24"><path d="M14 6l-6 6 6 6"/></svg>
    </button>
  </aside>

  <div id="body-col">
    <header class="topbar">
      <span class="dot" id="dot"></span>
      <span class="title">mihomo-pool</span>
      <span class="ver" id="ver"></span>
      <span class="ver" id="pver" title="面板版本（git 提交 + 日期）；与 mihomo 内核版本无关"></span>
      <!-- 这行是「整页的数据是几时取的」。面板不会自动刷新，所以每个数后面
           都该有它——它可点（重新取一次），失败时变红并写明原因。 -->
      <span class="ver" id="fresh" data-act="refresh-all"
            title="整页数据的取数时刻；点一下重新取一次"></span>
      <span class="spacer"></span>
      <button class="icon-btn" id="scheme-light" data-act="scheme" title="切换外观（亮 / 暗 / 跟随系统）" aria-label="切换外观">
        <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M18.4 5.6L17 7M7 17l-1.4 1.4"/></svg>
      </button>
      <button class="icon-btn" id="scheme-dark" data-act="scheme" title="切换外观（亮 / 暗 / 跟随系统）" aria-label="切换外观">
        <svg viewBox="0 0 24 24"><path d="M20 14.5A8 8 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/></svg>
      </button>
      <button class="btn gray" data-act="logout" title="清除本机保存的 Token">退出</button>
    </header>

    <main>
      <!-- 状态文件读不出来时的横幅：坏文件被按「空状态」启动，和「本来就没有」必须分得开 -->
      <div id="state-errors" role="status"></div>
      <!-- 写盘失败是另一件事：这次没写进去（读侧那条是启动时读不出来）。两条横幅分开，别混成一句 -->
      <div id="state-write" role="status"></div>
      <!-- 鉴权横幅：没设 MPOOL_TOKEN / 还在用 .env.example 的示例值时一直挂着。
           它说的是「谁能改这台机器上的配置」，不是一闪而过的 toast。 -->
      <div id="auth-banner" role="status"></div>
      <div class="page act" id="p-home">
        <div class="page-head">
          <h1>概览</h1>
          <div class="sub">端口条目（一个端口一条 listener）与门限内可用节点</div>
        </div>
        <div class="cards">
          <div class="card"><div class="k">运行状态</div><div class="v small" id="c-run">—</div></div>
          <div class="card"><div class="k">节点数</div><div class="v" id="c-nodes">—</div></div>
          <div class="card"><div class="k">端口条目</div><div class="v" id="c-entries">—</div></div>
          <div class="card"><div class="k">门限内可用（缓存）</div><div class="v" id="c-fresh">—</div></div>
          <div class="card"><div class="k">后台自动测速</div><div class="v small" id="c-auto">—</div></div>
        </div>
        <div class="box">
          <h3>出口 IP / 纯度</h3>
          <div class="hint" id="home-ipq-hint">加载中…</div>
        </div>
        <div class="row">
          <button class="btn" id="btn-test-all-home" data-test-all="1" data-act="test-all">测速全部</button>
          <button class="btn gray" data-act="reload">重载配置</button>
          <button class="btn gray" data-act="refresh">刷新</button>
          <span id="home-msg" class="muted"></span>
        </div>
        <section class="box" id="globe">
          <h3>节点地球仪</h3>
          <div class="orbit">
            <canvas aria-label="拖动旋转地球，悬停或轻触节点预览往返路径"></canvas>
            <div class="orbit-panel">
              <strong id="orbit-count">正在读取节点…</strong>
              <div class="muted">拖动旋转 · 悬停或轻触节点 · 同址可在下方切换</div>
              <form id="orbit-origin">
                <label>机器位置（纬度, 经度）<input required placeholder="例如 31.23, 121.47" aria-label="机器纬度和经度"></label>
                <button class="btn gray">设置</button>
                <button type="button" class="btn gray" id="orbit-place" aria-pressed="false">球面选点</button>
              </form>
              <div class="muted" id="orbit-note">设置起点后可播放往返动画，仅保存在此浏览器。</div>
              <select aria-label="选择节点" id="orbit-node"></select>
              <select aria-label="选择链路" id="orbit-port" hidden></select>
              <div id="orbit-route"></div>
              <div class="row"><button class="btn" id="orbit-play" disabled>播放往返</button><span id="orbit-phase" class="muted"></span></div>
              <div class="muted">配置路径示意 · 位置取自出口 IP 缓存或地区估算</div>
            </div>
          </div>
        </section>
        <div class="box">
          <h3>端口条目</h3>
          <div class="tbl">
            <table>
              <thead><tr><th>端口</th><th>名称</th><th class="col-mode">模式</th><th class="col-members">成员</th><th>状态</th></tr></thead>
              <tbody id="home-entries"><tr><td colspan="5" class="muted">加载中…</td></tr></tbody>
            </table>
          </div>
          <div class="hint" id="home-entries-hint"></div>
        </div>
        <div class="box" id="src-box" style="display:none">
          <h3>当前配置</h3><div id="src-info" class="muted" style="font-size:13px"></div>
          <div id="src-err" class="err" style="font-size:13px;margin-top:4px"></div>
        </div>
      </div>

      <div class="page" id="p-nodes">
        <div class="page-head">
          <h1>节点</h1>
          <div class="sub">延迟、出口 IP 与地理位置；默认按出口 IP 合并，行内可启用/禁用节点、单节点测速与配置节点链式（目标经中转）。端口页的「手动链路实测」仍可一次性指定中转。</div>
        </div>
        <div class="row">
          <input id="kw" placeholder="关键词过滤（逗号分隔，命中任一即显示）" style="flex:1;min-width:200px">
          <button class="btn gray" data-act="load-nodes">过滤</button>
          <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--ink-2);white-space:nowrap">
            <input type="checkbox" id="dedupe" checked> 按出口 IP 合并
          </label>
          <span id="dedupe-note" class="muted" style="font-size:12px"></span>
          <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--ink-2);white-space:nowrap">
            <input type="checkbox" id="only-ok"> 只看可用
          </label>
          <button class="btn" id="btn-test-all" data-test-all="1" data-act="test-all">测速全部</button>
        </div>
        <div id="nodes-count" class="muted" style="font-size:12px;margin:0 0 8px">正在读取节点数…</div>
        <div id="nodes-age" class="muted" style="font-size:12px;margin:-4px 0 8px"></div>
        <div id="nodes-ipq" class="muted" style="font-size:12px;margin:-4px 0 8px"></div>
        <div id="nodes-test-status" class="muted" style="font-size:12px;margin:-4px 0 8px"></div>
        <div class="tbl scroll" id="nodes-scroll" style="max-height:60vh">
          <table>
            <thead><tr id="nodes-head">
              <th class="seq">序号</th>
              <th data-k="name" style="cursor:pointer">节点</th>
              <th data-k="delay_ms" style="cursor:pointer">延迟</th>
              <th data-k="ip" style="cursor:pointer">出口 IP</th>
              <th data-k="geo" style="cursor:pointer">地理位置</th>
              <th data-k="available" style="cursor:pointer">状态</th>
              <th>操作</th>
            </tr></thead>
            <tbody id="nodes-body"><tr><td colspan="7" class="muted">加载中…</td></tr></tbody>
          </table>
        </div>
        <div class="box" id="node-chain-box" style="margin-top:16px">
          <h3>节点链式</h3>
          <div class="hint" style="margin-top:0">给节点配置「目标 ← 中转」：保存后该节点的测速与引用它的端口条目都按链式路径出站，路径从内核 /proxies 读回；端口条目的 chain 模式显式 via 优先于落点节点的链式。</div>
          <div class="row" style="margin:12px 0 0">
            <label class="f" style="margin:0;min-width:220px;flex:1">目标节点
              <select id="nc-node"><option value="">加载节点中…</option></select>
            </label>
            <label class="f" style="margin:0;min-width:220px;flex:1">中转节点（via）
              <select id="nc-via"><option value="">不配置（清除链式）</option></select>
            </label>
          </div>
          <div class="row" style="margin:12px 0 0">
            <button class="btn" data-act="node-chain-save">保存链式</button>
            <button class="btn gray" data-act="node-chain-clear">清除链式</button>
            <button class="btn gray" data-act="node-chain-test">测速该节点</button>
            <span id="nc-msg" class="muted" style="font-size:12px"></span>
          </div>
          <div id="nc-status" class="hint" style="margin-top:8px">还没有选择节点</div>
        </div>
      </div>

      <div class="page" id="p-import">
        <div class="page-head">
          <h1>导入</h1>
          <div class="sub">多个来源按内容叠加，同一订阅重复导入只更新自己那条</div>
        </div>
        <div class="box">
          <h3>配置来源</h3>
          <div class="row">
            <button class="btn gray" data-act="sources-load">刷新列表</button>
            <button class="btn gray" data-act="sources-refresh-all">刷新全部订阅</button>
            <span class="muted" style="font-size:12px">同一订阅地址或同一份内容重复导入会更新原来源，不会新增重复节点。</span>
          </div>
          <div class="tbl">
            <table><thead><tr><th>来源</th><th>节点</th><th title="这条来源的节点里，实际进了合并配置 source.yaml 的个数；差额（内容重复 / 同名 / 缺 type）看本格 title">进配置</th><th title="有测速结果（拿到延迟数值）的节点数，含超过门限的；测速超时的不算。这不是「可用」">测出延迟</th><th title="其中未停用且延迟 ≤ 门限 max_ms 的节点数，与节点页「状态」列同一判据">门限内可用</th><th title="URL 订阅的 cron 定时刷新（5 段：分 时 日 月 周，按服务器本地时区）；留空/清空 = 不定时更新；只有 URL 订阅支持">定时刷新</th><th>订阅地址</th><th></th></tr></thead>
            <tbody id="src-list"><tr><td colspan="8" class="muted">加载中…</td></tr></tbody></table>
          </div>
          <div class="hint" id="src-hint"></div>
        </div>
        <div class="box">
          <h3>① URL 订阅导入</h3>
          <div class="row"><input id="imp-url" placeholder="https://.../clash" style="flex:1;min-width:240px"><input id="imp-cron" placeholder="定时 cron（可空）：分 时 日 月 周，按服务器本地时区" style="flex:1;min-width:240px"><button class="btn" id="imp-url-btn" data-act="imp-url">导入并重载</button><span id="imp-url-busy" class="muted" role="status" aria-live="polite" style="font-size:12px"></span></div>
          <div class="hint" id="imp-url-receipt" role="status" aria-live="polite"></div>
          <div class="hint">拉取远端订阅（≤10MB）作为独立来源，与其他来源合并后热重载。同一个地址重复导入是更新，不新增。cron 可留空（不定时更新），写 5 段（分 时 日 月 周），如 <code>*/30 * * * *</code>，按服务器本地时区计算；非法表达式不会导入。</div>
        </div>
        <div class="box">
          <h3>② 文件挂载（填路径）</h3>
          <div class="row"><input id="imp-path" placeholder="/workspace/xxx/config.yaml 或 ./configs/挂载/xxx.yaml" style="flex:1;min-width:240px"><button class="btn" id="imp-path-btn" data-act="imp-path">导入并重载</button><span id="imp-path-busy" class="muted" role="status" aria-live="polite" style="font-size:12px"></span></div>
          <div class="hint" id="imp-path-receipt" role="status" aria-live="polite"></div>
          <div class="hint">读服务器本地已挂载的文件，作为独立来源。文件内容变化后重新点一次就是更新。</div>
        </div>
        <div class="box">
          <h3>历史版本</h3>
          <div class="hint" id="hist-hint">正在读取 configs/history…</div>
          <div class="tbl">
            <table><thead><tr><th>文件</th><th>大小</th><th></th></tr></thead><tbody id="hist-body"><tr><td colspan="3" class="muted">加载中…</td></tr></tbody></table>
          </div>
        </div>
      </div>

      <div class="page" id="p-ports">
        <div class="page-head">
          <h1>端口</h1>
          <div class="sub">一个端口 = 一条端口条目；端口只能开在允许范围 <span id="port-range">20000-20999</span> 内（改 configs/ports.conf 的 range，重启生效）</div>
        </div>
        <div class="box">
          <h3>手写条目</h3>
          <div class="tbl">
            <table>
              <thead><tr><th>端口</th><th>名称</th><th class="col-mode">模式</th><th class="col-members">成员</th><th>状态</th><th class="act"></th></tr></thead>
              <tbody id="ports-body"><tr><td colspan="6" class="muted">加载中…</td></tr></tbody>
            </table>
          </div>
          <div class="muted narrow-only" style="font-size:11px;margin-top:6px">窄屏下这张表可左右滑动，编辑/连接/停用/删除在最右侧。</div>
          <div class="hint">国家分区自动生成的那几条不在这一块，在下面「国家分区」里；它们只能由同步维护。
            手写条目的成员被订阅轮换掉（成员列 0/N、状态写「成员都被禁用或不可用」）时行内会出现「重挑成员」：
            从当前池补上缺的成员并重建 listener，sticky 账号映射跟着改、回执里列明谁换成了谁。
            内核没起来 / 节点名单还没建立时成员列写「判不了」——那不是成员失效，也不会给重挑动作。</div>
          <div class="hint" id="ports-repair-hint"></div>
        </div>
        <div class="box">
          <h3>国家分区</h3>
          <div class="row">
            <button class="btn gray" data-act="sync-zones">立即同步</button>
            <span class="muted" id="zones-msg" title="后台每轮自动测速跑完也会同步一次">按当前延迟重算一遍</span>
          </div>
          <div class="row">
            <span class="muted">预览阈值（毫秒，50-10000）</span>
            <input type="number" id="zone-preview-ms" min="50" max="10000" placeholder="留空=当前阈值">
            <button class="btn gray" data-act="preview-zones">预览</button>
            <span class="muted" id="zone-preview-hint" style="font-size:12px;line-height:1.7">只读预算：按这个阈值算会分几个国家、各几条成员、占哪些端口，不改任何条目（关闭状态下也能算）。</span>
          </div>
          <div class="tbl">
            <table>
              <thead><tr><th>国家</th><th>节点</th><th>阈值</th><th>端口</th></tr></thead>
              <tbody id="zones-body"><tr><td colspan="4" class="muted">加载中…</td></tr></tbody>
            </table>
          </div>
          <div class="hint" id="zones-hint"></div>
        </div>
        <div class="box">
          <h3>链式推荐</h3>
          <div class="row">
            <button class="btn gray" data-act="chain-suggest">给超时 / 慢节点找中转</button>
            <button class="btn" id="chain-apply-all" data-act="chain-apply-all">自动试建列出的条目</button>
            <span class="muted" style="font-size:12px" id="chain-hint">估算只用来排序；建完会自动 probe，通不过的候选会被删掉、换下一个。</span>
          </div>
          <div class="tbl">
            <table><thead><tr><th>目标节点</th><th>类型</th><th>当前位置</th><th>首选中转（估算）</th><th>其他候选</th><th class="act"></th></tr></thead>
              <tbody id="chain-body"><tr><td colspan="6" class="muted">还没算过，点上面的按钮</td></tr></tbody></table>
          </div>
          <div class="hint" id="ports-hint"></div>
        </div>
        <div class="box">
          <h3>手动链路实测</h3>
          <div class="row" style="margin-bottom:8px">
            <label class="f" style="margin:0;min-width:220px;flex:1">目标节点
              <select id="chain-probe-target"><option value="">加载节点中…</option></select>
            </label>
            <label class="f" style="margin:0;min-width:220px;flex:1">中转节点
              <select id="chain-probe-transit"><option value="">加载节点中…</option></select>
            </label>
            <button class="btn" id="chain-probe-btn" data-act="chain-probe">实测这条链路</button>
          </div>
          <div class="hint" style="margin-top:0">指定「目标经中转」打一次真实测速：临时下发一条链路给内核，从 <code>/proxies</code> 读回真实生效的 <code>dialer-proxy</code>，用完删掉并重载回原配置。一次最长 30 秒，超时按失败报；不建端口条目，也不碰端口条目与来源的持久状态（<code>runtime/port_entries.json</code>、<code>configs/sources.json</code>）。</div>
          <div id="chain-probe-result" class="muted" style="font-size:13px;line-height:1.8;margin-top:10px">还没实测过：选好目标和中转，点「实测这条链路」。结果会留在这里，不会只弹一下。</div>
        </div>
        <div class="box" id="ports-creds" style="display:none">
          <h3>连接信息</h3>
          <div class="row" id="ports-creds-warn-row" style="display:none;margin:0 0 10px">
            <span class="badge off clip" id="ports-creds-warn"></span>
          </div>
          <pre id="ports-creds-pre"></pre>
          <div class="row" style="margin:12px 0 0">
            <button class="btn gray mini" data-act="ports-creds-copy">复制</button>
            <span class="muted" style="font-size:12px">带账号的地址可直接喂给 <code>curl -x</code> / 程序代理设置</span>
          </div>
        </div>
        <div class="box" id="port-form-box">
          <h3 id="port-form-title">新建条目</h3>
          <div class="grid2">
            <div>
              <label class="f">端口<input type="number" id="pe-port" placeholder="20001" aria-describedby="port-range-hint"><span class="muted" id="port-range-hint" style="font-size:11px">允许范围 <span id="port-range-2">20000-20999</span></span></label>
              <label class="f">名称（显示用）<input id="pe-name" placeholder="香港池"></label>
              <label class="f">模式
                <select id="pe-mode">
                  <option value="random">random · 池内随机（轮询）</option>
                  <option value="sticky">sticky · 按账号粘性</option>
                  <option value="specify">specify · 按用户名指定节点</option>
                  <option value="chain">chain · 链式（落点经 via 中转）</option>
                </select>
              </label>
              <label class="f">备注<input id="pe-note" placeholder="可选"></label>
            </div>
            <div>
              <label class="f">成员节点（可多选）
                <input id="pe-filter" placeholder="筛选：国家 / 关键词，回车=全选当前结果" style="margin-bottom:6px">
                <select id="pe-members" multiple size="10"></select>
                <span class="muted" id="pe-selcount" style="font-size:11px"></span>
              </label>
              <label class="f" id="pe-users-wrap">sticky 账号（每行一条：<code>账号</code> 或 <code>账号=节点</code>）
                <textarea id="pe-users" placeholder="acct-1=节点A&#10;acct-2"></textarea>
              </label>
              <label class="f" id="pe-via-wrap">chain via（中转节点 / 不选则用成员第二个）
                <select id="pe-via"><option value="">（自动：成员第二个）</option></select>
              </label>
            </div>
          </div>
          <div class="row" style="margin-bottom:0">
            <button class="btn" data-act="port-save">保存条目</button>
            <button class="btn gray" data-act="port-reset">取消编辑</button>
            <span id="pe-msg" class="muted"></span>
          </div>
        </div>
        <div class="box">
          <h3>四种模式</h3>
          <div class="hint" style="margin-top:0;font-size:13px;line-height:1.9">
            <b>random</b>：一个 listener 绑一个轮询组，请求依次落到成员节点，不需要账号。<br>
            <b>sticky</b>：同一个端口上按账号做一致性哈希，同一账号恒定同一节点；账号密码由服务端派生，面板「连接信息」里可复制。<br>
            <b>specify</b>：每个成员一个用户名，用不同用户名打同一个端口就能指定节点；不认识的用户名走该端口的池组兜底。<br>
            <b>chain</b>：落点节点（第一个成员）经 via 中转，出口是落点节点的 IP。
          </div>
        </div>
      </div>

      <div class="page" id="p-settings">
        <div class="page-head">
          <h1>设置</h1>
          <div class="sub">门限、测速与探测源；端口范围在 configs/ports.conf</div>
        </div>
        <div class="box">
          <h3>门限与测速</h3>
          <div class="grid2">
            <label class="f">节点名称（默认=服务器IP，用于 /api/v1/local 与 yaml/订阅里的节点名）<input id="s-nname" placeholder="如：家庭宽带"></label>
            <label class="f"><span>门限 max_ms（延迟上限，毫秒）</span><input type="number" id="s-max" min="50" max="10000" aria-describedby="s-max-hint"><span class="muted" id="s-max-hint" style="font-size:11px;line-height:1.7;font-weight:400"></span></label>
            <label class="f">默认关键词 keywords（逗号分隔，命中任一即可，如：家庭,香港；只影响 /api/v1/nodes 的 match 标记，不筛节点、不参与 pick）<input id="s-kw" placeholder="家庭,香港"></label>
            <label class="f">缓存有效期 ttl_s（测速结果缓存秒数）<input type="number" id="s-ttl" min="5" max="600"></label>
            <label class="f">自动测速间隔 auto_test_s（服务器后台定时测全部节点，0=关闭）<input type="number" id="s-auto" min="0" max="86400"></label>
            <label class="f"><span>测速并行数 test_parallel（测速全部并发上限，同时最多测这么多节点，1-64）</span><input type="number" id="s-par" min="1" max="64" aria-describedby="s-par-hint"><span class="muted" id="s-par-hint" style="font-size:11px;line-height:1.7;font-weight:400">测速全部并发上限：同时最多测这么多节点（1=严格逐个串行，默认 8，范围 1-64）</span></label>
            <label class="f">IP 质量检测（对节点查 ip-api 免费源，纯度高的优先）<select id="s-ipq"><option value="1">开启</option><option value="0">关闭</option></select></label>
            <label class="f">测速 URL<input id="s-url"></label>
            <label class="f">端口范围（只读，来自 configs/ports.conf 的 range）<input id="s-range" readonly></label>
            <label class="f">国家分区 country_zones（开启后每轮自动测速完按国家重算自动端口条目）
              <select id="s-zones"><option value="1">开启</option><option value="0">关闭</option></select>
            </label>
            <label class="f"><span>分区阈值 country_threshold_ms（延迟 ≤ 它的节点才收进分区）</span><input type="number" id="s-zone-ms" min="50" max="10000" aria-describedby="s-zone-ms-hint"><span class="muted" id="s-zone-ms-hint" style="font-size:11px;line-height:1.7;font-weight:400"></span></label>
          </div>
          <label class="f">国家→端口绑定 country_bindings（每行一条 <code>JP=20010</code>；留空=自动分配空闲端口，端口要在允许范围里）
            <textarea id="s-zone-bind" placeholder="JP=20010&#10;HK=20011"></textarea>
          </label>
          <div class="row" style="margin-bottom:0"><button class="btn" data-act="settings-save">保存设置</button><span id="set-msg" class="muted"></span></div>
        </div>
        <div class="box">
          <h3>说明</h3>
          <div class="hint" style="margin-top:0;font-size:13px;line-height:1.9">
            端口条目：在「端口」页建一条（端口、模式、成员），保存后立即生成 listener 并热重载。<br>
            random 轮询 / sticky 按账号粘性 / specify 按用户名指定节点 / chain 经 via 中转；四种都不需要额外进程。<br>
            端口只在 configs/ports.conf 的 range（默认 20000-20999）里开，越界保存直接 409，不会悄悄夹回。<br>
            条目存在 runtime/port_entries.json，重载与重启沿用；停用条目只是不生成 listener，配置保留。<br>
            自动测速：服务器后台每 auto_test_s 秒测全部节点并更新缓存；节点页「状态」列、自动取路与链式推荐都按这轮的延迟算（测速超时记「超时」，不算可用）。<br>
            门限 max_ms 只管「可用」这一个判据：节点页「状态」列 / 「只看可用」、自动链式取路（给超时或偏慢节点找中转）、链式推荐的默认目标延迟；<b>端口条目的成员由你在条目里选的节点决定，不看门限</b>；来源页「测出延迟」≠「门限内可用」。<br>
            节点「超时」是服务器视角：部分机场入口（CDN 类）会拒绝机房 IP 的 TLS 握手（家里住宅 IP 正常），这类节点从服务器永远不通，属来源 IP 选择性，非配置问题。<br>
            纯度分：每轮测速后探测出口 IP 并查 ip-api（免费源），机房 -35、代理 -25、移动 +5。出口 IP 6 小时内复用、IP 情报 48 小时内复用（否则每轮要打 300 次外部接口），所以节点页每一行都记着这两个数各自是什么时候量的——页头写「最旧」，单元格悬停看那一行；不知道时间就写不知道，不会替你当成刚测的。四个源分开记谁挂了：批量源（ip-api）挂了这一轮不会整轮都没，会接着用 48 小时内的旧情报算分，并把这次失败写进概览的「出口 IP / 纯度」与节点页那行——每轮的纯度还带「几个源算出来的」，1/4 源的 100 不是全量判据。<br>
            国家分区：开启后每轮自动测速完按国家重算——延迟 ≤ country_threshold_ms 的节点收进该国分区，超阈值 / 超时 / 禁用移出；国家零节点就删条目、把端口还回去；国家→端口绑定过就复用，没绑定就取范围内最小的空闲端口。自动条目的成员和启停只能由同步改（手写保存/停用/删除会 409），关掉开关会整体清掉。<br>
            后台独立性：自动测速在服务器进程里跑，关闭网页完全不影响；打开面板需先输入 API Token（<code>.env</code> 的 <code>MPOOL_TOKEN</code>）。
          </div>
        </div>
      </div>

      <div class="page" id="p-api">
        <div class="page-head">
          <h1>API</h1>
          <div class="sub">照抄即可用的调用示例，已填当前地址与 Token</div>
        </div>
        <div class="box">
          <h3>调用示例</h3>
          <div class="hint" style="margin-top:0">BASE = 当前访问地址；鉴权方式三选一：Authorization: Bearer &lt;token&gt; / X-Token 头 / ?token=</div>
          <pre id="api-snippets"></pre>
        </div>
      </div>
    </main>
  </div>
</div>
<div id="toast" role="status" aria-live="polite"></div>

`;
