# -*- coding: utf-8 -*-
"""封装 `gal` 子命令（小说→Galgame 管线）的全部 LLM 调用与确定性校验。

合并参考项目机制：
- 每阶段一次结构化 LLM 调用，YAML 文件缓存；缓存键含上游产物指纹
  （输入指纹 hash 锁：上游改，下游缓存自动失效，须重出）。
- 全局圣经（角色/场景/元信息/风格锚点）单一源；逐章剧本只引用其中
  id/name，不编造角色与场景（Kaleidoscope 角色圣经 + Pulpifier 单一源）。
- 逐章剧本严格 JSON 校验（compile_chapter 风格）：保存前校验，失败回填
  LLM 修复；三个子任务（叙事单元定型/场景边界/说话人归因，novel-agent
  三 Agent）折进同一结构化提示词，不依赖微调模型。
- 结局双层（description+closing）、互动节奏、特效克制——Story-to-game
  写作规范；章节=场景组、分支各自成章（LingChat 原则）。
"""

import json
import logging
import re
from os import path
from typing import List, Optional, Type

import json_repair
from pydantic import BaseModel, parse_obj_as

from .gal_models import (
    GalChapter, ProfileBundle, ProfileValidation, ScriptValidation,
)
from .gal_pmt import PROFILE_PMT, SCRIPT_PMT
from .openai import OpenAIClient
from .util import (
    ext_code_block, gen_objs_md5, json_dump_model, md5, read_yaml_model,
    render_prompt, write_yaml_model,
)

logger = logging.getLogger(__name__)

# 旁白系 speaker（不算角色）
_NARRATOR = {'系统', 'System', '旁白', 'Narrator', None, ''}
# 合法特效集合（Story-to-game 规范，含兼容别名）
_EFFECTS = {'shake', 'blur', 'noise', 'flash', 'blackout', 'silence',
            'heartbeat', 'pulse', 'breath', 'glitch', 'drown', 'heatwave',
            'heat', 'cold', 'red', 'blood'}
# 跨章接线哨兵：节点 next/choice.next 写 NEXT_CHAPTER 时由渲染器接下一章首节点
NEXT_CHAPTER = 'NEXT_CHAPTER'
_ID_RE = re.compile(r'^[a-z0-9_]+$')


class GalAgent:
    """统一封装「小说 → Galgame」的分阶段结构化 LLM 调用与确定性校验。"""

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

    def _call_phase(
        self, pmt: str, model: Type[BaseModel], key: str,
        input_fingerprint: str = '', use_cache: bool = True, **ctx
    ) -> BaseModel:
        """渲染阶段提示词，发起带 YAML 文件缓存（含输入指纹 hash 锁）的调用。

        use_cache=False 时跳过缓存读取，直接重调 LLM（用于校验回填
        轮次，避免反复读回已知未通过校验的旧缓存导致日志刷屏/卡住）。
        """
        ctx['input_fingerprint'] = input_fingerprint
        ctx = self._str_ctx(ctx)
        cache_fname = path.join(self.asset_dir, key + '_' + gen_objs_md5(ctx) + '.yaml')
        if use_cache:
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

    # ── 阶段 1：全局圣经（角色/场景/元信息）──────────────

    @staticmethod
    def _validate_profile(p: ProfileBundle) -> ProfileValidation:
        """确定性校验圣经：元信息非空、角色/场景 id 唯一且 ASCII 安全、外观硬描述齐备。"""
        issues: List[str] = []
        m = p.meta
        if not m.title.strip():
            issues.append('meta.title 为空')
        if not m.description.strip():
            issues.append('meta.description 为空')
        seen = set()
        for c in p.characters:
            if not c.name.strip():
                issues.append('存在无 name 的角色卡')
            if not _ID_RE.match(c.id):
                issues.append(f'角色 id {c.id!r} 不合法（须小写字母/数字/下划线）')
            elif c.id in seen:
                issues.append(f'角色 id {c.id} 重复')
            seen.add(c.id)
            if not c.appearance.strip():
                issues.append(f'角色 {c.id} 缺外观硬描述 appearance')
        seen2 = set()
        for s in p.scenes:
            if not s.name.strip():
                issues.append('存在无 name 的场景卡')
            if not _ID_RE.match(s.id):
                issues.append(f'场景 id {s.id!r} 不合法（须小写字母/数字/下划线）')
            elif s.id in seen2:
                issues.append(f'场景 id {s.id} 重复')
            seen2.add(s.id)
            if not s.description.strip():
                issues.append(f'场景 {s.id} 缺环境描述 description')
        if len(p.characters) < 1:
            issues.append('角色圣经为空（至少 1 个角色）')
        if len(p.scenes) < 3:
            issues.append(f'场景圣经 {len(p.scenes)} 个（须 >= 3）')
        return ProfileValidation(valid=not issues, issues=issues)

    def profile(
        self, novel_title: str, digest: str, chapters_text: str,
        val_name: str, style: str, episode_count: int, max_fix: int = 3,
    ) -> ProfileBundle:
        repair = ''
        last = None
        for attempt in range(max_fix + 1):
            res = self._call_phase(
                PROFILE_PMT, ProfileBundle, 'profile',
                input_fingerprint=md5(digest[:4096]),
                novel_title=novel_title, digest=digest,
                chapters_text=chapters_text, val_name=val_name or '（由你定案）',
                style=style or '（由你定案）', episode_count=episode_count,
                repair=repair,
                # 仅首轮读缓存；校验回填轮次强制重调 LLM，避免反复读回
                # 已知未通过校验的旧缓存。
                use_cache=(attempt == 0),
            )
            last = self._validate_profile(res)
            if last.valid:
                return res
            repair = '圣经校验未通过，请修复后重新输出 ProfileBundle：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'圣经经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 阶段 2：逐章剧本（严格校验 + 回填）───────────────

    @staticmethod
    def _chapter_names(profile: ProfileBundle):
        """角色显示名/异名集合与场景 id/名集合（校验引用用）。"""
        names = set()
        for c in profile.characters:
            names.add(c.name)
            names.update(c.aliases)
        scene_ids = {s.id for s in profile.scenes}
        scene_names = {s.name for s in profile.scenes if s.scene_type == 'major'}
        return names, scene_ids, scene_names

    @classmethod
    def _validate_script(cls, ch: GalChapter, profile: ProfileBundle,
                         is_last: bool, allow_branch: bool,
                         episode_count: int) -> ScriptValidation:
        """确定性校验逐章剧本：节点闭环、引用合法、结局齐备、节奏与特效克制。"""
        issues: List[str] = []
        if ch.chapter_no not in range(1, episode_count + 1):
            issues.append(f'chapter_no {ch.chapter_no} 超出改编范围 1-{episode_count}')
        if not ch.title.strip():
            issues.append('章标题 title 为空')
        if not ch.nodes:
            issues.append('nodes 为空')
            return ScriptValidation(valid=False, issues=issues)
        names, scene_ids, scene_names = cls._chapter_names(profile)
        idset = set()
        terminals = []
        for n in ch.nodes:
            if not _ID_RE.match(n.id):
                issues.append(f'节点 id {n.id!r} 不合法（须小写字母/数字/下划线）')
            elif n.id in idset:
                issues.append(f'节点 id {n.id} 重复')
            idset.add(n.id)
            # 死端：既无正文也无选项/跳转/结局
            if not n.segments and not n.choices and not n.next and not n.is_ending:
                issues.append(f'节点 {n.id} 无 segments/choices/next（死端）')
            # 说话人引用：未知说话人（小说中的次要 NPC）不致命——渲染器自动登记，
            # 仅在日志中提示，避免长网文小角色导致管线卡死在回填环里。
            for seg in n.segments:
                if not seg.text.strip():
                    issues.append(f'节点 {n.id} 存在空 segment')
                if seg.speaker is not None and seg.speaker.strip() and \
                        seg.speaker not in names and seg.speaker not in _NARRATOR:
                    logger.warning(
                        f'  ⚠ 第{ch.chapter_no}章 节点 {n.id} 说话人「{seg.speaker}」'
                        f'不在角色圣经，渲染时将自动登记为次要角色')
                if seg.effect and seg.effect not in _EFFECTS:
                    issues.append(f'节点 {n.id} 特效 {seg.effect!r} 不在合法集合')
            if n.ambient and n.ambient not in (
                    'none', 'rain', 'wind', 'tide', 'sea', 'heat', 'static'):
                issues.append(f'节点 {n.id} ambient {n.ambient!r} 非法')
            if n.effect and n.effect not in _EFFECTS:
                issues.append(f'节点 {n.id} 入场特效 {n.effect!r} 不在合法集合')
            # 场景引用：圣经 id 优先；未知名允许（渲染器自动登记为过场），但空串不行
            if n.scene is not None and not str(n.scene).strip():
                issues.append(f'节点 {n.id} scene 为空串')
            # 选项检查
            if n.choices:
                if not allow_branch:
                    issues.append(f'节点 {n.id} 有选项，但本章不允许分支')
                if len(n.choices) < 2:
                    issues.append(f'节点 {n.id} 选项不足 2 个')
                conditional = [c for c in n.choices
                               if c.condition and c.condition != 'default']
                if len(n.choices) >= 2 and len(conditional) == len(n.choices):
                    issues.append(
                        f'节点 {n.id} 全部选项带条件，须保留一个无条件/default 选项')
                for c in n.choices:
                    if is_last and c.next == NEXT_CHAPTER:
                        issues.append(
                            f'节点 {n.id} 选项 next=NEXT_CHAPTER（最后一章须以结局收束，禁用）')
                    if c.next not in idset and c.next != NEXT_CHAPTER and c.next not in \
                            {x.id for x in ch.nodes}:
                        issues.append(f'节点 {n.id} 选项 next={c.next!r} 指向未定义节点')
                    if c.changes:
                        if c.changes.val_set is not None and not (0 <= c.changes.val_set <= 100):
                            issues.append(
                                f'节点 {n.id} val_set={c.changes.val_set} 超出 0-100')
            # 自动跳转
            if n.next:
                if is_last and n.next == NEXT_CHAPTER:
                    issues.append(f'节点 {n.id} next=NEXT_CHAPTER（最后一章禁用）')
                elif n.next not in idset and n.next not in {x.id for x in ch.nodes}:
                    issues.append(f'节点 {n.id} next={n.next!r} 指向未定义节点')
            # 结局检查
            if n.is_ending:
                if not is_last:
                    issues.append(f'节点 {n.id} 是结局但本章非最后一章（结局只许在末章）')
                if n.ending is None or not n.ending.title.strip() \
                        or not n.ending.description.strip() \
                        or not n.ending.closing.strip():
                    issues.append(
                        f'结局节点 {n.id} 缺 ending 三层（title/description/closing 均必填）')
            else:
                if n.ending is not None:
                    issues.append(f'节点 {n.id} 非结局却带 ending 规格')
            # 端点：无 next 无 choices 非结局 = 章节端点（渲染器接下一章）
            if not n.next and not n.choices and not n.is_ending:
                terminals.append(n.id)
        # 端点约束：端点必须落在 nodes 尾部区（渲染器把所有端点接下一章首节点）
        if terminals and terminals[-1] != ch.nodes[-1].id:
            issues.append(
                f'章末节点 {ch.nodes[-1].id} 不是端点；端点 {terminals[-1]} 应在末尾'
                f'（渲染器把端点接下一章）')
        if is_last:
            if not any(n.is_ending for n in ch.nodes):
                issues.append('最后一章必须含至少一个结局节点（is_ending=true）')
        return ScriptValidation(valid=not issues, issues=issues)

    def script(
        self, profile: ProfileBundle, chapter_no: int, chapter_text: str,
        previous_tail: str, episode_count: int, allow_branch: bool,
        input_fingerprint: str = '', max_fix: int = 3,
    ) -> GalChapter:
        """逐章剧本生成 + 严格校验回填。"""
        is_last = chapter_no == episode_count
        repair = ''
        last = None
        for attempt in range(max_fix + 1):
            res = self._call_phase(
                SCRIPT_PMT, GalChapter, f'script_ch{chapter_no}',
                input_fingerprint=input_fingerprint,
                profile=profile, chapter_no=chapter_no,
                episode_count=episode_count, is_last='是' if is_last else '否',
                allow_branch='是' if allow_branch else '否',
                previous_tail=previous_tail or '（无，这是首章）',
                chapter_text=chapter_text, repair=repair,
                # 仅首轮读缓存；校验回填轮次强制重调 LLM，避免反复读回
                # 已知未通过校验的旧缓存导致日志刷屏/卡住。
                use_cache=(attempt == 0),
            )
            last = self._validate_script(
                res, profile, is_last, allow_branch, episode_count)
            if last.valid:
                return res
            repair = '剧本校验未通过，请修复后重新输出 GalChapter：\n' + '\n'.join(
                f'- {i}' for i in last.issues)
        raise ValueError(
            f'第{chapter_no}章剧本经 {max_fix} 次回填后仍未通过校验：'
            f'{last.issues if last else "未知"}')

    # ── 横切：上一章末尾（续写衔接上下文）────────────────

    @staticmethod
    def chapter_tail(chapter: GalChapter, n_nodes: int = 3) -> str:
        """取末 N 个节点的紧凑转录，喂给下一章 LLM 作衔接上下文。"""
        tail = chapter.nodes[-n_nodes:]
        lines: List[str] = []
        for n in tail:
            for seg in n.segments:
                sp = (seg.speaker + '：') if seg.speaker else ''
                lines.append(f'{sp}{seg.text}')
            for c in n.choices:
                lines.append(f'（选项）{c.text} → {c.next}')
            if n.next:
                lines.append(f'（跳转）{n.next}')
            if n.is_ending and n.ending:
                lines.append(f'（结局）{n.ending.description} {n.ending.closing}')
        return '\n'.join(lines)
