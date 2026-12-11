# -*- coding: utf-8 -*-
"""`comic` 子命令编排器：小说→漫画的可恢复、可审计、可门禁、可落盘管线。

合并 4 个参考项目的漫画工作流并补齐端到端缺口：
  codex-novel-to-comic-studio  阶段门禁 / 不覆盖已有产物 / QC / adaptation_added 溯源 / 权利门禁 / PDF+CBZ
  inkstone                     state.json 原子检查点 / 输入指纹失效 / 一致性(L1·L2·立绘) / 别名不静默
  text2comics                  视觉圣经单一源 / 分镜严格 JSON 校验回填 / 对白不进生图 / 一格一张图
  ai-comic-drama               输入指纹 hash 锁 / 审批门禁 / 证据分级

十阶段：
  ⓪ ingest（源导入切章，确定性）→ ① adapt（速览定案+权利）→ ② bible（三圣经+别名，门禁）
  → ②b portrait（L2 立绘/参考卡任务）→ ③ panels（分镜，门禁）→ ④ briefs（整页导演简报）
  → ⑤ image（一格一张图任务）→ ⑥ letter（嵌字）→ ⑥b compose（格→页组版）→ ⑦ bind（装订落盘）

LLM 只产「可解析的声明层」；实际落盘（切章、组版栅格、CBZ/PDF 装订）由编排器
用确定性代码完成。出图后端缺失时（默认 none），组版/装订如实标注、不臆造已出图。

产物（工作区，机器可读真相层）：
  source/（导入）· adapt.json · bible.json · portraits/portrait-tasks.json
  panels/epNNN.json(.coverage) · briefs/epNNN.json · image/image-tasks.json
  lettering/epNNN.json · compose/epNNN.json · pages/（组版栅格）· bind/MANIFEST.json
  state.json（检查点）· asset/（YAML 缓存，含输入指纹）· APPROVED_<phase>（审批门禁）
"""

import glob
import hashlib
import json
import logging
import os
import re
import zipfile
from os import path
from typing import List, Optional

from .comic_agent import ComicAgent
from .comic_models import (
    AdaptPlan, BiblesBundle, BindManifest, BriefsBundle, ChapterRef,
    ComposeManifest, ComposePage, ComicState, ImageTaskList, IngestManifest,
    PanelScript, PortraitTaskList,
)
from .novel_anls import extract_text_from_epub
from .util import json_dump_model, md5, read_text, write_text

logger = logging.getLogger(__name__)

PHASES = ['ingest', 'adapt', 'bible', 'portrait', 'panels', 'briefs',
          'image', 'letter', 'compose', 'bind']
GATED = {'bible', 'panels'}          # 需审批门禁后才放行的阶段
_RIGHTS_GATE_PHASE = 'adapt'          # 权利门禁挂在 adapt 之后
_PER_EP = {'panels': 'panels', 'briefs': 'briefs', 'letter': 'lettering',
           'compose': 'compose'}

# 组版画幅（像素）。A4 竖版 @150dpi 为默认。
_PAGE_PX = {
    'a4': (1240, 1754), 'a5': (874, 1240), 'b5': (1000, 1414),
}


class ComicOrchestrator:
    """编排「小说 → 漫画」的固定十阶段管线。"""

    def __init__(self, args):
        self.args = args
        self.agent = ComicAgent(args)
        self.novel_path = args.novel
        self.novel_title = getattr(args, 'title', None) or path.splitext(
            path.basename(self.novel_path))[0]
        self.output_dir = args.output or path.join(
            path.dirname(path.abspath(self.novel_path)),
            path.splitext(path.basename(self.novel_path))[0] + '_comic',
        )
        os.makedirs(self.output_dir, exist_ok=True)
        self.up_to = getattr(args, 'up_to', 'bind') or 'bind'
        if self.up_to not in PHASES:
            raise ValueError(f'--up-to 取值无效：{self.up_to}（可选 {" / ".join(PHASES)}）')
        self.force = getattr(args, 'force', False)
        self.gate = getattr(args, 'gate', False)
        self.auto_approve = not self.gate          # quick 模式自动放行门禁
        self.review_aliases = getattr(args, 'review_aliases', False) or self.gate
        self.approve = getattr(args, 'approve', None)
        self.rights = getattr(args, 'rights', None)
        self.bind = getattr(args, 'bind', True)
        self.page_size = getattr(args, 'page_size', 'a4') or 'a4'
        self._completed: List[str] = []
        self._state_pending = []

    # ── 文件布局 ──────────────────────────────────────────

    def _p(self, rel: str) -> str:
        return path.join(self.output_dir, rel)

    def _novel_fp(self) -> str:
        """输入文件指纹（二进制安全，跨运行稳定，作各阶段缓存键的上游锁）。"""
        with open(self.novel_path, 'rb') as f:
            return hashlib.md5(f.read()).hexdigest()

    def _source_text(self) -> str:
        """下游 LLM 用的归一化源文本：优先 source/source.txt，回退原始文件。"""
        t = read_text(self._p('source/source.txt'))
        if t and t.strip():
            return t
        return read_text(self.novel_path) or ''

    def _episode_count(self) -> int:
        override = getattr(self.args, 'episodes', None)
        if override:
            return int(override)
        text = read_text(self._p('adapt.json'))
        if text:
            try:
                return max(1, AdaptPlan(**json.loads(text)).episode_count)
            except (json.JSONDecodeError, ValueError):
                return 1
        return 1

    def _phase_done(self, phase: str, eps: int) -> bool:
        if phase in _PER_EP:
            d = _PER_EP[phase]
            return all(
                path.isfile(self._p(f'{d}/ep{ep:03d}.json'))
                for ep in range(1, eps + 1))
        files = {
            'ingest': 'source/manifest.json', 'adapt': 'adapt.json',
            'bible': 'bible.json', 'portrait': 'portraits/portrait-tasks.json',
            'image': 'image/image-tasks.json', 'bind': 'bind/MANIFEST.json',
        }
        return path.isfile(self._p(files.get(phase, '')))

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

    def _write_marker(self, phase: str) -> None:
        write_text(self._p(f'APPROVED_{phase}'), phase)

    def _approved(self, phase: str) -> bool:
        return path.isfile(self._p(f'APPROVED_{phase}'))

    # ── 检查点（state.json，原子写）──────────────────────

    def _write_state(self, current: str, input_fp: str, next_hint: str,
                     pending_alias: Optional[List] = None, render_fp: str = '') -> None:
        state = ComicState(
            input_fingerprint=input_fp, render_fingerprint=render_fp,
            current_phase=current, completed=list(self._completed),
            artifacts={p: self._artifact_rel(p) for p in self._completed},
            next_hint=next_hint,
            pending_alias_review=(pending_alias or []),
        )
        write_text(self._p('state.json'), state.model_dump_json(indent=2))

    @staticmethod
    def _artifact_rel(phase: str) -> str:
        return {
            'ingest': 'source/manifest.json', 'adapt': 'adapt.json',
            'bible': 'bible.json', 'portrait': 'portraits/portrait-tasks.json',
            'panels': 'panels/epNNN.json', 'briefs': 'briefs/epNNN.json',
            'image': 'image/image-tasks.json', 'letter': 'lettering/epNNN.json',
            'compose': 'compose/epNNN.json', 'bind': 'bind/MANIFEST.json',
        }.get(phase, phase)

    # ── 阶段 0：源文件导入与切章（确定性，无 LLM）────────

    def _src_ext(self) -> str:
        return path.splitext(self.novel_path)[1].lstrip('.').lower()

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
        """按扩展名抽取章节，返回 (kind, [(title, text)])."""
        ext = self._src_ext()
        if ext == 'epub':
            chs = [('', '')]
            try:
                rows = extract_text_from_epub(self.novel_path)
                chs = [(c.title, c.text) for c in rows] or [('', '')]
            except Exception as ex:
                logger.warning(f'  epub 解析失败：{ex}（按整体文本处理）')
                chs = [('', (read_text(self.novel_path) or '').strip())]
            return 'epub', chs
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

    def _run_ingest(self, fp: str, eps: int) -> None:
        logger.info('⓪ 源文件导入与切章 → source/')
        kind, chs = self._extract_chapters()
        full = '\n\n'.join(t for _, t in chs if t.strip())
        self._save('source/source.txt', full)
        for i, (title, text) in enumerate(chs, 1):
            self._save(f'source/chapters/ch{i:03d}.txt', (title + '\n\n' + text).strip())
        manifest = IngestManifest(
            source_path=self.novel_path, source_kind=kind,
            total_chars=len(full), chapter_count=len(chs),
            chapters=[ChapterRef(index=i, title=t, chars=len(c))
                      for i, (t, c) in enumerate(chs, 1)],
            clean_text=True,
            notes=('epub/docx 已按 spine/heading 切章' if kind in ('epub', 'docx')
                   else 'txt/md 按章回启发式切章（无标记则整篇为一章）'),
        )
        self._save('source/manifest.json', manifest)
        logger.info(f'  {kind} 共 {len(chs)} 章 / {len(full)} 字')
        self._completed.append('ingest')

    # ── 各阶段执行（从磁盘加载上游，写回本阶段产物）────────

    def _run_adapt(self, fp: str, eps: int) -> None:
        logger.info('① 速览原著与定案 → adapt.json')
        plan = self.agent.adapt(self.novel_title, self._source_text())
        self._save('adapt.json', plan)
        logger.info(f'  定案：target_finish={plan.target_finish}，'
                    f'{plan.episode_count} 话 × {plan.pages_per_episode} 页，'
                    f'权利={plan.rights_mode} 洁本={plan.clean_text}')
        if plan.open_decisions:
            logger.info(f'  ⚠ 待定项 {len(plan.open_decisions)} 条（下游不得擅自默认）')
        self._completed.append('adapt')
        if self.auto_approve:
            self._write_marker('rights')          # quick 模式自动放行权利门禁

    def _run_bible(self, fp: str, eps: int) -> None:
        logger.info('② 三圣经 + 别名审查 → bible.json')
        plan = self._load('adapt.json', AdaptPlan)
        bibles = self.agent.bible(plan, self._source_text())
        self._save('bible.json', bibles)
        pending = self.agent.pending_aliases(bibles)
        vis_fp = md5(json_dump_model(bibles.visual))
        if pending:
            logger.info(f'  别名变体 {len(pending)} 条（action=pending，不静默）')
        self._write_state('bible', fp, '', pending_alias=pending, render_fp=vis_fp)
        self._completed.append('bible')
        if 'bible' in GATED and self.auto_approve:
            self._write_marker('bible')

    def _run_portrait(self, fp: str, eps: int) -> None:
        logger.info(f'②b L2 立绘/参考卡任务 → portraits/portrait-tasks.json'
                    f'（后端：{self.agent.image_backend}）')
        plan = self._load('adapt.json', AdaptPlan)
        bibles = self._load('bible.json', BiblesBundle)
        tasks = self.agent.portrait(plan, bibles)
        self._save('portraits/portrait-tasks.json', tasks)
        none_ct = sum(1 for t in tasks.characters if t.backend == 'none')
        logger.info(f'    立绘任务 {len(tasks.characters)} 张（none={none_ct}）')
        self._completed.append('portrait')

    def _run_panels(self, fp: str, eps: int) -> None:
        plan = self._load('adapt.json', AdaptPlan)
        bibles = self._load('bible.json', BiblesBundle)
        for ep in range(1, eps + 1):
            logger.info(f'③ 分镜脚本（第{ep}话，严格校验+回填）→ panels/ep{ep:03d}.json')
            slice_json = json_dump_model(
                [plan.chapters[ep - 1]] if ep - 1 < len(plan.chapters) else plan.chapters)
            panels = self.agent.panels(plan, bibles, ep, slice_json, fp)
            self._save(f'panels/ep{ep:03d}.json', panels)
            cov = self.agent.coverage(panels)
            self._save(f'panels/ep{ep:03d}.coverage.json', cov)
            logger.info(f'    格数={sum(len(pg.panels) for pg in panels.pages)}，'
                        f'证据分级={cov.status}（measured={cov.measured}/adapted={cov.adapted}）')
        self._completed.append('panels')
        if 'panels' in GATED and self.auto_approve:
            self._write_marker('panels')

    def _run_briefs(self, fp: str, eps: int) -> None:
        plan = self._load('adapt.json', AdaptPlan)
        bibles = self._load('bible.json', BiblesBundle)
        for ep in range(1, eps + 1):
            logger.info(f'④ 整页导演简报（第{ep}话，严格校验+回填）→ briefs/ep{ep:03d}.json')
            panels = self._load(f'panels/ep{ep:03d}.json', PanelScript)
            briefs = self.agent.briefs(plan, bibles, panels, ep, fp)
            self._save(f'briefs/ep{ep:03d}.json', briefs)
        self._completed.append('briefs')

    def _run_image(self, fp: str, eps: int) -> None:
        logger.info(f'⑤ 一格一张图 → image/image-tasks.json（后端：{self.agent.image_backend}）')
        all_tasks: ImageTaskList = ImageTaskList(tasks=[])
        for ep in range(1, eps + 1):
            briefs = self._load(f'briefs/ep{ep:03d}.json', BriefsBundle)
            partial = self.agent.image(briefs, ep, fp)
            all_tasks.tasks.extend(partial.tasks)
        self._save('image/image-tasks.json', all_tasks)
        none_ct = sum(1 for t in all_tasks.tasks if t.backend == 'none')
        logger.info(f'    出图任务 {len(all_tasks.tasks)} 条（none={none_ct}）')
        self._completed.append('image')

    def _run_letter(self, fp: str, eps: int) -> None:
        for ep in range(1, eps + 1):
            logger.info(f'⑥ 嵌字（第{ep}话，对白不进生图）→ lettering/ep{ep:03d}.json')
            briefs = self._load(f'briefs/ep{ep:03d}.json', BriefsBundle)
            letter = self.agent.letter(briefs, ep, fp)
            self._save(f'lettering/ep{ep:03d}.json', letter)
        self._completed.append('letter')

    def _run_compose(self, fp: str, eps: int) -> None:
        """⑥b 组版（格→页）：确定性几何 + PIL 栅格（PIL 缺失则仅几何，rendered=false）。"""
        for ep in range(1, eps + 1):
            logger.info(f'⑥b 组版（第{ep}话，格→页）→ compose/ep{ep:03d}.json')
            panels = self._load(f'panels/ep{ep:03d}.json', PanelScript)
            pages = self._compose_episode(ep, panels)
            self._save(f'compose/ep{ep:03d}.json', pages)
            logger.info(f'    页数={pages.total_pages}，rendered={pages.rendered}')
        self._completed.append('compose')

    def _run_bind(self, fp: str, eps: int) -> None:
        logger.info('⑦ 装订 → bind/MANIFEST.json'
                    + ('（落盘）' if self.bind else '（仅清单）'))
        plan = self._load('adapt.json', AdaptPlan)
        image_tasks = self._load('image/image-tasks.json', ImageTaskList) \
            or ImageTaskList(tasks=[])
        man = self.agent.bind(plan, image_tasks, eps, fp)
        self._finalize_bind(man, eps)
        self._save('bind/MANIFEST.json', man)
        self._completed.append('bind')

    # ── 组版：把一格一张图拼回页面（确定性 + PIL）────────

    @staticmethod
    def _panel_img_rel(ep: int, page_no: int, panel_no: int) -> str:
        return f'image/ep{ep:03d}/p{page_no:03d}_s{panel_no:02d}.png'

    def _compose_episode(self, ep: int, panels: PanelScript) -> ComposeManifest:
        W, H = self._page_px(self.page_size)
        try:
            from PIL import Image
        except Exception:
            Image = None
        pages_dir = f'pages/ep{ep:03d}'
        os.makedirs(self._p(pages_dir), exist_ok=True)
        comp_pages: List[ComposePage] = []
        all_rendered = bool(panels.pages)
        any_image = False
        for pg in panels.pages:
            boxes, present = [], 0
            for p in pg.panels:
                rel = self._panel_img_rel(ep, pg.page_no, p.panel_no)
                boxes.append(list(p.box or [0.0, 0.0, 1.0, 1.0]))
                if path.isfile(self._p(rel)):
                    present += 1
            if present > 0:
                any_image = True
            if Image is not None and present == len(pg.panels) and pg.panels:
                self._raster_page(Image, ep, pg.page_no, pg.panels, boxes,
                                  pages_dir, (W, H))
            elif pg.panels:
                all_rendered = False
            comp_pages.append(ComposePage(
                page_no=pg.page_no,
                panel_images=[self._panel_img_rel(ep, pg.page_no, p.panel_no)
                              for p in pg.panels],
                placement=boxes,
                rendered=bool(Image) and present == len(pg.panels) and bool(pg.panels),
            ))
        rendered = bool(all_rendered and any_image and comp_pages)
        notes = ''
        if not any_image:
            notes = '无格图（出图后端未出图），仅输出几何组版'
        elif Image is None:
            notes = 'PIL 不可用，仅输出几何组版（未栅格化）'
        return ComposeManifest(
            total_pages=len(comp_pages),
            page_size=self._page_size_label(),
            pages_dir=pages_dir,
            pages=comp_pages, rendered=rendered, notes=notes,
        )

    def _raster_page(self, Image, ep: int, page_no: int, panels, boxes,
                     pages_dir: str, wh) -> None:
        W, H = wh
        canvas = Image.new('RGB', (W, H), 'white')
        for p, box in zip(panels, boxes):
            rel = self._panel_img_rel(ep, page_no, p.panel_no)
            ip = self._p(rel)
            if not path.isfile(ip):
                continue
            x0, y0, x1, y1 = box
            bw, bh = int(W * (x1 - x0)), int(H * (y1 - y0))
            if bw <= 0 or bh <= 0:
                continue
            im = Image.open(ip).convert('RGB').resize((bw, bh))
            canvas.paste(im, (int(W * x0), int(H * y0)))
        canvas.save(self._p(f'{pages_dir}/p{page_no:03d}.png'))

    def _page_px(self, spec: str):
        s = spec.lower()
        if s in _PAGE_PX:
            return _PAGE_PX[s]
        m = re.fullmatch(r'\d+\s*[xX*]\s*\d+', s.replace(' ', ''))
        if m:
            a, b = re.split(r'[xX*]', s.replace(' ', ''), 1)
            return int(a), int(b)
        logger.warning(f'  未知画幅「{spec}」，回退 A4')
        return _PAGE_PX['a4']

    def _page_size_label(self) -> str:
        W, H = self._page_px(self.page_size)
        return f'{W}x{H}（{self.page_size}）'

    # ── 装订：把页面图实际落盘（CBZ 恒可用，PDF 需 PIL）──

    def _collect_pages(self):
        out = []
        for f in sorted(glob.glob(self._p('pages/*/p*.png'))):
            out.append((path.relpath(f, self.output_dir), f))
        return out

    def _bind_slug(self) -> str:
        slug = re.sub(r'[^0-9A-Za-z_\-]+', '_', self.novel_title).strip('_')
        return slug or 'comic'

    def _make_cbz(self, page_imgs, slug: str) -> str:
        cbz = self._p(f'bind/{slug}.cbz')
        os.makedirs(path.dirname(cbz), exist_ok=True)
        with zipfile.ZipFile(cbz, 'w', zipfile.ZIP_DEFLATED) as z:
            for rel, ab in page_imgs:
                z.write(ab, rel.replace('/', '_'))
        return cbz

    def _make_pdf(self, page_imgs, slug: str) -> Optional[str]:
        try:
            from PIL import Image
        except Exception:
            return None
        imgs = [Image.open(ab).convert('RGB') for _, ab in page_imgs]
        if not imgs:
            return None
        pdf = self._p(f'bind/{slug}.pdf')
        os.makedirs(path.dirname(pdf), exist_ok=True)
        imgs[0].save(pdf, save_all=True, append_images=imgs[1:], format='PDF')
        return pdf

    def _finalize_bind(self, man: BindManifest, eps: int) -> None:
        """把实际落盘结果回填进 BindManifest（bound/rendered_pages/output_files）。"""
        man.episodes = eps
        page_imgs = self._collect_pages()
        slug = self._bind_slug()
        outputs: List[str] = []
        if self.bind and page_imgs:
            outputs.append(self._make_cbz(page_imgs, slug))
            pdf = self._make_pdf(page_imgs, slug)
            if pdf:
                outputs.append(pdf)
            man.bound = True
            man.rendered_pages = len(page_imgs)
            man.output_files = [path.relpath(o, self.output_dir) for o in outputs]
            man.notes = (man.notes + '；已装订落盘 ' +
                         '、'.join(path.basename(o) for o in outputs)).strip('； ')
        else:
            man.bound = False
            man.rendered_pages = 0
            man.output_files = []
            reason = '已禁用落盘（--no-bind）' if not self.bind \
                else '页面未生成，装订待页面就绪后执行'
            man.notes = (man.notes + '；' + reason).strip('； ')

    # ── 门禁 / 别名暂停判定 ───────────────────────────────

    def _apply_approve(self) -> None:
        """--gate 模式下，--approve / --rights 写入审批标记以放行对应门禁。"""
        if self.approve in ('rights', 'all'):
            self._write_marker('rights')
        if self.approve in ('bible', 'all'):
            self._write_marker('bible')
        if self.approve in ('panels', 'all'):
            self._write_marker('panels')
        if self.rights:
            self._write_marker('rights')          # 显式 --rights 视为权利已清

    def _stop_reason(self, phase: str, eps: int) -> Optional[str]:
        """运行完某阶段后是否需停止（权利门禁 / 别名审查 / 审批门禁）。"""
        if phase == _RIGHTS_GATE_PHASE and self.gate and not self._approved('rights'):
            return ('权利门禁：adapt 未确认权利模式；'
                    f'--rights {self.rights or "<mode>"} 或 --approve rights 后重跑')
        if phase == 'bible' and self.review_aliases:
            bibles = self._load('bible.json', BiblesBundle)
            pending = self.agent.pending_aliases(bibles) if bibles else []
            if pending:
                self._state_pending = pending
                return (f'发现 {len(pending)} 个待处置别名变体（不静默）：'
                        f'请人工合并/驳回后重跑，或去掉 --gate/--review-aliases 记录为待定继续')
        if phase in GATED and self.gate and not self._approved(phase):
            return f'审批门禁：{phase} 未获人工确认；--approve {phase}（或 all）后重跑'
        return None

    def _next_hint(self, last_done: str) -> str:
        if self._state_pending:
            return f'{len(self._state_pending)} 个别名变体待处置；处置后重跑'
        nxt = PHASES[PHASES.index(last_done) + 1] \
            if PHASES.index(last_done) + 1 < len(PHASES) else ''
        return f'下一步：{nxt}' if nxt else '全部阶段完成'

    # ── 主流程 ───────────────────────────────────────────

    def run(self) -> None:
        if not path.isfile(self.novel_path):
            logger.fatal(f'原著文件不存在：{self.novel_path}')
            raise FileNotFoundError(self.novel_path)
        fp = self._novel_fp()
        eps = self._episode_count()
        logger.info(f'📖 原著：{self.novel_path}（fp={fp[:8]}）')
        logger.info(f'📂 工作区：{self.output_dir}（{eps} 话，执行到 {self.up_to}）')

        if self.gate:
            self._apply_approve()

        dispatch = {
            'ingest': self._run_ingest, 'adapt': self._run_adapt,
            'bible': self._run_bible, 'portrait': self._run_portrait,
            'panels': self._run_panels, 'briefs': self._run_briefs,
            'image': self._run_image, 'letter': self._run_letter,
            'compose': self._run_compose, 'bind': self._run_bind,
        }
        for phase in PHASES:
            if PHASES.index(phase) > PHASES.index(self.up_to):
                break
            if self.force or not self._phase_done(phase, eps):
                dispatch[phase](fp, eps)
                reason = self._stop_reason(phase, eps)
                if reason:
                    self._write_state(
                        self._next_hint_done_phase(phase), fp, reason,
                        pending_alias=self._state_pending)
                    logger.warning(f'⏸ 停止：{reason}')
                    logger.info(f'🎉 comic 管线到 {phase} 暂停，产物 → {self.output_dir}')
                    return
            else:
                logger.info(f'⏭ 跳过已完成：{phase}（不覆盖已有产物）')
                if phase not in self._completed:
                    self._completed.append(phase)

        last = self._completed[-1] if self._completed else 'ingest'
        self._write_state(self._next_hint_done_phase(last), fp,
                          self._next_hint(last), pending_alias=self._state_pending)
        logger.info(f'🎉 comic 管线完成（到 {last}），产物 → {self.output_dir}')

    def _next_hint_done_phase(self, last_done: str) -> str:
        return PHASES[PHASES.index(last_done) + 1] \
            if PHASES.index(last_done) + 1 < len(PHASES) else 'done'


def comic(args):
    """CLI 入口函数：创建编排器并运行。"""
    orchestrator = ComicOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        'comic',
        help='小说改编漫画：可恢复、可门禁、可落盘的十阶段管线'
             '（导入→速览→圣经→立绘→分镜→简报→出图→嵌字→组版→装订）',
    )
    parser.add_argument('novel', help='原著文本文件路径（.txt/.md/.epub/.docx）')
    parser.add_argument('-o', '--output', default=None,
                        help='工作区目录（默认 <原著所在目录>/<书名>_comic）')
    parser.add_argument('--title', default=None, help='原著名称（默认取文件名）')
    parser.add_argument('--episodes', default=None,
                        help='改编话数（默认由 adapt 阶段定案，或 1）')
    parser.add_argument('--up-to', dest='up_to', default='bind',
                        choices=PHASES,
                        help='执行到该阶段后停止（默认 bind，即跑完全部）')
    parser.add_argument('--force', action='store_true',
                        help='忽略已有产物重跑（默认不覆盖已有产物，可续跑）')
    parser.add_argument('--gate', action='store_true',
                        help='在权利/bible/panels 设审批门禁，人工确认后才放行下游'
                             '（默认 quick 自动放行）')
    parser.add_argument('--approve', default=None,
                        choices=['rights', 'bible', 'panels', 'all'],
                        help='写入对应阶段的 APPROVED 审批标记后继续（--gate 模式用）')
    parser.add_argument('--rights', default=None,
                        choices=['private_experiment', 'licensed_commercial',
                                 'public_domain'],
                        help='显式声明权利模式（视为权利已清，放行权利门禁）')
    parser.add_argument('--review-aliases', action='store_true',
                        help='bible 阶段发现别名变体时暂停，等待人工合并/驳回（不静默）')
    parser.add_argument('--image-backend', dest='image_backend', default='none',
                        choices=['none', 'comfyui', 'agnes'],
                        help='一格一张图出图后端；none 时仅出 image-prompt 清单（默认）')
    parser.add_argument('--bind', dest='bind', action='store_true', default=True,
                        help='bind 阶段实际落盘 CBZ/PDF（默认开）')
    parser.add_argument('--no-bind', dest='bind', action='store_false',
                        help='bind 阶段只出装订清单，不实际落盘')
    parser.add_argument('--page-size', dest='page_size', default='a4',
                        help='组版画幅：a4/a5/b5 或 WxH（默认 a4）')
    parser.add_argument('--resume', action='store_true',
                        help='显式续跑（默认即跳过已完成阶段，此标志仅为语义清晰）')
    parser.set_defaults(func=comic)
