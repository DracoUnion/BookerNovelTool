# -*- coding: utf-8 -*-
"""封装 `game` 子命令（小说改编游戏设计管线）的全部 LLM 调用。

固定工作流：每个阶段一次结构化 LLM 调用，复用 game_pmt.py 的提示词与
game_models.py 的 Pydantic 模型；每次调用带 YAML 文件缓存，上游变更后
（指纹变化）旧缓存自动失效，支持 --resume 复用已完成阶段。
"""

import json
import logging
from os import path
from typing import Type

import json_repair
from pydantic import BaseModel, parse_obj_as

from .game_models import (
    ArtDirection, BuildBrief, Concept, GameDesign, PlaytestPlan, ProductBrief,
    SourceBible,
)
from .game_pmt import (
    ANALYZE_PMT, ART_PMT, BRIEF_PMT, BUILD_PMT, CONCEPT_PMT, DESIGN_PMT, QA_PMT,
)
from .openai import OpenAIClient
from .util import (
    ext_code_block, gen_objs_md5, json_dump_model, read_yaml_model,
    render_prompt, write_yaml_model,
)

logger = logging.getLogger(__name__)


class GameAgent:
    """统一封装「小说 → 改编游戏设计文档」的分阶段结构化 LLM 调用。"""

    def __init__(self, args):
        self.args = args
        self.model = args.model
        self.asset_dir = path.join(
            getattr(args, 'output', '') or '.', 'asset')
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

    def _call_stage_json(self, pmt: str, model: Type[BaseModel], key: str, **ctx) -> BaseModel:
        """渲染阶段提示词，发起带 YAML 文件缓存的结构化 LLM 调用。"""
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

    # ── 阶段一：需求确认 ─────────────────────────────────

    def make_brief(self, novel_title: str, novel_language: str,
                   source_type: str, novel_digest: str) -> ProductBrief:
        return self._call_stage_json(
            BRIEF_PMT, ProductBrief, 'brief',
            novel_title=novel_title, novel_language=novel_language,
            source_type=source_type, novel_digest=novel_digest,
        )

    # ── 阶段二：拆书 ─────────────────────────────────────

    def analyze(self, novel_text: str, product_brief: ProductBrief) -> SourceBible:
        return self._call_stage_json(
            ANALYZE_PMT, SourceBible, 'analyze',
            product_brief=product_brief, novel_text=novel_text,
        )

    # ── 阶段三：概念选型 ─────────────────────────────────

    def concept(self, product_brief: ProductBrief,
                source_bible: SourceBible) -> Concept:
        return self._call_stage_json(
            CONCEPT_PMT, Concept, 'concept',
            product_brief=product_brief, source_bible=source_bible,
        )

    # ── 阶段四：玩法/系统/叙事 ───────────────────────────

    def design(self, product_brief: ProductBrief,
               source_bible: SourceBible, concept: Concept) -> GameDesign:
        return self._call_stage_json(
            DESIGN_PMT, GameDesign, 'design',
            product_brief=product_brief, source_bible=source_bible,
            concept=concept,
        )

    # ── 阶段五：美术/视听 ────────────────────────────────

    def art(self, product_brief: ProductBrief,
            game_design: GameDesign) -> ArtDirection:
        return self._call_stage_json(
            ART_PMT, ArtDirection, 'art',
            product_brief=product_brief, game_design=game_design,
        )

    # ── 阶段六：构建方案 ─────────────────────────────────

    def build(self, product_brief: ProductBrief,
              game_design: GameDesign, art_direction: ArtDirection) -> BuildBrief:
        return self._call_stage_json(
            BUILD_PMT, BuildBrief, 'build',
            product_brief=product_brief, game_design=game_design,
            art_direction=art_direction,
        )

    # ── 阶段七：验收方案 ─────────────────────────────────

    def qa(self, product_brief: ProductBrief, build_brief: BuildBrief) -> PlaytestPlan:
        return self._call_stage_json(
            QA_PMT, PlaytestPlan, 'qa',
            product_brief=product_brief, build_brief=build_brief,
        )
