/* Small shared UI layer. Original form controls remain the source of truth. */
(() => {
  const isPopoverOpen=el=>{try{return el.matches(':popover-open')}catch(e){return el.__vhOpen===true}};
  const paths = {
    accounts:'<rect x="3" y="3" width="5" height="5" rx="1.3"/><rect x="12" y="3" width="5" height="5" rx="1.3"/><rect x="3" y="12" width="5" height="5" rx="1.3"/><rect x="12" y="12" width="5" height="5" rx="1.3"/>',
    tasks:'<path d="M5 3h10a1 1 0 0 1 1 1v13H4V4a1 1 0 0 1 1-1Z"/><path d="m7 8 1 1 2-2m2 1h1m-6 5h6"/>',
    link:'<path d="m8 12 4-4m-5 3-1 1a3 3 0 0 0 4 4l2-2m-4-8 2-2a3 3 0 0 1 4 4l-1 1"/>',
    settings:'<path d="M4 5h12M4 10h12M4 15h12"/><circle cx="7" cy="5" r="2" fill="var(--surface,#111)"/><circle cx="13" cy="10" r="2" fill="var(--surface,#111)"/><circle cx="8" cy="15" r="2" fill="var(--surface,#111)"/>',
    plus:'<path d="M10 4v12M4 10h12"/>', refresh:'<path d="M16 8a6 6 0 0 0-10-3L3 8m0-4v4h4m-3 4a6 6 0 0 0 10 3l3-3m0 4v-4h-4"/>',
    trash:'<path d="M3 5h14M7 5V3h6v2M5 5l1 12h8l1-12M8 8v6m4-6v6"/>',
    edit:'<path d="m12 4 4 4M4 16l4-1L17 6l-3-3-9 9-1 4ZM11 17h6"/>',
    chevron:'<path d="m6 8 4 4 4-4"/>', back:'<path d="m11 5-5 5 5 5M6 10h10"/>',
    next:'<path d="m8 5 5 5-5 5"/>', close:'<path d="m5 5 10 10M15 5 5 15"/>',
    check:'<path d="m4 10 4 4 8-8"/>', search:'<circle cx="8.5" cy="8.5" r="5"/><path d="m12 12 4.5 4.5"/>',
    save:'<path d="M4 3h10l3 3v11H3V3h1Zm2 0v5h7V3M6 17v-6h8v6"/>',
    arrow:'<path d="M4 10h12m-5-5 5 5-5 5"/>', book:'<path d="M10 5c-2-2-5-2-7-1v12c2-1 5-1 7 1 2-2 5-2 7-1V4c-2-1-5-1-7 1Zm0 0v12"/>',
    copy:'<rect x="7" y="7" width="10" height="10" rx="2"/><path d="M13 7V3H3v10h4"/>',
    info:'<circle cx="10" cy="10" r="7"/><path d="M10 9v5m0-8v.1"/>',
    play:'<path d="m7 4 9 6-9 6V4Z"/>', audio:'<rect x="7" y="2" width="6" height="10" rx="3"/><path d="M4 9a6 6 0 0 0 12 0m-6 6v3m-3 0h6"/>',
    download:'<path d="M10 3v10m-4-4 4 4 4-4M3 14v3h14v-3"/>',
    external:'<path d="M11 3h6v6m0-6-9 9M8 4H3v13h13v-5"/>',
    radar:'<circle cx="10" cy="10" r="7.2"/><circle cx="10" cy="10" r="4.1"/><circle cx="10" cy="10" r="1.2" fill="currentColor" stroke="none"/><path d="M10 10 15.2 4.8"/>',
    trending:'<path d="M3 14.5 8 9.5l3.2 3.2L17 6.5"/><path d="M12.5 6.5H17V11"/>',
    flame:'<path d="M10.8 2.8c.4 2.4-1.3 3.8-2.3 5-1.1 1.3-1.8 2.6-1.8 4.2a3.8 3.8 0 0 0 7.6 0c0-2.1-1.2-3.8-2.3-5.2-.2 1.1-.8 1.8-1.5 2 .7-1.7.9-3.9.3-6Z"/>',
    bolt:'<path d="M11.2 2.5 4.8 11h4.6l-.7 6.5 6.5-8.5h-4.6l.6-6.5Z"/>',
    star:'<path d="m10 3 2.1 4.3 4.7.7-3.4 3.3.8 4.7L10 13.8 5.8 16l.8-4.7-3.4-3.3 4.7-.7L10 3Z"/>',
    locate:'<circle cx="10" cy="10" r="5.5"/><path d="M10 2.5v2.2M10 15.3v2.2M2.5 10h2.2M15.3 10h2.2"/><circle cx="10" cy="10" r="1.3" fill="currentColor" stroke="none"/>',
    sparkle:'<path d="M10 2.8 11.7 7.8 16.8 9.5 11.7 11.2 10 16.2 8.3 11.2 3.2 9.5 8.3 7.8 10 2.8Z"/>',
    chart:'<path d="M3.5 16.5h13M6 16.5V11m4 5.5V6.5m4 10V9"/>',
    bag:'<path d="M5 7h10l1 10H4L5 7Z"/><path d="M7.5 7V5.5a2.5 2.5 0 0 1 5 0V7"/>',
    calendar:'<rect x="3" y="4.5" width="14" height="12.5" rx="2"/><path d="M6.5 2.8v3M13.5 2.8v3M3 8.5h14"/>',
    cpu:'<rect x="6" y="6" width="8" height="8" rx="1.5"/><path d="M8 2.8V6M12 2.8V6M8 14v3.2M12 14v3.2M2.8 8H6M2.8 12H6M14 8h3.2M14 12h3.2"/>',
    folder:'<path d="M3 5.5a1.5 1.5 0 0 1 1.5-1.5h3.7l1.6 1.8h5.7A1.5 1.5 0 0 1 17 7.3v7.2a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5v-9Z"/>',
    camera:'<rect x="3" y="5.5" width="14" height="10.5" rx="2"/><circle cx="10" cy="10.8" r="2.7"/><path d="M7.2 5.5 8.2 3.8h3.6l1 1.7"/>'
  };
  function icon(name) { return `<svg class="icon" viewBox="0 0 20 20" aria-hidden="true" focusable="false">${paths[name]||paths.info}</svg>`; }
  const ids={navAccounts:'accounts',navIntel:'radar',navJobs:'tasks',navCollector:'link',analyzeButton:'sparkle',deleteSelected:'trash',prev:'back',next:'next',saveDouyinCookie:'save',saveCfg:'save',testCfg:'link',go:'play',refreshLibs:'refresh',loadFailedBtn:'download',retryAllBtn:'refresh',copyBtn:'copy',copyBtn2:'copy',seedSnapshotsBtn:'camera',runRadarNow:'play',enableStarredRadar:'star',discoverSearchBtn:'search',copyMcpConfigBtn:'copy'};
  const labels=[[/^(＋\s*)?添加/,'plus'],[/^(↻\s*)?刷新|正在刷新|正在同步/,'refresh'],[/^编辑/,'edit'],[/^删除|^清理音视频/,'trash'],[/^连接与设置|^设置$/,'settings'],[/^保存/,'save'],[/^搜索$|^搜视频号/,'search'],[/^检查.*连接|^测试连接/,'link'],[/^单条采集/,'link'],[/^继续选择|^选择作品/,'accounts'],[/^原视频链接/,'external'],[/^清空$/,'close'],[/^查看文案$/,'book'],[/^定位列表$/,'locate'],[/^定位(文件|音视频)$/,'folder'],[/^复制(口令|链接|信息| MCP)/,'copy'],[/^单检$/,'refresh'],[/^导出到/,'download'],[/^处理待分析/,'sparkle'],[/^补全挂车/,'bolt']];
  function decorate(root) {
    root.querySelectorAll('[data-icon]').forEach(el=>{if(!el.querySelector('svg'))el.innerHTML=icon(el.dataset.icon)});
    root.querySelectorAll('button').forEach(el=>{
      if(el.matches('.select-trigger,.select-menu button')||el.querySelector(':scope > .icon'))return;
      const label=el.textContent.trim();
      const name=el.dataset.uiIcon||ids[el.id]||(el.getAttribute('aria-label')==='关闭'?'close':labels.find(([re])=>re.test(label))?.[1]);
      if(!name)return;
      if(/^[＋↻×]/.test(label))el.textContent=label.replace(/^[＋↻×]\s*/,'');
      el.insertAdjacentHTML('afterbegin',icon(name));
    });
    root.querySelectorAll('.settings h2').forEach(el=>{if(!el.querySelector('svg'))el.insertAdjacentHTML('afterbegin',icon(el.textContent.includes('知识库')?'book':el.textContent.includes('模型')?'settings':el.textContent.includes('MCP')?'cpu':'link'))});
  }
  let floatTip=null, tipTarget=null;
  function ensureFloatTip(){
    if(!floatTip){
      floatTip=document.createElement('div');
      floatTip.id='vcaFloatTip';
      floatTip.className='vca-float-tip';
      floatTip.setAttribute('role','tooltip');
      document.body.append(floatTip);
    }
    return floatTip;
  }
  function positionFloatTip(el){
    if(!el||!el.isConnected)return;
    const text=el.getAttribute('data-tip');
    if(!text){hideFloatTip();return;}
    const tip=ensureFloatTip();
    tip.textContent=text;
    tip.classList.add('is-visible');
    const r=el.getBoundingClientRect();
    const tw=tip.offsetWidth||220, th=tip.offsetHeight||36, pad=12;
    let left=r.left+r.width/2-tw/2;
    left=Math.max(pad,Math.min(left,window.innerWidth-tw-pad));
    let top=r.top-th-8;
    if(top<pad)top=Math.min(window.innerHeight-th-pad,r.bottom+8);
    tip.style.left=`${Math.round(left)}px`;
    tip.style.top=`${Math.round(top)}px`;
  }
  function hideFloatTip(){
    tipTarget=null;
    if(floatTip)floatTip.classList.remove('is-visible');
  }
  document.addEventListener('mouseover',e=>{
    const el=e.target.closest?.('.has-tip[data-tip]');
    if(el){tipTarget=el;positionFloatTip(el);}
    else if(tipTarget){hideFloatTip();}
  },true);
  document.addEventListener('focusin',e=>{
    const el=e.target.closest?.('.has-tip[data-tip]');
    if(el){tipTarget=el;positionFloatTip(el);}
  },true);
  document.addEventListener('focusout',e=>{
    if(tipTarget&&e.target.closest?.('.has-tip[data-tip]')===tipTarget)hideFloatTip();
  },true);
  window.addEventListener('scroll',()=>{if(tipTarget)hideFloatTip();},true);
  window.addEventListener('resize',()=>{if(tipTarget)hideFloatTip();});
  const selects=new Map(), suggestions=new Map(), roots=new Set();
  let sequence=0, scheduled=false, openMenu=null, openAnchor=null;
  function upgradeSelect(select) {
    if(!HTMLElement.prototype.showPopover||select.multiple)return;
    if(selects.has(select)){selects.get(select).sync();return}
    const shell=document.createElement('span');shell.className='select-shell';
    select.before(shell);shell.append(select);select.classList.add('native-select');select.tabIndex=-1;select.setAttribute('aria-hidden','true');
    const trigger=document.createElement('button');trigger.type='button';trigger.className='select-trigger';trigger.id=`select-trigger-${++sequence}`;
    trigger.setAttribute('role','combobox');trigger.setAttribute('aria-haspopup','listbox');trigger.setAttribute('aria-expanded','false');
    shell.append(trigger);
    const menu=document.createElement('div');menu.className='select-menu';menu.id=`select-menu-${sequence}`;menu.popover='auto';menu.setAttribute('role','listbox');
    trigger.setAttribute('aria-controls',menu.id);
    (select.closest('dialog')||document.body).append(menu);
    let signature='';
    function sync(){
      const label=select.getAttribute('aria-label')||select.labels?.[0]?.textContent.trim()||select.id;
      const value=select.selectedOptions[0]?.textContent||'请选择';
      const next=JSON.stringify([label,value,select.disabled]);
      if(next===signature)return;signature=next;
      trigger.replaceChildren();const text=document.createElement('span');text.className='select-value';text.textContent=value;trigger.append(text);trigger.insertAdjacentHTML('beforeend',icon('chevron'));
      trigger.setAttribute('aria-label',label);menu.setAttribute('aria-label',label);
      if(trigger.disabled!==select.disabled)trigger.disabled=select.disabled;
    }
    function hide(focus=false){if(isPopoverOpen(menu))menu.hidePopover();menu.__vhOpen=false;if(focus&&trigger.isConnected)trigger.focus()}
    function show(){
      if(trigger.disabled)return;
      if(openMenu&&openMenu!==menu)openMenu.hidePopover();
      menu.replaceChildren();
      [...select.options].forEach(option=>{
        const item=document.createElement('button');item.type='button';item.setAttribute('role','option');item.setAttribute('aria-selected',String(option.selected));item.disabled=option.disabled;
        const text=document.createElement('span');text.textContent=option.textContent;item.append(text);if(option.selected)item.insertAdjacentHTML('beforeend',icon('check'));
        item.onclick=()=>{select.value=option.value;select.dispatchEvent(new Event('input',{bubbles:true}));select.dispatchEvent(new Event('change',{bubbles:true}));sync();hide(true)};
        menu.append(item);
      });
      menu.showPopover();menu.__vhOpen=true;openMenu=menu;trigger.setAttribute('aria-expanded','true');
      const r=trigger.getBoundingClientRect();openAnchor={element:trigger,left:r.left,top:r.top};
      const width=Math.min(Math.max(r.width,190),innerWidth-24);
      menu.style.width=`${width}px`;menu.style.left=`${Math.max(12,Math.min(r.left,innerWidth-width-12))}px`;
      const height=menu.getBoundingClientRect().height;
      menu.style.top=`${r.bottom+height+8>innerHeight?Math.max(12,r.top-height-6):r.bottom+6}px`;
      (menu.querySelector('[aria-selected=true]:not(:disabled)')||menu.querySelector('button:not(:disabled)'))?.focus({preventScroll:true});
    }
    let wasOpenOnPointerDown=false;
    trigger.onpointerdown=()=>{wasOpenOnPointerDown=isPopoverOpen(menu)};
    trigger.onclick=()=>{if(wasOpenOnPointerDown){wasOpenOnPointerDown=false;hide();return}isPopoverOpen(menu)?hide():show()};
    trigger.onkeydown=e=>{if(e.key==='Enter'||e.key===' ')wasOpenOnPointerDown=isPopoverOpen(menu);if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){e.preventDefault();show();const items=[...menu.querySelectorAll('button:not(:disabled)')];if(e.key==='Home')items[0]?.focus();if(e.key==='End')items.at(-1)?.focus()}};
    menu.onkeydown=e=>{
      if(e.key==='Escape'){e.preventDefault();hide(true);return}
      if(e.key==='Tab'){hide();return}
      const items=[...menu.querySelectorAll('button:not(:disabled)')], index=items.indexOf(document.activeElement);
      if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){
        e.preventDefault();const next=e.key==='Home'?0:e.key==='End'?items.length-1:(index+(e.key==='ArrowDown'?1:-1)+items.length)%items.length;items[next]?.focus();
      }
    };
    menu.addEventListener('toggle',()=>{if(!isPopoverOpen(menu)){menu.__vhOpen=false;trigger.setAttribute('aria-expanded','false');if(openMenu===menu)openMenu=null}});
    select.addEventListener('change',sync);select.form?.addEventListener('reset',()=>queueMicrotask(sync));
    select.labels?.forEach(label=>label.addEventListener('click',e=>{e.preventDefault();trigger.focus()}));
    selects.set(select,{sync,menu,shell});sync();
  }
  function refresh(){
    scheduled=false;
    for(const [select,entry] of selects)if(!select.isConnected){entry.menu.remove();selects.delete(select)}
    for(const [input,menu] of suggestions)if(!input.isConnected){menu.remove();suggestions.delete(input)}
    for(const root of roots){decorate(root);root.querySelectorAll('select').forEach(upgradeSelect);root.querySelectorAll('input[list]').forEach(upgradeSuggestions)}
  }
  function upgradeSuggestions(input){
    if(!HTMLElement.prototype.showPopover||suggestions.has(input))return;
    const list=input.list;if(!list)return;
    input.removeAttribute('list');input.setAttribute('role','combobox');input.setAttribute('aria-autocomplete','list');input.setAttribute('aria-expanded','false');
    const menu=document.createElement('div');menu.className='select-menu';menu.popover='auto';menu.id=`suggestions-${++sequence}`;menu.setAttribute('role','listbox');menu.setAttribute('aria-label',input.getAttribute('aria-label')||input.labels?.[0]?.textContent.trim()||'建议');input.setAttribute('aria-controls',menu.id);
    (input.closest('dialog')||document.body).append(menu);suggestions.set(input,menu);
    function hide(){if(isPopoverOpen(menu))menu.hidePopover();menu.__vhOpen=false}
    function show(){
      const values=[...new Set([...list.options].map(o=>o.value))].filter(v=>v.toLowerCase().includes(input.value.toLowerCase())).slice(0,30);
      if(!values.length){hide();return}
      if(openMenu&&openMenu!==menu)openMenu.hidePopover();
      menu.replaceChildren();values.forEach(value=>{const option=document.createElement('button');option.type='button';option.setAttribute('role','option');option.setAttribute('aria-selected',String(value===input.value));option.textContent=value;option.onclick=()=>{input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));hide();input.focus()};menu.append(option)});
      if(!isPopoverOpen(menu))menu.showPopover();menu.__vhOpen=true;openMenu=menu;input.setAttribute('aria-expanded','true');
      const r=input.getBoundingClientRect();openAnchor={element:input,left:r.left,top:r.top};const width=Math.min(Math.max(r.width,190),innerWidth-24);menu.style.width=`${width}px`;menu.style.left=`${Math.max(12,Math.min(r.left,innerWidth-width-12))}px`;const height=menu.getBoundingClientRect().height;menu.style.top=`${r.bottom+height+8>innerHeight?Math.max(12,r.top-height-6):r.bottom+6}px`;
    }
    input.addEventListener('input',show);input.addEventListener('click',show);
    input.addEventListener('keydown',e=>{if(e.key==='ArrowDown'){e.preventDefault();show();menu.querySelector('button')?.focus()}if(e.key==='Escape'&&isPopoverOpen(menu)){e.preventDefault();hide()}});
    menu.addEventListener('keydown',e=>{if(e.key==='Escape'){e.preventDefault();hide();input.focus()}else if(e.key==='Tab')hide();else if(['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();const items=[...menu.children],index=items.indexOf(document.activeElement);items[(index+(e.key==='ArrowDown'?1:-1)+items.length)%items.length]?.focus()}});
    menu.addEventListener('toggle',()=>{if(!isPopoverOpen(menu)){menu.__vhOpen=false;input.setAttribute('aria-expanded','false');if(openMenu===menu)openMenu=null}});
  }
  function schedule(){if(!scheduled){scheduled=true;requestAnimationFrame(refresh)}}
  function observe(root){if(roots.has(root))return;roots.add(root);new MutationObserver(schedule).observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled','selected','value']});refresh()}
  window.addEventListener('resize',()=>openMenu?.hidePopover());
  window.addEventListener('scroll',e=>{
    if(!openMenu||openMenu.contains(e.target)||!openAnchor)return;
    const r=openAnchor.element.getBoundingClientRect();
    // Delayed scroll events from bringing the trigger into view must not close a new menu.
    if(!openAnchor.element.isConnected||Math.abs(r.left-openAnchor.left)>1||Math.abs(r.top-openAnchor.top)>1)openMenu.hidePopover();
  },true);
  let confirmations=Promise.resolve();
  function confirmDialog(message,{title='确认操作',accept='确认',symbol='info'}={}){
    const result=confirmations.then(()=>new Promise(resolve=>{
      const previous=document.activeElement;
      const dialog=document.createElement('dialog');dialog.className='confirm-dialog';dialog.setAttribute('aria-labelledby','confirm-title');dialog.setAttribute('aria-describedby','confirm-message');
      dialog.innerHTML=`<div class="dialog-mark">${icon(symbol)}</div><h2 id="confirm-title"></h2><p id="confirm-message" class="confirm-message"></p><form method="dialog" class="dialog-actions"><button value="cancel" autofocus>取消</button><button value="accept" class="primary"></button></form>`;
      dialog.querySelector('h2').textContent=title;dialog.querySelector('p').textContent=message;dialog.querySelector('[value=accept]').textContent=accept;
      document.body.append(dialog);
      dialog.addEventListener('close',()=>{const accepted=dialog.returnValue==='accept';dialog.remove();if(previous?.isConnected)previous.focus();resolve(accepted)},{once:true});
      dialog.addEventListener('click',e=>{if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close('cancel')}});
      dialog.showModal();
    }));
    confirmations=result.then(()=>undefined);return result;
  }
  window.UI={icon,observe,refresh,confirm:confirmDialog};
  observe(document);
})();
