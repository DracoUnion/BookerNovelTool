# -*- coding: utf-8 -*-
"""`game` 子命令编排器：小说改编游戏固定设计管线。

把 `novel-to-game` 技能工作流改写为离线、固定顺序的七阶段 LLM 管线，
每阶段产出一份设计文档落盘到工作区，镜像技能的工作区布局。

固定流程：
  1. 需求确认   → PRODUCT_BRIEF.md
  2. 拆书       → analysis/SOURCE_BIBLE.md
  3. 概念选型   → concepts/CONCEPT.md
  4. 玩法/叙事  → design/GAME_DESIGN.md
  5. 美术/视听  → design/ART_DIRECTION.md
  6. 构建方案   → build/BUILD_BRIEF.md
  7. 验收方案   → qa/PLAYTEST_PLAN.md

本管线只产设计与构建/验收方案，不实际编码或盲玩实跑；正式
qa/verification.json 须由独立盲玩会话实跑 verify 命令后生成。
"""

import json
import logging
import os
from os import path
from typing import List, Optional

from .game_agent import GameAgent
from .game_models import (
    ArtDirection, BuildBrief, Concept, GameDesign, PlaytestPlan, Progress,
    ProductBrief, SourceBible,
)
from .util import md5, read_text, write_text

logger = logging.getLogger(__name__)

# 七阶段：key / 标签 / 相对工作区的落盘路径
STAGES = [
    ('brief', '需求确认', 'PRODUCT_BRIEF.md'),
    ('analyze', '拆书', 'analysis/SOURCE_BIBLE.md'),
    ('concept', '概念选型', 'concepts/CONCEPT.md'),
    ('design', '玩法/叙事', 'design/GAME_DESIGN.md'),
    ('art', '美术/视听', 'design/ART_DIRECTION.md'),
    ('build', '构建方案', 'build/BUILD_BRIEF.md'),
    ('qa', '验收方案', 'qa/PLAYTEST_PLAN.md'),
]
_STAGE_KEYS = [k for k, _, _ in STAGES]
DIGEST_CHARS = 6000
_STATE_FILE = 'game_state.json'


class GameOrchestrator:
    """编排「小说 → 改编游戏设计文档」的固定七阶段管线。"""

    def __init__(self, args):
        self.args = args
        self.agent = GameAgent(args)
        self.novel_path = args.novel
        self.novel_title = getattr(args, 'title', None) or path.splitext(
            path.basename(self.novel_path))[0]
        self.novel_language = getattr(args, 'language', None) or '（未指定，跟随对话语言）'
        self.source_type = getattr(args, 'source_type', None) or 'raw_text'
        self.output_dir = args.output or path.join(
            path.dirname(path.abspath(self.novel_path)),
            path.splitext(path.basename(self.novel_path))[0] + '_game',
        )
        os.makedirs(self.output_dir, exist_ok=True)
        self.up_to = getattr(args, 'up_to', 'qa') or 'qa'
        if self.up_to not in _STAGE_KEYS:
            logger.fatal(f'--up-to 取值无效：{self.up_to}（可选 {" / ".join(_STAGE_KEYS)}）')
            raise ValueError(self.up_to)

        self.brief: Optional[ProductBrief] = None
        self.bible: Optional[SourceBible] = None
        self.concept: Optional[Concept] = None
        self.design: Optional[GameDesign] = None
        self.art: Optional[ArtDirection] = None
        self.build: Optional[BuildBrief] = None
        self.qa: Optional[PlaytestPlan] = None
        self._completed: List[str] = []

    # ── 工具方法 ──────────────────────────────────────────

    def _stage_rel(self, key: str) -> str:
        for k, _label, rel in STAGES:
            if k == key:
                return rel
        raise KeyError(key)

    def _write_stage(self, key: str, model) -> None:
        fname = path.join(self.output_dir, self._stage_rel(key))
        write_text(fname, model.to_markdown())
        self._completed.append(key)
        logger.info(f'  💾 已写入：{fname}')

    def _write_progress(self, current: str) -> None:
        progress = Progress(
            source=self.novel_path,
            mode='quick',
            target_finish=self.brief.target_finish if self.brief else '（待定）',
            completed_stages=[self._stage_rel(k) for k in self._completed],
            current_stage=current,
            unconfirmed_assumptions=(
                self.brief.unconfirmed_assumptions if self.brief else []),
        )
        write_text(path.join(self.output_dir, '_progress.md'), progress.to_markdown())

    def _save_state(self) -> None:
        """保存各阶段模型，供后续重跑时按 --up-to 续接（阶段调用本身带缓存）。"""
        state = {
            'brief': self.brief.model_dump(mode='json') if self.brief else None,
            'bible': self.bible.model_dump(mode='json') if self.bible else None,
            'concept': self.concept.model_dump(mode='json') if self.concept else None,
            'design': self.design.model_dump(mode='json') if self.design else None,
            'art': self.art.model_dump(mode='json') if self.art else None,
            'build': self.build.model_dump(mode='json') if self.build else None,
            'qa': self.qa.model_dump(mode='json') if self.qa else None,
            'completed': self._completed,
        }
        write_text(
            path.join(self.output_dir, _STATE_FILE),
            json.dumps(state, ensure_ascii=False, indent=2),
        )

    def _load_state(self) -> bool:
        """--resume：从已保存的 game_state.json 重建上游模型，跳过已完成阶段。"""
        text = read_text(path.join(self.output_dir, _STATE_FILE))
        if not text:
            return False
        try:
            state = json.loads(text)
        except json.JSONDecodeError:
            return False
        if state.get('brief'):
            self.brief = ProductBrief(**state['brief'])
        if state.get('bible'):
            self.bible = SourceBible(**state['bible'])
        if state.get('concept'):
            self.concept = Concept(**state['concept'])
        if state.get('design'):
            self.design = GameDesign(**state['design'])
        if state.get('art'):
            self.art = ArtDirection(**state['art'])
        if state.get('build'):
            self.build = BuildBrief(**state['build'])
        if state.get('qa'):
            self.qa = PlaytestPlan(**state['qa'])
        self._completed = state.get('completed', [])
        return bool(self.brief)

    # ── 阶段 1：需求确认 ──────────────────────────────────

    def step_brief(self, novel_text: str) -> ProductBrief:
        logger.info('① 需求确认 → PRODUCT_BRIEF.md')
        digest = novel_text[:DIGEST_CHARS]
        self.brief = self.agent.make_brief(
            self.novel_title, self.novel_language, self.source_type, digest,
        )
        self._write_stage('brief', self.brief)
        return self.brief

    # ── 阶段 2：拆书 ─────────────────────────────────────

    def step_analyze(self, novel_text: str) -> SourceBible:
        logger.info('② 拆书 → analysis/SOURCE_BIBLE.md')
        self.bible = self.agent.analyze(novel_text, self.brief)
        self._write_stage('analyze', self.bible)
        return self.bible

    # ── 阶段 3：概念选型 ─────────────────────────────────

    def step_concept(self) -> Concept:
        logger.info('③ 概念选型 → concepts/CONCEPT.md')
        self.concept = self.agent.concept(self.brief, self.bible)
        self._write_stage('concept', self.concept)
        return self.concept

    # ── 阶段 4：玩法/系统/叙事 ───────────────────────────

    def step_design(self) -> GameDesign:
        logger.info('④ 玩法/叙事 → design/GAME_DESIGN.md')
        self.design = self.agent.design(self.brief, self.bible, self.concept)
        self._write_stage('design', self.design)
        return self.design

    # ── 阶段 5：美术/视听 ────────────────────────────────

    def step_art(self) -> ArtDirection:
        logger.info('⑤ 美术/视听 → design/ART_DIRECTION.md')
        self.art = self.agent.art(self.brief, self.design)
        self._write_stage('art', self.art)
        return self.art

    # ── 阶段 6：构建方案 ─────────────────────────────────

    def step_build(self) -> BuildBrief:
        logger.info('⑥ 构建方案 → build/BUILD_BRIEF.md')
        self.build = self.agent.build(self.brief, self.design, self.art)
        self._write_stage('build', self.build)
        return self.build

    # ── 阶段 7：验收方案 ─────────────────────────────────

    def step_qa(self) -> PlaytestPlan:
        logger.info('⑦ 验收方案 → qa/PLAYTEST_PLAN.md')
        self.qa = self.agent.qa(self.brief, self.build)
        self._write_stage('qa', self.qa)
        return self.qa

    # ── 主流程 ────────────────────────────────────────────

    def run(self) -> None:
        text = read_text(self.novel_path)
        if not text:
            logger.fatal(f'原著文件不存在或为空：{self.novel_path}')
            raise FileNotFoundError(self.novel_path)
        logger.info(f'📖 原著：{self.novel_path}（{len(text)} 字）')
        logger.info(f'📂 工作区：{self.output_dir}')
        if self.up_to != 'qa' or logger.isEnabledFor(logging.INFO):
            logger.info(f'⚙ 将执行到阶段：{self.up_to}（可选：{" / ".join(_STAGE_KEYS)}）')

        # 若已有状态且未强制重跑，续接
        if getattr(self.args, 'resume', False) and self._load_state():
            logger.info('🔄 --resume：已从 game_state.json 恢复上游状态')

        # 依序执行尚未完成、且在 --up-to 内的阶段
        resume_keys = set(self._completed)
        for key, label, _rel in STAGES:
            if _STAGE_KEYS.index(key) > _STAGE_KEYS.index(self.up_to):
                break
            if key in resume_keys:
                logger.info(f'⏭ 跳过已完成阶段：{label}')
                continue
            if key == 'brief':
                self.step_brief(text)
            elif key == 'analyze':
                self.step_analyze(text)
            elif key == 'concept':
                self.step_concept()
            elif key == 'design':
                self.step_design()
            elif key == 'art':
                self.step_art()
            elif key == 'build':
                self.step_build()
            elif key == 'qa':
                self.step_qa()

        self._write_progress(self.up_to)
        self._save_state()
        logger.info(f'🎉 game 完成，产出 {len(self._completed)} 份文档 → {self.output_dir}')


def game(args):
    """CLI 入口函数：创建编排器并运行。"""
    orchestrator = GameOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        'game',
        help='小说改编游戏：把原著经固定七阶段管线做成忠于原著的设计/构建/验收文档包',
    )
    parser.add_argument('novel', help='原著文本或拆文库文件路径（UTF-8 文本/markdown）')
    parser.add_argument('-o', '--output', default=None,
                        help='工作区目录（默认 <原著所在目录>/<书名>_game）')
    parser.add_argument('--title', default=None, help='原著名称（默认取文件名）')
    parser.add_argument('--language', default=None,
                        help='原著语言（默认由模型推断并跟随对话语言）')
    parser.add_argument('--source-type', default='raw_text',
                        choices=['raw_text', 'breakdown_lib', 'writing_project'],
                        help='来源类型：原始文本 / 拆文库 / 写作工程')
    parser.add_argument('--up-to', dest='up_to', default='qa',
                        choices=_STAGE_KEYS,
                        help='执行到该阶段后停止（默认 qa，即跑完全部七阶段）')
    parser.add_argument('--resume', action='store_true',
                        help='从已保存的 game_state.json 恢复上游状态并续接未完成阶段')
    parser.set_defaults(func=game)
