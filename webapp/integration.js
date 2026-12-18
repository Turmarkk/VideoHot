// Keep the original collection workflow mounted while switching sections.
// Shadow DOM isolates its existing field IDs, without an iframe or navigation.
const collectorPage = document.createElement('main');
collectorPage.id = 'collectorPage';
collectorPage.className = 'hidden';
document.body.append(collectorPage);
const collectorRoot = collectorPage.attachShadow({mode: 'open'});
let collectorReady, collectorController;
const originalNav = nav;
nav = function(section) {
  originalNav(section);
  main.classList.toggle('hidden', section === 'collector');
  collectorPage.classList.toggle('hidden', section !== 'collector');
  document.getElementById('navCollector')?.classList.toggle('active', section === 'collector');
  window.scrollTo(0, 0);
};
function replaceCollectorLinks() {
  document.querySelectorAll('a[href="/legacy"]').forEach(link => {
    const button = document.createElement('button');
    button.textContent = link.closest('aside') ? '单条链接采集' : '单条采集与高级模型设置';
    button.onclick = showCollector;
    if (link.closest('aside')) {
      button.id = 'navCollector';
      document.querySelector('aside nav').append(button);
      link.remove();
    } else link.replaceWith(button);
  });
}
async function showCollector() {
  if(!await canLeaveSettings())return;
  const leaving=view==='detail'?current:null;
  if(leaving) await markAccountSeen(leaving);
  nav('collector');
  current=null;
  if (!collectorReady) {
    collectorRoot.innerHTML = '<p style="color:#a3a3a3">正在加载采集工作区…</p>';
    collectorReady = Promise.all([
      fetch('/ui/collector', {cache: 'no-store'}).then(r => {if (!r.ok) throw Error('采集页面加载失败'); return r.text();}),
      fetch('/ui/collector.css', {cache: 'no-store'}).then(r => {if (!r.ok) throw Error('采集样式加载失败'); return r.text();})
    ]).then(([html, css]) => {
      collectorRoot.innerHTML = `<link rel="stylesheet" href="/ui/design.css"><style>${css}</style>${html}`;
      const cfgPanel = collectorRoot.getElementById('cfgPanel');
      if (cfgPanel) {
        const panels = collectorRoot.querySelectorAll('.panel');
        if (panels[1] && panels[0]) panels[1].after(panels[0]);
        cfgPanel.open = false;
        const notice = document.createElement('div');
        notice.className = 'collector-global-cfg';
        notice.innerHTML = '<span>与工作台共用全局分析模型配置</span><button type="button" class="ghost sm" data-goto-settings>前往连接与设置</button>';
        notice.querySelector('[data-goto-settings]').onclick = () => showSettings();
        cfgPanel.closest('.panel')?.prepend(notice);
      }
      collectorRoot.getElementById('links')?.setAttribute('aria-label', '视频链接或分享文案');
      collectorController = window.mountCollector(collectorRoot);
      UI.observe(collectorRoot);
      if (window.VCAMotion) window.VCAMotion.updateThemeControls();
    }).catch(error => {
      collectorReady = null;
      collectorRoot.textContent = '加载失败，请再次点击「单条链接采集」。';
      toast(error.message);
    });
  }
  await collectorReady;
}
const originalSettings = showSettings;
showSettings = async function() {
  await originalSettings();
  replaceCollectorLinks();
  updateWxConnection({ start: 'auto' });
};
replaceCollectorLinks();


let accountPlatform = '';
// Connection checks are local-only; never issue repeated account searches while waiting.
let wxConnectionBusy = false, wxSearchBusy = false, wxPendingSearch = false;
let wxPollTimer = null;
function stopWxPoll() {
  if (wxPollTimer) { clearTimeout(wxPollTimer); wxPollTimer = null; }
}
function shouldPollWx() {
  const dialog = $('addDialog');
  const searching = !!(dialog?.open && $('platform')?.value === 'channels');
  return searching || view === 'settings';
}
function scheduleWxPoll(delayMs) {
  stopWxPoll();
  if (document.hidden || !shouldPollWx()) return;
  wxPollTimer = setTimeout(() => {
    wxPollTimer = null;
    updateWxConnection({ start: 'auto' });
  }, delayMs);
}
function syncWxHealthItem(data) {
  if (data?.health_item && window.VcaHealthSync?.updateItem) {
    window.VcaHealthSync.updateItem('channels', data.health_item);
  }
}
async function fixWxFinder(button) {
  if (button) button.disabled = true;
  try {
    const response = await api('library/channels/finder-fix', 'POST', {});
    toast(response.message);
  } catch(error) {
    toast(error.message);
  } finally {
    if (button) button.disabled = false;
    updateWxConnection({ start: 'auto', manual: true });
  }
}
window.fixWxFinder = fixWxFinder;
function showWxMessage(el, message, data) {
  if (!el) return;
  el.textContent = message;
  if (!data?.finder) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'primary sm';
  button.textContent = '一键修复视频号';
  button.addEventListener('click', () => fixWxFinder(button));
  el.append(' ', button);
}
const connectedSearch = searchWx;
searchWx = async function() {
  if(wxSearchBusy) return;
  wxSearchBusy=true;
  try {
    const response=await api('library/connection?start=auto');
    syncWxHealthItem(response.data);
    if(!(response.data?.search_ready_clients > 0)) {
      wxPendingSearch=true;
      showWxMessage($('results'), response.data?.message || '等待微信视频号连接，连接成功后自动搜索', response.data);
      scheduleWxPoll(1200);
      return;
    }
    wxPendingSearch=false;
    await connectedSearch();
  } catch(error) { $('results').textContent=error.message; }
  finally { wxSearchBusy=false; }
};
async function updateWxConnection(opts) {
  const options = (opts && typeof opts === 'object') ? opts : {};
  const manual = !!options.manual;
  const dialog = $('addDialog');
  const searching = !!(dialog?.open && $('platform')?.value === 'channels');
  if (!manual && (document.hidden || (!searching && view !== 'settings'))) {
    if (!searching) wxPendingSearch = false;
    stopWxPoll();
    return;
  }
  if (wxConnectionBusy) return;
  wxConnectionBusy = true;
  if (manual && $('connectionResult')) {
    $('connectionResult').textContent = '正在检测视频号连接…';
  }
  const startParam = options.start === true ? '?start=1' : (options.start === 'auto' ? '?start=auto' : '');
  let nextDelay = 5000;
  try {
    const response = await api('library/connection' + startParam);
    const data = response.data || {};
    const message = data.message || '正在检测视频号连接';
    showWxMessage($('connectionResult'), message, data);
    syncWxHealthItem(data);
    if (searching && wxPendingSearch) {
      if (data.search_ready_clients > 0) await searchWx();
      else showWxMessage($('results'), message, data);
    } else if (searching && data.finder) {
      showWxMessage($('results'), message, data);
    }
    if (data.starting) nextDelay = 1200;
    else if (!(data.search_ready_clients > 0)) nextDelay = 1500;
    else nextDelay = 5000;
  } catch(error) {
    if ($('connectionResult')) $('connectionResult').textContent = error.message;
    nextDelay = 2500;
  } finally {
    wxConnectionBusy = false;
    scheduleWxPoll(nextDelay);
  }
}
checkConnection = (opts) => updateWxConnection({ start: true, manual: true, ...(opts && typeof opts === 'object' ? opts : {}) });
window.addEventListener('focus', () => {
  if (shouldPollWx()) updateWxConnection({ start: 'auto' });
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && shouldPollWx()) updateWxConnection({ start: 'auto' });
  else if (document.hidden) stopWxPoll();
});
const platformAccountsView = showAccounts;
showAccounts = async function() {
  await platformAccountsView();
  main.querySelectorAll('.account[data-id]').forEach(row => {
    const account = accountList.find(item => item.id === row.dataset.id);
    const slot = row.querySelector('.avatar');
    if (account && slot && account.avatar && /^https?:\/\//i.test(account.avatar)) {
      const image = document.createElement('img'); image.className = 'account-avatar'; image.src = account.avatar;
      image.alt = ''; image.loading = 'lazy'; image.referrerPolicy = 'no-referrer'; slot.replaceWith(image);
    }
  });
};

const progressiveWorksView = renderWorks;
renderWorks = async function() {
  const previousMode=$('mode')?.value;
  const hadTranscript=!!$('mode')?.querySelector('option[value="transcript"]');
  stopPoll();
  await progressiveWorksView();
  if(view !== 'detail') return;
  const modes=$('mode');
  if(!modes.querySelector('option[value="transcript"]')) {
    const option=document.createElement('option');
    option.value='transcript';option.textContent='获取口播逐字稿';
    modes.prepend(option);modes.value='transcript';
  }
  modes.querySelector('option[value="video"]').disabled=false;
  modes.querySelector('option[value="text"]').disabled=false;
  modes.querySelector('option[value="video"]').textContent='获取口播并识别带货';
  modes.querySelector('option[value="text"]').textContent='识别发布文案带货';
  // The base view resets Channels to text; preserve the default extraction path here.
  modes.value=hadTranscript?previousMode:'transcript';
  $('analyzeButton').textContent='处理并保存到项目';
  UI.refresh();
  const status = main.querySelector('.section-head small');
  if(status?.textContent.includes('正在读取平台分页'))
    status.textContent='后台继续同步，已获取作品可立即翻页查看 / 平台原始顺序';
  main.querySelectorAll('.work-title').forEach(title => {
    if(title.querySelector('a')) return;
    const button=document.createElement('button');
    button.textContent='原视频链接未提供';
    button.className='source-missing';
    button.onclick=()=>toast('视频号助手没有返回此作品的分享链接。请在微信视频号内打开原作品。');
    title.after(button);
  });
};

// Both scopes share the paginated works renderer, while keeping independent filters.
let scopeChosen = false;
let splitAccountId = null, globalSort = 'platform', splitRequest = 0, shellRequest = 0;
let splitController, searchTimer;
const sortChoices = [['platform','默认（平台顺序）'],['likes','点赞高到低'],['collects','收藏高到低'],['comments','评论高到低'],['shares','分享高到低'],['published','时间新到旧'],['saved','项目已保存'],['commerce','带货视频'],['archived','已导出 Obsidian']];
const splitNav = nav;
const TOPBAR_SECTION_META = {
  intel: ['雷达与发现', '增速监测与自动盯盘'],
  jobs: ['分析任务', '本地口播提取与带货分析队列'],
  collector: ['单条链接采集', '抖音 / B站 / YouTube 快速口播提取'],
  settings: ['连接与设置', '本地运行环境、平台连接与模型配置'],
};
function setTopBarCrumb(section) {
  const slot = document.getElementById('topBarSlot');
  if (!slot) return;
  const meta = TOPBAR_SECTION_META[section];
  if (!meta) return;
  slot.innerHTML = `<div class="titlebar-crumb" data-drag-region><span class="titlebar-crumb-title">${esc(meta[0])}</span><span class="titlebar-crumb-sep" aria-hidden="true">/</span><span class="titlebar-crumb-sub">${esc(meta[1])}</span></div>`;
}
nav = function(section) {
  ++shellRequest; ++splitRequest; splitController?.abort(); clearTimeout(searchTimer); searchTimer=null;
  splitNav(section);
  if (section !== 'accounts' && section !== 'detail') setTopBarCrumb(section);
  requestAnimationFrame(() => window.VCAMotion?.syncNavGlide());
};
function sortOptions(value) {
  return sortChoices.map(([key,label])=>`<option value="${key}" ${key===value?'selected':''}>${label}</option>`).join('');
}
function railControls(name, label) {
  return `<div class="rail-resize" data-rail-resize="${name}" role="separator" tabindex="0" aria-label="调节${label}宽度" aria-orientation="vertical"></div><button type="button" class="rail-toggle" data-rail-toggle="${name}" aria-label="收起${label}">‹</button>`;
}
const railDefaults = {navigation:196, accounts:256};
const railMinimum = {navigation:160, accounts:204};
let railState = {};
try {railState=JSON.parse(localStorage.getItem('research-rails')||'{}')||{};} catch {}
function saveRails(){try{localStorage.setItem('research-rails',JSON.stringify(railState));}catch{}}
if (railState.accounts != null && Number(railState.accounts) < railMinimum.accounts) {
  railState.accounts = railMinimum.accounts;
  saveRails();
}
function railLimit(name){
  if(name==='navigation'){
    const narrowCap = innerWidth < 1180 ? Math.max(railMinimum.navigation, Math.round(innerWidth * 0.19)) : 320;
    return Math.max(railMinimum.navigation, Math.min(narrowCap, innerWidth - 440));
  }
  const navigationSpace=railState.navigationClosed?24:railWidth('navigation');
  const narrowCap = innerWidth < 1180 ? Math.max(railMinimum.accounts, Math.round(innerWidth * 0.25)) : 460;
  return Math.max(railMinimum.accounts, Math.min(narrowCap, innerWidth - navigationSpace - 380));
}
function railWidth(name,value=railState[name]??railDefaults[name]){
  return Math.max(railMinimum[name],Math.min(railLimit(name),Number(value)||railMinimum[name]));
}
function applyRails(){
  for(const name of Object.keys(railDefaults)){
    const width=railWidth(name);
    const closed=!!railState[name+'Closed'];
    document.documentElement.style.setProperty(`--${name}-width`,`${width}px`);
    document.body.classList.toggle(`${name}-closed`,closed);
    document.querySelectorAll(`[data-rail-toggle="${name}"]`).forEach(button=>{
      const label=name==='navigation'?'导航栏':'账号列表';
      button.textContent='';button.setAttribute('aria-expanded',String(!closed));
      button.setAttribute('aria-label',`${closed?'展开':'收起'}${label}`);button.title=button.getAttribute('aria-label');
    });
    document.querySelectorAll(`[data-rail-resize="${name}"]`).forEach(handle=>{
      handle.setAttribute('aria-valuemin',String(railMinimum[name]));
      handle.setAttribute('aria-valuemax',String(railLimit(name)));handle.setAttribute('aria-valuenow',String(width));
    });
  }
}
function bindRails(root){
  root.querySelectorAll('[data-rail-toggle]').forEach(button=>button.onclick=()=>{
    const name=button.dataset.railToggle;railState[name+'Closed']=!railState[name+'Closed'];applyRails();saveRails();
  });
  root.querySelectorAll('[data-rail-resize]').forEach(handle=>{
    const name=handle.dataset.railResize;
    const change=value=>{railState[name]=railWidth(name,value);applyRails();};
    handle.ondblclick=()=>{if(railState[name+'Closed'])return;change(railDefaults[name]);saveRails();};
    handle.onkeydown=e=>{if(railState[name+'Closed'])return;if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();change(e.key==='Home'?railMinimum[name]:e.key==='End'?railLimit(name):railWidth(name)+(e.key==='ArrowRight'?16:-16));saveRails();};
    handle.onpointerdown=e=>{
      if(e.button!==0||railState[name+'Closed'])return;e.preventDefault();handle.setPointerCapture(e.pointerId);
      const start=e.clientX,width=parseFloat(getComputedStyle(document.documentElement).getPropertyValue(`--${name}-width`));
      document.body.classList.add('rail-dragging');
      handle.onpointermove=event=>change(width+event.clientX-start);
      handle.onlostpointercapture=()=>{handle.onpointermove=null;document.body.classList.remove('rail-dragging');saveRails();};
      handle.onpointerup=event=>handle.releasePointerCapture(event.pointerId);
      handle.onpointercancel=()=>{handle.onpointermove=null;document.body.classList.remove('rail-dragging');};
    };
  });
  applyRails();
}
const navigationRail=document.querySelector('body > aside');
const navigationBody=document.createElement('div');navigationBody.className='navigation-body';
while(navigationRail.firstChild)navigationBody.append(navigationRail.firstChild);
navigationRail.append(navigationBody);navigationRail.insertAdjacentHTML('beforeend',railControls('navigation','导航栏'));
bindRails(navigationRail);window.addEventListener('resize',applyRails);

const refreshes=new Map(), refreshResults=new Map();
let refreshWatchTimer=null,refreshWatchBusy=false,refreshAllSubmitting=false;
function refreshButton(button,busy,label){
  if(!button)return;
  const signature=`${busy}:${label}`;
  if(button.dataset.refreshSignature===signature)return;
  button.dataset.refreshSignature=signature;button.disabled=busy;
  button.classList.toggle('is-refreshing',busy);button.setAttribute('aria-busy',String(busy));
  button.innerHTML=UI.icon('refresh')+`<span>${esc(label)}</span>`;
}
function updateRefreshUI(){
  const running=refreshes.get(current),account=accountList.find(a=>a.id===current),result=refreshResults.get(current);
  refreshButton(main.querySelector('[data-refresh-account]'),!!running,running?'正在刷新…':'刷新作品');
  refreshButton(document.querySelector('[data-refresh-all]'),refreshAllSubmitting||refreshes.size>0,refreshAllSubmitting?'正在提交…':refreshes.size?`正在刷新 ${refreshes.size} 个账号…`:'刷新全部');
  const status=main.querySelector('.refresh-feedback');if(!status)return;
  const message=running?(running.connectionError?'连接暂时中断，正在重试查询刷新状态…':running.phase==='submitting'?'正在提交刷新请求…':`正在刷新「${account?.name||'当前账号'}」，已获取 ${account?.count||0} 条作品，请稍候。`):result?.message||'';
  if(status.textContent!==message)status.textContent=message;
  const state=running?'running':result?.error?'error':result?'success':'';
  if(status.dataset.state!==state)status.dataset.state=state;
}
function scheduleRefreshWatch(delay=1500){
  if(refreshWatchTimer||refreshWatchBusy||!refreshes.size)return;
  refreshWatchTimer=setTimeout(()=>{refreshWatchTimer=null;watchRefreshes();},delay);
}
function trackRunningRefreshes(){
  for(const a of accountList)if(a.syncing&&!refreshes.has(a.id))refreshes.set(a.id,{phase:'running',beforeCount:null});
  scheduleRefreshWatch();
}
async function watchRefreshes(){
  if(refreshWatchBusy)return;refreshWatchBusy=true;
  const watched=[...refreshes].filter(([,state])=>state.phase==='running');
  let retry=false;
  try{
    if(!watched.length)return;
    const response=await api('library/accounts');
    const oldRail=JSON.stringify(accountList);accountList=response.items;
    const completed=[];
    for(const [id,state] of watched){
      if(refreshes.get(id)!==state)continue;
      const a=accountList.find(a=>a.id===id);state.connectionError=false;
      if(a?.syncing)continue;
      refreshes.delete(id);
      const error=!a||!!a.error;
      const message=!a?'账号已移除，刷新已结束。':error?`「${a.name}」刷新失败：${a.error}`:`「${a.name}」刷新完成，${state.beforeCount===null?'':`新增 ${Math.max(0,a.count-state.beforeCount)} 条，`}共 ${a.count} 条作品。`;
      refreshResults.set(id,{error,message});completed.push({id,message,error});
    }
    if(oldRail!==JSON.stringify(accountList))renderAccountRail();
    updateRefreshUI();
    if(completed.length)toast(completed.length===1?completed[0].message:`${completed.length} 个账号刷新结束：${completed.filter(x=>!x.error).length} 个成功，${completed.filter(x=>x.error).length} 个失败。`);
    if(completed.some(x=>x.id===current)&&$('scopeResults')&&!searchTimer)await renderWorks({background:true});
    else if(completed.length&&scopeChosen&&!current&&$('scopeResults')&&!searchTimer)await renderWorks({background:true});
  }catch(error){retry=true;for(const [,state] of watched)state.connectionError=true;updateRefreshUI();}
  finally{refreshWatchBusy=false;scheduleRefreshWatch(retry?5000:1500);}
}
async function startAccountRefresh(id, mode='incremental', maxPages=null){
  if(!id||refreshes.has(id))return;
  const state={phase:'submitting',mode,beforeCount:accountList.find(a=>a.id===id)?.count||0};
  refreshes.set(id,state);refreshResults.delete(id);updateRefreshUI();
  const payload={mode,...(maxPages?{max_pages:maxPages}:{})};
  try{await api(`library/accounts/${encodeURIComponent(id)}/refresh`,'POST',payload);state.phase='running';scheduleRefreshWatch(100);}
  catch(error){refreshes.delete(id);refreshResults.set(id,{error:true,message:`刷新请求失败：${error.message}`});toast(error.message);}
  updateRefreshUI();
  if(id&&current===id&&window.VcaModules?.intel?.mountAccountProfile){
    window.VcaModules.intel.mountAccountProfile(id);
  }
}
refreshAccount=()=>startAccountRefresh(current,'incremental');
refreshAllAccounts=async function(mode='incremental'){
  if(refreshAllSubmitting||refreshes.size)return;
  refreshAllSubmitting=true;
  const started=[];
  for(const a of accountList){const state={phase:'submitting',mode,beforeCount:a.count};refreshes.set(a.id,state);refreshResults.delete(a.id);started.push([a.id,state]);}
  updateRefreshUI();
  try{const result=await api('library/refresh-all','POST',{mode});for(const [,state] of started)state.phase='running';if(!result.count&&!started.length)toast('没有需要刷新的账号');scheduleRefreshWatch(100);}
  catch(error){for(const [id,state] of started)if(refreshes.get(id)===state){refreshes.delete(id);refreshResults.set(id,{error:true,message:`刷新请求失败：${error.message}`});}toast(error.message);}
  finally{refreshAllSubmitting=false;updateRefreshUI();}
};

let accountSearchQuery='', managingAccounts=false, railContextMenu=null, categoryCatalog=[];

function deriveCategoryCatalog(accounts, serverCategories){
  if(Array.isArray(serverCategories)&&serverCategories.length){
    return serverCategories.map(c=>({
      name:String(c.name||'').trim()||'未分类',
      count:Number(c.count||0),
      builtin:Boolean(c.builtin)||String(c.name||'').trim()==='未分类',
    }));
  }
  const counts=new Map();
  (accounts||[]).forEach(a=>{
    const name=String(a.category||'').trim()||'未分类';
    counts.set(name,(counts.get(name)||0)+1);
  });
  if(!counts.size)counts.set('未分类',0);
  return [...counts.entries()]
    .map(([name,count])=>({name,count,builtin:name==='未分类'}))
    .sort((a,b)=>(a.builtin?1:0)-(b.builtin?1:0)||b.count-a.count||a.name.localeCompare(b.name,'zh-CN'));
}

function getCategoryCatalog(){
  return categoryCatalog.length?categoryCatalog:deriveCategoryCatalog(accountList,null);
}

const baseLoadAccounts=loadAccounts;
loadAccounts=async function(){
  const res=await api('library/accounts');
  accountList=res.items||[];
  categoryCatalog=deriveCategoryCatalog(accountList,res.categories);
  renderCategories();
  syncScopeCategorySelect();
};

const baseRenderCategories=renderCategories;
renderCategories=function(){
  const cats=getCategoryCatalog().map(c=>c.name);
  const dl=$('categoryOptions');
  if(dl)dl.innerHTML=cats.map(c=>`<option value="${esc(c)}">`).join('');
};

function syncScopeCategorySelect(){
  const sel=$('scopeCategory');
  const countBadge=$('railAccountCount');
  if(countBadge)countBadge.textContent=String(accountList.length);
  if(!sel)return;
  const cats=getCategoryCatalog();
  if(categoryFilter&&!cats.some(c=>c.name===categoryFilter)){
    categoryFilter='';
  }
  const html=`<option value="">全部分类 (${accountList.length})</option>`+cats.map(c=>`<option value="${esc(c.name)}">${esc(c.name)} (${c.count})</option>`).join('');
  if(sel.innerHTML!==html)sel.innerHTML=html;
  sel.value=categoryFilter;
  if(window.UI?.refresh)window.UI.refresh();
}

function showContextPopover(anchor, actions){
  if(!railContextMenu){
    railContextMenu=document.createElement('div');
    railContextMenu.className='select-menu account-context-menu';
    railContextMenu.popover='auto';
    railContextMenu.setAttribute('role','menu');
    document.body.append(railContextMenu);
  }
  railContextMenu.replaceChildren();
  for(const act of actions){
    const btn=document.createElement('button');
    btn.type='button';btn.setAttribute('role','menuitem');
    if(act.danger)btn.className='menu-danger';
    btn.textContent=act.label;
    btn.onclick=()=>{railContextMenu.hidePopover();act.onClick();};
    railContextMenu.append(btn);
  }
  try{if(railContextMenu.matches(':popover-open'))railContextMenu.hidePopover()}catch(e){try{railContextMenu.hidePopover()}catch(_){}}
  railContextMenu.showPopover();
  const r=anchor.getBoundingClientRect(), w=Math.max(156, railContextMenu.getBoundingClientRect().width);
  railContextMenu.style.width=`${w}px`;
  railContextMenu.style.left=`${Math.max(10, Math.min(r.right-w, innerWidth-w-10))}px`;
  const h=railContextMenu.getBoundingClientRect().height;
  railContextMenu.style.top=`${r.bottom+h+8>innerHeight?Math.max(10,r.top-h-6):r.bottom+6}px`;
}

function getVisibleRailIds(){
  const rail=main.querySelector('.split-account-items');
  if(!rail)return [];
  return [...rail.querySelectorAll('[data-rail-pick]')].map(el=>el.dataset.railPick).filter(Boolean);
}

function updateAccountManageBar(){
  const railEl=main.querySelector('.split-accounts');
  const bar=main.querySelector('.account-manage-bar');
  const toggle=$('toggleAccountManage');
  if(railEl)railEl.classList.toggle('is-managing',managingAccounts);
  if(toggle){
    toggle.textContent=managingAccounts?'完成':'管理';
    toggle.classList.toggle('is-active',managingAccounts);
    toggle.setAttribute('aria-pressed',String(managingAccounts));
  }
  const rail=main.querySelector('.split-account-items');
  if(rail){
    rail.querySelectorAll('.split-account-row').forEach(row=>{
      const cb=row.querySelector('[data-rail-pick]');
      const picked=Boolean(cb&&accountSelected.has(cb.dataset.railPick));
      if(cb)cb.checked=picked;
      row.classList.toggle('is-picked',managingAccounts&&picked);
    });
  }
  if(!bar)return;
  bar.classList.toggle('hidden',!managingAccounts);
  const visibleIds=getVisibleRailIds();
  const visibleSelected=visibleIds.filter(id=>accountSelected.has(id)).length;
  const count=accountSelected.size;
  const selectAll=$('manageSelectAll');
  const summary=$('manageSelectSummary');
  const clearBtn=$('manageClearSelection');
  if(selectAll){
    selectAll.disabled=visibleIds.length===0;
    selectAll.checked=visibleIds.length>0&&visibleSelected===visibleIds.length;
    selectAll.indeterminate=visibleSelected>0&&visibleSelected<visibleIds.length;
  }
  if(summary){
    summary.textContent=count?`已选 ${count} / ${visibleIds.length}`:`全选当前 (${visibleIds.length})`;
  }
  if(clearBtn)clearBtn.disabled=!count;
  const delBtn=bar.querySelector('[data-batch-delete]');
  const catBtn=bar.querySelector('[data-batch-categorize]');
  if(delBtn){
    delBtn.disabled=!count;
    const span=delBtn.querySelector('span');
    const txt=count?`删除 (${count})`:'删除所选';
    if(span)span.textContent=txt; else delBtn.textContent=txt;
  }
  if(catBtn){
    catBtn.disabled=!count;
    const span=catBtn.querySelector('span');
    const txt=count?`改分类 (${count})`:'批量改分类';
    if(span)span.textContent=txt; else catBtn.textContent=txt;
  }
}

function ensureBatchCategoryDialog(){
  let dialog=$('batchCategoryDialog');
  if(dialog)return dialog;
  dialog=document.createElement('dialog');
  dialog.id='batchCategoryDialog';
  dialog.className='cat-dialog';
  dialog.setAttribute('aria-labelledby','batchCatTitle');
  dialog.innerHTML=`
    <div class="dialog-top">
      <h2 id="batchCatTitle">批量修改分类</h2>
      <button type="button" data-close-dialog aria-label="关闭">×</button>
    </div>
    <form id="batchCategoryForm" class="cat-dialog-body">
      <p id="batchCatSubtitle" class="cat-dialog-sub"></p>
      <div class="cat-pick-label">快捷选择已有分类</div>
      <div id="batchCatChips" class="cat-pick-chips"></div>
      <label for="batchCategoryInput">或输入新分类名称</label>
      <input id="batchCategoryInput" type="text" maxlength="60" placeholder="例如：历史人物、人物故事、个人认知" autocomplete="off">
      <div class="dialog-actions">
        <button type="button" data-close-dialog>取消</button>
        <button type="submit" class="primary" id="batchCatSubmit">确认应用</button>
      </div>
    </form>`;
  dialog.addEventListener('click',e=>{if(e.target===dialog)dialog.close();});
  dialog.querySelectorAll('[data-close-dialog]').forEach(btn=>btn.onclick=()=>dialog.close());
  document.body.append(dialog);
  if(window.UI?.refresh)window.UI.refresh();
  return dialog;
}

async function batchCategorizeAccounts(){
  const ids=[...accountSelected];
  if(!ids.length){toast('请先勾选账号');return;}
  const dialog=ensureBatchCategoryDialog();
  const input=dialog.querySelector('#batchCategoryInput');
  const chipsWrap=dialog.querySelector('#batchCatChips');
  const subtitle=dialog.querySelector('#batchCatSubtitle');
  const form=dialog.querySelector('#batchCategoryForm');
  const submitBtn=dialog.querySelector('#batchCatSubmit');
  subtitle.textContent=`为已选中的 ${ids.length} 个对标账号统一设置分类，可点选下方已有分类或直接输入新名称。`;
  input.value=categoryFilter||'';
  const cats=getCategoryCatalog();
  const syncChips=()=>{
    const cur=input.value.trim();
    chipsWrap.querySelectorAll('[data-pick-cat]').forEach(b=>b.classList.toggle('is-selected',b.dataset.pickCat===cur));
  };
  chipsWrap.innerHTML=cats.map(c=>`<button type="button" class="cat-pick-chip" data-pick-cat="${esc(c.name)}"><span>${esc(c.name)}</span><small>${c.count}</small></button>`).join('');
  chipsWrap.querySelectorAll('[data-pick-cat]').forEach(btn=>{
    btn.onclick=()=>{input.value=btn.dataset.pickCat;syncChips();input.focus();};
  });
  input.oninput=syncChips;
  syncChips();
  form.onsubmit=async e=>{
    e.preventDefault();
    const target=input.value.trim()||'未分类';
    submitBtn.disabled=true;submitBtn.textContent='保存中…';
    try{
      await api('library/accounts/batch','POST',{action:'categorize',ids,category:target});
      dialog.close();
      accountSelected.clear();managingAccounts=false;
      await loadAccounts();renderAccountRail();updateAccountManageBar();
      toast(`已将 ${ids.length} 个账号归入「${target}」`);
    }catch(err){toast(err.message);}
    finally{submitBtn.disabled=false;submitBtn.textContent='确认应用';}
  };
  if(!dialog.open)dialog.showModal();
  input.focus();
  input.select();
}

function ensureCategoryManagerDialog(){
  let dialog=$('categoryManagerDialog');
  if(dialog)return dialog;
  dialog=document.createElement('dialog');
  dialog.id='categoryManagerDialog';
  dialog.className='cat-dialog cat-manager-dialog';
  dialog.setAttribute('aria-labelledby','catMgrTitle');
  dialog.innerHTML=`
    <div class="dialog-top">
      <h2 id="catMgrTitle">账号分类管理</h2>
      <button type="button" data-close-dialog aria-label="关闭">×</button>
    </div>
    <div class="cat-dialog-body">
      <p class="cat-dialog-sub">新增、重命名、合并或删除账号分类。删除分类时，该分类下账号会自动移至「未分类」，不会删除账号与作品。</p>
      <form id="catAddForm" class="cat-add-form">
        <input id="newCategoryInput" type="text" maxlength="60" placeholder="输入新分类名称（如：心理成长、历史科普）" autocomplete="off">
        <button type="submit" class="primary" id="newCategorySubmit" data-ui-icon="plus">新增分类</button>
      </form>
      <div id="catMgrList" class="cat-mgr-list"></div>
      <div class="dialog-actions">
        <button type="button" data-close-dialog>完成</button>
      </div>
    </div>`;
  dialog.addEventListener('click',e=>{if(e.target===dialog)dialog.close();});
  dialog.querySelectorAll('[data-close-dialog]').forEach(btn=>btn.onclick=()=>dialog.close());
  document.body.append(dialog);
  if(window.UI?.refresh)window.UI.refresh();
  return dialog;
}

async function openCategoryManager(){
  const dialog=ensureCategoryManagerDialog();
  const listEl=dialog.querySelector('#catMgrList');
  const addForm=dialog.querySelector('#catAddForm');
  const addInput=dialog.querySelector('#newCategoryInput');
  const addBtn=dialog.querySelector('#newCategorySubmit');
  let editingName='';

  const paintList=()=>{
    const cats=getCategoryCatalog();
    listEl.innerHTML=cats.map(c=>{
      if(editingName===c.name){
        return `<div class="cat-mgr-row is-editing" data-cat-row="${esc(c.name)}">
          <form class="cat-rename-form" data-rename-from="${esc(c.name)}">
            <input type="text" class="cat-rename-input" maxlength="60" value="${esc(c.name)}" aria-label="新分类名">
            <button type="submit" class="primary sm">保存</button>
            <button type="button" class="ghost sm" data-rename-cancel>取消</button>
          </form>
        </div>`;
      }
      return `<div class="cat-mgr-row" data-cat-row="${esc(c.name)}">
        <div class="cat-mgr-info">
          <strong class="cat-mgr-name">${esc(c.name)}</strong>
          <span class="cat-mgr-count ${c.count?'':'is-zero'}">${c.count?`${c.count} 个账号`:'暂无账号'}</span>
        </div>
        <div class="cat-mgr-actions">
          ${c.builtin?'<span class="cat-builtin-tag">系统默认</span>':`
            <button type="button" class="ghost sm" data-cat-rename="${esc(c.name)}" data-ui-icon="edit">重命名</button>
            <button type="button" class="ghost sm danger-text" data-cat-delete="${esc(c.name)}" data-ui-icon="trash">删除</button>
          `}
        </div>
      </div>`;
    }).join('');
    if(window.UI?.refresh)window.UI.refresh();

    listEl.querySelectorAll('[data-cat-rename]').forEach(btn=>{
      btn.onclick=()=>{
        editingName=btn.dataset.catRename||'';
        paintList();
        const inp=listEl.querySelector('.cat-rename-input');
        inp?.focus();inp?.select();
      };
    });
    listEl.querySelectorAll('[data-rename-cancel]').forEach(btn=>{
      btn.onclick=()=>{editingName='';paintList();};
    });
    listEl.querySelectorAll('.cat-rename-form').forEach(form=>{
      form.onsubmit=async e=>{
        e.preventDefault();
        const oldName=form.dataset.renameFrom||'';
        const newName=(form.querySelector('.cat-rename-input')?.value||'').trim();
        if(!newName){toast('分类名称不能为空');return;}
        if(newName===oldName){editingName='';paintList();return;}
        const btn=form.querySelector('button[type="submit"]');
        if(btn)btn.disabled=true;
        try{
          const res=await api('library/categories','PATCH',{old_name:oldName,new_name:newName});
          if(categoryFilter===oldName)categoryFilter=newName;
          editingName='';
          await loadAccounts();renderAccountRail();paintList();
          toast(res.merged?`已将「${oldName}」合并到「${newName}」（更新 ${res.updated_accounts} 个账号）`:`已重命名为「${newName}」`);
        }catch(err){toast(err.message);if(btn)btn.disabled=false;}
      };
    });
    listEl.querySelectorAll('[data-cat-delete]').forEach(btn=>{
      btn.onclick=async()=>{
        const target=btn.dataset.catDelete||'';
        const info=getCategoryCatalog().find(x=>x.name===target);
        const msg=info&&info.count>0
          ? `确定删除分类「${target}」？\n\n该分类下的 ${info.count} 个账号将自动移至「未分类」，不会删除任何账号或作品。`
          : `确定删除空分类「${target}」？`;
        if(!await UI.confirm(msg,{title:'删除账号分类',accept:'确定删除',symbol:'trash'}))return;
        btn.disabled=true;
        try{
          const res=await api('library/categories','DELETE',{name:target});
          if(categoryFilter===target)categoryFilter='';
          await loadAccounts();renderAccountRail();paintList();
          toast(res.moved_accounts?`已删除分类「${target}」，${res.moved_accounts} 个账号已归入「未分类」`:`已删除分类「${target}」`);
        }catch(err){toast(err.message);btn.disabled=false;}
      };
    });
  };

  addForm.onsubmit=async e=>{
    e.preventDefault();
    const name=addInput.value.trim();
    if(!name){toast('请先输入分类名称');addInput.focus();return;}
    addBtn.disabled=true;
    try{
      await api('library/categories','POST',{name});
      addInput.value='';
      await loadAccounts();renderAccountRail();paintList();
      toast(`已新增分类「${name}」`);
    }catch(err){toast(err.message);}
    finally{addBtn.disabled=false;addInput.focus();}
  };

  if(!dialog.open)dialog.showModal();
  try{
    const res=await api('library/categories');
    if(Array.isArray(res.items))categoryCatalog=deriveCategoryCatalog(accountList,res.items);
  }catch{}
  paintList();
  addInput.focus();
}

deleteAccounts=async function(ids){
  ids=[...new Set(ids.filter(Boolean))];
  if(!ids.length){toast('请先勾选要删除的账号');return;}
  const names=ids.map(id=>accountList.find(a=>a.id===id)?.name||'未命名');
  if(!await UI.confirm(`确定删除${ids.length>1?`这 ${ids.length} 个账号`:'「'+names[0]+'」'}？\n\n${ids.length>1?names.map(n=>'· '+n).join('\n')+'\n\n':''}作品缓存会一并移除，已写入知识库的笔记不会删除。`,{title:'删除账号',accept:'确定删除',symbol:'trash'}))return;
  try{
    if(ids.length>1){await api('library/accounts/batch','POST',{action:'delete',ids});}
    else{await api(`library/accounts/${encodeURIComponent(ids[0])}`,'DELETE');}
    ids.forEach(id=>accountSelected.delete(id));
    if(current&&ids.includes(current))current=null;
    toast(ids.length>1?`已删除 ${ids.length} 个账号`:`已删除「${names[0]}」`);
    await showAccounts();
  }catch(e){toast(e.message);}
};

async function toggleAccountStar(aid){
  const target=accountList.find(a=>a.id===aid);
  if(!target)return;
  const next=!target.starred;
  try{
    const res=await api(`library/accounts/${encodeURIComponent(aid)}/star`,'POST',{starred:next});
    await loadAccounts();
    renderAccountRail();
    toast(res.starred?`已星标并置顶「${target.name}」`:`已取消星标「${target.name}」`);
  }catch(e){toast(e.message);}
}

function renderAccountRail(){
  const q=accountSearchQuery.trim().toLowerCase();
  const baseList=accountList.filter(a=>(!categoryFilter||a.category===categoryFilter)&&matchesAccountFilter(a));
  const sorted=[...baseList].sort((a,b)=>(b.starred?1:0)-(a.starred?1:0));
  const list=q?sorted.filter(a=>(a.name||'').toLowerCase().includes(q)||(a.category||'').toLowerCase().includes(q)):sorted;
  const rail=main.querySelector('.split-account-items');if(!rail)return;
  const rowsHtml=list.length?list.map(a=>`<div class="split-account-row ${a.id===current?'is-active':''} ${a.starred?'is-starred':''}"><input type="checkbox" class="account-rail-check" data-rail-pick="${esc(a.id)}" ${accountSelected.has(a.id)?'checked':''} aria-label="选择 ${esc(a.name)}"><button type="button" class="split-account-item ${a.id===current?'active':''}" data-split-account="${esc(a.id)}">${avatarMarkup(a,'split-avatar')}<span class="rail-info"><strong title="${esc(a.name)}">${a.starred?'<span class="star-mark" aria-hidden="true">★</span>':''}${esc(a.name)}</strong><small title="${platformName(a.platform)} / ${esc(a.category||'未分类')}">${platformName(a.platform)} / ${esc(a.category||'未分类')}</small></span><em><span>${a.count} 条</span>${a.new_count?`<span class="account-new-badge">新增 ${a.new_count}</span>`:''}</em></button><button type="button" class="account-star-trigger ${a.starred?'on':''}" data-star-account="${esc(a.id)}" aria-label="${a.starred?'取消星标置顶':'星标置顶'}：${esc(a.name)}" title="${a.starred?'取消星标置顶':'星标置顶'}">${a.starred?'★':'☆'}</button><button type="button" class="account-menu-trigger" data-account-menu="${esc(a.id)}" aria-label="账号操作：${esc(a.name)}" title="账号操作">⋯</button></div>`).join(''):(q?'<div class="rail-empty"><p>没有匹配的账号</p><button type="button" class="ghost sm" data-clear-account-search>清空筛选</button></div>':'');
  rail.innerHTML=`<button type="button" class="split-account-item ${scopeChosen&&!current?'active':''}" data-all-works><span><strong>全部账号作品</strong><small>${baseList.length} 个账号 · 搜索发布文案与已存口播</small></span></button>`+rowsHtml;
  rail.querySelector('[data-all-works]').onclick=()=>activateScope(null);
  rail.querySelectorAll('[data-split-account]').forEach(button=>button.onclick=()=>{
    if(managingAccounts){
      const aid=button.dataset.splitAccount;
      if(accountSelected.has(aid))accountSelected.delete(aid); else accountSelected.add(aid);
      updateAccountManageBar();
      return;
    }
    openAccount(button.dataset.splitAccount);
  });
  rail.querySelectorAll('[data-rail-pick]').forEach(cb=>cb.onchange=()=>{cb.checked?accountSelected.add(cb.dataset.railPick):accountSelected.delete(cb.dataset.railPick);updateAccountManageBar();});
  rail.querySelectorAll('[data-star-account]').forEach(btn=>btn.onclick=e=>{e.stopPropagation();toggleAccountStar(btn.dataset.starAccount);});
  rail.querySelectorAll('[data-account-menu]').forEach(btn=>btn.onclick=e=>{
    e.stopPropagation();
    const aid=btn.dataset.accountMenu;
    const acc=accountList.find(x=>x.id===aid);
    showContextPopover(btn,[
      {label:acc?.starred?'取消星标置顶':'★ 星标并置顶',onClick:()=>toggleAccountStar(aid)},
      {label:'编辑名称与分类',onClick:()=>openAdd(aid)},
      {label:'增量刷新（快）',onClick:()=>startAccountRefresh(aid,'incremental')},
      {label:'全量刷新历史与数据',onClick:()=>startAccountRefresh(aid,'full')},
      {label:'删除账号',danger:true,onClick:()=>deleteAccounts([aid])},
    ]);
  });
  rail.querySelector('[data-clear-account-search]')?.addEventListener('click',()=>{accountSearchQuery='';if($('accountSearch'))$('accountSearch').value='';renderAccountRail();});
  updateAccountManageBar();
}
function renderScopeToolbar(){
  const detail=main.querySelector('.split-detail');if(!detail)return;
  const a=accountList.find(a=>a.id===current);
  detail.innerHTML=`<header class="split-detail-head"><div><h1>${a?esc(a.name):'全部账号作品'}</h1><p>${a?`${platformName(a.platform)} / ${esc(a.category||'未分类')}`:'跨账号筛选 · 每页 40 条作品'}</p></div><div class="actions">${a?`<button data-edit-account>编辑账号</button><div class="refresh-split"><button data-refresh-account>刷新作品</button><button type="button" class="refresh-more" data-refresh-menu aria-label="更多刷新方式" title="选择增量或全量刷新">▾</button></div>`:''}<button class="primary" data-process-pending data-build-transcripts>处理待分析作品</button></div></header><div class="refresh-feedback" role="status" aria-live="polite"></div><div class="split-toolbar"><form class="content-search" id="scopeSearch" role="search"><input type="search" id="scopeQuery" aria-label="${a?'筛选当前账号作品':'筛选全部账号作品'}" placeholder="搜索发布文案、已保存口播和分析" value="${esc(a?workQuery:libraryQuery)}"><button type="submit">筛选</button><button type="button" data-clear-scope>清除筛选</button></form><select id="scopeSort" aria-label="作品排序">${sortOptions(a?workSort:globalSort)}</select></div><div id="scopeResults" aria-live="polite"></div>`;
  detail.querySelector('[data-process-pending]').onclick=e=>processPendingLibrary(e.currentTarget);
  const input=$('scopeQuery');
  const run=()=>{clearTimeout(searchTimer);searchTimer=null;if(current)workQuery=input.value.trim();else libraryQuery=input.value.trim();page=1;selected.clear();renderSelection();renderWorks();};
  $('scopeSearch').onsubmit=e=>{e.preventDefault();run();};
  input.oninput=()=>{
    clearTimeout(searchTimer);++splitRequest;splitController?.abort();
    if(input.composing)return;searchTimer=setTimeout(run,300);
  };
  input.oncompositionstart=()=>{input.composing=true;clearTimeout(searchTimer);};
  input.oncompositionend=()=>{input.composing=false;input.oninput();};
  input.onsearch=()=>{if(!input.value)run();};
  detail.querySelector('[data-clear-scope]').onclick=()=>{
    input.value='';if(current)workSort='platform';else{
      globalSort='platform';accountFilter='all';categoryFilter='';
      document.querySelectorAll('[data-account-filter]').forEach(b=>{const active=b.dataset.accountFilter==='all';b.classList.toggle('primary',active);b.setAttribute('aria-pressed',String(active));});
      if($('scopeCategory'))$('scopeCategory').value='';renderCategories();renderAccountRail();
    }
    $('scopeSort').value='platform';UI.refresh();input.focus();run();
  };
  $('scopeSort').onchange=e=>{if(current)workSort=e.target.value;else globalSort=e.target.value;page=1;renderWorks();};
  detail.querySelector('[data-edit-account]')?.addEventListener('click',()=>openAdd(current));
  detail.querySelector('[data-refresh-account]')?.addEventListener('click',()=>startAccountRefresh(current,'incremental'));
  detail.querySelector('[data-refresh-menu]')?.addEventListener('click',e=>{
    showContextPopover(e.currentTarget,[
      {label:'增量刷新（仅查新作品，快）',onClick:()=>startAccountRefresh(current,'incremental')},
      {label:'全量刷新（更新全部历史与数据）',onClick:()=>startAccountRefresh(current,'full')},
    ]);
  });
  updateRefreshUI();
  if(a&&window.VcaModules?.intel?.mountAccountProfile){
    window.VcaModules.intel.mountAccountProfile(a.id);
  }
}
async function activateScope(id){
  scopeChosen=true;
  const leaving=current;
  nav(id?'detail':'accounts');current=id;splitAccountId=id;page=1;selected.clear();
  if(id!==leaving){workQuery='';workSort='platform';}
  renderAccountRail();renderScopeToolbar();await renderWorks();
  if(leaving&&leaving!==id)markAccountSeen(leaving);
}
openAccount=async function(id){
  if(!main.querySelector('.benchmark-split')){await showAccounts();}
  await activateScope(id);
};
showAccounts=async function(){
  if(!await canLeaveSettings())return;
  scopeChosen=false;
  const leaving=current;nav('accounts');const request=shellRequest;current=null;splitAccountId=null;selected.clear();page=1;
  await loadAccounts();trackRunningRefreshes();if(request!==shellRequest||view!=='accounts')return;
  const topSlot = document.getElementById('topBarSlot');
  const controlsMarkup = `<div class="split-controls" data-drag-region><div class="split-controls-left">${accountFilters()}</div><div class="split-controls-spacer" data-drag-region></div><div class="actions"><button type="button" data-open-media-cleanup title="查看存储目录并一键清理已下载音视频">清理音视频</button><div class="refresh-split"><button data-refresh-all onclick="refreshAllAccounts('incremental')">↻ 刷新全部</button><button type="button" class="refresh-more" data-refresh-all-menu aria-label="更多全局刷新方式" title="选择增量或全量刷新">▾</button></div><button class="primary" onclick="openAdd()">＋ 添加账号</button></div></div>`;
  if (topSlot) topSlot.innerHTML = controlsMarkup;
  main.innerHTML=`${topSlot ? '' : controlsMarkup}<div class="benchmark-split"><section class="split-accounts"><div class="account-rail-body"><div class="split-accounts-head"><div class="rail-head-top"><div class="rail-head-title"><h2>账号列表</h2><span class="rail-head-count" id="railAccountCount">${accountList.length}</span></div><div class="rail-head-actions"><button type="button" id="openCategoryManager" class="ghost sm" data-ui-icon="folder" title="新增、重命名、合并或删除账号分类">分类</button><button type="button" id="toggleAccountManage" class="ghost sm ${managingAccounts?'is-active':''}" aria-pressed="${managingAccounts}">${managingAccounts?'完成':'管理'}</button></div></div><select id="scopeCategory" aria-label="账号分类"></select><div class="rail-search-wrap"><span class="rail-search-ico" data-icon="search" aria-hidden="true"></span><input type="search" id="accountSearch" aria-label="筛选账号列表" placeholder="按名称或分类筛选账号" value="${esc(accountSearchQuery)}"></div></div><div class="split-account-items"></div><div class="account-manage-bar hidden"><div class="manage-bar-top"><label class="manage-select-all"><input type="checkbox" id="manageSelectAll" aria-label="全选当前列表账号"><span id="manageSelectSummary">全选当前</span></label><button type="button" class="manage-clear-btn" id="manageClearSelection" disabled>清空</button></div><div class="manage-bar-actions"><button type="button" class="manage-cat-btn" data-batch-categorize data-ui-icon="folder" disabled><span>批量改分类</span></button><button type="button" class="ghost sm danger-text" data-batch-delete data-ui-icon="trash" disabled><span>删除所选</span></button></div></div></div>${railControls('accounts','账号列表')}</section><section class="split-detail"></section></div>`;
  const controlsRoot = topSlot || main;
  syncScopeCategorySelect();
  controlsRoot.querySelectorAll('[data-account-filter]').forEach(button=>button.onclick=()=>{
    accountFilter=button.dataset.accountFilter;
    controlsRoot.querySelectorAll('[data-account-filter]').forEach(b=>{b.classList.toggle('primary',b===button);b.setAttribute('aria-pressed',String(b===button));});
    if(scopeChosen)activateScope(null);else renderAccountRail();
  });
  $('scopeCategory').onchange=e=>{categoryFilter=e.target.value;renderCategories();if(scopeChosen)activateScope(null);else renderAccountRail();};
  $('accountSearch').oninput=e=>{accountSearchQuery=e.target.value;renderAccountRail();};
  $('openCategoryManager').onclick=()=>openCategoryManager();
  $('toggleAccountManage').onclick=()=>{managingAccounts=!managingAccounts;if(!managingAccounts)accountSelected.clear();updateAccountManageBar();};
  $('manageSelectAll').onchange=e=>{
    const visibleIds=getVisibleRailIds();
    visibleIds.forEach(id=>e.target.checked?accountSelected.add(id):accountSelected.delete(id));
    updateAccountManageBar();
  };
  $('manageClearSelection').onclick=()=>{accountSelected.clear();updateAccountManageBar();};
  main.querySelector('[data-batch-categorize]').onclick=batchCategorizeAccounts;
  main.querySelector('[data-batch-delete]').onclick=()=>deleteAccounts([...accountSelected]);
  controlsRoot.querySelector('[data-open-media-cleanup]')?.addEventListener('click',()=>openMediaCleanupDialog());
  controlsRoot.querySelector('[data-refresh-all-menu]').onclick=e=>{
    showContextPopover(e.currentTarget,[
      {label:'增量刷新全部（快，仅查新作品）',onClick:()=>refreshAllAccounts('incremental')},
      {label:'全量刷新全部（较慢，更新历史数据）',onClick:()=>refreshAllAccounts('full')},
    ]);
  };
  UI.observe(controlsRoot);
  renderAccountRail();bindRails(main);updateRefreshUI();
  const totalWorks=accountList.reduce((s,a)=>s+Number(a.count||0),0);
  const totalArchived=accountList.reduce((s,a)=>s+Number(a.archive_count||0),0);
  const totalNew=accountList.reduce((s,a)=>s+Number(a.new_count||0),0);
  const detail=main.querySelector('.split-detail');
  detail.innerHTML=`<div class="empty scope-placeholder vca-stage">
    <canvas class="vca-hero-canvas" aria-hidden="true"></canvas>
    <div class="vca-stage-scrim" aria-hidden="true"></div>
    <div class="vca-stage-content">
      <div class="vca-stage-kicker">本地视频爆款研究台 · VideoHot</div>
      <h2>把值得研究的创作者，沉淀为可检索的文案资产</h2>
      <p class="vca-stage-lead">从左侧选择任意对标账号查看全部作品，或进入跨账号全文检索，在本地完成口播转写、带货线索高亮与 Obsidian 知识归档。</p>
      ${window.VCAMotion?window.VCAMotion.vernierMarkup(41,18):''}
      <div class="vca-kpi-grid">
        <div class="vca-kpi"><span class="vca-kpi-label">已追踪账号</span><strong class="vca-kpi-value" data-count="${accountList.length}">${accountList.length}</strong></div>
        <div class="vca-kpi"><span class="vca-kpi-label">已索引作品</span><strong class="vca-kpi-value accent" data-count="${totalWorks}">${totalWorks.toLocaleString('zh-CN')}</strong></div>
        <div class="vca-kpi"><span class="vca-kpi-label">已归档笔记</span><strong class="vca-kpi-value" data-count="${totalArchived}">${totalArchived.toLocaleString('zh-CN')}</strong></div>
        <div class="vca-kpi"><span class="vca-kpi-label">近期新增</span><strong class="vca-kpi-value" data-count="${totalNew}">${totalNew.toLocaleString('zh-CN')}</strong></div>
      </div>
      <div class="vca-launch-grid">
        <button type="button" class="vca-launch-card" data-stage-all><span class="vca-launch-index">全库检索</span><strong>跨账号作品检索</strong><span>按点赞、收藏、带货或关键词筛选全库内容</span></button>
        <button type="button" class="vca-launch-card" data-stage-add><span class="vca-launch-index">账号追踪</span><strong>添加对标账号</strong><span>导入抖音主页或搜索微信视频号并自动分类</span></button>
        <button type="button" class="vca-launch-card" data-stage-collector><span class="vca-launch-index">批量采集</span><strong>单条链接批量采集</strong><span>粘贴抖音 / B站 / YouTube 分享文案，提取口播并留在本页</span></button>
      </div>
    </div>
    <footer class="vca-stage-footer">
      <span class="vca-stage-footer-left">SQLite 本地存储 · 零云端锁定 · 开源工作台</span>
      <span class="vca-stage-keys"><span><kbd>/</kbd>聚焦检索</span><span><kbd>Esc</kbd>关闭面板</span></span>
    </footer>
  </div>`;
  detail.querySelector('[data-stage-all]').onclick=()=>activateScope(null);
  detail.querySelector('[data-stage-add]').onclick=()=>openAdd();
  detail.querySelector('[data-stage-collector]').onclick=()=>showCollector();
  if(window.VCAMotion){
    window.VCAMotion.mountSignalField(detail.querySelector('.vca-hero-canvas'));
    window.VCAMotion.animateCounters(detail);
    window.VCAMotion.bindCardSheen(detail);
    window.VCAMotion.syncNavGlide();
  }
  if(leaving)markAccountSeen(leaving);
};
function workSourceAction(w, aid){
  const url=safeUrl(w.url);
  const titleClean=String(w.title||'').replace(/\s+/g,' ').trim().slice(0,80);
  const accName=w.account_name||accountList.find(a=>a.id===(w.account_id||aid))?.name||'';
  const copyPayload=url||`视频号【${accName}】${titleClean} (ID: ${w.id})`;
  if(url){
    return `<a class="work-jump-link" href="${url}" target="_blank" rel="noopener noreferrer" title="在浏览器中打开原视频">↗ 原视频</a><button type="button" class="work-copy-link" data-copy-text="${esc(copyPayload)}" data-copy-kind="链接" title="一键复制原视频链接">复制链接</button>`;
  }
  const previewBtn=w.has_media?`<button type="button" class="work-preview-btn" data-preview-account="${esc(w.account_id||aid)}" data-preview-work="${esc(w.id)}" data-preview-title="${esc(titleClean)}" data-copy-text="${esc(copyPayload)}" title="直接在线播放已下载的本地视频">▶ 播放</button>`:'';
  return `${previewBtn}<button type="button" class="work-copy-link" data-copy-text="${esc(copyPayload)}" data-copy-kind="视频口令" title="视频号无公开网页链接；一键复制账号与标题口令，粘贴到微信搜索即可直达">复制口令</button>`;
}
function workStatusChip(w){
  const processed=!!(w.has_transcript||w.has_analysis||w.note);
  if(!processed)return '<span class="work-state-pill is-pending">未处理</span>';
  const st=w.commerce?.status;
  if(st==='suspected')return `<span class="badge badge-commerce" title="${esc(w.commerce?.reason||'AI 识别为疑似带货')}">疑似带货</span>`;
  if(st==='no_signal')return `<span class="work-state-pill is-clean" title="${esc(w.commerce?.reason||'未发现明显带货')}">未带货</span>`;
  if(st==='uncertain')return `<span class="work-state-pill is-warn" title="${esc(w.commerce?.reason||'建议人工复核')}">待复核</span>`;
  if(st==='error')return `<span class="work-state-pill is-error" title="${esc(w.commerce?.reason||'带货识别失败，可重新识别')}">识别失败</span>`;
  return '<span class="work-state-pill is-partial" title="口播逐字稿已保存，尚未识别带货">待识别</span>';
}
function workSignalPill(w){
  const parts=[];
  if(w.hard_proof){
    const lbl=(w.hard_proof_labels&&w.hard_proof_labels[0])||'实锤挂车';
    parts.push(`<span class="signal-pill is-proof has-tip" data-tip="微信底层返回的真实挂载组件：${esc((w.hard_proof_labels||[]).join('、'))}">${esc(lbl)}</span>`);
  }
  const sig=w.signals||{};
  if(sig.delta_likes_24h>=30){
    parts.push(`<span class="signal-pill is-rising has-tip" data-tip="对比历史快照新增 ${num(sig.delta_likes_24h)} 个点赞（约每小时 +${Math.round(sig.likes_per_hour||0)} 赞），正在被持续推流">赞 +${num(sig.delta_likes_24h)}</span>`);
  }else if(sig.is_breakout&&sig.breakout_ratio>=2.5){
    const mult=sig.breakout_ratio>=10?Math.round(sig.breakout_ratio):sig.breakout_ratio.toFixed(1);
    parts.push(`<span class="signal-pill is-breakout has-tip" data-tip="点赞高于该账号平时中位点赞（${num(Math.round(sig.account_median_likes||0))} 赞）的 ${sig.breakout_ratio} 倍，属于破圈选题">超平时 ${mult} 倍</span>`);
  }
  return parts.join('');
}
function worksTable(items,id,sort){
return `<div class="table-wrap"><table><thead><tr><th>${id?'<input type="checkbox" id="selectPage" aria-label="选择本页作品">':''}</th><th>序号</th><th>作品</th>${['likes','collects','comments','shares'].map((key,i)=>`<th class="sortable ${sort===key?'on':''}" data-sort="${key}">${['点赞','收藏','评论','分享'][i]}</th>`).join('')}</tr></thead><tbody>${items.map((w,i)=>`<tr><td>${id?`<input type="checkbox" data-work="${esc(w.id)}" aria-label="选择 ${esc(w.title)}" ${selected.has(w.id)?'checked':''}>`:''}</td><td class="work-index">${w.index??(page-1)*40+i+1}</td><td><div class="work">${safeUrl(w.cover)?`<img class="cover" src="${safeUrl(w.cover)}" alt="" loading="lazy" referrerpolicy="no-referrer">`:'<div class="cover"></div>'}<div><div class="work-title">${safeUrl(w.url)?`<a href="${safeUrl(w.url)}" target="_blank" rel="noopener noreferrer">${esc(w.title)}</a>`:esc(w.title)}</div><small>${!id?`<button class="work-account-link" data-open-account="${esc(w.account_id)}">${esc(w.account_name)}</button>`:''}${w.new?'<span class="badge badge-new">新增</span>':''}${w.has_transcript||w.has_analysis||w.note?`<button class="content-open" data-read-account="${esc(w.account_id||id)}" data-read-work="${esc(w.id)}">查看文案</button>`:''}${workSourceAction(w,id)}${w.has_media?`<button type="button" class="media-reveal-open" data-reveal-account="${esc(w.account_id||id)}" data-reveal-work="${esc(w.id)}" title="在文件夹中定位已下载的视频/音频">定位文件</button>`:''}${workSignalPill(w)}${workStatusChip(w)}<time class="work-date">${date(w.published)}</time></small></div></div></td>${['likes','collects','comments','shares'].map(key=>`<td>${num(w[key])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
function renderSearchAccounts(box,d,{request,query,sort,controller}){
  const groups=filterSearchGroups(d.groups,accountList,accountFilter,categoryFilter);
  box.innerHTML=`<div class="works-summary">${d.total} 条匹配作品 · ${groups.length} 个账号</div>`+(groups.length?groups.map(g=>{
    const account=accountList.find(a=>a.id===g.id)||g;
    return `<details class="result-account" data-result-account="${esc(g.id)}"><summary>${avatarMarkup(account,'split-avatar')}<span class="result-account-label"><strong>${esc(g.name)}</strong><small>${platformName(g.platform)} · <span class="result-category">${esc(account.category||'未分类')}</span></small></span><span class="result-count">${g.total} 条匹配</span><span class="result-chevron" aria-hidden="true">›</span></summary><div class="result-account-works"></div></details>`;
  }).join(''):'<div class="empty"><h2>没有找到匹配作品</h2><p>可以调整关键词或分类。</p></div>');
  box.querySelectorAll('[data-result-account]').forEach(group=>{
    const aid=group.dataset.resultAccount,content=group.querySelector('.result-account-works');
    let groupPage=1,loaded=false,loading=false,groupRequest=0;
    async function load(){
      if(loading)return;loading=true;const version=++groupRequest;
      content.setAttribute('aria-busy','true');
      if(!loaded)content.innerHTML='<p class="group-loading">正在加载匹配作品…</p>';
      const params=new URLSearchParams({q:query,sort,page:String(groupPage)});
      if(accountFilter==='archived')params.set('archived','1');
      if(sort==='commerce')params.set('commerce','1');
      try{
        const response=await fetch(`/api/library/accounts/${encodeURIComponent(aid)}/works?${params}`,{signal:controller.signal});
        const result=await response.json();if(!response.ok)throw Error(result.error||'读取作品失败');
        if(request!==splitRequest||version!==groupRequest||!group.isConnected)return;
        content.innerHTML=worksTable(result.items,null,sort)+`<div class="pager"><button data-view-matches>在账号内查看</button><small>${result.total} 条匹配</small><button data-group-prev ${groupPage===1?'disabled':''}>上一页</button><span>${groupPage} / ${Math.max(1,Math.ceil(result.total/40))}</span><button data-group-next ${groupPage*40>=result.total?'disabled':''}>下一页</button></div>`;
        content.querySelector('[data-group-prev]').onclick=()=>{groupPage--;load();};
        content.querySelector('[data-group-next]').onclick=()=>{groupPage++;load();};
        const openMatches=()=>{
          nav('detail');current=aid;splitAccountId=aid;workQuery=query;workSort=sort;page=1;selected.clear();
          renderAccountRail();renderScopeToolbar();renderWorks();
        };
        content.querySelector('[data-view-matches]').onclick=openMatches;
        content.querySelectorAll('[data-open-account]').forEach(b=>b.onclick=openMatches);
        content.querySelectorAll('[data-note-work]').forEach(b=>b.onclick=()=>openArchive(b.dataset.noteAccount,b.dataset.noteWork));
        content.querySelectorAll('[data-sort]').forEach(b=>b.onclick=()=>{globalSort=b.dataset.sort;$('scopeSort').value=globalSort;$('scopeSort').dispatchEvent(new Event('change'));});
        loaded=true;
      }catch(error){
        if(error.name!=='AbortError'&&request===splitRequest&&group.isConnected){content.innerHTML=`<div class="notice">${esc(error.message)} <button data-group-retry>重试</button></div>`;content.querySelector('[data-group-retry]').onclick=load;}
      }finally{loading=false;if(group.isConnected)content.setAttribute('aria-busy','false');}
    }
    group.ontoggle=()=>{if(group.open&&!loaded)load();};
  });
  const first=box.querySelector('[data-result-account]');if(first)first.open=true;
}
renderWorks=async function({background=false}={}){
  stopPoll();
  const box=$('scopeResults');if(!box||!['accounts','detail'].includes(view))return;
  splitController?.abort();const controller=new AbortController();splitController=controller;
  const request=++splitRequest,id=current,sort=id?workSort:globalSort,query=id?workQuery:libraryQuery;
  const params=new URLSearchParams({page:String(page),sort,q:query});
  if(!id){if(['douyin','channels'].includes(accountFilter))params.set('platform',accountFilter);if(categoryFilter)params.set('category',categoryFilter);if(accountFilter==='archived')params.set('archived','1');}
  if(sort==='commerce')params.set('commerce','1');
  if(!id&&query)params.set('group','account');
  if(!background)box.setAttribute('aria-busy','true');
  try{
    const response=await fetch(`/api/library/${id?'accounts/'+encodeURIComponent(id)+'/works':'works'}?${params}`,{signal:controller.signal});
    const d=await response.json();if(!response.ok)throw Error(d.error||'读取作品失败');
    if(request!==splitRequest||!box.isConnected||current!==id)return;
    if(!id&&query){renderSearchAccounts(box,d,{request,query,sort,controller});return;}
    const a=d.account;
    if(a?.syncing&&!refreshes.has(a.id)){refreshes.set(a.id,{phase:'running',beforeCount:null});scheduleRefreshWatch();}
    updateRefreshUI();
    const signature=JSON.stringify([id,page,sort,query,d.total,a?.error,d.items]);
    if(background&&box.dataset.renderSignature===signature)return;
    box.dataset.renderSignature=signature;
    const scroll=main.querySelector('.split-detail')?.scrollTop||0;
    box.innerHTML=`${a?.error?`<div class="notice account-error-banner"><span>上次同步提示：${esc(a.error)}</span><div class="actions"><button type="button" class="sm" data-retry-account-refresh="${esc(a.id)}">立即重试刷新</button><button type="button" class="sm ghost" data-clear-account-error="${esc(a.id)}">关闭提示</button></div></div>`:''}<div class="works-summary">${d.total} 条${query?'匹配':d.commerce?'带货':sort==='saved'?'已保存':sort==='archived'||d.archived?'已导出':''}作品</div>`+(d.items.length?`${worksTable(d.items,id,sort)}<div class="pager"><small>— 表示平台未提供数据</small><button id="prev" ${page===1?'disabled':''}>上一页</button><span>${page} / ${Math.max(1,Math.ceil(d.total/40))}</span><button id="next" ${page*40>=d.total?'disabled':''}>下一页</button></div>`:`<div class="empty"><h2>${sort==='commerce'?'还没有带货视频':query||sort==='archived'||sort==='saved'||accountFilter==='archived'?'没有找到匹配作品':'还没有采集到作品'}</h2><p>${sort==='commerce'?'只有 AI 判定为疑似带货的作品会出现在这里。请先对已保存文案做 AI 分析。':'可以调整筛选条件，或刷新账号作品。'}</p></div>`);
    box.querySelector('[data-retry-account-refresh]')?.addEventListener('click',e=>startAccountRefresh(e.currentTarget.dataset.retryAccountRefresh,'incremental'));
    box.querySelector('[data-clear-account-error]')?.addEventListener('click',async e=>{const aid=e.currentTarget.dataset.clearAccountError;try{await api(`library/accounts/${encodeURIComponent(aid)}/clear-error`,'POST',{});renderWorks();}catch(err){toast(err.message);}});
    box.querySelectorAll('[data-sort]').forEach(button=>button.onclick=()=>{if(id)workSort=button.dataset.sort;else globalSort=button.dataset.sort;$('scopeSort').value=button.dataset.sort;$('scopeSort').dispatchEvent(new Event('change'));});
    box.querySelectorAll('[data-open-account]').forEach(button=>button.onclick=()=>openAccount(button.dataset.openAccount));
    box.querySelectorAll('[data-note-work]').forEach(button=>button.onclick=()=>openArchive(button.dataset.noteAccount,button.dataset.noteWork));
    box.querySelectorAll('[data-work]').forEach(input=>input.onchange=()=>{input.checked?selected.add(input.dataset.work):selected.delete(input.dataset.work);renderSelection();});
    if($('selectPage'))$('selectPage').onchange=e=>{d.items.forEach(w=>e.target.checked?selected.add(w.id):selected.delete(w.id));box.querySelectorAll('[data-work]').forEach(input=>input.checked=selected.has(input.dataset.work));renderSelection();};
    if($('prev'))$('prev').onclick=()=>{page--;renderWorks();};
    if($('next'))$('next').onclick=()=>{page++;renderWorks();};
    const modes=$('mode');
    if(modes){
      if(!modes.querySelector('option[value="smart"]'))modes.prepend(new Option('获取逐字稿并识别带货','smart'));
      modes.value='smart';
    }
    $('analyzeButton').textContent='获取逐字稿并识别带货';renderSelection();
    if(background&&main.querySelector('.split-detail'))main.querySelector('.split-detail').scrollTop=scroll;
  }catch(error){if(error.name!=='AbortError'&&request===splitRequest&&box.isConnected)box.innerHTML=`<div class="notice" role="alert">${esc(error.message)} <button data-retry>重试</button></div>`;box.querySelector('[data-retry]')?.addEventListener('click',()=>renderWorks());}
  finally{if(request===splitRequest&&box.isConnected)box.setAttribute('aria-busy','false');}
};

// Project reader and export deliberately use separate endpoints: viewing never downloads media.
function formatBytes(bytes){
  const n=Number(bytes||0);
  if(n>=1073741824)return (n/1073741824).toFixed(2)+' GB';
  if(n>=1048576)return (n/1048576).toFixed(1)+' MB';
  if(n>=1024)return (n/1024).toFixed(0)+' KB';
  return n+' B';
}
async function revealWorkMedia(aid,wid,button){
  if(button)button.disabled=true;
  try{
    const d=await api(`library/accounts/${encodeURIComponent(aid)}/works/${encodeURIComponent(wid)}/reveal-media`,'POST',{});
    if(d.desktop_isolated){
      const folder=d.folder||d.path||'';
      if(folder&&navigator.clipboard?.writeText)navigator.clipboard.writeText(folder).catch(()=>{});
      toast('已触发文件管理器定位；当前服务运行在后台隔离桌面，若未弹出窗口可直接粘贴已复制的文件夹路径：'+folder);
    }else{
      toast('已在文件管理器定位：'+d.path);
    }
  }catch(error){toast(error.message);}
  finally{if(button)button.disabled=false;}
}
async function deleteSelectedMedia(button){
  const aid=current,ids=[...selected];
  if(!aid||!ids.length){toast('请先在右侧勾选要清理音视频的作品');return;}
  if(!await UI.confirm(`确定删除所选 ${ids.length} 条作品的本地音视频文件？\n\n已识别的逐字稿、带货分析和 Obsidian 笔记都会完整保留。`,{title:'删除所选音视频',accept:'确认删除',symbol:'trash'}))return;
  button.disabled=true;
  try{
    const res=await api(`library/accounts/${encodeURIComponent(aid)}/delete-media`,'POST',{ids});
    toast(res.deleted_files?`已清除 ${res.deleted_files} 个音视频文件，释放 ${formatBytes(res.freed_bytes)}`:'所选作品没有可清理的本地音视频文件');
    if(current===aid)await renderWorks({background:true});
  }catch(error){toast(error.message);}
  finally{button.disabled=false;}
}
async function openMediaCleanupDialog(){
  const dialog=$('mediaCleanupDialog'),body=$('mediaCleanupBody');
  if(!dialog||!body)return;
  body.innerHTML='<p class="group-loading">正在扫描各目录音视频占用…</p>';
  if(!dialog.open)dialog.showModal();
  try{
    const stats=await api('library/media-stats');
    const scopes=stats.scopes||[];
    body.innerHTML=`<p class="cleanup-lead">删除音视频原文件不会影响已提取的逐字稿、带货识别和 Obsidian 笔记。纯文字缓存位于 <code>${esc(stats.transcript_cache_path||'webapp/transcript-cache')}</code>（体积很小，不清理）。</p>
      <div class="media-scope-list">${scopes.map(s=>`<label class="media-scope-item"><input type="checkbox" data-cleanup-scope="${esc(s.key)}" ${s.default_checked?'checked':''}><div class="media-scope-copy"><div class="media-scope-top"><strong>${esc(s.label)}</strong><div class="media-scope-actions"><span class="badge">${s.count} 个文件 · ${formatBytes(s.bytes)}</span><button type="button" class="ghost sm" data-open-scope-folder="${esc(s.key)}" title="在文件管理器中打开此目录">打开目录</button></div></div><code>${esc(s.path)}</code><small>${esc(s.note)}</small></div></label>`).join('')}</div>
      <div class="dialog-actions"><button type="button" data-cleanup-close>关闭</button><button type="button" class="primary" data-cleanup-run ${stats.total_count?'':'disabled'}>一键清除所选音视频</button></div>`;
    body.querySelectorAll('[data-open-scope-folder]').forEach(btn=>btn.onclick=async e=>{
      e.preventDefault();e.stopPropagation();
      try{const d=await api('library/open-folder','POST',{kind:btn.dataset.openScopeFolder});toast(d.desktop_isolated?`目录位置：${d.path}`:`已打开目录：${d.path}`);}catch(err){toast(err.message);}
    });
    body.querySelector('[data-cleanup-close]').onclick=()=>dialog.close();
    body.querySelector('[data-cleanup-run]').onclick=async e=>{
      const chosen=[...body.querySelectorAll('[data-cleanup-scope]:checked')].map(x=>x.dataset.cleanupScope);
      if(!chosen.length){toast('请至少勾选 1 个目录');return;}
      const btn=e.currentTarget;btn.disabled=true;btn.textContent='正在清理…';
      try{
        const res=await api('library/media-cleanup','POST',{scopes:chosen});
        toast(`清理完成：删除 ${res.deleted_files} 个文件，释放 ${formatBytes(res.freed_bytes)}`);
        dialog.close();
        if(view==='detail'||view==='accounts')renderWorks({background:true});
      }catch(err){toast(err.message);btn.disabled=false;btn.textContent='一键清除所选音视频';}
    };
  }catch(error){
    body.innerHTML=`<div class="notice">${esc(error.message)}</div><div class="dialog-actions"><button type="button" onclick="document.getElementById('mediaCleanupDialog').close()">关闭</button></div>`;
  }
}
async function jumpToJobScope(aid, wid = '', title = ''){
  if(!aid)return;
  await openAccount(aid);
  if(!wid)return;
  const escapeAttr = s => String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  let targetRow = main.querySelector(`[data-work="${escapeAttr(wid)}"]`)?.closest('tr');
  if(!targetRow && title){
    const snippet = String(title).split(/[#\n]/)[0].trim().slice(0, 16);
    if(snippet){
      workQuery = snippet;
      page = 1;
      if($('scopeQuery')) $('scopeQuery').value = snippet;
      await renderWorks();
      targetRow = main.querySelector(`[data-work="${escapeAttr(wid)}"]`)?.closest('tr');
    }
  }
  if(targetRow){
    targetRow.classList.remove('work-focus-row');
    void targetRow.offsetWidth;
    targetRow.classList.add('work-focus-row');
    targetRow.scrollIntoView({behavior:'smooth',block:'center'});
  }else{
    toast('已进入账号作品列表');
  }
}
async function copyPlainText(text, kind='链接'){
  const val=String(text||'').trim();
  if(!val){toast('暂无可复制内容');return;}
  try{
    if(navigator.clipboard&&navigator.clipboard.writeText){
      await navigator.clipboard.writeText(val);
    }else{
      const ta=document.createElement('textarea');ta.value=val;ta.style.position='fixed';ta.style.opacity='0';
      document.body.append(ta);ta.select();document.execCommand('copy');ta.remove();
    }
    toast(`已复制${kind}：${val.slice(0,48)}${val.length>48?'…':''}`);
  }catch{
    window.prompt(`请复制${kind}：`,val);
  }
}
function openVideoPreview(aid, wid, title, copyText){
  const dialog=$('videoPreviewDialog'), player=$('videoPreviewPlayer'), meta=$('videoPreviewMeta');
  if(!dialog||!player)return;
  $('videoPreviewTitle').textContent=title||'本地音视频预览';
  player.src=`/api/library/accounts/${encodeURIComponent(aid)}/works/${encodeURIComponent(wid)}/media`;
  if(meta)meta.textContent='本地流式播放（已解密原片）';
  $('videoPreviewReveal').onclick=()=>revealWorkMedia(aid,wid,$('videoPreviewReveal'));
  $('videoPreviewCopy').onclick=()=>copyPlainText(copyText||title,'视频口令');
  dialog.onclose=()=>{player.pause();player.removeAttribute('src');player.load();};
  if(!dialog.open)dialog.showModal();
  player.play().catch(()=>{});
}
let contentReaderTimer=null;
document.addEventListener('click',e=>{
  const readBtn=e.target.closest('[data-read-work]');
  if(readBtn){openWorkContent(readBtn.dataset.readAccount,readBtn.dataset.readWork);return;}
  const revealBtn=e.target.closest('[data-reveal-work]');
  if(revealBtn){revealWorkMedia(revealBtn.dataset.revealAccount,revealBtn.dataset.revealWork,revealBtn);return;}
  const previewBtn=e.target.closest('[data-preview-work]');
  if(previewBtn){openVideoPreview(previewBtn.dataset.previewAccount,previewBtn.dataset.previewWork,previewBtn.dataset.previewTitle||'',previewBtn.dataset.copyText||'');return;}
  const copyBtn=e.target.closest('[data-copy-text]');
  if(copyBtn){e.stopPropagation();copyPlainText(copyBtn.dataset.copyText,copyBtn.dataset.copyKind||'链接');return;}
  const jumpBtn=e.target.closest('[data-jump-account]');
  if(jumpBtn)jumpToJobScope(jumpBtn.dataset.jumpAccount,jumpBtn.dataset.jumpWork||'',jumpBtn.dataset.jumpTitle||'');
});
$('archiveDialog').addEventListener('close',()=>clearTimeout(contentReaderTimer));
async function exportSelectedContent(button){
  const aid=current,ids=[...selected];if(!aid||!ids.length)return;
  button.disabled=true;
  try{const result=await api(`library/accounts/${encodeURIComponent(aid)}/export`,'POST',{ids});toast(result.skipped?`已导出 ${result.count} 条含口播的笔记，${result.skipped} 条还没有口播未导出`:`已导出 ${result.count} 条到 Obsidian`);if(current===aid)await renderWorks({background:true});}
  catch(error){toast(error.message);}finally{button.disabled=false;}
}
async function processPendingLibrary(button){
  if(button.disabled)return;
  const targets=current?accountList.filter(a=>a.id===current):accountList.filter(a=>(!categoryFilter||a.category===categoryFilter)&&matchesAccountFilter(a));
  button.disabled=true;const original=button.textContent;button.textContent='正在加入队列…';
  let count=0;const failures=[];
  try{
    for(const a of targets){
      try{
        let result;
        try{result=await api(`library/accounts/${encodeURIComponent(a.id)}/process-pending`,'POST',{});}
        catch(err){if(String(err.message).includes('404'))result=await api(`library/accounts/${encodeURIComponent(a.id)}/build-transcripts`,'POST',{});else throw err;}
        count+=result.count||0;
      }
      catch(error){failures.push(`${a.name}：${error.message}`);}
    }
    toast((count?`已加入 ${count} 条待分析作品，后台将自动提取口播并识别带货。`:'没有待处理的作品，已完成和排队中的作品会自动跳过。')+(failures.length?` 提交失败：${failures.join('；')}`:''));
    refreshJobStatus();
  }finally{button.disabled=false;button.textContent=original;}
}
async function buildTranscriptLibrary(button){return processPendingLibrary(button);}
async function buildReviewLibrary(button){
  if(button.disabled)return;
  const targets=current?accountList.filter(a=>a.id===current):accountList.filter(a=>(!categoryFilter||a.category===categoryFilter)&&matchesAccountFilter(a));
  button.disabled=true;const original=button.textContent;button.textContent='正在加入队列…';
  let count=0;const failures=[];
  try{
    for(const a of targets){
      try{const result=await api(`library/accounts/${encodeURIComponent(a.id)}/build-reviews`,'POST',{});count+=result.count||0;}
      catch(error){failures.push(`${a.name}：${error.message}`);}
    }
    toast((count?`已加入 ${count} 条已保存文案，后台只识别带货并高亮原文。`:'没有需要识别的文案。未保存口播、已识别带货和排队中的作品会自动跳过。')+(failures.length?` 提交失败：${failures.join('；')}`:''));
    refreshJobStatus();
  }finally{button.disabled=false;button.textContent=original;}
}
function commerceLabel(review){
  return ({suspected:'AI 疑似带货',no_signal:'AI 未发现明显带货',uncertain:'AI 带货待复核',error:'AI 带货分析失败'})[review?.status]||'带货未分析';
}
async function testAnalysisConnection(button){
  button.disabled=true;
  const status=$('modelConnectionResult');
  if(status){status.className='cookie-test-result is-loading';status.textContent='正在测试模型连接…';}
  try{
    const keyVal=$('key')?.value.trim()||'';
    const result=await api('test_llm','POST',{
      provider:$('provider').value,
      model:$('model').value,
      base_url:$('baseUrl').value,
      ...(keyVal?{api_key:keyVal}:{})
    });
    if(result && result.ok){
      const needSave=(typeof isModelConfigDirty==='function' && isModelConfigDirty()) || Boolean(keyVal);
      if(needSave && typeof saveModelConfig==='function'){
        try{
          await saveModelConfig(null,{silentToast:true});
          if(status){status.className='cookie-test-result is-ok';status.textContent=`${result.msg||'连接成功'} · 配置已自动保存到本机`;}
          toast('模型连接成功，配置已自动保存到本机');
        }catch(saveErr){
          if(status){status.className='cookie-test-result is-ok';status.textContent=`${result.msg||'连接成功'}（自动保存失败：${saveErr.message}，请点「保存模型配置」）`;}
        }
      }else{
        if(status){status.className='cookie-test-result is-ok';status.textContent=result.msg||'连接成功';}
        window.VcaHealthSync?.refresh?.();
      }
    }else{
      if(status){status.className='cookie-test-result is-err';status.textContent=result?.msg||'连接测试失败';}
    }
  }catch(error){
    if(status){status.className='cookie-test-result is-err';status.textContent=error.message||'连接测试失败';}
  }finally{
    button.disabled=false;
  }
}
function commerceBadge(w){
  if(!w.has_transcript&&!w.has_analysis)return '';
  return `<span class="badge ${w.commerce?.suspected?'badge-commerce':''}" title="${esc(w.commerce?.reason||'尚未进行 AI 带货识别')}">${commerceLabel(w.commerce)}</span>`;
}
function highlightCommerce(content, commerce){
  if(!commerce?.excerpts?.length)return;
  const walker=document.createTreeWalker(content,NodeFilter.SHOW_TEXT),nodes=[];
  let node,inTranscript=false;
  while(node=walker.nextNode()){
    const heading=node.parentElement.closest('h2,h3,h4');
    if(heading){inTranscript=heading.textContent.trim()===(commerce.source==='title'?'原始发布文案':'口播逐字稿');continue;}
    if(inTranscript&&!node.parentElement.closest('button,script,style'))nodes.push(node);
  }
  // Track original offsets while ignoring layout whitespace introduced by the reader.
  const chars=[],positions=[];
  nodes.forEach((n,i)=>{for(let j=0;j<n.nodeValue.length;j++){if(!/\s/.test(n.nodeValue[j])){chars.push(n.nodeValue[j]);positions.push([i,j]);}}});
  const joined=chars.join(''),allRanges=nodes.map(()=>[]);
  for(const excerpt of commerce.excerpts){
    const needle=excerpt.replace(/\s/g,'');if(!needle)continue;
    let start=0,index;
    while((index=joined.indexOf(needle,start))!==-1){
      const [first,from]=positions[index],[last,to]=positions[index+needle.length-1];
      for(let i=first;i<=last;i++)allRanges[i].push([i===first?from:0,i===last?to+1:nodes[i].nodeValue.length]);
      start=index+needle.length;
    }
  }
  for(const [nodeIndex,textNode] of nodes.entries()){
    const text=textNode.nodeValue,ranges=allRanges[nodeIndex];
    ranges.sort((a,b)=>a[0]-b[0]);
    const merged=[];
    for(const range of ranges){const last=merged.at(-1);if(last&&range[0]<=last[1])last[1]=Math.max(last[1],range[1]);else merged.push([...range]);}
    if(!merged.length)continue;
    const fragment=document.createDocumentFragment();let offset=0;
    for(const [start,end] of merged){
      fragment.append(document.createTextNode(text.slice(offset,start)));
      const mark=document.createElement('mark');mark.className='commerce-highlight';mark.title='疑似带货线索';mark.textContent=text.slice(start,end);fragment.append(mark);offset=end;
    }
    fragment.append(document.createTextNode(text.slice(offset)));textNode.replaceWith(fragment);
  }
}
async function openWorkContent(aid,wid){
  clearTimeout(contentReaderTimer);
  const dialog=$('archiveDialog'),request=++archiveRequest,body=$('archiveBody'),content=$('archiveContent'),toggle=$('archiveTitleToggle');
  const kicker=dialog.querySelector('.archive-kicker');
  if(kicker)kicker.textContent='归档笔记';
  dialog.classList.remove('archive-title-expanded');toggle.classList.add('hidden');toggle.setAttribute('aria-expanded','false');toggle.textContent='展开标题';
  $('archiveTitle').textContent='正在读取项目文案…';$('archiveMeta').textContent='';$('archiveObsidian').classList.add('hidden');$('archiveUpdated').textContent='';$('archiveProgress').style.width='0';
  content.innerHTML='<div class="archive-loading"><span></span><p>正在读取项目数据库</p></div>';
  if(!dialog.open)dialog.showModal();
  const valid=()=>request===archiveRequest&&dialog.open;
  try{
    const url=`library/accounts/${encodeURIComponent(aid)}/works/${encodeURIComponent(wid)}/content`;
    const d=await api(url);if(!valid())return;
    $('archiveTitle').textContent=d.title;$('archiveTitle').title=d.title;
    $('archiveMeta').innerHTML=`<span>${esc(d.account)}</span><span>${platformName(d.platform)}</span><span>项目文案</span>`;
    toggle.classList.toggle('hidden',d.title.length<=34);
    $('archiveUpdated').textContent=d.updated?`项目保存于 ${d.updated.slice(0,19)}`:'已保存发布文案';
    if(d.path){$('archiveObsidian').href='obsidian://open?path='+encodeURIComponent(d.path);$('archiveObsidian').classList.remove('hidden');}
    const mediaButtons=d.has_media?`<button type="button" data-preview-media>▶ 播放视频</button><button type="button" data-reveal-media>定位音视频</button><button type="button" class="danger-text" data-delete-media>删除音视频${d.media_size?` (${formatBytes(d.media_size)})`:''}</button>`:'';
    const mediaLoc=d.media_path?`<p class="media-location-hint">本地音视频：<code>${esc(d.media_path)}</code></p>`:'';
    const hasTranscript=Boolean(d.transcript&&String(d.transcript).trim());
    const needsTranscript=Boolean(d.is_video&&!hasTranscript);
    const alreadyReviewed=Boolean(d.commerce?.status&&d.commerce.status!=='unreviewed'&&d.commerce.status!=='error');
    const actionLabel=needsTranscript?'获取逐字稿并识别带货':(alreadyReviewed?'重新识别带货':'识别带货');
    const copyText=hasTranscript?String(d.transcript).trim():String(d.title||'').trim();
    const copyBtn=`<button type="button" data-copy-work-content data-ui-icon="copy"${copyText?'':' disabled'}>一键复制文案</button>`;
    content.innerHTML=`<div class="project-content-actions"><button class="primary" data-smart-process data-analyze-content>${actionLabel}</button>${copyBtn}${mediaButtons}<button data-export-content>导出到 Obsidian</button></div>${mediaLoc}<p class="content-task-status" role="status"></p>`+(needsTranscript?'<p class="content-missing">尚未提取口播。点击上方「获取逐字稿并识别带货」自动提取并识别，下方发布文案可直接阅读。</p>':'')+renderArchiveMarkdown(d.content);
    decorateArchiveDocument(content);body.scrollTop=0;
    const status=content.querySelector('.content-task-status');
    const setStatus=value=>{
      status.textContent=value.processing?`${value.processing.status==='queued'?'已排队':value.processing.stage||'正在处理'} · 完成后自动显示`:value.error||'';
      content.querySelectorAll('[data-smart-process]').forEach(b=>b.disabled=!!value.processing);
    };
    setStatus(d);
    let watching=false;
    const watch=()=>{
      if(watching||!valid())return;watching=true;
      contentReaderTimer=setTimeout(async()=>{
        watching=false;if(!valid())return;
        try{const next=await api(url);if(!valid())return;setStatus(next);
          if(next.updated!==d.updated||(!next.processing&&d.processing)){renderWorks({background:true});openWorkContent(aid,wid);return;}
          if(next.processing)watch();
        }catch(error){if(valid()){status.textContent='状态暂时读取失败，正在重试…';watch();}}
      },2000);
    };
    const submit=async(mode,force=false)=>{
      status.textContent='正在提交…';content.querySelectorAll('[data-smart-process]').forEach(b=>b.disabled=true);
      try{await api(`library/accounts/${encodeURIComponent(aid)}/analyze`,'POST',{ids:[wid],mode,destination:'project',...(force?{force:true}:{})});if(valid()){status.textContent='已加入项目处理队列';watch();}refreshJobStatus();}
      catch(error){if(valid()){status.textContent=error.message;content.querySelectorAll('[data-smart-process]').forEach(b=>b.disabled=false);}}
    };
    highlightCommerce(content,d.commerce);
    const review=d.commerce;
    const ev=d.evidence||{};
    const sig=d.signals||{};
    const summary=document.createElement('div');summary.className='commerce-summary';
    const hardBadges=(ev.labels||[]).map(l=>`<span class="signal-pill is-proof">${esc(l)}</span>`).join('');
    const cueBadges=(ev.caption_cues||[]).map(l=>`<span class="badge">${esc(l)}</span>`).join('');
    const evLinks=(ev.links||[]).map(lk=>`<li><strong>${esc(lk.kind)}</strong>：${lk.url&&safeUrl(lk.url)?`<a href="${safeUrl(lk.url)}" target="_blank" rel="noopener noreferrer">${esc(lk.title||lk.url)}</a>`:esc(lk.title||'')}</li>`).join('');
    const sigBits=[
      sig.breakout_ratio>=1.5?`相对中位 ${sig.breakout_ratio}x`:'',
      sig.delta_likes_24h>0?`24h +${num(sig.delta_likes_24h)}`:'',
      sig.collect_ratio?`藏赞 ${(sig.collect_ratio*100).toFixed(1)}%`:'',
      sig.share_ratio?`转赞 ${(sig.share_ratio*100).toFixed(1)}%`:'',
    ].filter(Boolean).join(' · ');
    summary.innerHTML=`<strong>${commerceLabel(review)}</strong>${hardBadges}${cueBadges}${review?.product?`<span>推广产品：${esc(review.product)}</span>`:''}${review?.reason?`<p>${esc(review.reason)}</p>`:''}${evLinks?`<ul class="evidence-links">${evLinks}</ul>`:''}${sigBits?`<small class="evidence-signals">增长与互动信号：${esc(sigBits)}${(d.snapshots||[]).length?` · 已存 ${d.snapshots.length} 次快照`:''}</small>`:''}${review?.model?`<small>${esc(review.model)} · ${esc(review.reviewed_at||'')}</small>`:''}`;
    content.querySelector('.project-content-actions').after(summary);
    const processMode=needsTranscript?'smart':'text';
    content.querySelector('[data-smart-process]').textContent=actionLabel;
    content.querySelector('[data-smart-process]').onclick=()=>submit(processMode,alreadyReviewed);
    content.querySelector('[data-copy-work-content]')?.addEventListener('click',e=>{
      if(!copyText){toast('暂无可复制文案');return;}
      copyPlainText(copyText,hasTranscript?'口播文案':'发布文案');
      const btn=e.currentTarget;
      btn.textContent='✓ 已复制';
      setTimeout(()=>{if(btn.isConnected){btn.textContent='一键复制文案';if(window.UI?.refresh)window.UI.refresh();}},1800);
    });
    content.querySelector('[data-preview-media]')?.addEventListener('click',()=>openVideoPreview(aid,wid,d.title,`视频号【${d.account}】${d.title} (ID: ${wid})`));
    content.querySelector('[data-reveal-media]')?.addEventListener('click',e=>revealWorkMedia(aid,wid,e.currentTarget));
    content.querySelector('[data-delete-media]')?.addEventListener('click',async e=>{
      const btn=e.currentTarget;
      if(!await UI.confirm('删除此作品的本地音视频文件？\n\n已提取的逐字稿、带货识别结果和笔记都会保留。',{title:'删除单条音视频',accept:'确认删除',symbol:'trash'}))return;
      btn.disabled=true;
      try{
        const res=await api(`library/accounts/${encodeURIComponent(aid)}/works/${encodeURIComponent(wid)}/delete-media`,'POST',{});
        toast(res.deleted_files?`已删除音视频，释放 ${formatBytes(res.freed_bytes)}`:'音视频已清理');
        if(valid()){openWorkContent(aid,wid);renderWorks({background:true});}
      }catch(err){if(valid())status.textContent=err.message;btn.disabled=false;}
    });
    content.querySelector('[data-export-content]').onclick=async e=>{
      const button=e.currentTarget;button.disabled=true;
      try{await api(`library/accounts/${encodeURIComponent(aid)}/export`,'POST',{ids:[wid]});toast('已导出到 Obsidian');if(valid())openWorkContent(aid,wid);}
      catch(error){if(valid())status.textContent=error.message;}finally{button.disabled=false;}
    };
    if(d.processing)watch();
  }catch(error){if(valid())content.innerHTML=`<div class="archive-error"><h3>无法读取项目文案</h3><p>${esc(error.message)}</p></div>`;}
}

function collectorPlatformLabel(p){
  return {douyin:'抖音',bilibili:'B站',youtube:'YouTube'}[p]||platformName(p)||'链接';
}
function formatCollectorDuration(sec){
  const n=Math.round(Number(sec)||0);
  if(!n)return '';
  const m=Math.floor(n/60),s=n%60;
  return m?(s?`${m} 分 ${s} 秒`:`${m} 分`):`${s} 秒`;
}
async function revealCollectorFile(cid,btn){
  if(btn)btn.disabled=true;
  try{
    const r=await fetch(`/api/collector/items/${encodeURIComponent(cid)}/reveal`,{method:'POST'});
    const d=await r.json().catch(()=>({}));
    if(!r.ok||d.ok===false)throw Error(d.msg||d.error||'没有定位到本地文件');
    toast('已在文件资源管理器中定位');
  }catch(e){toast(e.message);}
  finally{if(btn)btn.disabled=false;}
}
window.openCollectorVideo=function(item){
  const cid=typeof item==='string'?item:(item?.id||'');
  if(!cid)return;
  const dialog=$('videoPreviewDialog'),player=$('videoPreviewPlayer'),meta=$('videoPreviewMeta');
  if(!dialog||!player)return;
  const rawTitle=String(item?.title||'本地音视频预览');
  const displayTitle=rawTitle.split(/\s*#/)[0].trim()||rawTitle;
  $('videoPreviewTitle').textContent=displayTitle;
  player.src=`/api/collector/items/${encodeURIComponent(cid)}/media`;
  if(meta)meta.textContent=`${collectorPlatformLabel(item?.platform)} · 单条采集本地原片`;
  $('videoPreviewReveal').onclick=()=>revealCollectorFile(cid,$('videoPreviewReveal'));
  $('videoPreviewCopy').onclick=()=>copyPlainText(item?.url||rawTitle,item?.url?'原视频链接':'标题');
  dialog.onclose=()=>{player.pause();player.removeAttribute('src');player.load();};
  if(!dialog.open)dialog.showModal();
  player.play().catch(()=>{});
};
window.openCollectorContent=async function(item){
  const cid=typeof item==='string'?item:(item?.id||'');
  if(!cid)return;
  clearTimeout(contentReaderTimer);
  const dialog=$('archiveDialog'),request=++archiveRequest,body=$('archiveBody'),content=$('archiveContent'),toggle=$('archiveTitleToggle');
  const kicker=dialog.querySelector('.archive-kicker');
  if(kicker)kicker.textContent='单条采集文案';
  dialog.classList.remove('archive-title-expanded');toggle.classList.add('hidden');toggle.setAttribute('aria-expanded','false');toggle.textContent='展开标题';
  $('archiveTitle').textContent='正在读取采集文案…';$('archiveMeta').textContent='';$('archiveObsidian').classList.add('hidden');$('archiveUpdated').textContent='';$('archiveProgress').style.width='0';
  content.innerHTML='<div class="archive-loading"><span></span><p>正在读取本地口播逐字稿</p></div>';
  if(!dialog.open)dialog.showModal();
  const valid=()=>request===archiveRequest&&dialog.open;
  try{
    const r=await fetch(`/api/collector/items/${encodeURIComponent(cid)}/transcript`);
    const d=await r.json().catch(()=>({}));
    if(!valid())return;
    if(!r.ok||d.ok===false)throw Error(d.msg||d.error||'暂时没有可阅读的文案');
    const rawTitle=String(d.title||item?.title||d.url||'未命名视频');
    const displayTitle=rawTitle.split(/\s*#/)[0].trim()||rawTitle;
    const plat=d.platform||item?.platform||'';
    const durationText=formatCollectorDuration(d.duration||item?.duration);
    const linesCount=Number(d.lines||item?.lines||0);
    const hasMedia=d.has_media!=null?Boolean(d.has_media):Boolean(item?.has_media);
    const hasFolder=d.has_folder!=null?Boolean(d.has_folder):Boolean(item?.folder||hasMedia);
    const sourceLabel=d.source||'本地 SenseVoice（coli）';
    const created=d.created||item?.created||'';
    const videoUrl=safeUrl(d.url||item?.url||'');
    $('archiveTitle').textContent=displayTitle;$('archiveTitle').title=rawTitle;
    $('archiveMeta').innerHTML=[
      `<span>${esc(collectorPlatformLabel(plat))}</span>`,
      durationText?`<span>时长 ${esc(durationText)}</span>`:'',
      linesCount?`<span>口播 ${linesCount} 条</span>`:'',
      '<span>单条采集</span>',
    ].filter(Boolean).join('');
    toggle.classList.toggle('hidden',displayTitle.length<=34);
    $('archiveUpdated').textContent=created?`采集于 ${String(created).slice(0,19)}`:'已保存在本地采集库';
    const transcriptText=String(d.text||'').trim();
    const mdParts=[
      '### 原始发布文案',
      '',
      rawTitle,
      '',
      '### 口播逐字稿',
      '',
      `来源：${sourceLabel}`,
      '',
      transcriptText||'（暂无口播正文）',
    ];
    const actionsHtml=`<div class="project-content-actions">
      <button type="button" class="primary" data-col-copy-text data-ui-icon="copy">复制口播全文</button>
      ${hasMedia?'<button type="button" data-col-play data-ui-icon="play">播放视频</button>':''}
      ${hasFolder?'<button type="button" data-col-reveal data-ui-icon="folder">定位文件</button>':''}
      ${videoUrl?`<button type="button" data-col-open-url data-ui-icon="external">打开原视频</button>`:''}
    </div>`;
    content.innerHTML=actionsHtml+renderArchiveMarkdown(mdParts.join('\n'));
    decorateArchiveDocument(content);
    body.scrollTop=0;
    if(window.UI?.refresh)window.UI.refresh();
    content.querySelector('[data-col-copy-text]')?.addEventListener('click',()=>copyPlainText(transcriptText||rawTitle,'口播全文'));
    content.querySelector('[data-col-play]')?.addEventListener('click',()=>window.openCollectorVideo({id:cid,title:rawTitle,platform:plat,url:d.url||item?.url||''}));
    content.querySelector('[data-col-reveal]')?.addEventListener('click',e=>revealCollectorFile(cid,e.currentTarget));
    content.querySelector('[data-col-open-url]')?.addEventListener('click',()=>window.open(d.url||item?.url,'_blank','noopener,noreferrer'));
  }catch(error){
    if(valid()){
      $('archiveTitle').textContent='无法读取采集文案';
      content.innerHTML=`<div class="archive-error"><h3>没有读取到口播文案</h3><p>${esc(error.message)}</p></div>`;
    }
  }
};

// ---------- Merge WeChat Channels SPH short-link ingest into "添加对标账号 -> 视频号" ----------
const SPH_URL_MATCH_RE=/https:\/\/(?:weixin\.qq\.com\/sph\/[A-Za-z0-9_-]+|channels\.weixin\.qq\.com\/finder-preview\/pages\/sph\?[^\s"'<>]+)/gi;
let wxAddMode='search';
function countSphUrls(text){
  const m=String(text||'').match(SPH_URL_MATCH_RE);
  return m?new Set(m).size:0;
}
function ensureWxDualField(){
  const wxField=$('wxField');
  if(!wxField||wxField.dataset.dualReady==='1')return;
  wxField.dataset.dualReady='1';
  const searchPane=document.createElement('div');
  searchPane.id='wxSearchPane';
  while(wxField.firstChild)searchPane.append(wxField.firstChild);

  const switcher=document.createElement('div');
  switcher.className='platform-filters wx-add-switcher';
  switcher.setAttribute('role','tablist');
  switcher.setAttribute('aria-label','视频号添加方式');
  switcher.innerHTML='<button type="button" role="tab" data-wx-mode="search" aria-selected="true" class="primary">按名称搜索</button><button type="button" role="tab" data-wx-mode="links" aria-selected="false">通过短链入库</button>';

  const linkPane=document.createElement('div');
  linkPane.id='wxLinkPane';
  linkPane.className='hidden';
  linkPane.innerHTML=`
    <div class="wx-sph-head"><label for="wxSphLinks">手机转发链接 / 短链</label><span id="wxSphCount" class="badge">已识别 0 条短链</span></div>
    <textarea id="wxSphLinks" rows="4" placeholder="粘贴手机微信复制的转发文本或视频号短链（https://weixin.qq.com/sph/xxxx，支持批量最多 50 条），自动识别归属账号并收入作品库"></textarea>
    <div class="wx-sph-opts">
      <label class="intel-inline-check"><input type="checkbox" id="wxSphEnrich" checked><span>补全挂车/公众号证据</span></label>
      <label class="intel-inline-check"><input type="checkbox" id="wxSphAutoAnalyze"><span>入库后自动转写并识别带货</span></label>
    </div>
    <small>无需先搜账号：系统会自动解析原视频作者并建号/归并，同时记录快照与挂车实锤。</small>`;

  wxField.append(switcher,searchPane,linkPane);
  switcher.querySelectorAll('[data-wx-mode]').forEach(btn=>{
    btn.onclick=()=>setWxAddMode(btn.dataset.wxMode);
  });
  linkPane.querySelector('#wxSphLinks').oninput=e=>{
    $('wxSphCount').textContent=`已识别 ${countSphUrls(e.target.value)} 条短链`;
  };
}
function setWxAddMode(mode){
  ensureWxDualField();
  wxAddMode=mode==='links'?'links':'search';
  const isWx=!editId&&$('platform')?.value==='channels';
  const useLinks=isWx&&wxAddMode==='links';
  const wxField=$('wxField');
  wxField?.querySelectorAll('[data-wx-mode]').forEach(btn=>{
    const active=btn.dataset.wxMode===wxAddMode;
    btn.classList.toggle('primary',active);
    btn.setAttribute('aria-selected',String(active));
  });
  $('wxSearchPane')?.classList.toggle('hidden',useLinks);
  $('wxLinkPane')?.classList.toggle('hidden',!useLinks);
  const nameInput=$('accountName'), nameLabel=$('accountForm')?.querySelector('label[for="accountName"]');
  if(nameInput){
    nameInput.required=!useLinks&&($('platform')?.value!=='douyin'||!!editId);
    nameInput.classList.toggle('hidden',useLinks);
  }
  if(nameLabel)nameLabel.classList.toggle('hidden',useLinks);
  $('initialSyncField')?.classList.toggle('hidden',!!editId||useLinks);
  const submitBtn=$('accountForm')?.querySelector('button[type="submit"]');
  if(submitBtn)submitBtn.textContent=useLinks?'解析链接并入库':'保存账号';
  $('formError')?.classList.add('hidden');
}
const prevPlatformChanged=platformChanged;
platformChanged=function(){
  prevPlatformChanged();
  if($('platform').value!=='channels')wxAddMode='search';
  else if($('addDialog')?.open)updateWxConnection({ start: 'auto' });
  setWxAddMode(wxAddMode);
};
const prevOpenAdd=openAdd;
openAdd=function(id){
  wxAddMode='search';
  prevOpenAdd(id);
  if($('wxSphLinks'))$('wxSphLinks').value='';
  if($('wxSphCount'))$('wxSphCount').textContent='已识别 0 条短链';
  setWxAddMode('search');
};
window.openWxLinkIngest=function(){
  openAdd();
  $('platform').value='channels';
  platformChanged();
  setWxAddMode('links');
  $('wxSphLinks')?.focus();
};
const prevSearchWx=searchWx;
searchWx=async function(){
  const kw=$('keyword')?.value||'';
  if(countSphUrls(kw)>0){
    setWxAddMode('links');
    if($('wxSphLinks'))$('wxSphLinks').value=kw;
    if($('wxSphCount'))$('wxSphCount').textContent=`已识别 ${countSphUrls(kw)} 条短链`;
    toast('已自动识别视频号短链，点下方「解析链接并入库」即可');
    return;
  }
  return prevSearchWx();
};
const prevAccountSubmit=$('accountForm').onsubmit;
$('accountForm').onsubmit=async e=>{
  if(!editId&&$('platform').value==='channels'&&wxAddMode==='links'){
    e.preventDefault();
    const b=e.submitter;
    const text=$('wxSphLinks')?.value||'';
    if(!countSphUrls(text)){
      $('formError').textContent='请粘贴至少一条有效的微信视频号短链（例如 https://weixin.qq.com/sph/xxxx）';
      $('formError').classList.remove('hidden');
      return;
    }
    b.disabled=true;b.textContent='解析入库中…';
    $('formError').classList.add('hidden');
    try{
      const res=await api('channels/ingest-sph','POST',{
        text,
        category:$('category').value.trim()||'手机随手收',
        enrich_profile:$('wxSphEnrich')?.checked!==false,
        auto_analyze:!!$('wxSphAutoAnalyze')?.checked,
      });
      if(!res.ingested_count&&res.failed?.length){
        $('formError').textContent=res.failed[0].error||'短链解析失败';
        $('formError').classList.remove('hidden');
        return;
      }
      $('addDialog').close();
      await loadAccounts();
      const firstId=res.ingested?.[0]?.account_id;
      if(firstId)await openAccount(firstId);else renderAccountRail();
      toast(`解析完成：成功入库 ${res.ingested_count} 条${res.failed_count?`，失败 ${res.failed_count} 条`:''}${(res.queued_jobs||[]).length?'，已加入分析队列':''}`);
    }catch(err){
      $('formError').textContent=err.message;
      $('formError').classList.remove('hidden');
    }finally{
      b.disabled=false;
      b.textContent=wxAddMode==='links'?'解析链接并入库':'保存账号';
    }
    return;
  }
  return prevAccountSubmit(e);
};

/* ==================== Unified Desktop Titlebar & Frameless Window Bridge ==================== */
(() => {
  const titlebar = document.getElementById('appTitlebar');
  if (!titlebar) return;

  const navToggle = document.getElementById('titlebarNavToggle');
  if (navToggle) {
    navToggle.onclick = () => {
      railState.navigationClosed = !railState.navigationClosed;
      applyRails();
      saveRails();
      navToggle.setAttribute('aria-pressed', String(!!railState.navigationClosed));
    };
    navToggle.setAttribute('aria-pressed', String(!!railState.navigationClosed));
  }

  const updateMaxUI = (isMax) => {
    const maxed = !!isMax;
    document.documentElement.classList.toggle('is-maximized', maxed);
    const maxBtn = titlebar.querySelector('[data-win-action="maximize"]');
    if (!maxBtn) return;
    maxBtn.querySelector('.icon-max')?.classList.toggle('hidden', maxed);
    maxBtn.querySelector('.icon-restore')?.classList.toggle('hidden', !maxed);
    maxBtn.title = maxed ? '还原窗口' : '最大化';
    maxBtn.setAttribute('aria-label', maxBtn.title);
  };
  window.__vcaDesktopState = (state) => {
    if (state && typeof state.maximized === 'boolean') updateMaxUI(state.maximized);
  };

  const INTERACTIVE_SEL = 'button, a, input, select, textarea, label, [role="button"], .select-trigger, .win-controls, .platform-filters, .refresh-split';

  const bindDesktopApi = () => {
    const apiBridge = window.pywebview?.api;
    if (!apiBridge?.start_drag) return false;
    document.documentElement.classList.add('is-desktop-app');
    try {
      const theme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
      apiBridge.set_theme?.(theme);
    } catch {}
    try {
      Promise.resolve(apiBridge.is_maximized?.()).then(v => updateMaxUI(!!v)).catch(() => {});
    } catch {}
    return true;
  };

  titlebar.querySelectorAll('[data-win-action]').forEach(btn => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      const apiBridge = window.pywebview?.api;
      if (!apiBridge) return;
      const act = btn.dataset.winAction;
      if (act === 'minimize') apiBridge.minimize?.();
      else if (act === 'maximize') {
        try {
          const res = await apiBridge.toggle_maximize?.();
          if (typeof res === 'boolean') updateMaxUI(res);
        } catch {}
      } else if (act === 'close') apiBridge.close?.();
    };
  });

  titlebar.addEventListener('mousedown', (e) => {
    if (e.button !== 0 || e.detail !== 1) return;
    if (e.target.closest(INTERACTIVE_SEL)) return;
    const apiBridge = window.pywebview?.api;
    if (!apiBridge?.start_drag) return;
    e.preventDefault();
    apiBridge.start_drag();
  });

  titlebar.addEventListener('dblclick', async (e) => {
    if (e.target.closest(INTERACTIVE_SEL)) return;
    const apiBridge = window.pywebview?.api;
    if (!apiBridge?.toggle_maximize) return;
    try {
      const res = await apiBridge.toggle_maximize();
      if (typeof res === 'boolean') updateMaxUI(res);
    } catch {}
  });

  document.querySelectorAll('.win-resize-edge[data-resize]').forEach(edge => {
    edge.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      if (document.documentElement.classList.contains('is-maximized')) return;
      const apiBridge = window.pywebview?.api;
      if (!apiBridge?.start_resize) return;
      e.preventDefault();
      apiBridge.start_resize(edge.dataset.resize);
    });
  });

  if (!bindDesktopApi()) {
    window.addEventListener('pywebviewready', () => bindDesktopApi(), { once: true });
  }
})();
