# -*- coding: utf-8 -*-
"""`gal` 子命令编排器：小说（epub/txt/md/docx）→ Galgame 视觉小说的固定六阶段管线。

合并 5 个参考项目的 Galgame 工作流：
  Kaleidoscope   角色圣经 / Ren'Py 项目（head.rpy 站位 transform、编号背景、
                 说话人站位 tag）/ 出图任务（img.py 的立绘/背景任务清单）
  novel-agent    场景边界 / 说话人归因 / 叙事单元三子任务，折入 LLM 结构化提示词
                 （不依赖其微调 LoRA 模型）
  Pulpifier      单文件 HTML = 内嵌 JSON 数据 + 紧凑 JS 运行时；出图任务缺失标记
  Story-to-game  目标剧本 JSON 规范（nodes/segments/choices/routes/scene/ambient/
                 effects/val/flags/achievements/endings）与互动节奏/结局双层写作规范
  LingChat       章=场景组、分支各自成章、事件密度 20-100/章

六阶段（LLM 只产「可解析的声明层」，渲染/接线/出图任务全部确定性）：
  ⓪ ingest（切章+选章，确定性）→ ① profile（全局角色/场景/元信息圣经，LLM）
  → ② script（逐章剧本，LLM，严格校验回填）→ ③ html（Story-to-game 兼容
  script.json + 自包含单文件 game.html，确定性）
  → ④ renpy（Ren'Py 工程 + 占位图，确定性）→ ⑤ images（出图任务清单 +
  OpenAI 兼容 TTI 文生图接口实跑，全局 -ik/-ih/-im）

产物（工作区，机器可读真相层）：
  source/（manifest/切章/选定）· profile.json · script/chNNN.json
  html/script.json · html/game.html · renpy/game/*.rpy · images/image-tasks.json
  state.json（检查点）· asset/（YAML 缓存，含输入指纹）
"""

import json
import logging
import os
import re
from os import path
from typing import List, Optional

from .gal_agent import GalAgent, NEXT_CHAPTER
from .gal_html import build_story, render_html, slugify, validate_story
from .gal_models import (
    ChapterRef, GalChapter, GalState, IngestManifest, ImageTask, ImageTaskList,
    ProfileBundle, RenpyReport,
)
from .novel_anls import extract_text_from_epub
from .util import md5, read_text, write_text

logger = logging.getLogger(__name__)

PHASES = ['ingest', 'profile', 'script', 'html', 'renpy', 'images']
DIGEST_CHARS = 12000          # 全书摘要截断（profile 用）
CH_TEXT_CAP = 20000          # 单章喂 LLM 的原文上限（超出截断并注记）
TINY_CHAPTER = 100          # 少于该字数视为标题页/杂质页（默认选章时跳过）

# Ren'Py 占位图尺寸
_BG_PX = (1280, 720)
_CHAR_PX = (512, 768)


def parse_chapter_spec(spec: str, total: int) -> List[int]:
    """解析「2-5,7」/「2,3,4」形式的选章规格（1 基源章序号，升序去重）。"""
    out: List[int] = []
    seen = set()
    for part in (spec or '').split(','):
        part = part.strip()
        if not part:
            continue
        try:
            if '-' in part:
                a, b = part.split('-', 1)
                rng = range(int(a), int(b) + 1)
            else:
                rng = [int(part)]
        except ValueError:
            continue
        for i in rng:
            if 1 <= i <= total and i not in seen:
                seen.add(i)
                out.append(i)
    return sorted(out)


class GalOrchestrator:
    """编排「小说 → Galgame」的固定六阶段管线。"""

    def __init__(self, args):
        self.args = args
        self.agent = GalAgent(args)
        self.novel_path = args.novel
        self.novel_title = getattr(args, 'title', None) or path.splitext(
            path.basename(self.novel_path))[0]
        self.output_dir = args.output or path.join(
            path.dirname(path.abspath(self.novel_path)),
            path.splitext(path.basename(self.novel_path))[0] + '_gal',
        )
        os.makedirs(self.output_dir, exist_ok=True)
        self.format = getattr(args, 'format', 'both') or 'both'
        self.up_to = getattr(args, 'up_to', None) or 'images'
        if self.up_to not in PHASES:
            raise ValueError(f'--up-to 取值无效：{self.up_to}（可选 {" / ".join(PHASES)}）')
        self.force = getattr(args, 'force', False)
        self.val_name = getattr(args, 'val_name', None) or ''
        self.style = getattr(args, 'style', None) or ''
        self.allow_branch = getattr(args, 'allow_branch', True)
        self.max_fix = getattr(args, 'max_fix', 3)
        self.tti_key = getattr(args, 'tti_key', None) or ''
        self.tti_host = getattr(args, 'tti_host', None) or ''
        self.tti_model = getattr(args, 'tti_model', None) or ''
        self._completed: List[str] = []
        self._selected: List[int] = []
        self._chapters: List[GalChapter] = []

    # ── 文件布局 / 检查点 ────────────────────────────────

    def _p(self, rel: str) -> str:
        return path.join(self.output_dir, rel)

    def _load(self, rel: str, model):
        text = read_text(self._p(rel))
        if not text:
            return None
        return model(**json.loads(text))

    def _save(self, rel: str, obj) -> str:
        fname = self._p(rel)
        if isinstance(obj, str):
            write_text(fname, obj)
        elif hasattr(obj, 'model_dump_json'):
            write_text(fname, obj.model_dump_json(indent=2))
        else:
            write_text(fname, json.dumps(obj, ensure_ascii=False, indent=2))
        return fname

    def _novel_fp(self) -> str:
        """源文件二进制指纹（输入指纹 hash 锁，跨运行稳定）。"""
        import hashlib
        with open(self.novel_path, 'rb') as f:
            return hashlib.md5(f.read()).hexdigest()

    def _write_state(self, current: str, next_hint: str) -> None:
        state = GalState(
            input_fingerprint=self._novel_fp(),
            current_phase=current,
            completed=list(self._completed),
            next_hint=next_hint,
        )
        write_text(self._p('state.json'), state.model_dump_json(indent=2))

    # ── 阶段 0：源文件导入与切章（确定性，无 LLM）────────

    @staticmethod
    def _split_text_chapters(text: str):
        """按章回/Markdown 标题启发式切 txt/md 为 (title, text) 列表。"""
        lines = text.splitlines()
        marks = re.compile(
            r'^\s*(#{1,2}\s|第\s*[0-9一二三四五六七八九十百千零两]+\s*[章回节卷集话])')
        chapters, cur_title, buf = [], '', []
        for ln in lines:
            if marks.match(ln):
                if buf and ''.join(buf).strip():
                    chapters.append((cur_title, ''.join(buf).strip()))
                cur_title = ln.strip()
                buf = []
            else:
                buf.append(ln + '\n')
        if buf and ''.join(buf).strip():
            chapters.append((cur_title, ''.join(buf).strip()))
        if not chapters:
            chapters = [('', text.strip())]
        return chapters

    def _extract_chapters(self):
        """按扩展名抽取章节，返回 (kind, [(title, text)])。"""
        ext = path.splitext(self.novel_path)[1].lstrip('.').lower()
        if ext == 'epub':
            try:
                rows = extract_text_from_epub(self.novel_path)
                return 'epub', [(c.title, c.text) for c in rows] or [('', '')]
            except Exception as ex:
                logger.warning(f'  epub 解析失败：{ex}（按整体文本处理）')
                return 'epub', [('', (read_text(self.novel_path) or '').strip())]
        if ext == 'docx':
            return self._extract_docx()
        text = read_text(self.novel_path) or ''
        kind = 'md' if ext == 'md' else 'txt'
        return kind, self._split_text_chapters(text)

    def _extract_docx(self):
        try:
            import docx
        except Exception as ex:
            logger.error(f'  需要 python-docx 才能解析 .docx：{ex}')
            raise SystemExit('docx 源文件需安装 python-docx（pip install python-docx）')
        d = docx.Document(self.novel_path)
        chunks: List[str] = []
        cur: List[str] = []
        for p in d.paragraphs:
            t = p.text.strip()
            style = (p.style.name or '').lower() if p.style is not None else ''
            if t and style.startswith('heading'):
                if ''.join(cur).strip():
                    chunks.append(''.join(cur).strip())
                cur = [t + '\n']
            elif t:
                cur.append(t + '\n')
        if ''.join(cur).strip():
            chunks.append(''.join(cur).strip())
        if not chunks:
            return 'docx', [('', '')]
        return 'docx', [(f'第{i}节', c) for i, c in enumerate(chunks, 1)]

    def _run_ingest(self) -> None:
        logger.info('⓪ 源文件导入与切章 → source/')
        kind, chs = self._extract_chapters()
        full = '\n\n'.join(t for _, t in chs if t.strip())
        self._save('source/source.txt', full)
        for i, (title, text) in enumerate(chs, 1):
            self._save(f'source/chapters/ch{i:03d}.txt',
                       (title + '\n\n' + text).strip())
        spec = getattr(self.args, 'chapters', None)
        if spec:
            selected = parse_chapter_spec(spec, len(chs))
            if not selected:
                logger.fatal(f'--chapters {spec!r} 未选中任何章节（全书共 {len(chs)} 章）')
                raise ValueError(spec)
            notes = f'按 --chapters {spec!r} 选章 {selected}'
        else:
            selected = [i for i, (_, t) in enumerate(chs, 1)
                       if len(t) >= TINY_CHAPTER]
            if not selected:
                selected = list(range(1, len(chs) + 1))
            notes = (f'默认全选有效章（跳过 <{TINY_CHAPTER} 字标题页）；'
                     f'全书 {len(chs)} 章较大时建议显式 --chapters 限流')
        self._selected = selected
        manifest = IngestManifest(
            source_path=self.novel_path, source_kind=kind,
            total_chars=len(full), chapter_count=len(chs),
            chapters=[ChapterRef(index=i, title=t[:60], chars=len(c))
                      for i, (t, c) in enumerate(chs, 1)],
            selected=selected,
            digest=full[:DIGEST_CHARS],
            notes=notes,
        )
        self._save('source/manifest.json', manifest)
        self._save('source/selected.json', selected)
        logger.info(f'  {kind} 共 {len(chs)} 章 / {len(full)} 字；'
                    f'选入 {len(selected)} 章：{selected[:12]}{"…" if len(selected) > 12 else ""}')
        if len(selected) > 30:
            logger.warning(f'  ⚠ 选入 {len(selected)} 章（每章一次 LLM 调用），'
                          f'成本较高；建议 --chapters 限流')
        self._completed.append('ingest')

    # ── 阶段 1：全局圣经（LLM）───────────────────────────

    def _run_profile(self) -> None:
        logger.info('① 全局角色/场景圣经 + 游戏元信息 → profile.json')
        man = self._load('source/manifest.json', IngestManifest)
        digest = man.digest or ''
        # 选章原文节选（每章截断，控制提示词体量）
        sel_texts: List[str] = []
        cap_each = 4000
        for i in self._selected:
            t = read_text(self._p(f'source/chapters/ch{i:03d}.txt')) or ''
            t = t[:cap_each]
            sel_texts.append(f'【第{i}章】{t}')
        chapters_text = '\n\n'.join(sel_texts)[:16000]
        prof = self.agent.profile(
            self.novel_title, digest, chapters_text, self.val_name, self.style,
            len(self._selected), max_fix=self.max_fix,
        )
        self._save('profile.json', prof)
        logger.info(f'  游戏「{prof.meta.title}」：角色 {len(prof.characters)}，'
                    f'场景 {len(prof.scenes)}，主状态 {prof.meta.variable_name}'
                    f'={prof.meta.initial_variable}')
        if prof.open_decisions:
            logger.info(f'  ⚠ 待定项 {len(prof.open_decisions)} 条（下游不得擅自默认）')
        self._completed.append('profile')

    # ── 阶段 2：逐章剧本（LLM，逐章缓存）─────────────────

    def _run_script(self) -> None:
        prof = self._load('profile.json', ProfileBundle)
        man = self._load('source/manifest.json', IngestManifest)
        self._selected = man.selected or self._selected
        os.makedirs(self._p('script'), exist_ok=True)
        prev_tail = ''
        for ep, src_i in enumerate(self._selected, 1):
            rel = f'script/ch{ep:03d}.json'
            if not self.force and path.isfile(self._p(rel)):
                logger.info(f'⏭ 跳过已完成：第{ep}章剧本')
                self._chapters.append(self._load(rel, GalChapter))
                prev_tail = GalAgent.chapter_tail(self._chapters[-1])
                continue
            logger.info(f'② 第{ep}章剧本（源第{src_i}章）→ {rel}')
            ch_text = (read_text(self._p(f'source/chapters/ch{src_i:03d}.txt')) or '')
            if len(ch_text) > CH_TEXT_CAP:
                ch_text = ch_text[:CH_TEXT_CAP] + '\n（……本章原文截断，按前文续写收尾）'
            ch = self.agent.script(
                prof, ep, ch_text, prev_tail, len(self._selected), self.allow_branch,
                input_fingerprint=self._novel_fp(), max_fix=self.max_fix,
            )
            self._save(rel, ch)
            self._chapters.append(ch)
            prev_tail = GalAgent.chapter_tail(ch)
        self._completed.append('script')
        logger.info(f'  共 {len(self._selected)} 章剧本完成')

    # ── 阶段 3：HTML 渲染（确定性）───────────────────────

    def _load_chapters(self) -> List[GalChapter]:
        out: List[GalChapter] = []
        for ep in range(1, len(self._selected) + 1):
            ch = self._load(f'script/ch{ep:03d}.json', GalChapter)
            if ch is None:
                raise RuntimeError(f'script/ch{ep:03d}.json 缺失，无法渲染（先跑 script 阶段）')
            ch.chapter_no = ep          # 归一化：改编章序号 = 选章序位（渲染器接线依据）
            out.append(ch)
        return out

    def _run_html(self) -> None:
        logger.info('③ HTML 渲染（Story-to-game 兼容）→ html/')
        prof = self._load('profile.json', ProfileBundle)
        chs = self._load_chapters()
        story = build_story(prof, chs)
        issues = validate_story(story)
        if issues:
            logger.warning(f'  ⚠ 剧本校验 {len(issues)} 条（仍继续渲染）：'
                           + '；'.join(issues[:6]))
        self._save('html/script.json', json.dumps(story, ensure_ascii=False, indent=2))
        n_img = self._embed_images_in_html(prof)
        logger.info(f'  script.json {len(story["nodes"])} 节点 / '
                    f'{len(story.get("endings", []))} 结局 → html/game.html'
                    f'（{path.getsize(self._p("html/game.html"))//1024}KB 单文件，'
                    f'嵌图 {n_img} 张）')
        self._completed.append('html')

    # ── HTML 图片嵌入（背景/立绘 → data URI）─────────────

    @staticmethod
    def _data_uri(fp: str) -> str:
        """读图片文件为 data URI；不存在/不可读返回空串。"""
        if not path.isfile(fp):
            return ''
        ext = path.splitext(fp)[1].lstrip('.').lower() or 'png'
        mime = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                'webp': 'image/webp', 'gif': 'image/gif'}.get(ext, f'image/{ext}')
        try:
            with open(fp, 'rb') as f:
                raw = f.read()
        except OSError:
            return ''
        import base64
        return f'data:{mime};base64,' + base64.b64encode(raw).decode('ascii')

    def _html_assets(self, prof: ProfileBundle) -> dict:
        """收集可嵌入 HTML 的图片：bg（scene.id → uri）与 char（说话人名 → uri）。

        图片来自 renpy/game/images/{bg,char}/<slug>.png（PIL 占位或 TTI 真图）；
        角色同时按 name / aliases / id 建索引（说话人字段可能是任一写法）。
        """
        assets: dict = {'bg': {}, 'char': {}}
        bg_dir = self._p('renpy/game/images/bg')
        ch_dir = self._p('renpy/game/images/char')
        try:
            chs = self._load_chapters()
        except RuntimeError:
            chs = None
        scenes = self._used_scenes(prof, chs) if chs else list(prof.scenes)
        for sc in scenes:
            uri = self._data_uri(path.join(bg_dir, self._rpy_label(sc.id) + '.png'))
            if uri:
                assets['bg'][sc.id] = uri
        for c in self._all_characters(prof):
            uri = self._data_uri(path.join(ch_dir, self._rpy_label(c.id) + '.png'))
            if not uri:
                continue
            for nm in [c.name, c.id] + list(c.aliases):
                if nm:
                    assets['char'].setdefault(nm, uri)
        return assets

    def _embed_images_in_html(self, prof: Optional[ProfileBundle] = None) -> int:
        """把已生成的图片（data URI）嵌入 html/game.html（基于 html/script.json）。"""
        sp = self._p('html/script.json')
        if not path.isfile(sp):
            return 0
        try:
            story = json.loads(read_text(sp))
        except Exception:
            return 0
        prof = prof or self._load('profile.json', ProfileBundle)
        if prof is None:
            return 0
        assets = self._html_assets(prof)
        html = render_html(story, prof.meta.title, assets)
        write_text(self._p('html/game.html'), html)
        return len(set(assets['bg'].values()) | set(assets['char'].values()))

    # ── 阶段 4：Ren'Py 渲染（确定性）─────────────────────

    def _rpy_label(self, s: str) -> str:
        return slugify(s)

    @staticmethod
    def _extra_characters(prof, chs, char_by_name):
        """自动登记剧本中出现、但不在角色圣经里的说话人（次要 NPC）。

        保持 Ren'Py 工程可运行（不静默降级为旁白），并如实标注为自动登记。
        返回 (扩充分量角色卡, 按首次出现顺序的扩展名映射)。
        """
        from .gal_models import CharCard
        extra: List[CharCard] = []
        seen = {c.id for c in prof.characters}
        extra_by_name = {}
        for ch in chs:
            for n in ch.nodes:
                for seg in n.segments:
                    sp = (seg.speaker or '').strip()
                    if not sp or sp in char_by_name:
                        continue
                    if sp in extra_by_name:
                        continue
                    cid = slugify(sp) or f'minor_{len(extra):02d}'
                    card = CharCard(
                        id=cid, name=sp, role='次要角色',
                        appearance='（自动登记：原著次要角色，无外观描写）',
                        notes='渲染器自动登记（未列入角色圣经）')
                    extra.append(card)
                    extra_by_name[sp] = card
                    seen.add(cid)
        return extra

    def _all_characters(self, prof):
        """profile 角色 + 剧本中自动登记的次要角色（剧本缺失时仅 profile 角色）。"""
        chs = None
        try:
            chs = self._load_chapters()
        except RuntimeError:
            chs = None
        if not chs:
            return list(prof.characters)
        char_by_name = {c.name: c for c in prof.characters}
        char_by_name.update({a: c for c in prof.characters for a in c.aliases})
        return list(prof.characters) + self._extra_characters(prof, chs, char_by_name)

    def _used_scenes(self, prof, chs):
        """剧本中实际用到的场景（按 scene.id 去重；未在圣经里的自动登记为过场）。"""
        scene_by_ref = {}
        for s in prof.scenes:
            scene_by_ref[s.id] = s
            scene_by_ref[s.name] = s
        used, seen = [], set()
        for ch in chs:
            for n in ch.nodes:
                ref = str(n.scene or '').strip()
                if not ref:
                    continue
                sc = scene_by_ref.get(ref)
                if sc is None:
                    sc = type('S', (), {'id': self._rpy_label(ref), 'name': ref,
                                        'scene_type': 'transient',
                                        'description': ''})()
                if sc.id in seen:
                    continue
                seen.add(sc.id)
                used.append(sc)
        return used

    def _run_renpy(self) -> None:
        logger.info('④ Ren\'Py 工程 → renpy/game/')
        prof = self._load('profile.json', ProfileBundle)
        chs = self._load_chapters()
        gdir = 'renpy/game'
        os.makedirs(self._p(gdir), exist_ok=True)

        char_by_name = {c.name: c for c in prof.characters}
        char_by_name.update({a: c for c in prof.characters for a in c.aliases})
        scene_by_ref = {}
        for s in prof.scenes:
            scene_by_ref[s.id] = s
            scene_by_ref[s.name] = s
        # 自动登记次要 NPC（不在角色圣经里的说话人）
        extra_chars = self._extra_characters(prof, chs, char_by_name)
        all_chars = list(prof.characters) + extra_chars
        if extra_chars:
            logger.info(f'  自动登记 {len(extra_chars)} 个次要角色：'
                        f'{[c.name for c in extra_chars]}')
            for c in extra_chars:
                char_by_name[c.name] = c
        files: List[str] = []
        # characters.rpy（含自动登记角色）
        lines = ['# -*- coding: utf-8 -*-', '# 自动生成（gal 子命令）：角色定义']
        for c in all_chars:
            label = self._rpy_label(c.id)
            lines.append(
                f'define {label} = Character({json.dumps(c.name, ensure_ascii=False)}, '
                f'image="char/{label}.png", position="char_center")')
        lines.append('define narrator = Character("旁白")')
        self._save(f'{gdir}/characters.rpy', '\n'.join(lines) + '\n')
        files.append('characters.rpy')
        # backgrounds.rpy
        scenes_used = self._used_scenes(prof, chs)
        blines = ['# -*- coding: utf-8 -*-', '# 自动生成（gal 子命令）：背景定义']
        for sc in scenes_used:
            blines.append(f'define bg.{self._rpy_label(sc.id)} = '
                          f'"bg/{self._rpy_label(sc.id)}.png"')
        self._save(f'{gdir}/backgrounds.rpy', '\n'.join(blines) + '\n')
        files.append('backgrounds.rpy')
        # head.rpy（Kaleidoscope 全屏/站位 transform + 主状态默认值）
        # 主状态值恒命名 val（ASCII，与 script.rpy 一致）；显示名见 README
        head = HEAD_RPY_TEMPLATE.replace('__VAR__', 'val')
        head = head.replace('__INIT__', str(prof.meta.initial_variable))
        self._save(f'{gdir}/head.rpy', head)
        files.append('head.rpy')
        # options.rpy
        self._save(f'{gdir}/options.rpy', OPTIONS_RPY_TEMPLATE.replace(
            '__TITLE__', prof.meta.title).replace(
            '__AUTHOR__', prof.meta.author or self.novel_title))
        files.append('options.rpy')
        # script.rpy
        script_rpy, node_count = self._render_script_rpy(
            prof, chs, char_by_name, scene_by_ref)
        self._save(f'{gdir}/script.rpy', script_rpy)
        files.append('script.rpy')
        # 占位图（PIL；缺失则 README 标注）
        placeholder_note = self._make_placeholders(scenes_used, all_chars)
        # 出图任务计数（清单由 ⑤ images 阶段落盘；此处不写文件，避免让
        # _phase_done('images') 误判已完成而跳过 TTI 实跑）
        tasks = self._image_tasks(prof, scenes_used, all_chars)
        # README + .rproj（Launcher 打开用）
        self._save(f'{gdir}/README.md', self._renpy_readme(
            prof, files, len(scenes_used), node_count, placeholder_note))
        proj_slug = self._rpy_label(prof.meta.title)
        if not proj_slug or proj_slug == 'x':
            proj_slug = 'galgame'          # 纯中文标题等无 ASCII slug 时
        rproj = json.dumps(
            {'name': prof.meta.title, 'version': prof.meta.version,
             'base_path': '.', 'renpy': '8.4.999', 'script': 'script.rpy',
             'default_resolution': [1920, 1080]},
            ensure_ascii=False, indent=2)
        self._save(f'renpy/{proj_slug}.rproj', rproj)
        files.append(f'../{proj_slug}.rproj')
        rep = RenpyReport(
            game_dir=gdir, files=files,
            character_count=len(all_chars),
            scene_count=len(scenes_used), node_count=node_count,
            images_task_count=len(tasks.tasks),
            notes=placeholder_note,
        )
        self._save('renpy/report.json', rep)
        logger.info(f'  角色 {len(all_chars)}（含 {len(extra_chars)} 自动登记）/ '
                    f'场景 {len(scenes_used)} / '
                    f'{node_count} 节点 → renpy/game/{len(files)} 个 .rpy')
        self._completed.append('renpy')

    # ── script.rpy 生成（逐节点 label + menu）────────────

    def _pyident(self, key: str, prefix: str = 'v') -> str:
        """ASCII 安全 Python 标识符（纯非 ASCII 名用确定性 hash，避免碰撞）。"""
        s = slugify(key)
        return s if s else f'{prefix}_{md5(str(key))[:8]}'

    def _render_script_rpy(self, prof, chs, char_by_name, scene_by_ref):
        """生成 script.rpy：label start + 章入口 label + 逐节点 label + menu。

        逐节点 label（chNNN_sXX）使分支可跳转；cur_scene 变量避免同场景
        重复转场（Kaleidoscope「场景不连续」约束）；主状态值恒命名 val
        （ASCII，避免中文字符串标识符问题；显示名见 README）。
        """
        var = 'val'
        total = len(chs)
        lines = [
            '# -*- coding: utf-8 -*-',
            '# 自动生成（gal 子命令）：主剧本',
            f'# 主状态值 val（0-100；显示名「{prof.meta.variable_name}」）',
            'label start:',
            f'    $ {var} = {prof.meta.initial_variable}',
            '    $ cur_scene = ""',
        ]
        # 预初始化全部将被引用的 flag/set 键（防 menu 守卫 NameError）
        flags: List[str] = []
        for ch in chs:
            for n in ch.nodes:
                for c in n.choices:
                    m = re.match(r"^!?hasFlag\s+'([^']*)'", c.condition or '')
                    if m:
                        flags.append(self._pyident(m.group(1), 'f'))
                    if c.changes:
                        if c.changes.add_flag:
                            flags.append(self._pyident(c.changes.add_flag, 'f'))
                        if c.changes.important_flag:
                            flags.append(self._pyident(
                                str(c.changes.important_flag).split('｜', 1)[0], 'f'))
                        flags.extend(self._pyident(k, 'v')
                                     for k in (c.changes.set or {}))
        for f in dict.fromkeys(flags):
            lines.append(f'    $ {f} = False')
        lines.append(f'    jump ch{chs[0].chapter_no:03d}')
        lines.append('')

        n_lines = 0
        for ch in chs:
            ch_no = ch.chapter_no
            lines.append(f'label ch{ch_no:03d}:')
            lines.append(f'    jump ch{ch_no:03d}_{ch.nodes[0].id}')
            lines.append('')
            first_ending = next((n.id for n in ch.nodes if n.is_ending), None)
            for n in ch.nodes:
                nlabel = f'ch{ch_no:03d}_{n.id}'
                lines.append(f'label {nlabel}:')
                if n is ch.nodes[0]:
                    lines.append(f'    narrator "【{ch.title}】"')
                    n_lines += 1
                ref = str(n.scene or '').strip()
                if ref:
                    sc = scene_by_ref.get(ref)
                    slabel = self._pyident(sc.id if sc else ref, 's')
                    lines.append(f'    if cur_scene != "{slabel}":')
                    lines.append(f'        scene bg.{slabel} at fullscreen_cover with dissolve')
                    lines.append(f'        $ cur_scene = "{slabel}"')
                    lines.append('        $ renpy.hide_all()')
                    n_lines += 1
                for seg in n.segments:
                    n_lines += 1
                    sp = (seg.speaker or '').strip()
                    text = json.dumps(seg.text, ensure_ascii=False)
                    if sp in _NARRATOR_RPY or not sp or sp not in char_by_name:
                        lines.append(f'    narrator {text}')
                    else:
                        lines.append(
                            f'    {self._pyident(char_by_name[sp].id, "c")} {text}')
                if n.is_ending and n.ending:
                    lines.append(f'    narrator {json.dumps(n.ending.title, ensure_ascii=False)}')
                    lines.append(
                        f'    narrator {json.dumps(n.ending.description, ensure_ascii=False)}')
                    lines.append(
                        f'    narrator {json.dumps(n.ending.closing, ensure_ascii=False)}')
                    lines.append('    with pause(2)')
                    lines.append('    return')
                    lines.append('')
                    continue
                if n.choices:
                    lines.append('    menu:')
                    for c in n.choices:
                        guard = self._cond_rpy(c.condition, var)
                        body: List[str] = []
                        if c.changes:
                            if c.changes.val is not None:
                                body.append(f'$ {var} += {c.changes.val}')
                            if c.changes.val_set is not None:
                                body.append(f'$ {var} = {c.changes.val_set}')
                            for k, v in (c.changes.set or {}).items():
                                body.append(f'$ {self._pyident(k, "v")} = '
                                            f'{json.dumps(v, ensure_ascii=False)}')
                            if c.changes.add_flag:
                                body.append(
                                    f'$ {self._pyident(c.changes.add_flag, "f")} = True')
                            if c.changes.important_flag:
                                fid = str(c.changes.important_flag).split('｜', 1)[0]
                                body.append(f'$ {self._pyident(fid, "f")} = True')
                        tgt = c.next
                        jump = (f'jump ch{ch_no + 1:03d}' if tgt == NEXT_CHAPTER
                                 else f'jump ch{ch_no:03d}_{tgt}')
                        body.append(jump)
                        label_txt = json.dumps(c.text, ensure_ascii=False)
                        if guard:
                            lines.append(f'        {guard}:')
                            lines.append(f'            {label_txt}:')
                            for b in body:
                                lines.append(f'                {b}')
                        else:
                            lines.append(f'        {label_txt}:')
                            for b in body:
                                lines.append(f'            {b}')
                    lines.append('')
                    continue
                # 自动跳转 / 端点接线（与 HTML 渲染器一致）
                if n.next:
                    tgt = n.next
                    lines.append(
                        f'    jump ch{ch_no + 1:03d}' if tgt == NEXT_CHAPTER
                        else f'    jump ch{ch_no:03d}_{tgt}')
                elif ch_no < total:
                    lines.append(f'    jump ch{ch_no + 1:03d}')
                elif first_ending and not n.is_ending:
                    # 末章非结局端点 → 兜底接第一个结局（对齐 HTML default 路由）
                    lines.append(f'    jump ch{ch_no:03d}_{first_ending}')
                else:
                    lines.append('    return')
                lines.append('')
        return '\n'.join(lines), n_lines

    def _cond_rpy(self, cond: Optional[str], var_name: str) -> str:
        """条件字符串 → Ren'Py menu 内 if 守卫（不支持时返回空串=无条件）。"""
        if not cond or cond == 'default':
            return ''
        m = re.match(rf'^{var_name}\s*(>=|<=|==|!=|>|<)\s*(-?\d+)$', cond)
        if m:
            return f'if {var_name} {m.group(1)} {m.group(2)}'
        m = re.match(r"^!hasFlag\s+'([^']*)'", cond)
        if m:
            return f'if not {self._pyident(m.group(1), "f")}'
        m = re.match(r"^hasFlag\s+'([^']*)'", cond)
        if m:
            return f'if {self._pyident(m.group(1), "f")}'
        m = re.match(r"^(\w+)\s*(>=|<=|==|!=|>|<)\s*(-?\d+)$", cond)
        if m:
            return f'if {self._pyident(m.group(1), "v")} {m.group(2)} {m.group(3)}'
        return ''

    def _placeholder_marker(self) -> str:
        return self._p('renpy/game/images/PLACEHOLDERS.txt')

    def _make_placeholders(self, scenes_used, chars) -> str:
        """PIL 生成占位背景/立绘（缺 PIL 则如实标注，不臆造已出图）。

        本次创建的文件记入 PLACEHOLDERS.txt，供 TTI 出图前
        清除替换（真图与占位图同路径）。
        """
        try:
            from PIL import Image, ImageDraw
        except Exception:
            return 'PIL 不可用，未生成占位图；Ren\'Py 打开前需自备 bg/char 图片'
        made: List[str] = []
        bg_dir = self._p('renpy/game/images/bg')
        ch_dir = self._p('renpy/game/images/char')
        os.makedirs(bg_dir, exist_ok=True)
        os.makedirs(ch_dir, exist_ok=True)
        for sc in scenes_used:
            label = self._rpy_label(sc.id)
            fp = path.join(bg_dir, label + '.png')
            if path.isfile(fp):
                continue
            im = Image.new('RGB', _BG_PX, (24, 26, 34))
            d = ImageDraw.Draw(im)
            d.rectangle([0, _BG_PX[1] - 90, _BG_PX[0], _BG_PX[1]], fill=(38, 40, 52))
            d.text((_BG_PX[0] // 2 - 60, _BG_PX[1] - 60), sc.name, fill=(150, 150, 165))
            im.save(fp)
            made.append(f'renpy/game/images/bg/{label}.png')
        for c in chars:
            label = self._rpy_label(c.id)
            fp = path.join(ch_dir, label + '.png')
            if path.isfile(fp):
                continue
            im = Image.new('RGB', _CHAR_PX, (30, 32, 44))
            d = ImageDraw.Draw(im)
            d.ellipse([180, 60, 330, 210], outline=(150, 150, 165), width=4)
            d.ellipse([136, 210, 376, 700], outline=(150, 150, 165), width=4)
            d.text((_CHAR_PX[0] // 2 - 40, 720), c.name, fill=(150, 150, 165))
            im.save(fp)
            made.append(f'renpy/game/images/char/{label}.png')
        if made:
            write_text(self._placeholder_marker(), '\n'.join(made) + '\n')
            return f'已生成 {len(made)} 张占位图（PIL 线框，待 TTI/人工出图替换）'
        return '占位图已存在（跳过）'

    def _clear_placeholders(self) -> int:
        """TTI 实跑前按标记文件清除占位图，让真图替换同名占位图。"""
        mk = self._placeholder_marker()
        text = read_text(mk)
        if not text:
            return 0
        n = 0
        for rel in text.splitlines():
            rel = rel.strip()
            fp = self._p(rel)
            if rel and path.isfile(fp):
                try:
                    os.remove(fp)
                    n += 1
                except OSError:
                    pass
        try:
            os.remove(mk)
        except OSError:
            pass
        return n

    def _image_tasks(self, prof, scenes_used, chars) -> ImageTaskList:
        """确定性出图任务（Kaleidoscope img/scene 任务；负向词排除文字）。"""
        tasks: List[ImageTask] = []
        anchor = prof.style_anchor or '电影感插画'
        for c in chars:
            label = self._rpy_label(c.id)
            tasks.append(ImageTask(
                kind='char', ref=c.id, name=c.name,
                prompt=f'{anchor}，角色立绘：{c.appearance}，正面半身，'
                       f'干净背景，无文字',
                target=f'renpy/game/images/char/{label}.png',
                backend='tti',
            ))
        for sc in scenes_used:
            label = self._rpy_label(sc.id)
            tasks.append(ImageTask(
                kind='bg', ref=sc.id, name=sc.name,
                prompt=f'{anchor}，场景背景：{sc.description}',
                target=f'renpy/game/images/bg/{label}.png',
                backend='tti',
                size='1920x1080',
            ))
        for t in tasks:
            t.negative = '文字、对白、水印、logo'
        return ImageTaskList(tasks=tasks)

    def _renpy_readme(self, prof, files, scene_count: int, node_count: int,
                      note: str) -> str:
        return f"""# Galgame Ren'Py 工程（gal 子命令自动生成）

游戏：{prof.meta.title}（原著：{self.novel_title}）
角色 {len(prof.characters)} / 场景 {scene_count} / {node_count} 节点

## 运行
本工具生成剧本层（script/characters/backgrounds/options）+ `head.rpy` 站位
transform + 占位图 + `.rproj`，但**不生成 `gui.rpy` 与默认 GUI 贴图**
（与 Kaleidoscope 一致：剧本可拷入已有工程）。两种运行方式：

1. **推荐（Copy & Launch）**：用 Ren'Py Launcher 新建一个 8.x 工程
   （或打开既有工程），把 `game/` 下的 `*.rpy`（除本工程 `options.rpy`
   外的）与 `images/` 拷入该工程的 `game/`，保留工程的 `gui.rpy` 与
   `options.rpy`，再 Run（入口 `label start`）。
2. 直接「Open Project」打开本目录（含 `.rproj`）：若 Ren'Py 提示缺
   `gui.rpy`，先按方式 1 补一个默认 gui.rpy。

## 文件
{chr(10).join('- ' + f for f in files)}

## 主状态值
`val`（显示名「{prof.meta.variable_name}」）初始 {prof.meta.initial_variable}，
0-100 钳制；flags/set 键为布尔变量（`label start` 预初始化，脚本内 `$` 变更）。

## 图片
{note}
出图任务清单见 `../images/image-tasks.json`；images 阶段用 OpenAI 兼容 TTI 文生图接口
（全局 -ik/-ih/-im，POST {{TTI_BASE_URL}}/images/generations）自动出图并替换占位图。
替换占位图：`images/bg/*.png`（1280x720）与 `images/char/*.png`（512x768）。

## 限制
- 条件选项以 menu 内 `if` 守卫渲染；无法解析的条件按无条件处理。
- 场景切换经 `cur_scene` 变量去重（同场景不重复转场，Kaleidoscope 约束）。
- 未生成 `gui.rpy`/GUI 贴图（界面层需由 Ren'Py 工程提供，见「运行」节）。
"""

    # ── 阶段 5：出图任务（确定性 + OpenAI 兼容 TTI 实跑）────

    def _run_images(self) -> None:
        logger.info('⑤ 出图任务 → images/image-tasks.json（TTI 出图）')
        prof = self._load('profile.json', ProfileBundle)
        old_tasks = self._load('images/image-tasks.json', ImageTaskList)
        try:
            chs = self._load_chapters()
        except RuntimeError:
            chs = None
        scenes = self._used_scenes(prof, chs) if chs else list(prof.scenes)
        tasks = self._image_tasks(prof, scenes, self._all_characters(prof))
        self._save('images/image-tasks.json', tasks)
        logger.info(f'  出图任务 {len(tasks.tasks)} 条')
        if not (self.tti_key or os.environ.get('TTI_API_KEY')):
            logger.warning('  未提供 TTI key（-ik / TTI_API_KEY），仅出任务清单，不实际出图')
            n_img = self._embed_images_in_html(prof)
            if n_img:
                logger.info(f'  HTML 嵌入图片：{n_img} 张 → html/game.html')
            self._completed.append('images')
            return
        cleared = self._clear_placeholders()        # 本次 renpy 阶段新建的占位图（有标记）
        if old_tasks is not None and old_tasks.tasks and \
                all(t.backend == 'none' for t in old_tasks.tasks):
            # 旧清单为 none 后端（旧版仅占位图）→ 同名图只能是占位图，删掉以便 TTI 真图重出
            for t in tasks.tasks:
                fp = self._p(t.target)
                if path.isfile(fp):
                    try:
                        os.remove(fp)
                        cleared += 1
                    except OSError:
                        pass
        if cleared:
            logger.info(f'  清除 {cleared} 张占位图（待 TTI 真图替换）')
        self._run_tti(tasks)
        n_img = self._embed_images_in_html(prof)
        if n_img:
            logger.info(f'  HTML 嵌入图片：{n_img} 张 → html/game.html')
        self._completed.append('images')

    def _run_tti(self, tasks: ImageTaskList) -> None:
        """用全局 OpenAI TTI 文生图接口实跑出图（-ik/-ih/-im，
        OpenAI SDK images.generate 调 {TTI_BASE_URL}/images/generations）。

        逐任务生成并落盘到 task.target（renpy/game/images/...）；已存在跳过；
        失败如实标记缺失（不臆造已出图）。
        """
        import base64
        import urllib.request
        import openai
        key = self.tti_key or os.environ.get('TTI_API_KEY')
        host = (self.tti_host or os.environ.get('TTI_BASE_URL')
                or 'https://open.bigmodel.cn/api/paas/v4').rstrip('/')
        model = self.tti_model or os.environ.get('TTI_MODEL') or 'cogview-3-flash'
        if not key:
            logger.warning('  未提供 TTI key（-ik / TTI_API_KEY），仅出任务清单，不实际出图')
            return
        client = openai.OpenAI(
            base_url=host, api_key=key,
            default_headers={'User-Agent': 'claude-cli/2.1.41 (external, cli)'})
        ok = miss = skipped = 0
        for t in tasks.tasks:
            fp = self._p(t.target)
            if path.isfile(fp):
                skipped += 1
                continue
            try:
                res = client.images.generate(
                    model=model, prompt=t.prompt, size='1024x1024',
                    n=1, response_format='url')
                item = res.data[0]
                if getattr(item, 'url', None):
                    with urllib.request.urlopen(item.url, timeout=180) as dl:
                        img_bytes = dl.read()
                elif getattr(item, 'b64_json', None):
                    img_bytes = base64.b64decode(item.b64_json)
                else:
                    raise ValueError('响应无图')
                os.makedirs(path.dirname(fp), exist_ok=True)
                open(fp, 'wb').write(img_bytes)
                ok += 1
                logger.info(f'  ✔ TTI 出图：{t.target}（{t.name or t.ref}）')
            except Exception as ex:
                miss += 1
                logger.warning(f'  ⚠ TTI 出图失败（{t.ref}，标记缺失）：{ex}')
        logger.info(f'  TTI 出图完成：成功 {ok} / 跳过已有 {skipped} / 失败 {miss}（共 {len(tasks.tasks)} 条）')

    # ── 主流程 ───────────────────────────────────────────

    def _phase_done(self, phase: str) -> bool:
        if phase == 'ingest':
            return path.isfile(self._p('source/manifest.json'))
        if phase == 'profile':
            return path.isfile(self._p('profile.json'))
        if phase == 'script':
            man = self._load('source/manifest.json', IngestManifest)
            sel = man.selected if man else self._selected
            return all(path.isfile(self._p(f'script/ch{i:03d}.json'))
                       for i in range(1, len(sel) + 1))
        if phase == 'html':
            return path.isfile(self._p('html/game.html'))
        if phase == 'renpy':
            return path.isfile(self._p('renpy/game/script.rpy'))
        if phase == 'images':
            tasks = self._load('images/image-tasks.json', ImageTaskList)
            if tasks is None:
                return False
            # 一律 TTI：清单须是 tti 后端（旧 none 清单需实跑）且目标图齐备
            if not tasks.tasks or any(t.backend != 'tti' for t in tasks.tasks):
                return False
            key = self.tti_key or os.environ.get('TTI_API_KEY')
            if not key:
                return True        # 无 key 时只出清单，重跑也出不了图
            return all(path.isfile(self._p(t.target)) for t in tasks.tasks)
        return False

    def run(self) -> None:
        if not path.isfile(self.novel_path):
            logger.fatal(f'原著文件不存在：{self.novel_path}')
            raise FileNotFoundError(self.novel_path)
        fp = self._novel_fp()
        logger.info(f'📖 原著：{self.novel_path}（fp={fp[:8]}）')
        logger.info(f'📂 工作区：{self.output_dir}（格式 {self.format}，执行到 {self.up_to}）')

        # 输入指纹变化 → 旧检查点/产物失效（缓存键自带指纹，自动重出）
        old = self._load('state.json', GalState)
        if old and old.input_fingerprint and old.input_fingerprint != fp:
            logger.info('🔄 源文件已变化：各阶段按指纹自动重出')

        dispatch = {
            'ingest': self._run_ingest, 'profile': self._run_profile,
            'script': self._run_script, 'html': self._run_html,
            'renpy': self._run_renpy, 'images': self._run_images,
        }
        # 恢复模式：从 manifest 载入选章（ingest 被跳过时 _selected 为空）
        man = self._load('source/manifest.json', IngestManifest)
        if man and man.selected:
            self._selected = man.selected
        limit = PHASES.index(self.up_to)
        for i, phase in enumerate(PHASES):
            if i > limit:
                break
            # 渲染层按 --format 取舍（html/renpy 互不依赖，images 供两者出图）
            if phase == 'html' and self.format == 'renpy':
                logger.info(f'⏭ 跳过 {phase}（--format renpy）')
                self._completed.append(phase)
                continue
            if phase == 'renpy' and self.format == 'html':
                logger.info(f'⏭ 跳过 {phase}（--format html）')
                self._completed.append(phase)
                continue
            if self.force or not self._phase_done(phase):
                dispatch[phase]()
            else:
                logger.info(f'⏭ 跳过已完成：{phase}')
                if phase not in self._completed:
                    self._completed.append(phase)

        # 图片可能晚于 html 阶段生成（TTI 在 ⑤）：结束时按现存图片刷新 HTML（幂等、无 LLM）
        if self.format != 'renpy' and path.isfile(self._p('html/script.json')):
            n_img = self._embed_images_in_html()
            if n_img:
                logger.info(f'  HTML 嵌入图片：{n_img} 张 → html/game.html')

        nxt = PHASES[limit + 1] if limit + 1 < len(PHASES) else 'done'
        self._write_state(PHASES[min(limit, len(PHASES) - 1)], nxt)
        logger.info(f'🎉 gal 管线完成（到 {self.up_to}），产物 → {self.output_dir}')


# ──── Ren'Py 模板 ────────────────────────────────────────

HEAD_RPY_TEMPLATE = '''# -*- coding: utf-8 -*-
# 自动生成（gal 子命令）：全屏铺满 + 角色站位 transform（Kaleidoscope 机制）

transform fullscreen_cover:
    xysize (config.screen_width, config.screen_height)
    fit "cover"
    xalign 0.5
    yalign 0.5

init python:
    W, H = config.screen_width, config.screen_height
    CHAR_W, CHAR_H = int(W * 0.45), int(H * 0.90)

transform charbox:
    xysize (CHAR_W, CHAR_H)
    fit "contain"
    anchor (0.5, 1.0)
    yalign 1.0

transform char_left:
    charbox
    xalign 0.10

transform char_center:
    charbox
    xalign 0.50

transform char_right:
    charbox
    xalign 0.90

# 主状态值（显示名见 options/README；val 即 __VAR__，0-100）
default __VAR__ = __INIT__
'''

OPTIONS_RPY_TEMPLATE = '''# -*- coding: utf-8 -*-
# 自动生成（gal 子命令）：仅游戏元信息；gui.rpy/gui 贴图由 Ren'Py 工程提供。
# 若并入既有工程，保留工程的 options.rpy，仅并入 game.title/author 等。

define config.screen_width = 1920
define config.screen_height = 1080

define game.title = "__TITLE__"
define game.origin = "gal/BookerNovelTool"
define game.author = "__AUTHOR__"
'''

_NARRATOR_RPY = {'系统', 'System', '旁白', 'Narrator'}


def gal(args):
    """CLI 入口函数：创建编排器并运行。"""
    orchestrator = GalOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        'gal',
        help='小说改编 Galgame：六阶段管线（切章→圣经→逐章剧本→HTML→Ren\'Py→出图任务），'
             '输入 epub/txt/md/docx，输出自包含 HTML 单文件与 Ren\'Py 工程',
    )
    parser.add_argument('novel', help='原著文件路径（.epub/.txt/.md/.docx）')
    parser.add_argument('-o', '--output', default=None,
                        help='工作区目录（默认 <原著所在目录>/<书名>_gal）')
    parser.add_argument('--title', default=None, help='原著名（默认取文件名）')
    parser.add_argument('--chapters', default=None,
                        help='选入改编的源章序号规格，如 2-5,7（1 基；缺省选全部有效章）')
    parser.add_argument('--format', dest='format', default='both',
                        choices=['html', 'renpy', 'both'],
                        help='渲染目标（默认 both：html + renpy）')
    parser.add_argument('--up-to', dest='up_to', default='images',
                        choices=PHASES,
                        help='执行到该阶段后停止（默认 images，即跑完全部）')
    parser.add_argument('--force', action='store_true',
                        help='忽略已有产物重跑（默认不覆盖，可续跑）')
    parser.add_argument('--no-branch', dest='allow_branch', action='store_false',
                        help='逐章剧本禁止选项分支（纯线性 + 单选项推进由节奏规则保留）')
    parser.set_defaults(allow_branch=True)
    parser.add_argument('--val-name', dest='val_name', default=None,
                        help='主状态值显示名（如 理性/确信/好感；缺省由模型定案）')
    parser.add_argument('--style', default=None,
                        help='视觉风格锚点（出图提示词合成用，如 浮世绘/赛博朋克）')
    parser.add_argument('--max-fix', dest='max_fix', type=int, default=3,
                        help='LLM 输出校验失败后的最大回填修复次数（默认 3；'
                             '提高可给顽固章节/圣经更多修复机会，成本随之上升）')
    parser.set_defaults(func=gal)
