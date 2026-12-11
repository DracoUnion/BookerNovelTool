# -*- coding: utf-8 -*-
"""封装 `comic` 子命令（小说→漫画管线）的全部 LLM 调用与确定性校验。

合并参考项目的可恢复/一致性/校验机制：
- 每阶段一次结构化 LLM 调用，YAML 文件缓存；缓存键含上游产物指纹
  （输入指纹 hash 锁：上游改，下游缓存自动失效，须重出）。
- 分镜/简报严格 JSON 校验（compile_chapter 风格）：保存前校验，失败回填 LLM 修复。
- 视觉圣经单一源；分镜/简报只引用角色 id 与参考图路径，不编造外观。
- 对白不进生图提示词；出图任务负向提示词排除文字。
- 别名变体不静默；来源追溯与证据分级（VERIFIED/PARTIAL/UNVERIFIED）。
"""

import json
import logging
from os import path
from typing import List, Optional, Type

import json_repair
from pydantic import BaseModel, parse_obj_as

from .comic_models import (
    AdaptPlan, AdaptValidation, AliasCandidate, BiblesBundle, BindManifest,
    BindValidation, BibleValidation, BriefsBundle, BriefValidation, CharCard,
    CoverageReport, ImageTaskList, ImageValidation, LetteringPlan,
    LetterValidation, PanelScript, PanelValidation, PortraitTaskList,
    PortraitValidation,
)
from .comic_pmt import (
    ADAPT_PMT, BIND_PMT, BIBLE_PMT, BRIEFS_PMT, IMAGE_PMT, LETTER_PMT,
    PANELS_PMT, PORTRAIT_PMT,
)
from .openai import OpenAIClient
from .util import (
    ext_code_block, gen_objs_md5, json_dump_model, md5, read_yaml_model,
    render_prompt, write_yaml_model,
)

logger = logging.getLogger(__name__)


class ComicAgent:
    """统一封装「小说 → 漫画」分阶段结构化 LLM 调用与确定性校验。"""

    def __init__(self, args):
        self.args = args
        self.model = args.model
        self.asset_dir = path.join(getattr(args, 'output', '') or '.', 'asset')
        self.image_backend = getattr(args, 'image_backend', 'none') or 'none'
        self.llm = OpenAIClient.from_args(args)

    # ── 工具方法 ──────────────────────────────────────────

    @staticmethod
    def _json_parse(raw: str, model: Type[BaseModel]):
        return parse_obj_as(model, json_repair.loads(ext_code_block(raw)))

    @staticmethod
    def _str_ctx(ctx: dict) -> dict:
        """把 ctx 中的 pydantic 模型序列化为 JSON 字符串，用于缓存指纹与渲染。"""
        return {
            k: json_dump_model(v) if isinstance(v, BaseModel) else v
            for k, v in ctx.items()
        }

    def _call_phase(
        self, pmt: str, model: Type[BaseModel], key: str,
        input_fingerprint: str = '', **ctx
    ) -> BaseModel:
        """渲染阶段提示词，发起带 YAML 文件缓存（含输入指纹 hash 锁）的调用。"""
        ctx['input_fingerprint'] = input_fingerprint
        ctx = self._str_ctx(ctx)
        cache_fname = path.join(self.asset_dir, key + '_' + gen_objs_md5(ctx) + '.yaml')
        cached = read_yaml_model(cache_fname, model)
        if cached is not None:
            logger.info(f'  ↻ 命中缓存：{path.basename(cache_fname)}')
            return cached
        ques = render_prompt(pmt, **ctx)
        res = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args,
            parse_output=lambda s: self._json_parse(s, model),
        )
        write_yaml_model(cache_fname, res)
        return res

    # ── 阶段 1：速览原著与定案 ───────────────────────────

    @staticmethod
    def _validate_adapt(plan: AdaptPlan) -> AdaptValidation:
        """确定性校验定案：体量/切章/改编计划/权利模式齐备。"""
        issues: List[str] = []
        if not plan.target_finish.strip():
            issues.append('target_finish 为空')
        if plan.episode_count < 1:
            issues.append('episode_count 须 >= 1')
        if plan.pages_per_episode < 1:
            issues.append('pages_per_episode 须 >= 1')
        if not plan.adaptation_plan.strip():
            issues.append('adaptation_plan 为空')
        if not plan.source_provenance.strip():
            issues.append('source_provenance 为空')
        if not plan.chapters:
            issues.append('chapters 为空，未切出任何章节切片')
        else:
            for i, c in enumerate(plan.chapters):
                if not c.source_span.strip():
                    issues.append(f'chapters[{i}] 缺少 source_span 出处')
        return AdaptValidation(valid=not issues, issues=issues)

    def adapt(
        self, novel_title: str, novel_text: str, max_fix: int = 3,
    ) -> AdaptPlan:
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                ADAPT_PMT, AdaptPlan, 'adapt',
                input_fingerprint=md5(novel_text),
                novel_title=novel_title, novel_text=novel_text,
                repair=repair,
            )
            last = self._validate_adapt(res)
            if last.valid:
                return res
            repair = '定案校验未通过，请修复后重新输出 AdaptPlan：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'定案经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 2：三圣经 + 别名审查 ─────────────────────────

    @staticmethod
    def _validate_bible(bibles: BiblesBundle) -> BibleValidation:
        """确定性校验三圣经：视觉圣经单一源非空、每角色有 id+L1、别名处置合法。"""
        issues: List[str] = []
        if not bibles.story.core_drive.strip():
            issues.append('故事圣经 core_drive 为空')
        vis = bibles.visual
        for f in ('style_statement', 'palette', 'line_work', 'aspect'):
            if not getattr(vis, f, '').strip():
                issues.append(f'视觉圣经 {f} 为空（单一源缺失）')
        for c in bibles.characters.characters:
            if not c.id.strip():
                issues.append('存在无 id 的角色卡')
            elif not c.l1_prompt.strip():
                issues.append(f'角色 {c.id} 缺少 L1 外观硬描述')
        for a in list(bibles.alias_review) + list(bibles.characters.alias_review):
            if a.action not in ('pending', 'merged', 'dismissed'):
                issues.append(f'别名 {a.alias} 处置 {a.action} 非法')
        return BibleValidation(valid=not issues, issues=issues)

    def bible(
        self, plan: AdaptPlan, novel_text: str, max_fix: int = 3,
    ) -> BiblesBundle:
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                BIBLE_PMT, BiblesBundle, 'bible',
                input_fingerprint=md5(novel_text),
                plan=plan, novel_text=novel_text, repair=repair,
            )
            last = self._validate_bible(res)
            if last.valid:
                return res
            repair = '三圣经校验未通过，请修复后重新输出 BiblesBundle：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'三圣经经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 2b：L2 立绘/参考卡任务 ───────────────────────

    @staticmethod
    def _validate_portrait(tasks: PortraitTaskList, bibles: BiblesBundle) -> PortraitValidation:
        """确定性校验立绘任务：char_id 须在角色圣经、提示词非空、负向排除文字。"""
        issues: List[str] = []
        known = {c.id for c in bibles.characters.characters}
        seen = set()
        for t in tasks.characters:
            if t.char_id not in known:
                issues.append(f'立绘任务引用了未知角色 {t.char_id}')
            elif t.char_id in seen:
                issues.append(f'角色 {t.char_id} 立绘任务重复')
            seen.add(t.char_id)
            if not t.portrait_prompt.strip():
                issues.append(f'角色 {t.char_id} portrait_prompt 为空')
            low = t.negative
            if not low.strip() or not any(k in low for k in ('文字', '对白', '水印', '文字/对白')):
                issues.append(f'角色 {t.char_id} 负向提示词未排除文字/对白/水印')
        return PortraitValidation(valid=not issues, issues=issues)

    def portrait(
        self, plan: AdaptPlan, bibles: BiblesBundle, max_fix: int = 3,
    ) -> PortraitTaskList:
        """L2 立绘/参考卡任务（供一格一张图作 img2img 参考源）。"""
        avail = '可用后端：' + self.image_backend if self.image_backend != 'none' \
            else '本机无 ComfyUI/Agnes 出图后端，backend 一律 none，仅出清单'
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                PORTRAIT_PMT, PortraitTaskList, 'portrait',
                input_fingerprint=md5(plan.novel_title),
                visual=bibles.visual, characters=bibles.characters,
                backends=avail, repair=repair,
            )
            last = self._validate_portrait(res, bibles)
            if last.valid:
                if self.image_backend == 'none':
                    for t in res.characters:
                        t.backend = 'none'
                return res
            repair = '立绘任务校验未通过，请修复后重新输出 PortraitTaskList：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'立绘任务经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 3：分镜脚本（严格校验 + 回填）───────────────

    @staticmethod
    def _validate_panels(panels: PanelScript, bibles: BiblesBundle) -> PanelValidation:
        """确定性校验分镜：角色 id 存在、归一化坐标合法、对白说话人已知、出处齐备。"""
        issues: List[str] = []
        known = {c.id for c in bibles.characters.characters}
        for page in panels.pages:
            if not page.panels:
                issues.append(f'第{page.page_no}页无画格')
            for p in page.panels:
                for cid in p.characters:
                    if cid not in known:
                        issues.append(f'第{page.page_no}页格{p.panel_no}引用了未知角色 {cid}')
                box = p.box or [0, 0, 1, 1]
                if len(box) != 4:
                    issues.append(f'第{page.page_no}页格{p.panel_no}坐标 {box} 不是 4 个归一化值')
                else:
                    x0, y0, x1, y1 = box
                    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                        issues.append(f'第{page.page_no}页格{p.panel_no}坐标越界/非法：{box}')
                for ln in p.dialogue:
                    if ln.speaker and ln.speaker not in known:
                        issues.append(
                            f'第{page.page_no}页格{p.panel_no}对白说话人 {ln.speaker} 不在角色圣经')
                if not p.source_span.strip() and not p.adapted:
                    issues.append(f'第{page.page_no}页格{p.panel_no}缺少 source_span 且未标 adaptation_added')
        return PanelValidation(valid=not issues, issues=issues)

    def panels(
        self, plan: AdaptPlan, bibles: BiblesBundle, episode: int,
        chapter_slice: str, input_fingerprint: str = '', max_fix: int = 3,
    ) -> PanelScript:
        """分镜生成 + compile_chapter 风格严格校验回填。"""
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                PANELS_PMT, PanelScript, f'panels_ep{episode}',
                input_fingerprint=input_fingerprint,
                plan=plan, visual=bibles.visual, characters=bibles.characters,
                chapter_slice=chapter_slice, episode=episode, repair=repair,
            )
            last = self._validate_panels(res, bibles)
            if last.valid:
                return res
            repair = '分镜校验未通过，请修复后重新输出 PanelScript：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'分镜经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 4：整页导演简报（严格校验 + 回填）───────────

    @staticmethod
    def _validate_briefs(briefs: BriefsBundle, panels: PanelScript,
                         bibles: BiblesBundle) -> BriefValidation:
        """校验简报：页数与分镜一致、生图提示词非空且不夹带对白。"""
        issues: List[str] = []
        panel_pages = {pg.page_no for pg in panels.pages}
        brief_pages = [b.page_no for b in briefs.briefs]
        if set(brief_pages) != panel_pages:
            issues.append(
                f'简报页集合 {sorted(brief_pages)} 与分镜页 {sorted(panel_pages)} 不一致')
        dlg_texts = set()
        for pg in panels.pages:
            for p in pg.panels:
                for ln in p.dialogue:
                    dlg_texts.add(ln.text.strip())
        for b in briefs.briefs:
            if not b.image_prompt.strip():
                issues.append(f'第{b.page_no}页 image_prompt 为空')
            for t in dlg_texts:
                if t and t in b.image_prompt:
                    issues.append(f'第{b.page_no}页生图提示词夹带了对白「{t[:12]}…」，必须剥离')
        return BriefValidation(valid=not issues, issues=issues)

    def briefs(
        self, plan: AdaptPlan, bibles: BiblesBundle, panels: PanelScript,
        episode: int, input_fingerprint: str = '', max_fix: int = 2,
    ) -> BriefsBundle:
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                BRIEFS_PMT, BriefsBundle, f'briefs_ep{episode}',
                input_fingerprint=input_fingerprint,
                visual=bibles.visual, characters=bibles.characters,
                panels=panels, episode=episode, repair=repair,
            )
            last = self._validate_briefs(res, panels, bibles)
            if last.valid:
                return res
            repair = '简报校验未通过，请修复后重新输出 BriefsBundle：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'简报经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 5：一格一张图 ───────────────────────────────

    @staticmethod
    def _validate_image(tasks: ImageTaskList, briefs: BriefsBundle) -> ImageValidation:
        """确定性校验出图任务：逐格 prompt 非空、负向排除文字、页号落在简报页集。"""
        issues: List[str] = []
        brief_pages = {b.page_no for b in briefs.briefs}
        per_page = {}
        for t in tasks.tasks:
            key = f'p{t.page_no}格{t.panel_no}'
            if not t.prompt.strip():
                issues.append(f'{key} prompt 为空')
            if not any(k in t.negative for k in ('文字', '对白', '水印', 'logo')):
                issues.append(f'{key} 负向提示词未排除对白/文字/水印')
            if t.backend not in ('comfyui', 'agnes', 'none'):
                issues.append(f'{key} backend {t.backend} 非法')
            if t.page_no not in brief_pages:
                issues.append(f'{key} 页号 {t.page_no} 不在简报页 {sorted(brief_pages)} 中')
            per_page[t.page_no] = per_page.get(t.page_no, 0) + 1
        for pg in sorted(brief_pages):
            if per_page.get(pg, 0) == 0:
                issues.append(f'简报第{pg}页没有任何出图任务（一格一张图缺失）')
        return ImageValidation(valid=not issues, issues=issues)

    def image(
        self, briefs: BriefsBundle, episode: int, input_fingerprint: str = '',
        max_fix: int = 2,
    ) -> ImageTaskList:
        avail = '可用后端：' + self.image_backend if self.image_backend != 'none' \
            else '本机无 ComfyUI/Agnes 出图后端，backend 一律 none，仅出清单'
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                IMAGE_PMT, ImageTaskList, f'image_ep{episode}',
                input_fingerprint=input_fingerprint,
                briefs=briefs, backends=avail, episode=episode, repair=repair,
            )
            last = self._validate_image(res, briefs)
            if last.valid:
                # 出图后端未就绪时，强制 backend=none，不臆造后端已出图
                if self.image_backend == 'none':
                    for t in res.tasks:
                        t.backend = 'none'
                return res
            repair = '出图任务校验未通过，请修复后重新输出 ImageTaskList：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'出图任务经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 6：嵌字 ─────────────────────────────────────

    @staticmethod
    def _validate_letter(plan: LetteringPlan, briefs: BriefsBundle) -> LetterValidation:
        """确定性校验嵌字：逐页对白框数与简报一致、坐标归一化合法、尾巴指向说话人。"""
        issues: List[str] = []
        brief_by_page = {b.page_no: b for b in briefs.briefs}
        plan_pages = {pg.page_no: pg for pg in plan.pages}
        for pno, brief in brief_by_page.items():
            page = plan_pages.get(pno)
            if page is None:
                issues.append(f'第{pno}页缺嵌字')
                continue
            n_lines = len(brief.lettering)
            if len(page.boxes) != n_lines:
                issues.append(f'第{pno}页对白框 {len(page.boxes)} 个，简报台词 {n_lines} 条，不一致')
            speakers = {ln.speaker for ln in brief.lettering if ln.speaker}
            for bx in page.boxes:
                for v in (bx.x, bx.y, bx.w, bx.h):
                    if not (0.0 <= v <= 1.0):
                        issues.append(f'第{pno}页对白框坐标 {v} 越界（须 0~1）')
                if bx.x + bx.w > 1.01 or bx.y + bx.h > 1.01:
                    issues.append(f'第{pno}页对白框溢出页面边界')
                if bx.tail_to and speakers and bx.tail_to not in speakers:
                    issues.append(f'第{pno}页对白框尾巴指向 {bx.tail_to} 不在本页说话人 {sorted(speakers)}')
        for pno in plan_pages:
            if pno not in brief_by_page:
                issues.append(f'第{pno}页嵌字无对应简报页')
        return LetterValidation(valid=not issues, issues=issues)

    def letter(
        self, briefs: BriefsBundle, episode: int, input_fingerprint: str = '',
        max_fix: int = 2,
    ) -> LetteringPlan:
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                LETTER_PMT, LetteringPlan, f'letter_ep{episode}',
                input_fingerprint=input_fingerprint,
                briefs=briefs, episode=episode, repair=repair,
            )
            last = self._validate_letter(res, briefs)
            if last.valid:
                return res
            repair = '嵌字校验未通过，请修复后重新输出 LetteringPlan：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'嵌字经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 7：装订 ─────────────────────────────────────

    @staticmethod
    def _validate_bind(man: BindManifest, episode: int) -> BindValidation:
        """确定性校验装订：格式合法、页面目录非空、话数一致。"""
        issues: List[str] = []
        if man.episodes != episode:
            issues.append(f'装订话数 {man.episodes} 与当前 {episode} 不一致')
        if man.total_pages < 0:
            issues.append('total_pages 不能为负')
        for f in man.formats:
            if f not in ('pdf', 'cbz', 'webtoon'):
                issues.append(f'装订格式 {f} 非法（pdf/cbz/webtoon）')
        if not man.pages_dir.strip():
            issues.append('pages_dir 为空')
        return BindValidation(valid=not issues, issues=issues)

    def bind(
        self, plan: AdaptPlan, image_tasks: ImageTaskList, episode: int,
        input_fingerprint: str = '', max_fix: int = 2,
    ) -> BindManifest:
        repair = ''
        last = None
        for _ in range(max_fix + 1):
            res = self._call_phase(
                BIND_PMT, BindManifest, 'bind',
                input_fingerprint=input_fingerprint,
                plan=plan, image_tasks=image_tasks, episode=episode, repair=repair,
            )
            last = self._validate_bind(res, episode)
            if last.valid:
                return res
            repair = '装订校验未通过，请修复后重新输出 BindManifest：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'装订经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 横切：证据分级（来源覆盖）────────────────────────

    @staticmethod
    def coverage(panels: PanelScript) -> CoverageReport:
        """按 ai-comic-drama 证据分级：measured(有出处)/adapted(改编新增)/unmeasured。"""
        measured = adapted = unmeasured = 0
        for page in panels.pages:
            for p in page.panels:
                if p.adapted:
                    adapted += 1
                elif p.source_span.strip() and '改编新增' not in p.source_span:
                    measured += 1
                else:
                    unmeasured += 1
        if unmeasured == 0:
            status = 'VERIFIED' if adapted == 0 else 'PARTIAL'
        elif measured + adapted == 0:
            status = 'UNVERIFIED'
        else:
            status = 'PARTIAL'
        return CoverageReport(
            status=status, measured=measured, adapted=adapted,
            unmeasured=unmeasured,
            notes='保守分级：存在无出处格或改编新增即不记 VERIFIED',
        )

    # ── 横切：别名变体（不静默）──────────────────────────

    @staticmethod
    def pending_aliases(bibles: BiblesBundle) -> List[AliasCandidate]:
        """尚未处置（action=pending）的别名变体，须人工合并/驳回。"""
        seen = set()
        out: List[AliasCandidate] = []
        for a in list(bibles.alias_review) + list(bibles.characters.alias_review):
            if a.action == 'pending' and a.alias not in seen:
                seen.add(a.alias)
                out.append(a)
        return out
