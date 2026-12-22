# -*- coding: utf-8 -*-
"""`gal` 子命令（小说→Galgame 视觉小说管线）的全部 Pydantic 模型。

合并 5 个参考项目的工作流（Kaleidoscope / novel-agent / Pulpifier /
Story-to-game / LingChat）：
- 切章与角色圣经（Kaleidoscope 增量角色提取 + novel-agent 场景边界/说话人归因
  三个子任务折入 LLM 结构化提示词，不依赖微调模型）；
- 目标剧本采用 Story-to-game JSON 规范（nodes/segments/choices/routes/
  scene/ambient/effects/val/flags/achievements/endings），HTML 产物为
  「内嵌 JSON + 紧凑运行时」的自包含单文件（Pulpifier 模式），script.json
  同时兼容 Story-to-game 启动器；
- Ren'Py 产物参考 Kaleidoscope：head.rpy 全屏/站位 transform、编号背景
  bg.<i>、说话人站位自动 tag、角色 Character 定义、出图任务清单（ComfyUI）；
- 每章 = 场景组，分支各自成章（LingChat 原则），互动节奏 1-5 句一选项
  （Story-to-game 写作规范）。

全部产物为 JSON（机器可读真相层），渲染层（HTML/Ren'Py/出图任务）由
确定性代码生成。
"""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field


# ──── 阶段 0：源文件导入与切章（确定性）→ source/ ─────────────


class ChapterRef(BaseModel):
    """源文件切章引用（ingest 确定性切章，非 LLM 产物）。"""

    index: int = Field(..., description="章节序号（从 1 开始）")
    title: str = Field(default="", description="章节标题")
    chars: int = Field(default=0, description="本章字符数")


class IngestManifest(BaseModel):
    """源文件导入：源类型、体量、切章、选定章节与全书摘要。"""

    source_path: str = Field(..., description="源文件路径")
    source_kind: Literal["txt", "md", "epub", "docx", "unknown"] = Field(
        default="unknown", description="源文件类型")
    total_chars: int = Field(default=0, description="全文字符数")
    chapter_count: int = Field(default=1, description="切章数")
    chapters: List[ChapterRef] = Field(default_factory=list, description="章节引用")
    selected: List[int] = Field(default_factory=list, description="选入改编的章节序号")
    digest: str = Field(default="", description="全书摘要（profile 用，截断）")
    notes: str = Field(default="", description="导入说明/限制")


# ──── 阶段 1：全局角色/场景圣经 + 游戏元信息 → profile.json ────
# （Kaleidoscope 增量角色提取的合并式 + Story-to-game meta）


class GameMeta(BaseModel):
    """游戏元信息（对应 Story-to-game 规范 meta）。"""

    title: str = Field(..., description="游戏标题（默认取原著名）")
    author: str = Field(default="", description="作者署名（可写原著作者/改编说明）")
    version: str = Field(default="1.0.0", description="剧本版本")
    description: str = Field(..., description="作品简介/气质一句话")
    ambient: str = Field(default="none",
                        description="默认环境氛围 none/rain/wind/tide/sea/heat/static")
    cover_label: str = Field(default="", description="封面短标签（卷号/类型/章节）")
    cover_tagline: str = Field(default="", description="封面气质短句")
    variable_name: str = Field(default="心象", description="主状态值名称（理性/好感/躁热等）")
    initial_variable: int = Field(default=50, ge=0, le=100, description="主状态值初始值 0-100")


class CharCard(BaseModel):
    """角色卡：id 为 ASCII 安全标识（下游只引用 id），appearance 为外观硬描述。"""

    id: str = Field(..., description="角色唯一标识（小写字母/数字/下划线，Ren'Py 安全）")
    name: str = Field(..., description="角色显示名（对白说话人）")
    role: str = Field(..., description="定位：主角/配角/反派/NPC")
    appearance: str = Field(..., description="外观硬描述（年龄/性别/时代/体貌/着装，跨章一致用）")
    notes: str = Field(default="", description="性格/诉求/软肋等")
    aliases: List[str] = Field(default_factory=list, description="文中异名（已合并）")


class SceneCard(BaseModel):
    """场景卡：scene.id 跨章必须一致（同场景不重复转场，Story-to-game 规范）。"""

    id: str = Field(..., description="场景唯一标识（小写字母/数字/下划线）")
    name: str = Field(..., description="场景名（地点，不写情绪）")
    scene_type: Literal["major", "transient"] = Field(
        default="major", description="major 大场景触发转场；transient 过场不转场")
    description: str = Field(..., description="稳定环境描述（光线/声音/空间关系，无人物）")
    ambient: str = Field(default="none", description="本场景默认氛围")


class ProfileValidation(BaseModel):
    """全局圣经校验结果（确定性校验，失败回填）。"""

    valid: bool = Field(..., description="是否通过校验")
    issues: List[str] = Field(default_factory=list, description="问题清单（喂回 LLM 修复）")


class ProfileBundle(BaseModel):
    """全局改编圣经（阶段 1 产物）：游戏元信息 + 角色圣经 + 场景圣经 + 风格锚点。"""

    meta: GameMeta = Field(..., description="游戏元信息")
    characters: List[CharCard] = Field(..., description="角色圣经（含主角与关键配角）")
    scenes: List[SceneCard] = Field(..., description="场景圣经（全书可复用场景池）")
    tone: str = Field(default="", description="叙事定调：温度/节奏/视角（第二人称旁白等）")
    style_anchor: str = Field(default="", description="视觉风格锚点（出图提示词用：画风/光影/配色）")
    open_decisions: List[str] = Field(default_factory=list, description="待定项（下游不得擅自默认）")


# ──── 阶段 2：逐章剧本 → script/chNNN.json ──────────────────
# （Story-to-game nodes 子集；Kaleidoscope 对白/旁白/场景行 + 分支选项）


class Segment(BaseModel):
    """一个逐段显示单元（对白或旁白；speaker 省略为旁白，系统/旁白/Narrator 为旁白样式）。"""

    speaker: Optional[str] = Field(None, description="说话人（角色名或 系统/旁白；None=叙述）")
    text: str = Field(..., description="对白/旁白文本（短句，一两句）")
    effect: Optional[str] = Field(
        None, description="关键句特效 shake/blur/noise/flash/blackout/silence/heartbeat/"
                          "pulse/breath/glitch/drown/heatwave/heat/cold/red/blood")


class ChoiceChanges(BaseModel):
    """选项后的状态变更（val 为主状态；set 为直接赋值；flags 记录关键决定）。"""

    val: Optional[int] = Field(None, description="主状态值增量（±N，运行时钳制 0-100）")
    val_set: Optional[int] = Field(None, description="主状态值直接置位")
    set: Dict[str, object] = Field(default_factory=dict, description="自定义变量赋值（不做加减）")
    add_flag: Optional[str] = Field(None, description="静默记录普通 flag")
    important_flag: Optional[str] = Field(
        None, description="记录重要 flag（浮动提示；可带 label 时写成 'id｜label' 形式）")
    unlock_achievement: Optional[str] = Field(None, description="解锁成就 id（渲染器自动生成定义）")


class Choice(BaseModel):
    """一个选项：text 为选项文本，next 为跳转节点（同章内 id，或渲染器接线目标）。"""

    text: str = Field(..., description="选项显示文本（态度/欲望/恐惧/误判，非真假题）")
    next: str = Field(..., description="跳转节点 id（同章节点，或渲染器接线目标）")
    condition: Optional[str] = Field(
        None, description="显示条件（val 比较 / hasFlag / !hasFlag / default）")
    changes: Optional[ChoiceChanges] = Field(None, description="选择后的状态变更")
    effect: Optional[str] = Field(None, description="选择触发的特效")


class EndingSpec(BaseModel):
    """结局规格（仅最后一章允许；description+closing 双层，Story-to-game 规范）。"""

    title: str = Field(..., description="结局标题（显示在结局卡）")
    ending_type: str = Field(default="NORMAL ENDING",
                            description="TRUE/NORMAL/BRANCH/RASH/HIDDEN/SPECIAL ENDING")
    description: str = Field(..., description="结局正文（发生了什么：人物/行动/代价/结果）")
    closing: str = Field(..., description="收束语（余韵/反讽/遗憾/确认，一句或几句）")
    achievement: Optional[str] = Field(None, description="抵达结局解锁的成就 id")


class Node(BaseModel):
    """一个剧情节点（segments 逐段 + 可选 choices；next 用于无选项自动跳转）。"""

    id: str = Field(..., description="章内节点 id（ASCII 安全；渲染器加 chNNN_ 前缀）")
    scene: Optional[str] = Field(None, description="所在场景（场景圣经 id 或 major 场景名）")
    segments: List[Segment] = Field(default_factory=list, description="正文段落")
    choices: List[Choice] = Field(default_factory=list, description="选项（互动节奏 1-5 句一次）")
    next: Optional[str] = Field(None, description="无选项时自动跳转（章内）")
    ambient: Optional[str] = Field(None, description="节点级氛围覆盖")
    effect: Optional[str] = Field(None, description="节点入场特效")
    is_ending: bool = Field(default=False, description="是否结局节点（仅最后一章）")
    ending: Optional[EndingSpec] = Field(None, description="结局规格（is_ending 时必填）")


class GalChapter(BaseModel):
    """一章改编剧本（对应 1-N 个源章；节点线性 + 局部分支，跨章由渲染器接线）。"""

    chapter_no: int = Field(..., description="改编章序号（从 1 开始）")
    title: str = Field(..., description="章标题（chapterTitle 幕）")
    nodes: List[Node] = Field(..., description="节点序列（>=1；末节点无 next，由渲染器接下一章）")
    notes: str = Field(default="", description="改编说明（取舍/新增分支理由）")


class ScriptValidation(BaseModel):
    """逐章剧本校验结果（确定性校验，失败回填）。"""

    valid: bool = Field(..., description="是否通过校验")
    issues: List[str] = Field(default_factory=list, description="问题清单（喂回 LLM 修复）")


# ──── 渲染层：Story-to-game 兼容剧本 JSON（html/ 输出）────────
# 说明：渲染层（gal_html.build_story / render_html）以 plain dict 构建
# Story-to-game 规范 JSON（meta/startNodeId/variables/achievements/nodes，
# 节点含 chapterTitle/scene/segments/choices/next/routes/isEnding/
# description/closing/achievement 等），因其为对外交换格式、字段多且宽松
# （extra=allow），故不再单独建 Pydantic 模型，形状以 gal_html 的
# build_story/validate_story 为准。


# ──── 渲染层：Ren'Py 项目报告 ─────────────────────────────


class RenpyReport(BaseModel):
    """Ren'Py 项目生成结果（文件清单 + 出图任务量）。"""

    game_dir: str = Field(..., description="game/ 目录相对路径")
    files: List[str] = Field(default_factory=list, description="生成的 .rpy/README 等文件")
    character_count: int = Field(default=0, description="角色定义数")
    scene_count: int = Field(default=0, description="场景（背景）数")
    node_count: int = Field(default=0, description="对话/节点行数")
    images_task_count: int = Field(default=0, description="出图任务数")
    notes: str = Field(default="", description="生成说明/限制（缺图占位等）")


# ──── 出图任务（Kaleidoscope img/scene 任务清单；Pulpifier 缺失标记）──


class ImageTask(BaseModel):
    """一条立绘/背景出图任务（默认 backend=none 仅清单；comfyui 时按 --comfyui-url 实跑）。"""

    kind: Literal["char", "bg"] = Field(..., description="立绘 char / 背景 bg")
    ref: str = Field(..., description="素材引用 id（角色 id 或场景 id）")
    name: str = Field(default="", description="显示名")
    prompt: str = Field(..., description="画面提示词（不含台词/文字）")
    negative: str = Field(default="文字、对白、水印、logo", description="负向提示词（排除文字）")
    backend: Literal["comfyui", "none"] = Field(default="none", description="出图后端")
    size: str = Field(default="1024x1024", description="出图尺寸（背景建议 1920x1080）")
    target: str = Field(default="", description="落盘相对路径（renpy/game/images/...）")


class ImageTaskList(BaseModel):
    """全部出图任务（渲染器按场景/角色圣经确定性生成，非 LLM）。"""

    tasks: List[ImageTask] = Field(default_factory=list, description="逐素材出图任务")


# ──── 检查点 ─────────────────────────────────────────────


class GalState(BaseModel):
    """管线检查点（可恢复：已完成阶段 + 输入指纹）。"""

    input_fingerprint: str = Field(default="", description="源文件 md5 指纹")
    current_phase: str = Field(default="", description="当前/最后完成阶段")
    completed: List[str] = Field(default_factory=list, description="已完成阶段")
    next_hint: str = Field(default="", description="下一步提示")
