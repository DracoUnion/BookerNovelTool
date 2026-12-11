# -*- coding: utf-8 -*-
"""`comic` 子命令（小说→漫画管线）的全部 Pydantic 模型。

合并 4 个参考项目（codex-novel-to-comic-studio / inkstone / text2comics /
ai-comic-drama）的漫画工作流：分阶段可恢复管线、视觉圣经单一源、严格分镜
JSON 校验回填、别名变体人工合并、对白不进生图（嵌字）、一格一张图、来源
追溯与证据分级、输入指纹缓存失效。全部产物为 JSON（机器可读真相层）。
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


# ──── 通用构件 ──────────────────────────────────────────────


class ChapSlice(BaseModel):
    """章节切分（改编计划的切片单元）。"""

    chapter_range: str = Field(..., description="章回范围，如 第1-3章")
    source_span: str = Field(..., description="原文出处（章回+定位词），证据来源")
    summary: str = Field(..., description="本段剧情白描")
    key_beats: List[str] = Field(default_factory=list, description="关键桥段")


# ──── 阶段 1：速览原著与定案 → adapt.json ──────────────────


class AdaptPlan(BaseModel):
    """速览原著、定案目标、章节切分与改编计划（对应 text2comics adapt + 大纲）。"""

    novel_title: str = Field(..., description="原著名称")
    source_provenance: str = Field(..., description="底本版本、授权或洁本说明")
    target_finish: Literal["graybox", "comic-slice", "finished-comic", "serialized"] = Field(
        ..., description="目标完成度：灰盒 / 单话切片 / 完整漫画 / 连载")
    art_style: str = Field(..., description="画风取向")
    episode_count: int = Field(default=1, description="改编成几话")
    pages_per_episode: int = Field(default=4, description="每话页数")
    target_pages_total: int = Field(default=4, description="目标总页数")
    chapters: List[ChapSlice] = Field(default_factory=list, description="章节切分")
    adaptation_plan: str = Field(..., description="改编计划/大纲：话数、场景、桥段、节奏")
    locked_decisions: List[str] = Field(default_factory=list, description="已定案条目（不可擅自改回默认）")
    open_decisions: List[str] = Field(default_factory=list, description="待定项（需用户定案，下游不得擅自默认）")


# ──── 阶段 2：三圣经 + 别名审查 → bible.json ───────────────


class KeyScene(BaseModel):
    """一场高光桥段。"""

    scene: str = Field(..., description="桥段名")
    source_span: str = Field(..., description="原文出处")
    stakes: str = Field(..., description="起因与赌注")
    playable: bool = Field(default=False, description="是否可玩切片候选（多步试探/拉锯/取舍）；一次性情感爆发为单次演出")


class StoryBible(BaseModel):
    """故事圣经。"""

    core_drive: str = Field(..., description="全书核心驱动力与根本矛盾")
    main_arcs: List[str] = Field(default_factory=list, description="主线阶段（谁想做什么→卡在哪→靠什么破局→得失与约束）")
    key_scenes: List[KeyScene] = Field(default_factory=list, description="高光桥段")


class CharCard(BaseModel):
    """角色卡（含 L1 外观硬描述与 L2 参考图，供跨格一致性）。"""

    id: str = Field(..., description="角色唯一标识（分镜只引用 id）")
    name: str = Field(..., description="角色名")
    role: str = Field(..., description="定位：主角/配角/反派")
    l1_prompt: str = Field(..., description="外观硬描述（生图时逐格内嵌，保证跨格一致）")
    reference_image: Optional[str] = Field(None, description="L2 参考卡路径（可选）")
    first_appearance: str = Field(..., description="首次出场（章回）")
    aliases: List[str] = Field(default_factory=list, description="同人异名（已合并者）")
    notes: str = Field(default="", description="性格/诉求/软肋等")


class AliasCandidate(BaseModel):
    """疑似同人异名变体：必须人工合并或驳回，绝不静默合并。"""

    alias: str = Field(..., description="疑似异名")
    canonical: str = Field(..., description="对应角色 id/名")
    evidence: str = Field(..., description="判定的原文出处与理由")
    action: Literal["pending", "merged", "dismissed"] = Field(
        default="pending", description="处置：待定 / 已合并 / 已驳回（默认待定，不静默）")


class CharacterBible(BaseModel):
    """角色圣经。"""

    characters: List[CharCard] = Field(default_factory=list, description="角色卡")
    alias_review: List[AliasCandidate] = Field(
        default_factory=list, description="别名变体审查清单（不静默）")


class VisualBible(BaseModel):
    """视觉圣经（单一事实源）：画风、色光、材质、比例、面板布局。"""

    style_statement: str = Field(..., description="画风定调")
    palette: str = Field(..., description="配色")
    line_work: str = Field(..., description="线条")
    aspect: str = Field(..., description="页面/面板比例（归一化坐标基准）")
    page_layout: str = Field(..., description="版面布局（九宫格/条漫等）")
    visual_targets: List[str] = Field(default_factory=list, description="视觉目标图/参照")


class BiblesBundle(BaseModel):
    """三圣经 + 别名审查（阶段二产物）。"""

    story: StoryBible = Field(..., description="故事圣经")
    characters: CharacterBible = Field(..., description="角色圣经")
    visual: VisualBible = Field(..., description="视觉圣经（单一源）")
    alias_review: List[AliasCandidate] = Field(
        default_factory=list, description="别名变体审查（与 characters.alias_review 一致，便于顶层访问）")


# ──── 阶段 3：分镜脚本（严格 JSON）→ panels/epNNN.json ────


class Line(BaseModel):
    """一行对白（不进生图提示词，走嵌字；speaker 为角色 id）。"""

    speaker: str = Field(..., description="说话人角色 id")
    text: str = Field(..., description="对白文本")


class Panel(BaseModel):
    """一个画格。坐标统一归一化 [x0,y0,x1,y1]（text2comics 约定）。"""

    panel_no: int = Field(..., description="格号")
    panel_type: Literal["single", "split", "bleed"] = Field(
        default="single", description="格型：单格/分格/满版")
    shot: str = Field(default="中景", description="镜头：远景/中景/近景/特写")
    characters: List[str] = Field(default_factory=list, description="出镜角色 id（引用角色圣经）")
    action: str = Field(..., description="画面动作描述（不含对白）")
    dialogue: List[Line] = Field(default_factory=list, description="对白（不进生图，走嵌字）")
    sfx: Optional[str] = Field(None, description="拟声/效果字")
    box: List[float] = Field(
        default_factory=lambda: [0.0, 0.0, 1.0, 1.0],
        description="归一化坐标 [x0,y0,x1,y1]（0~1，相对本页），嵌字/定位用")
    source_span: str = Field(..., description="原文出处；改编新增者标注「改编新增」")
    adapted: bool = Field(default=False, description="是否 adaptation_added（原著未展开、下游新增）")


class Page(BaseModel):
    """一页（多格）。"""

    page_no: int = Field(..., description="页号")
    panels: List[Panel] = Field(default_factory=list, description="本页画格")


class PanelScript(BaseModel):
    """一句话的分镜脚本（严格 JSON，保存前校验，失败回填 LLM 修复）。"""

    episode: int = Field(..., description="话数")
    pages: List[Page] = Field(default_factory=list, description="本页序列")


class PanelValidation(BaseModel):
    """分镜校验结果（compile_chapter 风格，失败回填）。"""

    valid: bool = Field(..., description="是否通过校验")
    issues: List[str] = Field(default_factory=list, description="问题清单（喂回 LLM 修复）")


# ──── 阶段 4：整页导演简报 → briefs/epNNN.json ───────────


class PageBrief(BaseModel):
    """一页的导演简报（参考锁定 + 布局 + 台词 + 生图提示词）。"""

    page_no: int = Field(..., description="页号")
    reference_locks: List[str] = Field(
        default_factory=list, description="引用的角色卡/参考图路径（锁定一致性）")
    layout: str = Field(..., description="版面与格布局指令")
    panel_directives: List[str] = Field(default_factory=list, description="逐格导演指令")
    lettering: List[Line] = Field(default_factory=list, description="本页台词（嵌字用）")
    image_prompt: str = Field(..., description="生图提示词（画面描述，已剥离对白，台词不进图）")
    notes: str = Field(default="", description="其他导演备注")


class BriefsBundle(BaseModel):
    """一句话的整页导演简报集合。"""

    episode: int = Field(..., description="话数")
    briefs: List[PageBrief] = Field(default_factory=list, description="逐页简报")


class BriefValidation(BaseModel):
    """导演简报校验结果。"""

    valid: bool = Field(..., description="是否通过")
    issues: List[str] = Field(default_factory=list, description="问题清单")


# ──── 阶段 5：一格一张图 → image/image-tasks.json ────────


class ImageTask(BaseModel):
    """一格一张图任务（对白不进生图提示词）。"""

    episode: int = Field(..., description="话数")
    page_no: int = Field(..., description="页号")
    panel_no: int = Field(..., description="格号")
    prompt: str = Field(..., description="画面描述（不含对白）")
    backend: Literal["comfyui", "agnes", "none"] = Field(
        default="none", description="出图后端；无可用后端时 none（仅出清单）")
    size: str = Field(default="1024x1024", description="出图尺寸")
    seed: int = Field(default=0, description="随机种子（可复现）")
    negative: str = Field(default="", description="负向提示词（排除对白/文字/水印）")


class ImageTaskList(BaseModel):
    """全部一格一张图任务。"""

    tasks: List[ImageTask] = Field(default_factory=list, description="出图任务清单")


# ──── 阶段 6：嵌字 → lettering/epNNN.json ─────────────────


class TextBox(BaseModel):
    """一个对白框（对白当 OCR 文本叠上，坐标归一化）。"""

    text: str = Field(..., description="对白文本")
    x: float = Field(..., description="归一化 x")
    y: float = Field(..., description="归一化 y")
    w: float = Field(default=0.28, description="归一化宽")
    h: float = Field(default=0.12, description="归一化高")
    tail_to: Optional[str] = Field(None, description="指向的角色 id（气泡尾巴）")


class PageLettering(BaseModel):
    """一页的嵌字。"""

    page_no: int = Field(..., description="页号")
    boxes: List[TextBox] = Field(default_factory=list, description="对白框")


class LetteringPlan(BaseModel):
    """一句话的嵌字计划。"""

    episode: int = Field(..., description="话数")
    pages: List[PageLettering] = Field(default_factory=list, description="逐页嵌字")


# ──── 阶段 7：装订 → bind/MANIFEST.json ───────────────────


class BindManifest(BaseModel):
    """PDF/CBZ/条漫装订清单。"""

    episodes: int = Field(..., description="话数")
    total_pages: int = Field(default=0, description="总页数")
    formats: List[str] = Field(default_factory=lambda: ["cbz"], description="输出格式 pdf/cbz/webtoon")
    pages_dir: str = Field(..., description="页面图片目录（供装订）")
    notes: str = Field(default="", description="装订说明/限制")


# ──── 横切：证据分级（ai-comic-drama 确定性检查）──────────


class CoverageReport(BaseModel):
    """分镜来源覆盖与证据分级（VERIFIED/PARTIAL/UNVERIFIED）。"""

    status: Literal["VERIFIED", "PARTIAL", "UNVERIFIED"] = Field(..., description="总体证据等级")
    measured: int = Field(default=0, description="有原文出处（measured）的格数")
    adapted: int = Field(default=0, description="改编新增（adaptation_added）的格数")
    unmeasured: int = Field(default=0, description="无出处的格数")
    notes: str = Field(default="", description="说明")


# ──── 横切：状态与可恢复（codex check_state + inkstone state.json）──


class ComicState(BaseModel):
    """管线状态（state.json）：当前阶段、已完成、产物路径、下一步指令、指纹。"""

    input_fingerprint: str = Field(..., description="输入（原著文本）指纹")
    render_fingerprint: str = Field(default="", description="视觉圣经/画风指纹（改动则下游出图失效）")
    current_phase: str = Field(default="adapt", description="当前阶段")
    completed: List[str] = Field(default_factory=list, description="已完成阶段")
    artifacts: dict = Field(default_factory=dict, description="阶段 → 产物路径")
    next_hint: str = Field(default="", description="下一步指令（h3d next 风格）")
    pending_alias_review: List[AliasCandidate] = Field(
        default_factory=list, description="待人工处置的别名变体（不静默）")
