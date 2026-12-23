# -*- coding: utf-8 -*-
"""`gal` 子命令的 HTML 渲染层（确定性，无 LLM）：
把 profile + 逐章剧本合并为 Story-to-game 兼容剧本 JSON，并渲染成
「内嵌 JSON + 紧凑运行时」的自包含单文件 game.html（Pulpifier 单文件模式）。

- build_story(profile, chapters)：跨章接线（NEXT_CHAPTER/端点接下一章首节点、
  末章非结局端点走 default 路由兜底）、成就/变量自动收集、进度百分比；
- validate_story(story)：确定性校验（start 存在、引用闭环、结局双层、
  成就已定义），失败抛出 ValueError（编排器如实报告，不静默）；
- render_html(story, title, assets)：单文件 HTML（运行时支持 线性/选项/场景转场/
  氛围特效/条件路由/flags/val/成就/多结局/自动与手动存档/章节选择/回放统计；
  assets 可选：{'bg': {scene_id: data_uri}, 'char': {speaker: data_uri}}，
  有图时显示背景与说话人立绘，无图时保持纯文本外观）。

script.json 与 Story-to-game 启动器规范兼容（meta/startNodeId/variables/
achievements/nodes），可直接导入其启动器游玩。
"""

import json
import re
from typing import Dict, List, Optional, Tuple

from .gal_agent import NEXT_CHAPTER
from .gal_models import GalChapter, ProfileBundle

# Story-to-game 合法氛围/特效集合（运行时与校验共用）
AMBIENTS = {'none', 'rain', 'wind', 'tide', 'sea', 'heat', 'static'}
EFFECTS = {'shake', 'blur', 'noise', 'flash', 'blackout', 'silence',
           'pulse', 'breath', 'glitch', 'drown', 'heatwave', 'heat', 'cold',
           'red', 'blood'}
_NARRATOR = {'系统', 'System', '旁白', 'Narrator'}
_ID_SAFE = re.compile(r'^[a-z0-9_]+$')


def slugify(text: str) -> str:
    """ASCII 安全 id（小写字母/数字/下划线）。"""
    s = re.sub(r'[^0-9A-Za-z_]+', '_', str(text)).strip('_').lower()
    return s or 'x'


# ──── 剧本合并（确定性接线）────────────────────────────────


def _scene_obj(profile: ProfileBundle, scene_ref: Optional[str],
               auto: Dict[str, dict]) -> Optional[dict]:
    """节点 scene 引用 → Story-to-game scene 对象；未知场景名自动登记为过场。"""
    if scene_ref is None or not str(scene_ref).strip():
        return None
    ref = str(scene_ref).strip()
    for s in profile.scenes:
        if s.id == ref or s.name == ref:
            obj = {'id': s.id, 'name': s.name, 'type': s.scene_type,
                   'description': s.description}
            if s.ambient and s.ambient != 'none':
                obj['ambient'] = s.ambient
            return obj
    key = slugify(ref)
    if key not in auto:
        auto[key] = {'id': key, 'name': ref, 'type': 'transient',
                     'description': ''}
    return dict(auto[key])


def build_story(profile: ProfileBundle, chapters: List[GalChapter]) -> dict:
    """合并全部改编章为 Story-to-game 兼容剧本 dict。"""
    m = profile.meta
    nodes: Dict[str, dict] = {}
    endings: List[str] = []
    variables: dict = {m.variable_name: m.initial_variable}
    achievements: dict = {}
    auto_scenes: Dict[str, dict] = {}

    def gid(ch_no: int, node_id: str) -> str:
        return f'ch{ch_no:03d}_{node_id}'

    first_ids: Dict[int, str] = {}
    for ch in chapters:
        first_ids[ch.chapter_no] = gid(ch.chapter_no, ch.nodes[0].id)
    total = len(chapters)

    for idx, ch in enumerate(chapters):
        is_last = idx == total - 1
        next_first = first_ids.get(ch.chapter_no + 1)
        ch_nodes = ch.nodes
        n_all = len(ch_nodes)
        for j, n in enumerate(ch_nodes):
            id_ = gid(ch.chapter_no, n.id)
            node: dict = {'segments': [], 'choices': []}
            if j == 0:
                node['chapterTitle'] = ch.title
                node['progress'] = 0
            elif not n.is_ending:
                node['progress'] = max(
                    1, min(99, round(100 * j / max(1, n_all - 1))))
            sc = _scene_obj(profile, n.scene, auto_scenes)
            if sc:
                node['scene'] = sc
            if n.ambient:
                node['ambient'] = n.ambient
            if n.effect:
                node['effect'] = n.effect
            for seg in n.segments:
                d: dict = {'text': seg.text}
                if seg.speaker:
                    d['speaker'] = seg.speaker
                if seg.effect:
                    d['effect'] = seg.effect
                node['segments'].append(d)
            for c in n.choices:
                cd: dict = {'text': c.text}
                if c.condition:
                    cd['condition'] = c.condition
                if c.changes:
                    chg: dict = {}
                    if c.changes.val is not None:
                        chg['val'] = c.changes.val
                    if c.changes.val_set is not None:
                        chg['valSet'] = c.changes.val_set
                    if c.changes.set:
                        chg['set'] = dict(c.changes.set)
                    if c.changes.add_flag:
                        chg['addFlag'] = c.changes.add_flag
                    if c.changes.important_flag:
                        v = c.changes.important_flag
                        if '｜' in v:
                            fid, label = v.split('｜', 1)
                            chg['importantFlag'] = {'id': fid.strip(),
                                                    'label': label.strip()}
                        else:
                            chg['importantFlag'] = v
                    if c.changes.unlock_achievement:
                        chg['unlockAchievement'] = c.changes.unlock_achievement
                    if chg:
                        cd['changes'] = chg
                        for k, v in c.changes.set.items():
                            variables.setdefault(k, False)
                        if c.changes.unlock_achievement:
                            aid = c.changes.unlock_achievement
                            achievements.setdefault(
                                aid, {'title': aid,
                                      'description': '关键选择解锁'})
                if c.effect:
                    cd['effect'] = c.effect
                cd['next'] = (next_first if c.next == NEXT_CHAPTER
                              else gid(ch.chapter_no, c.next))
                node['choices'].append(cd)
            if n.next:
                node['next'] = (next_first if n.next == NEXT_CHAPTER
                                else gid(ch.chapter_no, n.next))
            if n.is_ending:
                node['isEnding'] = True
                node['title'] = n.ending.title if n.ending else '结局'
                if n.ending:
                    node['type'] = n.ending.ending_type
                    node['description'] = n.ending.description
                    node['closing'] = n.ending.closing
                    if n.ending.achievement:
                        node['achievement'] = n.ending.achievement
                        achievements.setdefault(
                            n.ending.achievement,
                            {'title': n.ending.title,
                             'description': '抵达该结局解锁'})
                    else:
                        aid = f'ach_{slugify(id_)}'
                        node['achievement'] = aid
                        achievements.setdefault(
                            aid, {'title': n.ending.title,
                                  'description': n.ending.ending_type + ' 结局'})
                node['progress'] = 100
                endings.append(id_)
            elif not is_last:
                # 端点（无 next/choices）接下一章首节点
                if not node.get('next') and not node['choices']:
                    if next_first:
                        node['next'] = next_first
            else:
                # 末章非结局端点：default 路由兜底到第一个结局
                if not node.get('next') and not node['choices'] and endings:
                    node['routes'] = [{'condition': 'default',
                                       'next': endings[0]}]
            nodes[id_] = node

    story = {
        'meta': {
            'title': m.title, 'author': m.author, 'version': m.version,
            'description': m.description, 'ambient': m.ambient,
            'cover': {'label': m.cover_label, 'tagline': m.cover_tagline},
            'variableName': m.variable_name,
            'initialVariable': m.initial_variable,
        },
        'startNodeId': first_ids[chapters[0].chapter_no],
        'variables': variables,
        'achievements': achievements,
        'nodes': nodes,
    }
    # 结局类型收束：末章无结局时兜底（校验器已保证，这里防御性处理）
    if not endings:
        fb = gid(chapters[-1].chapter_no, chapters[-1].nodes[-1].id)
        node = nodes.get(fb) or {}
        if not node.get('isEnding'):
            node['isEnding'] = True
            node['title'] = '结局：未完待续'
            node['type'] = 'NORMAL ENDING'
            node['description'] = '故事暂告一段落。'
            node['closing'] = '—— 全文完 ——'
            node['progress'] = 100
            endings.append(fb)
            nodes[fb] = node
            story['nodes'] = nodes
    story['endings'] = endings
    return story


# ──── 确定性校验（渲染前门禁）─────────────────────────────


def validate_story(story: dict) -> List[str]:
    issues: List[str] = []
    nodes = story.get('nodes') or {}
    start = story.get('startNodeId')
    if not nodes:
        issues.append('nodes 为空')
        return issues
    if not start or start not in nodes:
        issues.append(f'startNodeId {start!r} 不存在于 nodes')
    defined = set(nodes)
    endings = 0
    for id_, n in nodes.items():
        for c in n.get('choices') or []:
            if not c.get('next') or c['next'] not in defined:
                issues.append(f'节点 {id_} 选项 next={c.get("next")!r} 悬空')
        if n.get('next') and n['next'] not in defined:
            issues.append(f'节点 {id_} next={n["next"]!r} 悬空')
        for r in n.get('routes') or []:
            if not r.get('next') or r['next'] not in defined:
                issues.append(f'节点 {id_} route next={r.get("next")!r} 悬空')
        if n.get('isEnding'):
            endings += 1
            if not n.get('description') or not n.get('closing'):
                issues.append(f'结局 {id_} 缺 description/closing 双层')
        for s in n.get('segments') or []:
            if not s.get('text'):
                issues.append(f'节点 {id_} 存在空 segment')
    for ach in {n.get('achievement') for n in nodes.values()
                if isinstance(n, dict)} - {None}:
        if ach not in (story.get('achievements') or {}):
            issues.append(f'结局引用了未定义成就 {ach!r}')
    for aid in {c.get('changes', {}).get('unlockAchievement')
                for n in nodes.values() for c in n.get('choices') or []} - {None}:
        if aid and aid not in (story.get('achievements') or {}):
            issues.append(f'选项引用了未定义成就 {aid!r}')
    if endings < 1:
        issues.append('无结局节点')
    return issues


# ──── 单文件 HTML 渲染 ─────────────────────────────────────

_HTML_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{--bg:#14151c;--panel:#1d1f2a;--ink:#e8e6df;--dim:#9a9aa5;--acc:#c9a86a;
--acc2:#7fd1c8;--line:#33354a;--shadow:0 12px 40px rgba(0,0,0,.45)}
html[data-color="light"]{--bg:#f4f1ea;--panel:#ffffff;--ink:#2a2a30;--dim:#8a8a93;
--acc:#a3803f;--acc2:#2f8f85;--line:#e2ddd2;--shadow:0 12px 40px rgba(80,70,50,.15)}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{background:var(--bg);color:var(--ink);font-family:"Songti SC","Noto Serif CJK SC",serif;
font-size:calc(17px*var(--fs,1));overflow:hidden}
#bg{position:fixed;inset:0;background-size:cover;background-position:center;
background-repeat:no-repeat;opacity:0;transition:opacity .8s ease;z-index:0}
#bg.on{opacity:1}
#bg::after{content:"";position:absolute;inset:0;
background:linear-gradient(to bottom,rgba(8,10,16,.18),rgba(8,10,16,.05) 40%,rgba(8,10,16,.78))}
#sprites{position:fixed;inset:0;pointer-events:none;display:flex;
justify-content:center;align-items:flex-end;z-index:0}
#sprite{height:82vh;max-width:56vw;object-fit:contain;opacity:0;
transform:translateY(10px);transition:opacity .45s ease,transform .45s ease;
filter:drop-shadow(0 10px 26px rgba(0,0,0,.5))}
#sprite.on{opacity:1;transform:none}
#stage{position:fixed;inset:0;display:flex;align-items:flex-end}
.card{position:relative;margin:0 4vw 4vh;max-width:860px;width:100%}
.scene{position:absolute;left:0;right:0;top:8vh;text-align:center;pointer-events:none;
opacity:0;transition:opacity .9s;z-index:2}
.scene.show{opacity:1}
.scene .sname{font-size:1.5em;letter-spacing:.35em;color:var(--ink)}
.scene .sdesc{color:var(--dim);margin-top:.6em;font-size:.9em}
.seg{background:var(--panel);border:1px solid var(--line);border-radius:10px;
box-shadow:var(--shadow);padding:1.1em 1.4em;margin-bottom:14px;min-height:2.2em;
white-space:pre-wrap;line-height:1.9}
.seg .sp{display:block;color:var(--acc);font-size:.85em;letter-spacing:.15em;margin-bottom:.35em}
.seg.narr{border-left:3px solid var(--acc2)}
.seg.narr .sp{color:var(--acc2)}
.chips{display:flex;flex-wrap:wrap;gap:10px;padding:4px 2px 10px}
.chip{background:transparent;border:1px solid var(--acc);color:var(--ink);
border-radius:8px;padding:.65em 1.2em;cursor:pointer;font-size:1em;font-family:inherit;
transition:all .15s}
.chip:hover,.chip.act{background:var(--acc);color:var(--bg)}
.ending{background:var(--panel);border:1px solid var(--line);border-radius:10px;
box-shadow:var(--shadow);padding:1.4em 1.6em;margin-bottom:14px}
.ending .et{color:var(--acc);letter-spacing:.2em;margin-bottom:.5em}
.ending .ed,.ending .ec{line-height:1.9}
.ending .ec{color:var(--dim);margin-top:.8em}
.bar{position:fixed;left:0;bottom:0;height:3px;background:var(--acc);width:0%;
transition:width .5s;z-index:40}
.hud{position:fixed;top:0;left:0;right:0;display:flex;justify-content:space-between;
align-items:center;padding:.7em 1.2em;z-index:40;font-size:.85em;color:var(--dim)}
.hud button{background:none;border:1px solid var(--line);color:var(--dim);
border-radius:6px;padding:.3em .9em;cursor:pointer;font-family:inherit}
.hud button:hover{color:var(--ink);border-color:var(--acc)}
#amb{position:fixed;inset:0;pointer-events:none;opacity:.5;z-index:1}
#amb.none{display:none}
#amb.rain{background:repeating-linear-gradient(105deg,transparent 0 46px,
rgba(160,190,235,.16) 46px 48px,transparent 48px 96px);
animation:ambmove 1.1s linear infinite}
#amb.wind{background:repeating-linear-gradient(0deg,transparent 0 34px,
rgba(210,220,230,.08) 34px 38px);animation:ambmove 2.4s linear infinite}
#amb.tide,#amb.sea{background:radial-gradient(ellipse at 50% 120%,
rgba(80,140,160,.28),transparent 60%);animation:breathe 5s ease-in-out infinite}
#amb.heat{background:radial-gradient(ellipse at 50% 40%,
rgba(220,120,60,.14),transparent 70%);animation:breathe 2.2s ease-in-out infinite}
#amb.static{background:repeating-conic-gradient(rgba(200,200,210,.05) 0 1deg,
transparent 1deg 3deg);animation:glitchy .12s steps(2) infinite}
@keyframes ambmove{to{background-position:96px 0}}
@keyframes breathe{50%{opacity:.75}}
@keyframes glitchy{50%{transform:translateX(2px)}}
.fx{position:fixed;inset:0;pointer-events:none;z-index:30}
.fx.shake .card{animation:shake .5s}
@keyframes shake{20%{transform:translate(-8px,2px)}40%{transform:translate(6px,-4px)}
60%{transform:translate(-4px,3px)}80%{transform:translate(3px,-2px)}}
.fx.flash::after{content:"";position:absolute;inset:0;background:#fff;
animation:flash .45s}
@keyframes flash{0%{opacity:.9}100%{opacity:0}}
.fx.blackout::after{content:"";position:absolute;inset:0;background:#000;
animation:blackout 1.2s}
@keyframes blackout{0%,100%{opacity:0}40%,60%{opacity:.95}}
.fx.glitch .card{animation:gl .35s steps(3)}
@keyframes gl{0%{clip-path:inset(0 0 60% 0);transform:translateX(6px)}
33%{clip-path:inset(40% 0 20% 0);transform:translateX(-8px)}
66%{clip-path:inset(10% 0 70% 0);transform:translateX(4px)}100%{clip-path:none}}
.fx.blur .card{animation:bl .8s}
@keyframes bl{30%{filter:blur(6px)}}
.fx.red::after,.fx.blood::after{content:"";position:absolute;inset:0;
background:radial-gradient(ellipse at 50% 50%,rgba(160,20,20,.4),transparent 70%);
animation:flash 1s}
.fx.cold::after{content:"";position:absolute;inset:0;
background:radial-gradient(ellipse at 50% 50%,rgba(140,180,230,.35),transparent 70%);
animation:flash 1s}
.fx.drown::after{content:"";position:absolute;inset:auto 0 0 0;height:45%;
background:linear-gradient(rgba(30,70,110,.55),rgba(30,70,110,0));
animation:flash 1.4s}
.fx.heartbeat .card,.fx.pulse .card{animation:beat 1s}
@keyframes beat{20%{transform:scale(1.02)}40%{transform:scale(.99)}
55%{transform:scale(1.015)}}
.fx.silence{opacity:.4}
.fx.breath .card{animation:breathe 2.4s ease-in-out infinite}
#menu,#toast{position:fixed;z-index:50}
#menu{top:50%;left:50%;transform:translate(-50%,-50%);background:var(--panel);
border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);
padding:1.2em 1.6em;min-width:320px}
#menu h3{margin:0 0 .8em;color:var(--acc);letter-spacing:.2em}
#menu button{display:block;width:100%;text-align:left;margin:.35em 0;background:none;
border:1px solid var(--line);color:var(--ink);border-radius:8px;padding:.55em 1em;
cursor:pointer;font-family:inherit;font-size:1em}
#menu button:hover{border-color:var(--acc)}
#menu .sec{color:var(--dim);font-size:.85em;margin-top:.9em}
#toast{bottom:16vh;left:50%;transform:translateX(-50%);background:var(--panel);
border:1px solid var(--acc);color:var(--ink);border-radius:8px;padding:.5em 1.1em;
opacity:0;transition:opacity .4s;pointer-events:none}
#home{position:fixed;inset:0;display:flex;flex-direction:column;justify-content:center;
align-items:center;z-index:60;background:var(--bg);text-align:center}
#home h1{letter-spacing:.3em;color:var(--ink);margin:0 0 .3em;font-weight:600}
#home .tag{color:var(--dim);margin-bottom:1.6em}
#home button{margin:.4em;min-width:200px;padding:.7em 1.4em;background:none;
border:1px solid var(--acc);color:var(--ink);border-radius:8px;cursor:pointer;
font-family:inherit;font-size:1em}
#home button:hover{background:var(--acc);color:var(--bg)}
html[data-motion="off"] *{animation:none!important;transition:none!important}
</style>
</head>
<body>
<div id="bg"></div>
<div id="amb" class="none"></div>
<div class="fx" id="fx"></div>
<div id="sprites"><img id="sprite" alt=""></div>
<div class="scene" id="sceneEl"><div class="sname"></div><div class="sdesc"></div></div>
<div id="stage"><div class="card" id="card"></div></div>
<div id="hud" class="hud" hidden>
  <span id="hudTitle"></span>
  <span><button id="btnMenu">菜单</button></span>
</div>
<div id="bar" class="bar"></div>
<div id="menu" hidden></div>
<div id="toast"></div>
<div id="home">
  <h1 id="homeTitle">__TITLE__</h1>
  <div class="tag" id="homeTag"></div>
  <div>
    <button id="btnStart">开始</button>
    <button id="btnContinue" hidden>继续</button>
    <button id="btnGallery">结局与成就</button>
  </div>
</div>
<script>
const STORY = __STORY_JSON__;
const ASSETS = __ASSETS_JSON__;
(function(){
"use strict";
const $ = s => document.querySelector(s);
const slug = String(STORY.meta.title||'game').toLowerCase().replace(/[^a-z0-9_]+/g,'_');
const SKEY = 'gal_'+slug;
const NARR = new Set(['系统','System','旁白','Narrator']);
const BG = (ASSETS && ASSETS.bg) || {};
const CH = (ASSETS && ASSETS.char) || {};
const state = {
  node:null, segIdx:0, vars:{}, flags:new Set(), imp:new Map(),
  seen:0, endingsSeen:[], ach:new Set(), hist:[], checkpoints:{},
  curScene:null, curChapter:null, mode:'home', autoplay:0, apTimer:null,
  choices:JSON.parse(localStorage.getItem(SKEY+'_stats')||'{}'),
};
function autoSave(){
  localStorage.setItem(SKEY+'_save', JSON.stringify({
    nodeId:state.nodeId, segIdx:state.segIdx, vars:state.vars,
    flags:[...state.flags], imp:[...state.imp], seen:state.seen,
    endingsSeen:state.endingsSeen, ach:[...state.ach],
  }));
}
function loadAuto(){
  try{
    const s=JSON.parse(localStorage.getItem(SKEY+'_save'));
    if(s&&s.nodeId&&STORY.nodes[s.nodeId]){
      state.nodeId=s.nodeId; state.segIdx=s.segIdx||0;
      state.vars=Object.assign({},STORY.variables||{},s.vars);
      state.vars[STORY.meta.variableName||'val']=
        s.vars[STORY.meta.variableName||'val']!==undefined?
        s.vars[STORY.meta.variableName||'val']:(STORY.meta.initialVariable??0);
      state.flags=new Set(s.flags||[]); state.imp=new Map(s.imp||[]);
      state.seen=s.seen||0; state.endingsSeen=s.endingsSeen||[];
      state.ach=new Set(s.ach||[]);
      return true;
    }
  }catch(e){}
  return false;
}
function freshVars(){
  state.vars=JSON.parse(JSON.stringify(STORY.variables||{}));
  state.flags=new Set(); state.imp=new Map();
  state.seen=0; state.endingsSeen=[]; state.ach=new Set(); state.hist=[];
  state.checkpoints={}; state.curScene=null; state.curChapter=null;
  setSprite(null);
}
function val(){const n=STORY.meta.variableName||'val';
  let v=state.vars[n]??(STORY.meta.initialVariable??0);
  return v;}
function toast(msg){const t=$('#toast');t.textContent=msg;t.style.opacity=1;
  setTimeout(()=>t.style.opacity=0,2600);}
function fx(name){const f=$('#fx');f.className='fx';
  if(name){f.classList.add(name);setTimeout(()=>f.className='fx',1600);}}
function ambient(a){a=(a||'none');if(a==='sea')a='tide';
  $('#amb').className=a==='none'?'none':a;}
function sceneOf(n){return (n.scene&&(typeof n.scene==='object'))?n.scene:null;}
function setBg(sc){
  const el=$('#bg');
  const id=(sc&&sc.id)?String(sc.id):'';
  const uri=(id&&BG[id])?BG[id]:'';
  if(el.dataset.id===id)return;
  el.dataset.id=id;
  if(uri){el.style.backgroundImage='url("'+uri+'")';el.classList.add('on');}
  else{el.classList.remove('on');}
}
function setSprite(name){
  const el=$('#sprite');
  if(name===null||name===undefined||name===''){
    el.classList.remove('on'); el.dataset.name=''; return;
  }
  const uri=CH[name];
  if(!uri)return;                 // 无图的说话人（次要 NPC 等）不打断当前立绘
  if(el.dataset.name===name && el.classList.contains('on'))return;
  el.dataset.name=name; el.src=uri; el.classList.add('on');
}
function showScene(sc){
  if(!sc)return;
  if(sc.id===state.curScene)return;
  setBg(sc);
  if(sc.type==='transient'||sc.type==='passing'||sc.type==='brief'||sc.type==='minor'){
    state.curScene=sc.id;return;
  }
  setSprite(null);                // 大场景切换收掉立绘
  const el=$('#sceneEl');
  el.querySelector('.sname').textContent=sc.name||'';
  el.querySelector('.sdesc').textContent=sc.description||'';
  el.classList.add('show');
  state.curScene=sc.id;
  setTimeout(()=>el.classList.remove('show'),2200);
}
function progress(n){
  const p=(n&&typeof n.progress==='number')?n.progress:
    Math.min(99,Math.round(100*state.seen/Math.max(1,seenTotal()-1)));
  $('#bar').style.width=(p||0)+'%';
}
function seenTotal(){return Object.keys(STORY.nodes).length;}
function goto(id){
  const n=STORY.nodes[id];
  if(!n){handleDeadEnd(id);return;}
  state._d=(state._d||0)+1;
  if(state._d>300){state._d=0;handleDeadEnd(id);return;}
  state.hist.push({id:state.nodeId});
  state.node=n;state.nodeId=id;state.segIdx=0;
  state.seen++;
  renderNode();
}
function handleDeadEnd(id){
  toast('剧情断点：'+id+'（回退到最近检查点）');
  const cps=Object.keys(state.checkpoints);
  if(cps.length){restoreCp(cps[cps.length-1]);goto(cps[cps.length-1]);}
  else{home();}
}
function renderNode(){
  const n=state.node;
  if(n.chapterTitle){
    state.curChapter=n.chapterTitle;
    state.checkpoints[state.nodeId]={nodeId:state.nodeId,segIdx:0,
      vars:{...state.vars},flags:[...state.flags],imp:[...state.imp]};
  }
  showScene(sceneOf(n));
  ambient(n.ambient||(sceneOf(n)||{}).ambient||STORY.meta.ambient);
  if(n.effect)fx(n.effect);
  progress(n);
  renderSeg();
  autoSave();
}
function renderSeg(){
  const n=state.node,c=$('#card');
  c.innerHTML='';
  const segs=n.segments||[];
  if(state.segIdx<segs.length){
    const s=segs[state.segIdx];
    if(s.speaker&&!NARR.has(s.speaker))setSprite(s.speaker);
    const div=document.createElement('div');
    div.className='seg'+(NARR.has(s.speaker)?' narr':'');
    if(s.speaker&&NARR.has(s.speaker)){
      const sp=document.createElement('span');sp.className='sp';
      sp.textContent=s.speaker==='系统'||s.speaker==='System'?'系统':'旁白';
      div.appendChild(sp);
    }else if(s.speaker){
      const sp=document.createElement('span');sp.className='sp';
      sp.textContent=s.speaker;div.appendChild(sp);
    }
    div.appendChild(document.createTextNode(s.text||''));
    if(s.effect)fx(s.effect);
    c.appendChild(div);
    return;
  }
  if(n.isEnding){renderEnding(n);return;}
  const visible=choiceVis(n);
  if(visible.length){
    const box=document.createElement('div');box.className='chips';
    for(const ch of visible){
      const b=document.createElement('button');b.className='chip';
      b.textContent=ch.text;
      b.onclick=()=>{
        state._d=0;
        if(ch.changes)applyChanges(ch.changes);
        if(ch.effect)fx(ch.effect);
        state.choices[ch.text]=(state.choices[ch.text]||0)+1;
        localStorage.setItem(SKEY+'_stats',JSON.stringify(state.choices));
        goto(ch.next);
      };
      box.appendChild(b);
    }
    c.appendChild(box);
  }else if(n.next){goto(n.next);}
  else if((n.routes||[]).length){goto(routeNext(n));}
  else{handleDeadEnd(state.nodeId);}
}
function routeNext(n){
  for(const r of n.routes||[]){if(condOk(r.condition))return r.next;}
  const d=(n.routes||[]).find(r=>r.condition==='default');
  if(d)return d.next;
  return null;
}
function choiceVis(n){
  let vis=(n.choices||[]).filter(c=>condOk(c.condition));
  if(!vis.length){
    vis=(n.choices||[]).filter(c=>c.condition===undefined||c.condition==='default');
  }
  return vis.length?vis:(n.choices||[]);
}
function condOk(c){
  if(c==null||c==='default')return true;
  if(typeof c==='object'){
    if(c.all)return c.all.every(p=>condPart(p));
    if(c.any)return (c.any||[]).some(p=>condPart(p));
    if(c.not)return !condPart(c.not);
    if(c.flag!==undefined)return c.flag?state.flags.has(c.flag):!state.flags.has(c.flag);
    if(c.var!==undefined)return condPart(c);
    return true;
  }
  const s=String(c);
  let m=s.match(/^(?:(\w+)\s*)?(>=|<=|==|!=|>|<)\s*(-?\d+(?:\.\d+)?)$/);
  if(m){
    const name=m[1]||'val',op=m[2],v=parseFloat(m[3]);
    const cur=name==='val'?val():(state.vars[name]??0);
    if(op==='>=')return cur>=v;if(op==='<=')return cur<=v;
    if(op==='>')return cur>v;if(op==='<' )return cur<v;
    if(op==='==')return cur===v;return cur!==v;
  }
  if(m=s.match(/^!hasFlag\s+'([^']*)'$/))return !state.flags.has(m[1]);
  if(m=s.match(/^hasFlag\s+'([^']*)'$/))return state.flags.has(m[1]);
  if(m=s.match(/^'?(true|false)'?\s*$/))return m[1]==='true';
  return true;
}
function condPart(p){
  if(p.flag!==undefined)return p.flag?state.flags.has(p.flag):!state.flags.has(p.flag);
  if(p.var!==undefined){
    const name=p.var,op=p.op||'==',v=p.value;
    const cur=name==='val'?val():(state.vars[name]??0);
    if(op==='>=')return cur>=v;if(op==='<=')return cur<=v;
    if(op==='>')return cur>v;if(op==='<' )return cur<v;
    if(op==='==')return cur===v;if(op==='!=')return cur!==v;
  }
  if(typeof p==='string')return condOk(p);
  return true;
}
function applyChanges(ch){
  if(ch.valSet!=null)state.vars[STORY.meta.variableName||'val']=
    Math.max(0,Math.min(100,Number(ch.valSet)));
  if(ch.val!=null){
    const n=STORY.meta.variableName||'val';
    state.vars[n]=Math.max(0,Math.min(100,(state.vars[n]??(STORY.meta.initialVariable??0))+ch.val));
  }
  if(ch.set){for(const [k,v] of Object.entries(ch.set))state.vars[k]=v;}
  if(ch.addFlag)state.flags.add(ch.addFlag);
  if(ch.removeFlag)state.flags.delete(ch.removeFlag);
  if(ch.importantFlags)for(const f of ch.importantFlags)addImp(f);
  if(ch.importantFlag!=null)addImp(ch.importantFlag);
  if(ch.unlockAchievement)unlockAch(ch.unlockAchievement);
}
function addImp(f){
  const key=(typeof f==='object')?f.id:f;
  if(typeof f==='object'){state.flags.add(f.id);state.imp.set(f.id,f.label||f.id);}
  else{state.flags.add(f);state.imp.set(f,f);}
  toast('重要决定已记录：'+(state.imp.get(key)||''));
}
function unlockAch(aid){
  if(state.ach.has(aid))return;
  state.ach.add(aid);
  const d=(STORY.achievements||{})[aid];
  toast('成就解锁：'+(d?d.title:aid));
  autoSave();
}
function renderEnding(n){
  setSprite(null);
  const c=$('#card');c.innerHTML='';
  const box=document.createElement('div');box.className='ending';
  const t=document.createElement('div');t.className='et';
  t.textContent=(n.type||'ENDING')+'  ·  '+(n.title||'结局');
  const d=document.createElement('div');d.className='ed';d.textContent=n.description||'';
  const e=document.createElement('div');e.className='ec';e.textContent=n.closing||'';
  box.append(t,d,e);c.appendChild(box);
  if(n.achievement)unlockAch(n.achievement);
  if(!state.endingsSeen.includes(state.nodeId))state.endingsSeen.push(state.nodeId);
  autoSave();
  const acts=document.createElement('div');acts.className='chips';
  const mk=(txt,fn)=>{const b=document.createElement('button');b.className='chip';
    b.textContent=txt;b.onclick=fn;acts.appendChild(b);};
  mk('重新开始',()=>{state._d=0;freshVars();goto(STORY.startNodeId);});
  mk('章节选择',showChapters);
  mk('结局与成就',showGallery);
  c.appendChild(acts);
}
function showChapters(){
  const ids=Object.keys(state.checkpoints);
  if(!ids.length){toast('尚无章节检查点');return;}
  closeMenu();
  const c=$('#card');c.innerHTML='';
  const h=document.createElement('div');h.className='seg';
  h.textContent='选择章节（回到当时的状态）：';c.appendChild(h);
  const box=document.createElement('div');box.className='chips';
  for(const id of ids){
    const b=document.createElement('button');b.className='chip';
    b.textContent=(STORY.nodes[id].chapterTitle||id);
    b.onclick=()=>{state._d=0;restoreCp(id);goto(id);};
    box.appendChild(b);
  }
  c.appendChild(box);
}
function restoreCp(id){
  const cp=state.checkpoints[id];if(!cp)return;
  state.vars={...cp.vars};state.flags=new Set(cp.flags);state.imp=new Map(cp.imp);
}
function showGallery(){
  closeMenu();
  const c=$('#card');c.innerHTML='';
  const all=Object.keys(STORY.nodes).filter(id=>STORY.nodes[id].isEnding);
  const box=document.createElement('div');box.className='ending';
  let h='<div class="et">结局 '+state.endingsSeen.length+' / '+all.length+'</div>';
  for(const id of all){
    const n=STORY.nodes[id];
    const seen=state.endingsSeen.includes(id);
    h+='<div class="seg" style="margin-bottom:8px">'+
      (seen?('✔ '+(n.title||id)):('？ 未解锁'))+'</div>';
  }
  const achs=Object.entries(STORY.achievements||{});
  h+='<div class="et" style="margin-top:.8em">成就 '+state.ach.size+' / '+achs.length+'</div>';
  for(const [k,d] of achs){
    h+='<div class="seg" style="margin-bottom:6px">'+
      (state.ach.has(k)?'✔ ':'○ '+(d.title||k))+'</div>';
  }
  box.innerHTML=h;c.appendChild(box);
  const acts=document.createElement('div');acts.className='chips';
  const b=document.createElement('button');b.className='chip';
  b.textContent='回到开始';b.onclick=()=>{state._d=0;freshVars();goto(STORY.startNodeId);};
  acts.appendChild(b);c.appendChild(acts);
}
function startGame(continueMode){
  state._d=0;
  $('#home').style.display='none';
  $('#hud').hidden=false;
  if(continueMode){
    if(loadAuto()){
      state.node=STORY.nodes[state.nodeId];
      state.segIdx=0;
      renderNode();
      return;
    }
    toast('无存档');
  }
  freshVars();
  goto(STORY.startNodeId);
}
function home(){$('#home').style.display='flex';$('#hud').hidden=true;
  $('#card').innerHTML='';stopAp();}
function stopAp(){if(state.apTimer){clearInterval(state.apTimer);state.apTimer=null;}}
function openMenu(){
  const m=$('#menu');m.hidden=false;
  const cps=Object.keys(state.checkpoints);
  m.innerHTML='<h3>菜单</h3>'+
    '<button data-a="cont">继续</button>'+
    '<button data-a="chaps">章节选择'+(cps.length?'（'+cps.length+'）':'')+'</button>'+
    '<button data-a="save">存档</button>'+
    '<button data-a="load">读档</button>'+
    '<button data-a="restart">重新开始</button>'+
    '<button data-a="gallery">结局与成就</button>'+
    '<button data-a="home">回到首页</button>'+
    '<div class="sec">字号 <button data-a="fs-">-</button> <button data-a="fs+">+</button></div>'+
    '<div class="sec">配色 <button data-a="theme">切换明暗</button></div>'+
    '<div class="sec">动效 <button data-a="motion">开关</button></div>'+
    '<div class="sec">自动播放 <button data-a="ap">开/关</button></div>';
  m.onclick=e=>{
    const a=e.target.dataset&&e.target.dataset.a;if(!a)return;
    if(a==='cont'){closeMenu();}
    else if(a==='chaps')showChapters();
    else if(a==='save'){
      const slots=[];for(let i=1;i<=2;i++){
        localStorage.setItem(SKEY+'_slot_'+i,JSON.stringify({
          nodeId:state.nodeId,segIdx:0,vars:state.vars,flags:[...state.flags],
          imp:[...state.imp],seen:state.seen,endingsSeen:state.endingsSeen,
          ach:[...state.ach]}));
      }toast('已存档（槽 1、2）');closeMenu();}
    else if(a==='load'){
      let done=false;
      for(let i=1;i<=2;i++){
        const s=JSON.parse(localStorage.getItem(SKEY+'_slot_'+i)||'null');
        if(s&&s.nodeId&&STORY.nodes[s.nodeId]){
          state.vars=Object.assign({},STORY.variables||{},s.vars);
          state.flags=new Set(s.flags||[]);state.imp=new Map(s.imp||[]);
          state.seen=s.seen||0;state.endingsSeen=s.endingsSeen||[];
          state.ach=new Set(s.ach||[]);
          state.node=STORY.nodes[s.nodeId];state.nodeId=s.nodeId;state.segIdx=0;
          state._d=0;renderNode();done=true;break;
        }
      }
      if(!done)toast('无可读档');closeMenu();
    }
    else if(a==='restart'){state._d=0;freshVars();closeMenu();goto(STORY.startNodeId);}
    else if(a==='gallery')showGallery();
    else if(a==='home'){closeMenu();home();}
    else if(a==='fs-'){setFs(getFs()-0.125);}
    else if(a==='fs+'){setFs(getFs()+0.125);}
    else if(a==='theme'){
      const h=document.documentElement;
      h.dataset.color=h.dataset.color==='light'?'':'light';
      localStorage.setItem(SKEY+'_theme',h.dataset.color||'dark');
    }
    else if(a==='motion'){
      const h=document.documentElement;
      h.dataset.motion=h.dataset.motion==='off'?'':'off';
    }
    else if(a==='ap'){
      state.autoplay=!state.autoplay||state.autoplay===1?2:0;
      if(state.autoplay){startAp();toast('自动播放 2s');}else{stopAp();toast('自动播放 关');}
    }
  };
}
function getFs(){return parseFloat(localStorage.getItem(SKEY+'_fs')||'1');}
function setFs(v){v=Math.max(.8,Math.min(1.5,Math.round(v*8)/8));
  localStorage.setItem(SKEY+'_fs',String(v));
  document.documentElement.style.setProperty('--fs',v);}
function closeMenu(){$('#menu').hidden=true;}
function startAp(){stopAp();state.apTimer=setInterval(()=>{
  const n=state.node;
  if(!n||$('#home').style.display!=='none')return;
  const segs=n.segments||[];
  if(state.segIdx<segs.length){state.segIdx++;renderSeg();return;}
  stopAp();   // 到选项/结局处交还控制权
},state.autoplay||2000);}
// 首页
const meta=STORY.meta||{};
$('#homeTitle').textContent=meta.title||'未命名剧本';
$('#homeTag').textContent=(meta.description||'')+' '+((meta.cover||{}).tagline||'');
if(loadAuto()){
  $('#btnContinue').hidden=false;
  $('#btnContinue').textContent='继续（'+(STORY.nodes[state.nodeId]&&STORY.nodes[state.nodeId].chapterTitle||state.nodeId)+')';
}
$('#btnStart').onclick=()=>startGame(false);
$('#btnContinue').onclick=()=>startGame(true);
$('#btnGallery').onclick=()=>{$('#home').style.display='none';
  $('#hud').hidden=false;showGallery();};
$('#btnMenu').onclick=openMenu;
document.addEventListener('click',e=>{
  if(e.target.closest('button')||e.target.closest('#menu'))return;
  if($('#home').style.display!=='none')return;
  const n=state.node;if(!n)return;
  const segs=n.segments||[];
  if(state.segIdx<segs.length){state._d=0;state.segIdx++;renderSeg();}
});
document.addEventListener('keydown',e=>{
  if(e.key===' '||e.key==='Enter'){
    if($('#home').style.display!=='none')return;
    e.preventDefault();
    const n=state.node;if(!n)return;
    const segs=n.segments||[];
    if(state.segIdx<segs.length){state._d=0;state.segIdx++;renderSeg();}
  }
  if(e.key==='Escape'){closeMenu();}
});
const th=localStorage.getItem(SKEY+'_theme');
if(th==='light')document.documentElement.dataset.color='light';
setFs(getFs());
if(!state.node){freshVars();}
})();
</script>
</body>
</html>
'''


def render_html(story: dict, title: str = '', assets: Optional[dict] = None) -> str:
    """把剧本 dict 渲染为自包含单文件 HTML（内嵌 STORY + 紧凑运行时 + 可选图片）。

    assets = {'bg': {scene_id: data_uri}, 'char': {speaker_name: data_uri}}；
    缺省为空（纯文本模式），有图时运行时按 scene.id / speaker 显示背景与立绘。
    """
    data = json.dumps(story, ensure_ascii=False).replace('</', '<\\/')
    assets_data = json.dumps(assets or {}, ensure_ascii=False).replace('</', '<\\/')
    html = _HTML_TEMPLATE.replace('__STORY_JSON__', data)
    html = html.replace('__ASSETS_JSON__', assets_data)
    html = html.replace('__TITLE__', (title or story.get('meta', {}).get('title', 'game')).replace('<', '&lt;'))
    return html
