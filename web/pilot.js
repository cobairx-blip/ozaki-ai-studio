// The player only receives a local File. No network access, file paths or uploads.
const ozakiPilot = (() => {
  'use strict';
  const el=id=>document.getElementById(id), video=el('userVideo');
  const say=(id,value)=>{el(id).textContent=value};
  let plan,edit,pin,file,verified=false,locked=true,selected=null,running=null,epoch=0;
  function controls(){
    const valid=verified && edit?.plan===plan?.id;
    for(const id of ['A','B']){
      el('cut'+id).disabled=!valid;
      el('cut'+id).setAttribute('aria-pressed',String((running?.id||selected)===id))
    }
    for(const b of el('shots').querySelectorAll('button'))b.disabled=!valid;
    el('saveEdit').disabled=locked||!valid||!selected||selected===edit?.choice;
    say('saveEdit',selected==='A'&&edit?.choice==='B'?'Вернуть A':selected==='B'?'Сохранить B':'Сохранить выбор');
    say('editState',edit?'В работе · '+edit.choice+' / '+edit.revision:'Выбор недоступен')
  }
  function stop(){
    if(!running)return;
    if(running.callback!==undefined)video.cancelVideoFrameCallback(running.callback);
    running=null;video.pause();controls();
    say('cutStatus','Сравнение прервано. Запустите вариант с начала.')
  }
  function start(id){
    if(!verified||!edit||edit.plan!==plan.id)return;
    stop();selected=null;
    const cut=plan.cuts[id],ranges=[];
    for(const key of cut.shots){
      const shot=plan.shots.find(s=>s.id===key),last=ranges.at(-1);
      if(last&&last.out===shot.in)last.out=shot.out;
      else ranges.push({in:shot.in,out:shot.out})
    }
    const run=running={id};
    const fps=plan.source.fps;
    let part=ranges.shift();
    function tick(_,frame){
      if(running!==run)return;
      if(Math.round(frame.mediaTime*fps)>=part.out-1){
        if(!ranges.length){
          video.pause();running=null;selected=id;controls();
          say('cutStatus','Просмотрен '+id+'. '+(id===edit.choice?'Этот вариант уже в работе.':'Выбор пока не сохранён.'));
          return
        }
        part=ranges.shift();run.next=part.in/fps;video.currentTime=run.next
      }
      run.callback=video.requestVideoFrameCallback(tick)
    }
    video.pause();video.currentTime=part.in/fps;
    run.next=part.in/fps;
    controls();say('cutStatus','Просмотр '+id+' · '+cut.title+'. Склейка в браузере приблизительная.');
    run.callback=video.requestVideoFrameCallback(tick);
    video.play().catch(()=>{if(running===run)stop()})
  }
  video.addEventListener('seeking',()=>{
    if(!running)return;
    const seconds=video.currentTime;
    if(running.next===undefined||Math.abs(seconds-running.next)>0.03)stop();
    else running.next=undefined
  });
  video.addEventListener('error',()=>{stop();verified=false;selected=null;controls()});
  video.addEventListener('loadedmetadata',verify);
  async function verify(){
    const current=++epoch;
    verified=false;selected=null;controls();
    el('reference').classList.remove('good');
    say('cutStatus','Сохраняется только порядок планов. Видео остаётся на устройстве.');
    if(!plan)return;
    const status=msg=>say('reference',msg);
    if(edit?.plan!==plan.id)return status('Состояние монтажного листа недоступно.');
    if(!pin)return status('Для сравнения укажите SHA-256 локальной версии V18 в brief.json.');
    if(!file)return status('Откройте локальный тизер V18 RU · 76 с. Сверка SHA-256 пройдёт в браузере.');
    if(!crypto.subtle||!video.requestVideoFrameCallback)return status('Для сравнения нужен современный браузер.');
    const s=plan.source;
    if(file.size>96*1024*1024||video.videoWidth!==s.width||video.videoHeight!==s.height||
       Math.abs(video.duration-s.frames/s.fps)>0.05)return status('Другой формат или длительность. Сравнение отключено.');
    status('Сверяю SHA-256…');
    try{
      const bytes=await crypto.subtle.digest('SHA-256',await file.arrayBuffer());
      if(current!==epoch)return;
      const hash=Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
      if(hash!==pin)return status('SHA-256 не совпадает. Сравнение отключено.');
      verified=true;controls();el('reference').classList.add('good');
      status('V18 RU · SHA-256 совпадает · 24 кадра/с')
    }catch{if(current===epoch)status('Не удалось проверить локальный файл.')}
  }
  function load(data){
    plan=data;say('logline',data.concept);
    const draft=data.treatment,beats=el('beats');
    say('treatmentTitle',draft.title+' · постановка · '+draft.frames/draft.fps+' с');
    say('treatmentNote',draft.description);
    beats.replaceChildren();
    for(const beat of draft.beats){
      const row=document.createElement('article'),title=document.createElement('h3');
      const cue=document.createElement('p'),sound=document.createElement('p');
      title.textContent=beat.id+' · '+beat.in/draft.fps+'–'+beat.out/draft.fps+' с · '+beat.title;
      cue.textContent=beat.action;sound.textContent=beat.sound;
      row.append(title,cue,sound);beats.append(row)
    }
    const list=el('shots');list.replaceChildren();
    for(const shot of data.shots){
      const row=document.createElement('article'),title=document.createElement('h3');
      const cue=document.createElement('p'),seek=document.createElement('button');
      title.textContent=shot.id+' · '+shot.title;cue.textContent=shot.cue;
      seek.type='button';seek.className='small';
      seek.textContent=(shot.in/data.source.fps).toFixed(3)+' с · '+shot.in+'–'+(shot.out-1);
      seek.onclick=()=>{if(verified){stop();video.pause();video.currentTime=shot.in/data.source.fps}};
      row.append(title,cue,seek);list.append(row)
    }
    for(const [id,cut] of Object.entries(data.cuts)){
      const frames=data.shots.reduce((n,s)=>n+(cut.shots.includes(s.id)?s.out-s.in:0),0);
      say('cut'+id,id+' · '+cut.title+' · '+(frames/data.source.fps).toFixed(2)+' с');
      el('cut'+id).onclick=()=>start(id)
    }
    verify()
  }
  return {
    load,stop,loaded:()=>!!plan,
    lock(value){locked=value;controls()},
    sync(value,hash){
      const changed=edit?.revision!==value?.revision||edit?.plan!==value?.plan;
      edit=value;
      if(changed){stop();selected=null;say('cutStatus','Выбор обновлён. Для изменения просмотрите другой вариант.')}
      if(pin!==hash){pin=hash;stop();verify()}
      controls()
    },
    selection:()=>el('saveEdit').disabled?null:{...edit,choice:selected},
    source(value){stop();file=value;++epoch;verified=false;selected=null;controls();if(!value)verify()}
  }
})();
