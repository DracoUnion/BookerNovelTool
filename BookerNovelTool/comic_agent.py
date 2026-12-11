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
    AdaptPlan, AliasCandidate, BiblesBundle, BindManifest, BriefsBundle,
    BriefValidation, CharCard, CoverageReport, ImageTaskList, LetteringPlan,
    PanelScript, PanelValidation,
)
from .comic_pmt import (
    ADAPT_PMT, BIND_PMT, BIBLE_PMT, BRIEFS_PMT, IMAGE_PMT, LETTER_PMT,
    PANELS_PMT,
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

    def adapt(self, novel_title: str, novel_text: str) -> AdaptPlan:
        return self._call_phase(
            ADAPT_PMT, AdaptPlan, 'adapt',
            input_fingerprint=md5(novel_text),
            novel_title=novel_title, novel_text=novel_text,
        )

    # ── 阶段 2：三圣经 + 别名审查 ─────────────────────────

    def bible(self, plan: AdaptPlan, novel_text: str) -> BiblesBundle:
        return self._call_phase(
            BIBLE_PMT, BiblesBundle, 'bible',
            input_fingerprint=md5(novel_text),
            plan=plan, novel_text=novel_text,
        )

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

    def image(self, briefs: BriefsBundle, episode: int,
              input_fingerprint: str = '') -> ImageTaskList:
        avail = '可用后端：' + self.image_backend if self.image_backend != 'none' else '本机无 ComfyUI/Agnes 出图后端，backend 一律 none，仅出清单'
        tasks = self._call_phase(
            IMAGE_PMT, ImageTaskList, f'image_ep{episode}',
            input_fingerprint=input_fingerprint,
            briefs=briefs, backends=avail, episode=episode,
        )
        # 出图后端未就绪时，强制 backend=none，不臆造后端已出图
        if self.image_backend == 'none':
            for t in tasks.tasks:
                t.backend = 'none'
        return tasks

    # ── 阶段 6：嵌字 ─────────────────────────────────────

    def letter(self, briefs: BriefsBundle, episode: int,
               input_fingerprint: str = '') -> LetteringPlan:
        return self._call_phase(
            LETTER_PMT, LetteringPlan, f'letter_ep{episode}',
            input_fingerprint=input_fingerprint,
            briefs=briefs, episode=episode,
        )

    # ── 阶段 7：装订 ─────────────────────────────────────

    def bind(self, plan: AdaptPlan, image_tasks: ImageTaskList, episode: int,
             input_fingerprint: str = '') -> BindManifest:
        return self._call_phase(
            BIND_PMT, BindManifest, 'bind',
            input_fingerprint=input_fingerprint,
            plan=plan, image_tasks=image_tasks, episode=episode,
        )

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
