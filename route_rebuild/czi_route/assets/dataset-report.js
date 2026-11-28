'use strict';
const data=window.dataset, $=id=>document.getElementById(id);
const axisNames={cohort:'Состав',domain:'Опора',filter:'Маски',count_rule:'Подсчёт',depth:'Толщина',
  target:'Канал',family:'Семья съёмки',variant:'Модель / вариант',scene_id:'Сцена',model_id:'Модель кластеров',mode:'Режим'};
const names={...data.targets,ALL_EXPECTED:'Все ожидаемые',QC_SELECTED:'Подтверждено QC',
  EXPLICIT_INCLUDE:'Явно оставлены',EXPLICIT_EXCLUDE:'Исключены',ALL_IDS:'Все ID',
  WITHOUT_BAD:'Без доказанных BAD',WITHOUT_BAD_OR_CENSORED:'Без BAD и усечённых',
  N_intersect:'Пересекающие ID',N_anchor:'Геометрические якоря',N_P10:'Полные P10',
  OBSERVED_CORE:'Наблюдение',SCENARIO_40_FROM_CORE:'Сценарий 40 мкм',GUARD:'Внутри guard',EDGE:'Край CORE'};
const rosters=Object.fromEntries(Object.entries(data.summary.cohorts).map(([k,v])=>[k,new Set(v.scene_ids)]));
const views=[];let selected=null,panelNumber=0,savedScenario=null;
function node(tag,text,parent) {
  const el=document.createElement(tag);
  if(text!==null)el.textContent=text;
  if(parent)parent.append(el);
  return el;
}
function format(x) {
  return x==null?'—':typeof x==='number'?new Intl.NumberFormat('ru-RU',{maximumSignificantDigits:5}).format(x):names[x]||String(x);
}
async function expand(value) {
  const bytes=Uint8Array.from(atob(value),x=>x.charCodeAt(0));
  return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
}
const requests=new Map();
function load(file,type) {
  if(requests.has(file))return requests.get(file);
  const promise=new Promise((resolve,reject)=>{
    const script=node('script',null,document.head);
    script.onload=()=>{const data=script.dataset.payload;script.remove();data?resolve(expand(data)):reject(Error('Пустая порция'));};
    script.onerror=()=>{script.remove();reject(Error('Не удалось открыть '+file));};
    script.dataset.type=type;script.src=file;
  });
  requests.set(file,promise);
  // A bounded cache keeps the offline report responsive on large projects.
  if(requests.size>24)requests.delete(requests.keys().next().value);
  return promise;
}
function registered(type,value) {
  const script=document.currentScript;
  if(script && script.dataset.type===type)script.dataset.payload=value;
}
window.registerPoints=value=>registered('points',value);
window.registerExact=value=>registered('exact',value);
function commonFilter(point,panel,settings) {
  const [x,y,label,axes,source,extra]=point;
  if(panel.domain&&panel.locked.includes("domain")&&axes.domain!==panel.domain)return false;
  for(const [k,v] of Object.entries(settings)){
    if(!v||panel.locked.includes(k))continue;
    if(Object.hasOwn(axes,k)&&axes[k]!==v)return false;
  }
  if(settings.cohort&&!panel.locked.includes('cohort')&&!axes.cohort&&axes.scene_id&&!rosters[settings.cohort].has(axes.scene_id))return false;
  if(settings.filter&&!panel.locked.includes('filter')&&extra.filters&&!extra.filters.includes(settings.filter))return false;
  if(settings.target&&extra.targets&&!extra.targets.includes(settings.target))return false;
  return !extra.domains||extra.domains.includes(settings.domain);
}
function sNode(parent,tag,attrs,text) {
  const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v);
  if(text)el.textContent=text;
  parent.append(el);return el;
}
function showPoint(mark,p,panel) {
  mark.setAttribute('role','button');mark.setAttribute('tabindex','0');
  sNode(mark,'title',{},[p[2],...panel.ys.map((y,i)=>y+' '+format(p[1][i])),p[3].domain,p[3].depth,p[5].state,
      p[5].denominator==null?null:'знаменатель '+format(p[5].denominator)].filter(Boolean).join(' · '));
  mark.addEventListener('click',()=>inspect(p));
  mark.addEventListener('keydown',e=>{if(e.key==='Enter')inspect(p);});
}
function graph(container,rows,panel) {
  container.replaceChildren();
  const valid=rows.filter(r=>r[0]!=null&&r[1].some(v=>typeof v==='number'));
  if(!valid.length){
    node('p',[panel.reason,rows[0]?.[5]?.reason].filter(Boolean).join(' · ')||'Для этого среза числовых строк нет.',container).className='chart-message';
    return;
  }
  const limit=950;
  const points=valid.length<=limit?valid:Array.from({length:limit},(_,i)=>valid[Math.round(i*(valid.length-1)/(limit-1))]);
  const levels=[...new Set(points.map(p=>p[0]))];
  const continuous=levels.every(x=>typeof x==='number');
  const cx=new Map(levels.map((v,i)=>[v,continuous?v:i]));
  const xmin=Math.min(...cx.values()),xmax=Math.max(...cx.values()),dx=xmax-xmin||1;
  const Y=points.flatMap(p=>p[1].filter(y=>typeof y==='number'));
  let ymin=Math.min(...Y),ymax=Math.max(...Y);
  if(panel.kind==='bar'){ymin=Math.min(ymin,0);ymax=Math.max(ymax,0);}
  if(ymin===ymax){ymin-=.5;ymax+=.5;}
  const X=x=>66+(cx.get(x)-xmin)/(dx||1)*553, y=v=>207-(v-ymin)/(ymax-ymin)*170;
  const svg=sNode(container,'svg',{viewBox:'0 0 665 260',role:'group','aria-label':panel.title});
  sNode(svg,'rect',{x:0,y:0,width:665,height:260,fill:'#fff'});
  for(let i=0;i<=5;i++){
    const v=ymin+(ymax-ymin)*i/5;
    sNode(svg,'line',{x1:58,x2:629,y1:y(v),y2:y(v),stroke:'#dce6ee'});
    sNode(svg,'text',{x:5,y:y(v)+3},format(v));
  }
  const labels=levels.length<=6?levels:Array.from({length:5},(_,i)=>levels[Math.round(i*(levels.length-1)/4)]);
  for(const v of labels){
    const label=format(v);sNode(svg,'text',{x:Math.max(62,Math.min(614,X(v))),y:224,'text-anchor':'middle'},label.length>17?label.slice(-13):label);
  }
  sNode(svg,'text',{x:58,y:15},panel.unit);
  if(panel.x_unit)sNode(svg,'text',{x:330,y:245,'text-anchor':'middle'},panel.x_unit);
  const series=new Map();
  for(const p of points)p[1].forEach((v,j)=>{
    if(typeof v!=='number')return;
    const key=p[2]+' · '+panel.ys[j];
    if(!series.has(key))series.set(key,[]);
    series.get(key).push([p,v]);
  });
  if(panel.kind==='box'){
    points.forEach((p,i)=>{
      if(!p[1].every(v=>typeof v==='number'))return;
      const [q10,q25,median,q75,q90]=p[1],xx=X(p[0])+((i%5)-2)*7;
      const color=data.colors[i%data.colors.length],g=sNode(svg,'g',{});
      sNode(g,'line',{x1:xx,x2:xx,y1:y(q10),y2:y(q90),stroke:color});
      sNode(g,'rect',{x:xx-4,y:y(q75),width:8,height:Math.max(1,y(q25)-y(q75)),fill:color,opacity:.45});
      sNode(g,'line',{x1:xx-5,x2:xx+5,y1:y(median),y2:y(median),stroke:color});
      showPoint(g,p,panel);
    });
  }else{
    let i=0;
    for(const [label,rs] of series){
      const color=data.colors[i%data.colors.length],scenario=label.includes('40 мкм');
      rs.sort((a,b)=>cx.get(a[0][0])-cx.get(b[0][0]));
      if(panel.kind==='line'&&rs.length>1)
        sNode(svg,'polyline',{points:rs.map(([p,v])=>X(p[0])+','+y(v)).join(' '),fill:'none',stroke:color,
          'stroke-width':1.5,'stroke-dasharray':scenario?'5 4':'none'});
      for(const [p,v] of rs){
        let m;
        if(panel.kind==='bar'){
          const width=Math.max(1.5,Math.min(18,550/(Math.max(1,levels.length)*series.size*1.4)));
          m=sNode(svg,'rect',{x:X(p[0])+(i-(series.size-1)/2)*width-width/2,y:Math.min(y(0),y(v)),
            width:width-.5,height:Math.max(1,Math.abs(y(0)-y(v))),fill:color});
        }else{
          m=sNode(svg,'circle',{cx:X(p[0]),cy:y(v),r:points.length>300?2:3,fill:scenario?'white':color,stroke:color});
        }
        showPoint(m,p,panel);
      }
      i++;
    }
  }
  const legend=node('div',null,container);legend.className='legend';
  [...series.keys()].slice(0,18).forEach((v,i)=>{
    const item=node('span',null,legend),chip=node('i',null,item);chip.style.background=data.colors[i%data.colors.length];
    item.append(v.replaceAll('488_soma','TH').replaceAll('647_soma','NeuN').replaceAll('DAPI_nucleus','DAPI'));
  });
  if(series.size>18)node('small','Показаны 18 подписей. Остальные в точных строках.',legend);
  if(valid.length>limit)node('p','График показывает '+limit+' из '+valid.length+' числовых точек. Таблица доступна полностью.',container).className='muted';
}
async function inspect(p) {
  const [table,file,index]=p[4];
  $('source-link').replaceChildren();
  node('span',table+' · '+file+' · строка '+(index+1)+' · ', $('source-link'));
  const a=node('a','Скачать исходную порцию',$('source-link'));a.href='../snapshot/tables/'+file;a.download=file;
  $('exact-row').textContent='Загрузка строки…';$('exact-row').dataset.key=file+':'+index;
  try{
    const source=(await load('exact/'+file+'.js','exact')).split('\n')[index];
    if($('exact-row').dataset.key!==file+':'+index)return;
    const row=JSON.parse(source);$('exact-row').textContent=JSON.stringify(row,null,2);
    if(p[5].model_path){
      const link=node('a','Замороженная модель', $('source-link'));
      link.href='../snapshot/'+p[5].model_path;link.download='cluster-model.json';
    }
    if(p[5].source_unit_key||p[5].unit_key){
      const unit=p[5].source_unit_key||p[5].unit_key,object=p[5].object_key||'';
      const scene=node('a','Открыть XY/XZ/YZ в COMPASS',$('source-link'));
      scene.href='../inspect/'+encodeURIComponent(unit)+'/'+encodeURIComponent(object||'unit');
      const b=node('button','Скопировать ID',$('source-link'));
      b.onclick=()=>{const text=p[5].object_key||p[5].source_unit_key||p[5].unit_key;
        if(navigator.clipboard)navigator.clipboard.writeText(text);else window.prompt('ID для просмотрщика COMPASS',text);};
    }
  }catch(error){$('exact-row').textContent=String(error);}
}
function slice(container,rows,panel){
  container.replaceChildren();let page=0;const size=15;
  if(!rows.length){node('p','Доступные и пропущенные строки для выбранного среза отсутствуют.',container);return;}
  const controls=node('div',null,container),prev=node('button','Назад',controls),next=node('button','Далее',controls),label=node('span',null,controls);
  const table=node('table',null,container),head=node('tr',null,node('thead',null,table));
  [panel.x,...panel.ys,'Серия / состояние','Данные'].forEach(v=>node('th',v,head));const body=node('tbody',null,table);
  function draw(){
    body.replaceChildren();const first=page*size,last=Math.min(rows.length,first+size);
    label.textContent=(first+1)+'–'+last+' из '+rows.length;prev.disabled=page===0;next.disabled=last===rows.length;
    for(const p of rows.slice(first,last)){
      const r=node('tr',null,body);
      [p[0],...p[1],p[2]+' '+(p[5].state||'')].forEach(v=>node('td',format(v),r));
      const b=node('button','Строка',node('td',null,r));b.onclick=()=>inspect(p);
    }
  }
  prev.onclick=()=>{page--;draw();};next.onclick=()=>{page++;draw();};draw();
}
function setupView(key){
  const parent=node('article',null,$('views'));parent.className='view';
  const head=node('div',null,parent);head.className='view-head';node('h3','Вид '+key,head);
  const pin=node('button','Закрепить',head);pin.setAttribute('aria-pressed','false');
  const area=node('div',null,parent);area.className='controls';const selects={};
  const extra=node('details',null,parent);
  node('summary','Сцена, семья съёмки и вариант модели',extra);
  const advanced=node('div',null,extra);advanced.className='controls';
  const primary=new Set(['cohort','domain','filter','count_rule','depth','target']);
  for(const [name,label] of Object.entries(axisNames)){
    const group=node('label',label,primary.has(name)?area:advanced);
    const s=node('select',null,group);selects[name]=s;
    if(!['cohort','domain','filter','count_rule','depth'].includes(name)){
      const option=node('option','Все',s);option.value='';
    }
    for(const v of data.options[name]||[]){
      const o=node('option',format(v),s);o.value=v;
    }
    s.value=data.defaults[name];s.addEventListener('change',draw);
  }
  const chart=node('div',null,parent);chart.className='chart';
  const list=node('div',null,parent);list.className='slice';
  const result={selects,chart,list,pin,locked:false,rows:[]};views.push(result);
  pin.onclick=()=>{result.locked=!result.locked;pin.setAttribute('aria-pressed',String(result.locked));
    pin.textContent=result.locked?'Снять закрепление':'Закрепить';draw();};
}
function getSettings(view){
  return Object.fromEntries(Object.entries(view.selects).map(([k,s])=>[k,s.value]));
}
async function draw(){
  const generation=++panelNumber,panel=selected;
  if(!panel)return;
  $('panel-title').textContent=panel.title;
  $('panel-note').textContent=panel.id+' · '+panel.source_table+' · PDF стр. '+panel.pdf_page+
    ' · числовых строк по всем срезам '+panel.coverage.numeric+'/'+panel.coverage.total;
  $('sensitivity').hidden=!panel.id.startsWith('TH-SENSITIVITY');$('save-sensitivity').disabled=true;savedScenario=null;
  for(const view of views){view.chart.replaceChildren();node('p','Загрузка панелей…',view.chart);view.list.replaceChildren();}
  try{
    const pts=[];
    for(const part of panel.chunks){
      const rows=JSON.parse(await load(part.file,'points'));
      if(generation!==panelNumber)return;
      for(const row of rows)pts.push(row);
    }
    for(const view of views){
      const settings=getSettings(view);
      if(panel.domain&&(settings.domain==='CORE'||panel.locked.includes('domain')))settings.domain=panel.domain;
      if(panel.one_scene&&!settings.scene_id){
        settings.scene_id=data.summary.cohorts[settings.cohort].scene_ids[0]||'';
      }
      for(const [axis,s] of Object.entries(view.selects))s.disabled=view.locked||panel.locked.includes(axis);
      const rows=pts.filter(p=>commonFilter(p,panel,settings));view.rows=rows;
      graph(view.chart,rows,panel);slice(view.list,rows,panel);
    }
  }catch(error){for(const view of views){view.chart.replaceChildren();node('p',String(error),view.chart);}}
}
function setup(){
  $('scope').textContent=data.environment+' · '+(data.owner_acceptance?'подтверждено владельцем':'инженерная редакция')+' · '+data.snapshot;
  const s=data.summary;
  const masks=s.missing_units ? s.verified_units+' / '+s.units : s.units;
  for(const [value,label] of [[s.scenes,'Сцены'],[masks,'Принятые маски'],[s.objects,'Объектные ID'],
    [s.cohorts.QC_SELECTED.scenes,'Сцены QC'],[s.numeric_RAW_units,'Нативный RAW'],[s.tissue_units,'Тканевая опора']]){
    const card=node('div',null,$('cards'));card.className='card';node('strong',value,card);node('span',label,card);
  }
  setupView('A');setupView('B');views[1].selects.filter.value='WITHOUT_BAD_OR_CENSORED';
  const buttons=[];
  data.groups.forEach((name,i)=>{
    const group=node('details',null,$('panels'));group.open=i===0;node('summary',name,group);
    for(const p of data.panels.filter(v=>v.group===i)){
      const b=node('button',p.title,group);buttons.push(b);b.type='button';b.setAttribute('aria-pressed','false');
      b.onclick=()=>{for(const other of buttons)other.setAttribute('aria-pressed',String(other===b));selected=p;draw();};
    }
  });
  const table=node('table',null,$('index'));
  const header=node('tr',null,table);['Таблица','Строки','Части','Первая порция'].forEach(v=>node('th',v,header));
  for(const [name,m] of Object.entries(data.tables)){
    const r=node('tr',null,table);
    [name,m.rows,m.shards.length].forEach(v=>node('td',v,r));
    const cell=node('td',null,r);if(m.shards.length){
      const file=m.shards[0].file,a=node('a',file,cell);a.href='../snapshot/tables/'+file;a.download=file;
    }
  }
  const params=['u_TH','m_TH','u_NeuN','m_NeuN'],input={};
  for(const k of params){
    const l=node('label',k,$('ranges'));
    input[k]=[0,1].map(i=>{const e=node('input',null,l);e.type='number';e.min=0;e.step=1;
      e.placeholder=i?'макс.':'мин.';e.setAttribute('aria-label',k+' '+e.placeholder);return e;});
  }
  $('calculate').onclick=()=>{
    const p=views[0].rows.find(p=>Number.isInteger(p[5].N_TH));
    const bounds=Object.fromEntries(params.map(k=>[k,input[k].map(e=>e.valueAsNumber)]));
    if(!p){$('scenario-result').textContent='Выберите область с наблюдаемой парой TH и NeuN.';return;}
    const {N_TH,N_NeuN,delta}=p[5], [a,b,c,d]=params.map(k=>bounds[k]);
    if(Object.values(bounds).some(([x,y])=>!Number.isSafeInteger(x)||!Number.isSafeInteger(y)||x<0||x>y)||a[1]>N_TH||c[1]>N_NeuN){
      $('scenario-result').textContent='Введите неотрицательные целые границы. Лишние ID ограничены наблюдаемым счётом.';
      savedScenario=null;$('save-sensitivity').disabled=true;return;
    }
    const minimum=delta-a[1]+b[0]+c[0]-d[1],maximum=delta-a[0]+b[1]+c[1]-d[0];
    savedScenario={snapshot:data.snapshot,source:p[4],axes:p[3],N_TH,N_NeuN,delta,bounds,minimum,maximum};
    $('scenario-result').textContent='Наблюдаемая разность '+format(delta)+' · диапазон Δ* ['+format(minimum)+'; '+format(maximum)+']';
    $('save-sensitivity').disabled=false;
  };
  $('save-sensitivity').onclick=()=>{
    if(!savedScenario)return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(savedScenario,null,2)],{type:'application/json'}));
    const a=node('a',null);a.href=url;a.download='compass-count-sensitivity.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  buttons[0]?.click();
}
setup();
