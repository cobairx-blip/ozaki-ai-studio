'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const token = document.querySelector('meta[name="session"]').content;
  const list = x => Array.isArray(x) ? x : [];
  const live = j => j.status === 'queued' || j.status === 'running';
  const ts = t => Date.parse(t) || 0;
  const newest = data => [...list(data)].sort((a, b) => ts(b.created) - ts(a.created));
  const clock = new Intl.DateTimeFormat('ru-RU', {hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const stamp = new Intl.DateTimeFormat('ru-RU', {day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const date = s => ts(s) ? stamp.format(new Date(s)) : '—';
  const num = (v,d=1) => v.toLocaleString('ru-RU',{maximumFractionDigits:d});
  const mb = v => !Number.isFinite(v)||v<0 ? '—' : v>=1024 ? num(v/1024)+' ГБ' : num(v,0)+' МБ';
  const bytes = v => !Number.isFinite(v)||v<0 ? '—' : v>=1048576 ? mb(v/1048576) : v>=1024 ? num(v/1024)+' КБ' : num(v)+' Б';
  const labels = {
    running:['В работе','ready'], queued:['В очереди','quiet'], done:['Готово','good'],
    error:['Ошибка','bad'], cancelled:['Отменено','quiet'], interrupted:['Прервано','caution']
  };
  const asset = j => !!j && j.status === 'done' && ['video/mp4','image/gif'].includes(j.mime)
    && /^\/api\/file\/[A-Za-z0-9_-]+$/.test(j.file);
  const fmt = j => j.mime === 'video/mp4' ? 'MP4' : 'GIF';
  const tabs = Array.from(document.querySelectorAll('[data-panel]'));
  let state = null, connected = false, busy = false, stopped = false, current = 'active', pending = null;
  let pollTimer,toastTimer,sequence=0,reading=false,dirtyPort=false,selection='',projectsKey='',rowsKey='',latest=null;
  let names = new Map(), wanGraph = null;
  const wanGuardKey='ozaki-wan-queue-unresolved';
  let wanGuard=true, wanStorage=true;
  try{wanGuard=localStorage.getItem(wanGuardKey)==='1'}catch{wanStorage=false}
  function persistWanGuard(value){
    try{localStorage.setItem(wanGuardKey,value?'1':'0');wanGuard=value;return true}
    catch{wanGuard=true;wanStorage=false;return false}
  }
  // Keep older per-origin browser guards, and require the durable server journal too.
  const hasWanGuard=()=>wanGuard||state?.wan_guard?.blocked!==false;
  const retries = new Map();
  const projectName = id => names.get(String(id)) || 'Проект '+String(id || 'без названия');
  const tones = ['good','bad','quiet','ready','caution'];
  function tone(node,key) { node.classList.remove(...tones); node.classList.add(key) }
  function show(id,visible) { $(id).hidden=!visible }
  function put(id,text) { $(id).textContent=String(text ?? '') }
  function node(tag,css,text) {
    const el=document.createElement(tag); if(css)el.className=css;
    if(text!==undefined)el.textContent=String(text); return el;
  }
  function icon(id) {
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    const use=document.createElementNS('http://www.w3.org/2000/svg','use');
    use.setAttribute('href','#i-'+id);svg.setAttribute('aria-hidden','true');svg.append(use);return svg;
  }
  function button(label,glyph,action){
    const b=node('button','small');b.type='button';b.append(icon(glyph),node('span','',label));
    b.addEventListener('click',action);return b;
  }
  function notify(text,error=false){
    clearTimeout(toastTimer);put('toast',text);tone($('toast'),error?'bad':'good');show('toast',true);
    toastTimer=setTimeout(()=>show('toast',false),error?7500:4300);
  }
  function service(id,text,color='quiet'){
    const el=$(id);tone(el,color);el.querySelector('strong span').textContent=text;
  }
  function gpuInfo(){
    const c=state.compute||{},up=c.online===true,hasGpu=up&&c.gpu===true;
    const online=hasGpu?'GPU доступен':'Без GPU';
    const failed=['error','invalid_response','invalid_port'].includes(c.state);
    const offline=c.state==='offline'?'Нет связи':failed?'Ошибка проверки':'Не проверен';
    service('svcGpu',up?'Подключён':offline,up?'good':failed?'caution':'quiet');
    put('gpuFlag',up?online:offline);tone($('gpuFlag'),hasGpu?'good':up||failed?'caution':'quiet');
    put('gpuDetail',c.detail || (up?'Узел ComfyUI отвечает на запросы.':'Запустите ComfyUI на этом компьютере и проверьте порт.'));
    show('metrics',up);
    put('device',c.device||'—');put('vram',hasGpu ? mb(c.vram_mb) : '—');
    put('models',c.models ?? '—');put('modelTypes',[c.wan,c.flux].map(t=>t===true?'есть':t===false?'нет':'—').join(' / '));
    if(!dirtyPort&&document.activeElement!==$('port'))$('port').value=Number.isInteger(state.port)?state.port:8188;
  }
  function displayProjects(prefer){
    const projects=list(state.projects);
    const key=JSON.stringify(projects.map(p=>[p.id,p.name]));
    if(key!==projectsKey) {
      projectsKey=key;names=new Map(projects.map(p=>[String(p.id),p.name]));
      $('project').replaceChildren();
      if(!projects.length)$('project').append(new Option('Создайте первый проект',''));
      for(const p of projects)$('project').append(new Option(p.name,String(p.id)));
      rowsKey='';
    }
    if(prefer){
      const found=projects.find(p=>p.name===prefer);if(found)selection=String(found.id);
    }
    if(!names.has(selection))selection=String(projects[0]?.id ?? '');
    $('project').value=selection;
    put('projectCount',projects.length);
  }
  function controls(){
    const lock=busy||!connected||stopped;
    const db=state?.db===true,worker=state?.worker===true,local=state?.local_only===true;
    const queued=state?.paused===true;
    $('snapshot').disabled=$('backup').disabled=lock||!db;
    $('newProject').disabled=$('createProject').disabled=lock||!db;
    $('project').disabled=lock||!db||!names.size;
    $('test').disabled=lock||!selection||!worker||!db||!local;
    $('pause').disabled=lock||!db;
    $('port').disabled=$('probe').disabled=lock||!local;
    $('rehearse').disabled=lock||!local;
    for(const input of $('wanForm').querySelectorAll('input,select'))input.disabled=lock||!local;
    $('wanPrepare').disabled=lock||!local;
    $('wanDownload').disabled=lock||!local||!wanGraph;
    $('wanJob').disabled=lock||!local;
    $('wanGetResult').disabled=lock||!local;
    const readyWan=state?.compute?.online===true&&state?.compute?.gpu===true&&!dirtyPort;
    $('wanRun').disabled=lock||!local||!wanGraph||!readyWan||hasWanGuard()||!wanStorage;
    $('wanQueueChecked').hidden=!hasWanGuard()||!wanStorage;
    $('wanQueueChecked').disabled=lock||!local;
    $('viduLink').disabled=$('viduCheck').disabled=lock;
    ozakiPilot.lock(lock||!db);
    $('stop').disabled=$('confirmAction').disabled=lock;
    $('refresh').disabled=reading||busy||stopped;
    $('refresh').classList.toggle('spin',reading&&(!connected||!state));
    $('report').setAttribute('aria-disabled',String(!connected||stopped));
    if(connected&&!stopped)$('report').href='/api/report';else $('report').removeAttribute('href');
    for(const b of $('rows').querySelectorAll('button'))b.disabled=lock;
    $('showLatest').disabled=lock;
    put('pauseText',queued?'Возобновить':'Пауза очереди');
    $('pauseIcon').setAttribute('href',queued?'#i-play':'#i-pause');
    put('testLabel',retries.has(selection)?'Повторить запрос':queued?'Поставить тест в очередь':'Запустить тест');
    const hint=!connected?'':!local?'Сервер не подтвердил локальный режим. Запуск теста заблокирован.':
      !db?'Каталог недоступен.':!worker?'Исполнитель сейчас недоступен.':
      !selection?'Сначала создайте проект.':queued?'Тест начнётся после возобновления очереди.':'';
    put('testMessage',hint);show('testMessage',!!hint);
  }
  function buildJob(j){
    const card=node('article','job'),info=node('div','job-info');
    const title=node('h3','',projectName(j.project));title.title=title.textContent;
    const [label,color]=j.status==='done'&&!asset(j)?['Нет файла','caution']:labels[j.status]||['Неизвестно','quiet'];
    const badge=node('span','chip '+color);badge.append(node('i','dot'),node('span','',label));
    info.append(title,node('p','',j.detail||'Технический тест'),node('time','when',date(j.created)));
    card.append(info,badge);
    if(asset(j))card.append(button('Просмотр','eye',()=>preview(j)));
    if(live(j))card.append(button('Отменить','close',()=>cancel(j)));
    return card;
  }
  function buildEvent(item){
    const row=node('div','log');
    row.append(node('time','when',date(item.created)),node('span','',item.text));return row;
  }
  function buildCopy(item){
    const row=node('div','copy'),info=node('div','copy-info'),name=node('h3','',item.name);
    name.title=item.name;info.append(name,node('p','',(item.bundle?'База и файлы':'Только база')+' · '+date(item.created)));row.append(icon('archive'),info,node('span','mono',bytes(item.size)));return row;
  }
  function empty(title,body,glyph){
    put('emptyTitle',title);put('emptyText',body);$('emptyIcon').querySelector('use').setAttribute('href','#i-'+glyph);
  }
  function displayRows(){
    tabs.forEach(t=>t.setAttribute('aria-pressed',String(t.dataset.panel===current)));
    const reviewing=current==='review'||current==='pilot';
    show('pilot',current==='pilot');
    if(current!=='pilot')ozakiPilot.stop();
    show('backupOptions',connected&&current==='backups');
    if(!reviewing&&$('userVideo').hasAttribute('src'))$('userVideo').pause();
    show('private',reviewing);show('rows',!reviewing);
    if(reviewing){show('latest',false);show('empty',false)}
    if(!state||!connected) {
      $('rows').replaceChildren();rowsKey='';show('latest',false);show('empty',!reviewing);return;
    }
    const jobs=newest(state.jobs),active=jobs.filter(live).reverse();
    active.sort((a,b)=>Number(b.status==='running')-Number(a.status==='running'));
    const running=active.filter(j=>j.status==='running').length;
    put('queueCount',active.length);
    const msg=state.paused?'Очередь на паузе':!state.worker?'Исполнитель недоступен':active.length?'Очередь работает':'Ожидание задач';
    put('queueState',msg+(active.length?' · Выполняется '+running+' · Ждёт '+(active.length-running):''));
    tone($('queueState'),state.paused||!state.worker?'caution':running?'good':'quiet');
    if(reviewing)return;
    const maps={
      active:[active,buildJob,['Очередь пуста',state.paused?'Возобновите очередь для запуска новых задач.':!names.size?'Создайте проект и запустите технический тест.':'Запустите технический тест, чтобы проверить работу студии.','list']],
      history:[jobs.filter(j=>!live(j)),buildJob,['История пока пуста','Здесь появятся завершённые и отменённые задачи.','history']],
      events:[newest(state.events),buildEvent,['Событий пока нет','Журнал обновляется автоматически.','list']],
      backups:[newest(state.backups),buildCopy,['Копий пока нет','Выберите копию базы или копию с тестовыми видео.','archive']]
    };
    const [data,make,placeholder]=maps[current],key=current+JSON.stringify(data);
    if(rowsKey!==key) {
      const saved=$('rows').scrollTop;
      $('rows').replaceChildren(...data.map(make));
      $('rows').scrollTop=rowsKey.startsWith(current)?saved:0;
      rowsKey=key;
    }
    show('empty',!data.length);if(!data.length)empty(...placeholder);
    latest=jobs.find(asset);
    show('latest',current==='active'&&!!latest);
    if(latest){
      put('latestProject',projectName(latest.project));put('latestTime',date(latest.created));
      put('latestType',fmt(latest)+' · Синтетические данные');
    }
  }
  function display(prefer){
    connected=true;show('offline',false);
    if(state?.wan_guard?.blocked===true){
      const g=state.wan_guard,port=Number.isInteger(g.port)?' Порт '+g.port+'.':'',job=/^[0-9a-f-]{36}$/.test(g.job||'')?' ID '+g.job+'.':'';
      put('wanRunStatus','Есть незавершённая или неопределённая задача.'+port+job+' Проверьте очередь и историю ComfyUI.');
    }
    show('brief',!!state.brief);put('briefTitle',state.brief?.title);put('briefText',state.brief?.text);
    ozakiPilot.sync(state.edit,state.brief?.source_sha256);
    tone($('connection'),'good');put('stateText','На связи');put('updated',clock.format(new Date()));
    put('summary',state.local_only===true?'Локальная очередь · Vidu только по запросу':'Локальный режим не подтверждён');
    service('svcDb',state.db?'Подключён':'Недоступен',state.db?'good':'bad');
    service('svcCpu',state.worker?'На связи':'Недоступен',state.worker?'good':'bad');
    service('svcFf',state.ffmpeg?'Доступен':'Не найден',state.ffmpeg?'good':'caution');
    service('svcCost','Не отслеживаются','caution');
    put('system',[state.platform,state.version?'Версия '+state.version:'',Number.isFinite(state.free_mb)?'Свободно '+mb(state.free_mb):''].filter(Boolean).join(' · '));
    put('testInfo',state.ffmpeg?'Проверка записи MP4 на синтетических данных.':'Проверка записи GIF на синтетических данных. FFmpeg не требуется.');
    displayProjects(prefer);gpuInfo();displayRows();controls();
  }
  function lost(message){
    $('viduKey').value='';show('viduResult',false);
    put('viduFlag','Нет связи');tone($('viduFlag'),'quiet');
    show('brief',false);put('briefTitle','');put('briefText','');
    connected=false;
    tone($('connection'),stopped?'quiet':'bad');put('stateText',stopped?'Остановлена':'Нет связи');put('updated','');
    put('summary',stopped?'Сервер завершает работу. Окно можно закрыть.':'Ожидаем восстановления связи с сервером');
    show('offline',!stopped);put('offlineText',message);
    for(const id of ['svcDb','svcCpu','svcFf','svcGpu'])service(id,'Нет данных');
    service('svcCost','Не отслеживаются','caution');
    put('gpuFlag','Нет данных');tone($('gpuFlag'),'quiet');show('metrics',false);
    put('gpuDetail','Статус локального узла недоступен.');put('queueState','Состояние неизвестно');tone($('queueState'),'quiet');
    put('queueCount','—');put('projectCount','—');put('system','Сведения о системе недоступны');
    put('testInfo','Проверка записи на синтетических данных.');
    empty(stopped?'Студия остановлена':'Сервер недоступен',stopped?'Для нового сеанса снова запустите студию.':'Состояние очереди появится после подключения.','monitor');
    displayRows();controls();
  }
  class ApiError extends Error {}
  async function request(path,body,settings={}){
    const signal=new AbortController();
    const timer=setTimeout(()=>signal.abort(),settings.timeoutMs||(body?60000:12000));
    const options={credentials:'same-origin',cache:'no-store',signal:signal.signal,headers:{'X-Ozaki':token},redirect:'error'};
    if(body){
      options.method='POST';options.headers['Content-Type']='application/json';options.body=JSON.stringify(body);
    }
    try{
      const response=await fetch('/api/'+path,options);
      let result;
      try{result=await response.json()}catch{
        if(response.status===403||response.status===401)throw new ApiError('Сеанс завершён. Обновите страницу студии.');
        throw new Error('Invalid reply');
      }
      if(!response.ok||body&&result.ok!==true&&!settings.allowOutcome)throw new ApiError(result?.message||'Сервер отклонил запрос.');
      return result
    }finally{clearTimeout(timer)}
  }
  function schedule(){
    clearTimeout(pollTimer);
    if(!stopped&&!busy)pollTimer=setTimeout(()=>refresh(),document.hidden?12000:connected?3000:6500);
  }
  async function refresh(prefer=''){
    if(stopped||busy||reading)return;
    const seq=++sequence;reading=true;controls();
    try{
      const next=await request('status');
      if(seq!==sequence||stopped)return;
      if(!next||typeof next.db!=='boolean'||typeof next.worker!=='boolean'||typeof next.ffmpeg!=='boolean'||typeof next.paused!=='boolean')throw Error('Invalid status');
      state=next;display(prefer)
    }catch(e){
      if(seq===sequence&&!stopped)lost(e instanceof ApiError?e.message:'Нет ответа от локального сервера. Проверка повторится автоматически.')
    }finally{
      if(seq===sequence){reading=false;controls();schedule()}
    }
  }
  async function post(path,body,opts={}){
    if(!connected||stopped||busy)return;
    ++sequence;reading=false;busy=true;clearTimeout(pollTimer);controls();
    if(opts.spin)$(opts.spin).classList.add('spin');
    if(opts.error)show(opts.error,false);
    let prefer='';
    try{
      const answer=await request(path,body);
      if(path==='test')retries.delete(body.project);
      if(opts.dialog?.open)opts.dialog.close();
      if(path==='shutdown'){
        stopped=true;lost('');return
      }
      if(path==='project')prefer=body.name;
      if(path==='probe')dirtyPort=false;
      if(path==='rehearsal')showChecks(answer.rehearsal);
      if(path==='vidu'||path==='vidu-link'){
        show('viduSetup',false);
        put('viduFlag','Подключено');tone($('viduFlag'),'good');
        put('viduResult',answer.message+' · '+clock.format(new Date()));show('viduResult',true)
      }
      if(opts.tab)current=opts.tab;
      notify(answer.message||'Готово',answer.rehearsal?.ok===false)
    }catch(e){
      if(path==='test' && e instanceof ApiError)retries.delete(body.project);
      const error=e instanceof ApiError?e.message:path==='test'?'Ответ не получен. Повторите запрос с тем же номером кнопкой ниже.':'Результат запроса неизвестен. Перед повтором проверьте журнал.';
      if(path==='vidu'||path==='vidu-link'){
        put('viduFlag','Нет данных');tone($('viduFlag'),'caution');
        put('viduResult',error);show('viduResult',true)
      }
      if(opts.dialog?.open&&opts.error){put(opts.error,error);show(opts.error,true)}else notify(error,true)
    }finally{
      busy=false;if(opts.spin)$(opts.spin).classList.remove('spin');
      if(!stopped)await refresh(prefer);controls()
    }
  }
  function preview(j){
    if(!connected||!asset(j))return;
    show('fileError',false);
    const type=fmt(j),media=node(type==='MP4'?'video':'img');
    if(type==='MP4'){media.controls=true;media.playsInline=true;media.preload='metadata'}
    else media.alt='Синтетическая диагностика';
    media.onerror=()=>show('fileError',true);media.src=j.file;
    $('media').replaceChildren(media);
    put('fileInfo',projectName(j.project)+' · '+type+' · '+date(j.created));
    $('saveFile').href=j.file;$('saveFile').download='Ozaki_test_'+String(j.id).replace(/[^\w-]/g,'')+'.'+type.toLowerCase();
    $('hashBox').open=false;show('hashBox',!!j.sha256);put('hash',j.sha256||'');
    $('preview').showModal()
  }
  function ask(title,description,action,callback){
    put('confirmTitle',title);put('confirmText',description);put('confirmAction',action);
    show('confirmError',false);pending=callback;$('confirmDialog').showModal()
  }
  const confirmOptions={dialog:$('confirmDialog'),error:'confirmError'};
  function cancel(j){
    ask('Отменить задачу?',projectName(j.project)+' · '+date(j.created)+'. Технический тест не будет завершён.','Отменить задачу',()=>post('cancel',{id:j.id},confirmOptions))
  }
  $('confirmAction').onclick=()=>pending?.();
  $('stop').onclick=()=>{
    const active=list(state.jobs).filter(live);
    ask('Остановить студию?',active.length?
      'В очереди есть задачи. Дождитесь их завершения или отмените их через диспетчер. Остановка сервера может прервать работу.':
      'Локальный сервер завершит работу. Для нового сеанса нужно будет снова запустить студию.','Остановить',()=>post('shutdown',{},confirmOptions))
  };
  $('refresh').onclick=()=>refresh();
  $('backup').onclick=()=>post('backup',{},{tab:'backups'});
  $('snapshot').onclick=()=>post('snapshot',{},{tab:'backups'});
  $('rehearse').onclick=()=>{show('outcome',false);post('rehearsal',{})};
  show('viduSetup',$('vidu').dataset.setup==='on');
  $('viduLink').onclick=()=>{
    const key=$('viduKey').value.trim();$('viduKey').value='';
    if(!key)return notify('Введите ключ Vidu.',true);
    post('vidu-link',{key},{spin:'viduLink'})
  };
  $('viduCheck').onclick=()=>post('vidu',{},{spin:'viduCheck'});
  function showChecks(report){
    const ok=report.checks.filter(c=>c.ok).length;
    put('checkScore','Пройдено '+ok+' из '+report.checks.length+' · $0');
    tone($('checkScore'),report.ok?'good':'bad');
    $('checkList').replaceChildren(...report.checks.map(c=>node('li',c.ok?'':'bad',(c.ok?'✓ ':'× ')+c.label)));
    $('saveChecks').onclick=()=>{
      const a=node('a'),url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
      a.download='Ozaki_rehearsal.json';a.href=url;a.click();setTimeout(()=>URL.revokeObjectURL(url),60000)
    };
    show('outcome',true);$('outcome').open=!report.ok
  }
  $('saveEdit').onclick=()=>{
    const edit=ozakiPilot.selection();
    if(edit)post('edit',edit)
  };
  $('pause').onclick=()=>post('pause',{paused:!state.paused},{tab:'active'});
  $('project').onchange=e=>{selection=e.target.value;controls()};
  $('newProject').onclick=()=>{show('projectError',false);$('projectName').value='';$('projectDialog').showModal();$('projectName').focus()};
  $('projectForm').onsubmit=e=>{
    e.preventDefault();const name=$('projectName').value.trim();
    if(!name){show('projectError',true);put('projectError','Введите название проекта.');return}
    post('project',{name},{dialog:$('projectDialog'),error:'projectError'})
  };
  $('test').onclick=()=>{
    if(!selection||!names.has(selection))return;
    if(!globalThis.crypto?.randomUUID){notify('Для идентификатора теста требуется современный браузер и локальный адрес.',true);return}
    const id=list(state.projects).find(item=>String(item.id)===selection)?.id;
    if(id===undefined)return;
    if(!retries.has(id))retries.set(id,crypto.randomUUID());
    post('test',{project:id,request_id:retries.get(id)},{tab:'active'})
  };
  $('port').oninput=()=>{
    dirtyPort=true;
    $('wanJob').value='';
    put('wanRunStatus','Порт изменён. Предыдущий статус относится к другому узлу. Проверьте подключение к новому узлу.');
    put('wanResultStatus','ID предыдущей задачи очищен. Ранее полученное видео остаётся доступным в этой сессии.');
    controls()
  };
  $('probeForm').onsubmit=e=>{
    e.preventDefault();const port=Number($('port').value);
    if(!Number.isInteger(port)||port<1||port>65535){notify('Порт должен быть целым числом от 1 до 65535.',true);return}
    post('probe',{port},{spin:'probe'})
  };
  $('wanForm').oninput=()=>{
    wanGraph=null;$('wanDownload').disabled=true;
    put('wanStatus','Поля изменены. Подготовьте новый граф. Статус предыдущих задач и загрузка моделей не проверены.')
  };
  $('wanForm').onsubmit=async e=>{
    e.preventDefault();
    if(!connected||busy||stopped||state?.local_only!==true)return;
    const data=Object.fromEntries(new FormData($('wanForm')).entries());
    if(!['standard','lightning'].includes(data.mode)){
      wanGraph=null;$('wanDownload').disabled=true;put('wanStatus','Выберите режим шагов.');return
    }
    const names=['image','high_model','low_model','high_lora','low_lora','text_encoder','vae'];
    for(const key of names){
      const value=data[key]?.trim()||'';
      const extension=key==='image'?/\.(png|jpe?g|webp)$/i:/\.safetensors$/i;
      if(!/^[A-Za-z0-9_ .-]{1,180}$/.test(value)||value.startsWith('.')||!extension.test(value)){
        wanGraph=null;$('wanDownload').disabled=true;
        put('wanStatus','Проверьте имена и расширения файлов. Указывайте только имена без папок.');
        $('wanForm').elements.namedItem(key)?.focus();return
      }
      data[key]=value
    }
    if(data.mode==='standard'&&[data.high_lora,data.low_lora].some(name=>name.toLowerCase().includes('lightx2v_4steps'))){
      wanGraph=null;$('wanDownload').disabled=true;
      put('wanStatus','Для LoRA LightX2V 4 steps выберите режим LightX2V.');$('wanMode').focus();return
    }
    ++sequence;reading=false;busy=true;clearTimeout(pollTimer);wanGraph=null;controls();
    put('wanStatus','Подготовка графа на этом компьютере…');
    try{
      const result=await request('wan-graph',data);
      if(!result.graph||typeof result.graph!=='object'||Array.isArray(result.graph))throw Error('Invalid graph');
      wanGraph=result.graph;
      put('wanStatus','Граф подготовлен и доступен для скачивания. Модели и LoRA не загружены, задача не отправлена.')
    }catch(err){
      put('wanStatus',err instanceof ApiError?err.message:'Не удалось подготовить граф. Проверьте локальный сервер.')
    }finally{busy=false;if(!stopped)await refresh();controls()}
  };
  $('wanDownload').onclick=()=>{
    if(!wanGraph)return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(wanGraph,null,2)],{type:'application/json'}));
    const a=node('a');a.href=url;a.download='Ozaki_Wan_neutral_API.json';document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),60000)
  };
  async function getWanResult(job,port){
    if(!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(job)){
      put('wanResultStatus','Укажите ID завершённой задачи ComfyUI.');return
    }
    put('wanResultStatus','Получаем и проверяем MP4. Загрузка LoRA проверяется отдельно.');
    try{
      const result=await request('wan-result',{job,port},{timeoutMs:180000});
      if(!/^\/api\/wan-file\/[a-f0-9]{24}$/.test(result.file)||!/^[a-f0-9]{64}$/i.test(result.sha256))throw Error('Invalid result');
      $('wanVideo').src=result.file;show('wanVideo',true);
      $('wanSaveVideo').href=result.file;show('wanSaveVideo',true);
      put('wanResultHash','SHA-256: '+result.sha256);show('wanResultHash',true);
      put('wanResultStatus','MP4 получен и декодирован. Применение LoRA проверьте по журналу.')
    }catch(err){
      put('wanResultStatus',err instanceof ApiError?err.message:'Не удалось получить или проверить видео. Проверьте ID, соединение и журнал ComfyUI.')
    }
  }
  $('wanGetResult').onclick=async()=>{
    const port=Number($('port').value),job=$('wanJob').value.trim();
    if(!connected||busy||stopped||state?.local_only!==true||!Number.isInteger(port)||port<1||port>65535)return;
    ++sequence;reading=false;busy=true;clearTimeout(pollTimer);controls();
    try{await getWanResult(job,port)}finally{busy=false;if(!stopped)await refresh();controls()}
  };
  if(!wanStorage)put('wanRunStatus','Не удалось сохранить состояние очереди в браузере. Запуск заблокирован.');
  else if(wanGuard)put('wanRunStatus','Статус предыдущего запуска неизвестен. Проверьте очередь и историю ComfyUI до повторной отправки.');
  else put('wanRunStatus','Для запуска подготовьте граф и проверьте GPU на выбранном порту.');
  $('wanQueueChecked').onclick=()=>{
    if(!hasWanGuard()||busy||!connected)return;
    ask('Вы проверили очередь ComfyUI?',
      'Подтвердите, что проверили очередь и историю указанного узла и предыдущий запуск больше не выполняется. Студия не проверяет это подтверждение самостоятельно.',
      'Очередь проверена',async()=>{
        try{
          await request('wan-clear',{confirm:true});
          if(!persistWanGuard(false))throw Error('local guard');
          $('confirmDialog').close();put('wanRunStatus','Проверка очереди подтверждена оператором.');
          await refresh();controls()
        }catch{put('confirmError','Не удалось сохранить подтверждение. Запуск заблокирован.');show('confirmError',true);controls()}
      })
  };
  $('wanRun').onclick=()=>{
    if($('wanRun').disabled)return;
    const port=Number($('port').value);
    if(!Number.isInteger(port)||port<1||port>65535||state?.port!==port||dirtyPort){
      put('wanRunStatus','Проверьте соединение с ComfyUI на выбранном порту.');return
    }
    ask('Запустить нейтральную пробу?',
      'Задача будет отправлена на ComfyUI через 127.0.0.1:'+port+'. Если это облачный GPU, работа может стоить денег. Подтвердите согласованный лимит расходов и готовность узла. Ожидание результата — до 10 минут.',
      'Запустить пробу',async()=>{
        if(!connected||busy||stopped||hasWanGuard()||!wanGraph||dirtyPort||state?.local_only!==true||state?.port!==port||state?.compute?.online!==true||state?.compute?.gpu!==true)return;
        if(!persistWanGuard(true)){
          put('confirmError','Не удалось сохранить состояние очереди. Запуск заблокирован.');show('confirmError',true);controls();return
        }
        $('confirmDialog').close();++sequence;reading=false;busy=true;clearTimeout(pollTimer);controls();
        put('wanRunStatus','Проверяем узел и ожидаем завершения задачи до 10 минут. Не запускайте повторно.');
        try{
          const answer=await request('wan-run',{graph:wanGraph,port,confirm:true,wait_seconds:600},{timeoutMs:660000,allowOutcome:true});
          const states=['completed','failed','preflight_error','no_gpu','busy','invalid_input','invalid_graph','confirmation_required','submitted_unknown','guard_blocked','guard_error'];
          if(!answer||!states.includes(answer.state)||typeof answer.detail!=='string'||typeof answer.submitted!=='boolean')throw Error('Unknown outcome');
          const job=typeof answer.job==='string'&&/^[0-9a-f-]{36}$/i.test(answer.job)?' · ID '+answer.job:'';
          if(answer.state!=='submitted_unknown'&&!persistWanGuard(false))throw Error('Cannot save outcome');
          put('wanRunStatus',answer.detail+job+(answer.state==='completed'?' Сверьте загрузку LoRA по журналам.':''));
          if(answer.job){$('wanJob').value=answer.job}
          if(answer.state==='completed'&&answer.job)await getWanResult(answer.job,port);
        }catch{
          put('wanRunStatus','Ответ о запуске не получен или неполон. Задача могла быть отправлена. Проверьте очередь и историю ComfyUI до повторного запуска.')
        }finally{busy=false;if(!stopped)await refresh();controls()}
      })
  };
  $('showLatest').onclick=()=>preview(latest);
  $('preview').onclose=()=>{const media=$('media').firstElementChild;if(media){media.onerror=null;media.pause?.();media.removeAttribute('src');media.remove()}};
  document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
  tabs.forEach(btn=>btn.onclick=async()=>{
    current=btn.dataset.panel;displayRows();controls();
    if(current==='pilot'&&!ozakiPilot.loaded()){
      try{ozakiPilot.load(await request('pilot'))}
      catch{put('reference','Монтажный лист недоступен. Откройте раздел повторно.')}
    }
  });
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
  refresh()
})();

// This panel deliberately has no reference to the server state or API functions.
(() => {
  const el=id=>document.getElementById(id);
  const video=el('userVideo'),pick=el('inputVideo');
  let objectUrl='',notes=[],metadata=null,dirty=false;
  const gcd=(a,b)=>b?gcd(b,a%b):a;
  function time(seconds){
    const ms=Math.max(0,Math.round(seconds*1000));
    return String(Math.floor(ms/60000)).padStart(2,'0')+':'+String(Math.floor(ms/1000)%60).padStart(2,'0')+'.'+String(ms%1000).padStart(3,'0')
  }
  function text(id,value){el(id).textContent=value}
  function setReady(ready){
    for(const id of ['previous','following','note','addNote','reviewExport'])el(id).disabled=!ready
  }
  function canDiscard(){
    return !(dirty||el('note').value.trim())||confirm('Несохранённые заметки будут потеряны. Продолжить?')
  }
  function clear(){
    ozakiPilot.source(null);
    video.pause();video.removeAttribute('src');video.load();
    if(objectUrl)URL.revokeObjectURL(objectUrl);
    objectUrl='';notes=[];metadata=null;dirty=false;pick.value='';el('note').value='';
    el('reviewContent').hidden=true;el('videoError').hidden=true;el('reviewNotes').replaceChildren();
    setReady(false)
  }
  function seek(t){
    if(!metadata)return;
    ozakiPilot.stop();
    video.pause();
    video.currentTime=Math.min(Math.max(0,t),video.duration);
    text('position',time(video.currentTime))
  }
  function render(){
    const holder=el('reviewNotes');holder.replaceChildren();
    notes.sort((a,b)=>a.time_ms-b.time_ms);
    for(const note of notes){
      const row=document.createElement('div'),button=document.createElement('button'),label=document.createElement('span'),remove=document.createElement('button');
      row.className='entry';button.type=remove.type='button';
      button.textContent=time(note.time_ms/1000);button.className='seek small plain';button.onclick=()=>seek(note.time_ms/1000);
      label.textContent=note.text;remove.textContent='Убрать';remove.className='small plain';
      remove.onclick=()=>{notes=notes.filter(n=>n!==note);dirty=true;render()};
      row.append(button,label,remove);holder.append(row)
    }
  }
  el('openVideo').onclick=()=>{if(canDiscard())pick.click()};
  pick.onchange=()=>{
    const file=pick.files?.[0];if(!file)return;
    clear();
    if(!/\.(mp4|webm|mov)$/i.test(file.name)){
      text('videoError','Выберите видео MP4, MOV или WebM.');el('videoError').hidden=false;return
    }
    objectUrl=URL.createObjectURL(file);
    ozakiPilot.source(file);
    el('reviewContent').hidden=false;text('videoMeta','Чтение параметров…');text('position',time(0));video.src=objectUrl
  };
  function error(){
    if(!objectUrl)return;
    text('videoError','Не удалось прочитать видео. Проверьте формат и поддержку кодека в браузере.');
    el('videoError').hidden=false;text('videoMeta','Параметры недоступны');
    if(!metadata)setReady(false)
  }
  video.onerror=error;
  video.onloadedmetadata=()=>{
    if(!objectUrl||video.currentSrc!==objectUrl)return;
    const width=video.videoWidth,height=video.videoHeight,duration=video.duration;
    if(!width||!height||!Number.isFinite(duration)||duration<=0){error();return}
    const d=gcd(width,height),ratio=(width/d)+':'+(height/d);
    metadata={width,height,aspect_ratio:ratio,duration_ms:Math.round(duration*1000)};
    text('videoMeta',width+' × '+height+'  ·  '+ratio+'  ·  '+time(duration));setReady(true)
  };
  video.ontimeupdate=()=>text('position',time(video.currentTime));
  el('previous').onclick=()=>seek(video.currentTime-1/24);
  el('following').onclick=()=>seek(video.currentTime+1/24);
  el('clearVideo').onclick=()=>{if(canDiscard())clear()};
  el('note').onfocus=()=>video.pause();
  el('noteForm').onsubmit=e=>{
    e.preventDefault();
    const value=el('note').value.trim();
    if(!metadata||!value)return;
    video.pause();notes.push({time_ms:Math.round(video.currentTime*1000),text:value});
    dirty=true;el('note').value='';render()
  };
  el('reviewExport').onclick=()=>{
    if(!metadata)return;
    const payload=JSON.stringify({video:metadata,notes},null,2);
    const data=new Blob([payload],{type:'application/json'});
    const a=document.createElement('a'),url=URL.createObjectURL(data);
    a.download='Video_review.json';a.href=url;document.body.append(a);a.click();a.remove();
    setTimeout(()=>URL.revokeObjectURL(url),60000);dirty=false
  };
  window.addEventListener('beforeunload',e=>{if(dirty||el('note').value.trim()){e.preventDefault();e.returnValue=''}})
})();
