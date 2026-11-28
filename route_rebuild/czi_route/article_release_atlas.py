"""Offline field and source-ID navigation, using prepared tables with no RAW access."""
from itertools import islice
from zipfile import ZipFile
import json
from .analysis_contracts import require
from .article_release_panels import TARGETS
from .core import canonical


def prepare(stage, folder, snapshot, boundary):
    atlas=stage/'atlas'
    atlas.mkdir()
    roster=[]
    with (ZipFile(folder/'sources/F03/fields.zip') as geometry,
          ZipFile(folder/'sources/F04/photometry.zip') as photo,
          ZipFile(folder/'sources/F05/profiles.zip') as model):
        def entries(book):
            return {(r['animal'],r['scene']):r for r in json.loads(book.read('index.json'))}
        gs,ps,ms=map(entries,(geometry,photo,model))
        require(set(gs)==set(ps)==set(ms),'ARTICLE_RELEASE_ROSTER')
        for animal in snapshot['order']:
            ids=iter(sorted(s for a,s in gs if a==animal))
            selected=snapshot['cohorts'][animal]['selected']
            while addresses:=list(islice(ids,16)):
                name='fields-'+str(len(roster))+'.js'
                chunk={}
                for scene in addresses:
                    boundary()
                    key=(animal,scene)
                    g=json.loads(geometry.read(gs[key]['file']))
                    p=json.loads(photo.read(ps[key]['file']))
                    rec=dict(animal=animal,scene=scene,czi=g['source'],selectors=g['selectors'],grid=g['grid'],channels={})
                    roster.append(dict(animal=animal,scene=scene,czi=g['source'],selectors=g['selectors'],
                                       core=g['core_source_z'],qc=None if selected is None else scene in selected,file=name))
                    for t in TARGETS:
                        m=json.loads(model.read(ms[key]['prefix']+'/'+t+'.json'))
                        require(g['source']==p['source']==m['source'] and m['scene']==scene,'ARTICLE_RELEASE_ROSTER')
                        labels={r['id']:r for r in m['rows']}
                        c=p['channels'][t]
                        objs=[]
                        for obj in c['objects']:
                            lo=labels[obj['id']]
                            require(lo['key']==obj['key'],'ARTICLE_RELEASE_OBJECT')
                            objs.append(dict(id=obj['id'],key=obj['key'],xyz=obj['point'],z=obj['z'],core=obj['core'],
                                        complete=obj['complete'],flags=lo['flags'],known=lo['known'],regions=lo['regions'],
                                        q_raw=obj['q_raw'],q_net=obj['q_net'],rank=lo['values'].get('relative_q_net_percentile'),
                                        components={k:v['component'] for k,v in lo['assignments'].items()}))
                        rec['channels'][t]=objs
                    chunk[scene]=rec
                (atlas/name).write_bytes(b'window.COMPASS_FIELDS='+canonical(chunk)+b';\n')
    (atlas/'roster.js').write_bytes(b'window.COMPASS_ROSTER='+canonical(roster)+b';\n')
    return roster


def page(stage, lang):
    ru=lang=='ru'
    title='Поля и исходные ID' if ru else 'Fields and original IDs'
    from html import escape
    labels=(('Проект','Поле · CZI','Канал','Исходный ID','Координаты якоря (XY, мкм)','Нет объектов','Слой Z') if ru else
            ('Project','Field · CZI','Channel','Original ID','Anchor coordinates (XY, µm)','No objects','Z plane'))
    content=''.join('<label>'+escape(text)+' <select id="'+id+'"></select></label> ' for text,id in zip(labels[:4],('animal','field','marker','object')))
    text=f'''<!doctype html><html lang="{lang}"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title}</title><link rel="stylesheet" href="../report.css"><body><main><h1>{title}</h1>{content}
<nav><a id="language" href="index-{'en' if ru else 'ru'}.html">{'English' if ru else 'Русский'}</a></nav>
<p aria-live="polite" id="address"></p>
<p aria-live="polite" id="details"></p><h2>{labels[4]}</h2><svg role="img" id="map" viewBox="0 0 530 320" style="width:min(100%,650px);height:auto"></svg>
<details><summary>{'Полные адреса и измерения' if ru else 'Full addresses and measurements'}</summary>
<pre id="evidence"></pre></details></main><script src="roster.js"></script><script src="atlas.js"></script></body></html>'''
    (stage/'atlas'/('index-'+lang+'.html')).write_text(text,encoding='utf-8')


SCRIPT="""'use strict';
const byId=id=>document.getElementById(id), opts=(id,items)=>byId(id).replaceChildren(...items.map(([label,v])=>new Option(label,v)));
const index=window.COMPASS_ROSTER, params=new URLSearchParams(location.search);
const value=id=>byId(id).value, en=document.documentElement.lang==='en';
const listZ=z=>!Array.isArray(z)||!z.length?'—':z.length>1&&z.every((v,i)=>!i||v===z[i-1]+1)?z[0]+'–'+z[z.length-1]:z.join(', ');
const format=n=>typeof n==='number'?n.toLocaleString(en?'en-GB':'ru-RU',{maximumFractionDigits:2}):'—';
let generation=0,record=null,address=null,group=[],czi=params.get('czi'),requestedId=params.get('object');
const report=(ru,eng)=>{byId('details').textContent=en?eng:ru;};
const markers=[['AF488','488_soma'],['AF647','647_soma'],['DAPI','DAPI_nucleus']];
opts('animal',[...new Set(index.map(i=>i.animal))].map(a=>[a,a]));
opts('marker',markers);
function link(){
  const address=new URLSearchParams({animal:value('animal'),scene:value('field'),target:value('marker')});
  if(czi)address.set('czi',czi);
  if(value('object'))address.set('object',value('object'));
  byId('language').href='index-'+(en?'ru':'en')+'.html?'+address.toString();
}
function fields(scene){
  const rows=index.filter(i=>i.animal===value('animal')&&(!czi||czi===i.czi));
  opts('field',rows.map(i=>[i.scene.slice(0,12)+' · '+i.czi.slice(0,9),i.scene]));
  if(scene)byId('field').value=scene;
  load();
}
function load(){
  const seq=++generation;
  record=null;address=null;group=[];opts('object',[]);draw();
  const r=index.find(i=>i.animal===value('animal')&&i.scene===value('field'));
  if(!r){byId('address').textContent='';report('Поле или CZI отсутствует в выпуске','Field or CZI absent from this edition');return;}
  address=r;
  const where=Object.entries(r.selectors).map(([k,v])=>k+' '+v).join(' / ');
  const qc=r.qc===null?'?':r.qc?(en?'included':'включено'):(en?'excluded':'исключено');
  byId('address').textContent=(en?'Field ':'Поле ')+r.scene.slice(0,12)+' · CZI '+r.czi.slice(0,12)+' · '+where+' · CORE Z '+listZ(r.core)+' · QC '+qc;
  report('Загрузка поля…','Loading field…');
  const script=document.createElement('script');script.src=r.file;
  script.onload=()=>{if(seq===generation){record=window.COMPASS_FIELDS[r.scene];objects();}script.remove();};
  script.onerror=()=>{if(seq===generation)report('Не удалось прочитать поле','Could not read field');script.remove();};
  document.head.append(script);
}
function objects(){
  if(!record)return;
  group=record.channels[value('marker')]||[];
  opts('object',group.map(o=>[String(o.id),o.id]));
  if(requestedId!==null){
    byId('object').value=requestedId;requestedId=null;
    if(!value('object')){draw();report('Исходный ID отсутствует в этом поле и канале','Original ID absent from this field and marker');return;}
  }
  draw();
}
function draw(){const svg=byId('map');svg.replaceChildren();link();
const id=value('object'),chosen=group.find(o=>String(o.id)===id);
byId('evidence').textContent=address?JSON.stringify({field:address,object:chosen||null},null,2):'';
if(chosen){
 const position=Array.isArray(chosen.xyz)?chosen.xyz.map(format).join(', '):'—';
 byId('details').textContent='ID '+chosen.id+' · XYZ ('+(en?'µm':'мкм')+') '+position+' · Z '+listZ(chosen.z)+
    ' · '+(en?'RAW signal':'Сигнал RAW')+' '+format(chosen.q_raw)+' ADU';
}
else if(record)report('Нет объектов','No objects');else byId('details').textContent='';
if(!record)return;
const [dy,dx]=record.grid.spacing_zyx_um.slice(1),[oy,ox]=[record.grid.origin_xyz_um[1],record.grid.origin_xyz_um[0]];
let xmax=record.grid.shape_yx[1]*dx,ymax=record.grid.shape_yx[0]*dy;
for(const o of group){if(!o.xyz)continue;let c=document.createElementNS('http://www.w3.org/2000/svg','circle');let scale=Math.min(490/xmax,285/ymax);
for(const [k,v] of Object.entries({cx:15+(o.xyz[0]-ox)*scale,cy:15+(o.xyz[1]-oy)*scale,r:String(o.id)===id?5:3,fill:String(o.id)===id?'#dd6825':'#167587'}))c.setAttribute(k,v);
c.onclick=()=>{byId('object').value=String(o.id);draw();};svg.append(c);}}
byId('animal').onchange=()=>{czi=null;requestedId=null;fields();};
byId('field').onchange=()=>{requestedId=null;load();};
byId('marker').onchange=()=>{requestedId=null;objects();};
byId('object').onchange=draw;
if(params.has('animal'))byId('animal').value=params.get('animal');
if(params.has('target'))byId('marker').value=params.get('target');
if(value('marker'))fields(params.get('scene'));
else report('Канал отсутствует в выпуске','Marker absent from this edition');
"""
