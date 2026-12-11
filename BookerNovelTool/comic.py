# -*- coding: utf-8 -*-
"""`comic` 子命令编排器：小说→漫画的可恢复、可审计、可门禁管线。

合并 4 个参考项目的漫画工作流：
  codex-novel-to-comic-studio  阶段门禁 / 不覆盖已有产物 / QC / adaptation_added 溯源 / PDF+CBZ
  inkstone                     state.json 原子检查点 / 输入指纹失效 / 一致性(L1·L2) / 别名不静默
  text2comics                  视觉圣经单一源 / 分镜严格 JSON 校验回填 / 对白不进生图 / 一格一张图
  ai-comic-drama               h3d next 单一入口 / 输入指纹 hash 锁 / 审批门禁 / 证据分级

只做漫画，不涉及视频/音频。出图后端缺失时，产出 image-prompt 清单与装订清单，
不臆造已出图。

产物（工作区，机器可读真相层）：
  adapt.json · bible.json · panels/epNNN.json(.coverage) · briefs/epNNN.json
  image/image-tasks.json · lettering/epNNN.json · bind/MANIFEST.json
  state.json（检查点）· asset/（YAML 缓存，含输入指纹）· APPROVED_<phase>（审批门禁）
"""

import json
import logging
import os
from os import path
from typing import List, Optional

from .comic_agent import ComicAgent
from .comic_models import (
    AdaptPlan, BiblesBundle, BindManifest, BriefsBundle, ComicState,
    ImageTaskList, PanelScript,
)
from .util import json_dump_model, md5, read_text, write_text

logger = logging.getLogger(__name__)

PHASES = ['adapt', 'bible', 'panels', 'briefs', 'image', 'letter', 'bind']
GATED = {'bible', 'panels'}          # 需审批门禁后才放行的阶段
_PER_EP = {'panels': 'panels', 'briefs': 'briefs', 'letter': 'lettering'}


class ComicOrchestrator:
    """编排「小说 → 漫画」的固定七阶段管线。"""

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
        self._completed: List[str] = []
        self._state_pending = []

    # ── 文件布局 ──────────────────────────────────────────

    def _p(self, rel: str) -> str:
        return path.join(self.output_dir, rel)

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
            'adapt': 'adapt.json', 'bible': 'bible.json',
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
        write_text(fname, obj.model_dump_json(indent=2)
                   if hasattr(obj, 'model_dump_json')
                   else json.dumps(obj, ensure_ascii=False, indent=2))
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
            'adapt': 'adapt.json', 'bible': 'bible.json',
            'panels': 'panels/epNNN.json', 'briefs': 'briefs/epNNN.json',
            'image': 'image/image-tasks.json', 'letter': 'lettering/epNNN.json',
            'bind': 'bind/MANIFEST.json',
        }.get(phase, phase)

    # ── 各阶段执行（从磁盘加载上游，写回本阶段产物）────────

    def _run_adapt(self, text: str, fp: str) -> None:
        logger.info('① 速览原著与定案 → adapt.json')
        plan = self.agent.adapt(self.novel_title, text)
        self._save('adapt.json', plan)
        logger.info(f'  定案：target_finish={plan.target_finish}，'
                    f'{plan.episode_count} 话 × {plan.pages_per_episode} 页')
        if plan.open_decisions:
            logger.info(f'  ⚠ 待定项 {len(plan.open_decisions)} 条（下游不得擅自默认）')
        self._completed.append('adapt')

    def _run_bible(self, text: str, fp: str, eps: int) -> None:
        logger.info('② 三圣经 + 别名审查 → bible.json')
        plan = self._load('adapt.json', AdaptPlan)
        bibles = self.agent.bible(plan, text)
        self._save('bible.json', bibles)
        pending = self.agent.pending_aliases(bibles)
        vis_fp = md5(json_dump_model(bibles.visual))
        if pending:
            logger.info(f'  别名变体 {len(pending)} 条（action=pending，不静默）')
        self._write_state('bible', fp, '', pending_alias=pending, render_fp=vis_fp)
        self._completed.append('bible')
        if 'bible' in GATED and self.auto_approve:
            self._write_marker('bible')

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

    def _run_bind(self, fp: str, eps: int) -> None:
        logger.info('⑦ 装订清单 → bind/MANIFEST.json')
        plan = self._load('adapt.json', AdaptPlan)
        image_tasks = self._load('image/image-tasks.json', ImageTaskList) or ImageTaskList(tasks=[])
        bind = self.agent.bind(plan, image_tasks, eps, fp)
        self._save('bind/MANIFEST.json', bind)
        self._completed.append('bind')

    # ── 门禁 / 别名暂停判定 ───────────────────────────────

    def _apply_approve(self) -> None:
        """--gate 模式下，--approve 写入审批标记以放行对应门禁。"""
        if self.approve in ('bible', 'all'):
            self._write_marker('bible')
        if self.approve in ('panels', 'all'):
            self._write_marker('panels')

    def _stop_reason(self, phase: str, eps: int) -> Optional[str]:
        """运行完某阶段后是否需停止（别名审查 / 审批门禁）。"""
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
        nxt = PHASES[PHASES.index(last_done) + 1] if PHASES.index(last_done) + 1 < len(PHASES) else ''
        return f'下一步：{nxt}' if nxt else '全部阶段完成'

    # ── 主流程 ────────────────────────────────────────────

    def run(self) -> None:
        text = read_text(self.novel_path)
        if not text:
            logger.fatal(f'原著文件不存在或为空：{self.novel_path}')
            raise FileNotFoundError(self.novel_path)
        fp = md5(text)
        eps = self._episode_count()
        logger.info(f'📖 原著：{self.novel_path}（{len(text)} 字）')
        logger.info(f'📂 工作区：{self.output_dir}（{eps} 话，执行到 {self.up_to}）')

        if self.gate:
            self._apply_approve()

        dispatch = {
            'adapt': self._run_adapt, 'bible': self._run_bible,
            'panels': self._run_panels, 'briefs': self._run_briefs,
            'image': self._run_image, 'letter': self._run_letter,
            'bind': self._run_bind,
        }
        for phase in PHASES:
            if PHASES.index(phase) > PHASES.index(self.up_to):
                break
            if self.force or not self._phase_done(phase, eps):
                fn = dispatch[phase]
                if phase == 'adapt':
                    fn(text, fp)
                elif phase == 'bible':
                    fn(text, fp, eps)
                else:
                    fn(fp, eps)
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

        last = self._completed[-1] if self._completed else 'adapt'
        self._write_state(self._next_hint_done_phase(last), fp,
                          self._next_hint(last), pending_alias=self._state_pending)
        logger.info(f'🎉 comic 管线完成（到 {last}），产物 → {self.output_dir}')

    def _next_hint_done_phase(self, last_done: str) -> str:
        return PHASES[PHASES.index(last_done) + 1] if PHASES.index(last_done) + 1 < len(PHASES) else 'done'


def comic(args):
    """CLI 入口函数：创建编排器并运行。"""
    orchestrator = ComicOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        'comic',
        help='小说改编漫画：可恢复、可门禁的七阶段管线（速览→圣经→分镜→简报→出图→嵌字→装订）',
    )
    parser.add_argument('novel', help='原著文本文件路径（UTF-8）')
    parser.add_argument('-o', '--output', default=None,
                        help='工作区目录（默认 <原著所在目录>/<书名>_comic）')
    parser.add_argument('--title', default=None, help='原著名称（默认取文件名）')
    parser.add_argument('--episodes', default=None,
                        help='改编话数（默认由 adapt 阶段定案，或 1）')
    parser.add_argument('--up-to', dest='up_to', default='bind',
                        choices=PHASES, help='执行到该阶段后停止（默认 bind，即跑完全部）')
    parser.add_argument('--force', action='store_true',
                        help='忽略已有产物重跑（默认不覆盖已有产物，可续跑）')
    parser.add_argument('--gate', action='store_true',
                        help='在 bible/panels 设审批门禁，人工确认后才放行下游（默认 quick 自动放行）')
    parser.add_argument('--approve', default=None, choices=['bible', 'panels', 'all'],
                        help='写入对应阶段的 APPROVED 审批标记后继续（--gate 模式用）')
    parser.add_argument('--review-aliases', action='store_true',
                        help='bible 阶段发现别名变体时暂停，等待人工合并/驳回（不静默）')
    parser.add_argument('--image-backend', dest='image_backend', default='none',
                        choices=['none', 'comfyui', 'agnes'],
                        help='一格一张图出图后端；none 时仅出 image-prompt 清单（默认）')
    parser.add_argument('--resume', action='store_true',
                        help='显式续跑（默认即跳过已完成阶段，此标志仅为语义清晰）')
    parser.set_defaults(func=comic)
