# -*- coding: utf-8 -*-
"""`game` 子命令（小说改编游戏设计管线）的全部 Pydantic 模型。

每个阶段产出一份结构化文档模型，`to_markdown()` 将其渲染为对应的工作区
文档。所有字段均带字符描述。
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


# ──── 通用构件 ──────────────────────────────────────────────


class Section(BaseModel):
    """带标题的 Markdown 小节。"""

    title: str = Field(..., description="小节标题")
    body: str = Field(..., description="小节正文，Markdown 格式")


def _md_table(headers: List[str], rows: List[List[str]]) -> str:
    """把表头与行渲染成 Markdown 表格；无数据时返回占位。"""
    if not rows:
        return "（无数据）"
    safe = lambda c: ('' if c is None else str(c)).replace('|', '\\|').replace('\n', ' ')
    lines = [
        '| ' + ' | '.join(headers) + ' |',
        '|' + '|'.join([' --- '] * len(headers)) + '|',
    ]
    for row in rows:
        cells = [safe(c) for c in row]
        cells += [''] * (len(headers) - len(cells))
        lines.append('| ' + ' | '.join(cells[:len(headers)]) + ' |')
    return '\n'.join(lines)


def _md_kv(pairs: List[tuple]) -> str:
    """把 (键, 值) 列表渲染成两列表格。"""
    return _md_table(['项', '内容'], list(pairs))


def _md_bullets(items: List[str]) -> str:
    return '\n'.join(f'- {it}' for it in (items or [])) or '（无）'


def _md_sections(sections: List[Section]) -> str:
    return '\n\n'.join(f'### {s.title}\n\n{s.body}' for s in (sections or [])) or '（无）'


# ──── 阶段一：需求确认 → PRODUCT_BRIEF.md ──────────────────


class ProductBrief(BaseModel):
    """需求确认产物：锁定平台、运行时、主体与变现、受众、玩法方向等边界。"""

    novel_title: str = Field(..., description="原著名称")
    novel_language: str = Field(..., description="原著语言")
    source_type: Literal["raw_text", "breakdown_lib", "writing_project"] = Field(
        ..., description="来源类型：原始文本 / 拆文库 / 写作工程")
    target_platform: str = Field(..., description="目标平台与运行时（如网页、桌面、移动端、微信/抖音小游戏、TapTap 制造 UrhoX+Lua）")
    package_form_and_size: str = Field(..., description="目标环境的包形式与体积上限")
    tested_env: str = Field(..., description="当前可测环境；本机缺真机/Runtime 时说明可否改用替代环境")
    viewport_input: str = Field(..., description="视口与输入方式")
    developer_subject: str = Field(..., description="开发者主体（个人/企业）与版号情况")
    monetization: str = Field(..., description="变现方式（单机免费/激励广告/内购）；个人免版号只做单机免费或激励广告，严禁内购充值")
    target_market: str = Field(..., description="目标市场")
    ui_language: str = Field(..., description="界面语言")
    audience: str = Field(..., description="受众")
    gameplay_direction: str = Field(..., description="玩法方向与参考先例")
    experience_profile: Literal["system-led", "narrative-led", "hybrid"] = Field(
        ..., description="体验取向：系统主导 / 叙事主导 / 混合，决定衡量标准")
    art_style: str = Field(..., description="画风取向")
    target_finish: Literal["graybox", "playable-prototype", "polished-vertical-slice", "showcase"] = Field(
        ..., description="制作完成度档位")
    content_rating: str = Field(..., description="内容分级；成人内容只涉成年角色，原著未成年角色严禁性化处理")
    core_immersion: str = Field(..., description="核心代入感：玩家扮演谁、追求什么")
    flow_length_budget: str = Field(..., description="流程时长与预算")
    out_of_scope: List[str] = Field(default_factory=list, description="明确不做的事项")
    unconfirmed_assumptions: List[str] = Field(default_factory=list, description="记入的未确认假设；下游不得擅自改回默认值")
    decision_notes: List[Section] = Field(
        default_factory=list, description="关键判断说明：版权与资产授权、真实人物、成人内容、含付费/大额投入等")

    def to_markdown(self) -> str:
        kv = _md_kv([
            ('原著', f'{self.novel_title}（{self.novel_language}，{self.source_type}）'),
            ('目标平台与运行时', self.target_platform),
            ('包形式与体积上限', self.package_form_and_size),
            ('可测环境', self.tested_env),
            ('视口与输入', self.viewport_input),
            ('开发者主体与版号', self.developer_subject),
            ('变现方式', self.monetization),
            ('目标市场', self.target_market),
            ('界面语言', self.ui_language),
            ('受众', self.audience),
            ('玩法方向', self.gameplay_direction),
            ('experienceProfile', self.experience_profile),
            ('画风', self.art_style),
            ('targetFinish', self.target_finish),
            ('内容分级', self.content_rating),
            ('核心代入感', self.core_immersion),
            ('流程时长与预算', self.flow_length_budget),
        ])
        notes = _md_sections(self.decision_notes)
        oos = _md_bullets(self.out_of_scope)
        ua = _md_bullets(self.unconfirmed_assumptions)
        return (
            f'# 产品简报（PRODUCT_BRIEF）\n\n## 边界与锁定项\n\n{kv}\n\n'
            f'## 关键判断说明\n\n{notes}\n\n## 明确不做\n\n{oos}\n\n'
            f'## 未确认假设\n\n{ua}\n'
        )


# ──── 阶段二：拆书 → analysis/SOURCE_BIBLE.md ──────────────


class HighlightScene(BaseModel):
    """一场高光桥段。"""

    chapter_ref: str = Field(..., description="章回与简短定位词")
    cause_and_stakes: str = Field(..., description="起因与赌注")
    negotiation_reversal: str = Field(..., description="博弈与反转")
    outcome_cost: str = Field(..., description="结果与代价")
    adaptation_value: str = Field(..., description="改编价值")
    playable_slice: bool = Field(default=False, description="是否为可玩切片候选（多步试探/拉锯/取舍）；纯身世揭晓或一次性情感爆发为单次演出")
    note: Optional[str] = Field(None, description="补充说明")


class RedLine(BaseModel):
    """一条改编红线。"""

    item: str = Field(..., description="条目")
    boundary_type: Literal["immutable", "adaptable", "open", "conflicted"] = Field(
        ..., description="边界类型：原著铁律 / 可压缩调适 / 原著留白 / 原文出入")
    evidence: str = Field(..., description="证据位置（章回与定位词）")


class SourceBible(BaseModel):
    """带原文出处的原著事实底稿，供下游选切片、定玩法、做美术。"""

    source_coverage: str = Field(
        ..., description="来源与全书覆盖：底本版本、授权或洁本说明、总章数与覆盖范围；核心驱动力与根本矛盾、按作品结构切出的主线阶段（谁想做什么→卡在哪→靠什么破局→得失与约束）")
    highlight_scenes: List[HighlightScene] = Field(
        default_factory=list, description="高光桥段列表")
    characters_relations: List[Section] = Field(
        default_factory=list, description="人物与关系：身份名分、性格、诉求、软肋、筹码、翻脸/让步条件与结局；关系按方向与转折记录")
    secrets_info_gaps: List[Section] = Field(
        default_factory=list, description="秘密与信息差（靠悬念/隐瞒/证词推进时必填）：同一真相只建一条，写清读者与关键人物各自何时知情、何时误信")
    world_rules_scenes: List[Section] = Field(
        default_factory=list, description="世界规矩与场景风物：力量/器物/礼法的触发条件、代价、克制与反例，破局手段，核心场景动线，可『以画代字』的视觉线索")
    adaptation_redlines: List[RedLine] = Field(
        default_factory=list, description="改编红线与留白")
    common_misunderstandings: List[str] = Field(
        default_factory=list, description="影视/戏曲/同人里流传甚广但本书未载的常见误区")
    glossary: List[str] = Field(
        default_factory=list, description="跨语种或含古语行话时的人名/地名/器物/规则统一术语表")

    def to_markdown(self) -> str:
        hl_rows = [
            [s.chapter_ref, s.cause_and_stakes, s.negotiation_reversal,
             s.outcome_cost, s.adaptation_value,
             '可玩切片候选' if s.playable_slice else ('单次演出' if s.note else '') or '']
            for s in self.highlight_scenes
        ]
        hl = _md_table(['章回', '起因与赌注', '博弈与反转', '结果代价', '改编价值', '切片判定'], hl_rows)
        rl_rows = [[r.item, r.boundary_type, r.evidence] for r in self.adaptation_redlines]
        rl = _md_table(['条目', '边界类型', '证据位置'], rl_rows)
        parts = [f'# 原著拆解（SOURCE_BIBLE）\n\n## 来源与全书覆盖\n\n{self.source_coverage}\n\n'
                 f'## 高光桥段\n\n{hl}\n']
        for s in self.characters_relations:
            parts.append(f'## 人物与关系 · {s.title}\n\n{s.body}\n')
        for s in self.secrets_info_gaps:
            parts.append(f'## 秘密与信息差 · {s.title}\n\n{s.body}\n')
        for s in self.world_rules_scenes:
            parts.append(f'## 世界规矩与场景风物 · {s.title}\n\n{s.body}\n')
        parts.append(f'## 改编红线与留白\n\n{rl}\n')
        if self.common_misunderstandings:
            parts.append(f'## 常见误区\n\n{_md_bullets(self.common_misunderstandings)}\n')
        if self.glossary:
            parts.append(f'## 术语表\n\n{_md_bullets(self.glossary)}\n')
        return '\n'.join(parts)


# ──── 阶段三：概念选型 → concepts/CONCEPT.md ──────────────


class CandidateConcept(BaseModel):
    """一个候选玩法概念。"""

    name: str = Field(..., description="概念名称")
    genre: str = Field(..., description="品类")
    experience_profile: str = Field(..., description="experienceProfile")
    reference_precedent: str = Field(..., description="参考先例的借用与舍弃")
    player_identity_and_loop: str = Field(..., description="玩家身份与核心循环")
    pressure_and_failure: str = Field(..., description="压力与失败后果")
    conflict_to_action: str = Field(..., description="原著冲突如何变成玩家亲手做的操作与抉择")
    signature_screen: str = Field(..., description="招牌画面")
    top_risk: str = Field(..., description="头号风险及推翻判据")
    rationale: str = Field(..., description="选择依据")


class Concept(BaseModel):
    """概念选型产物：选定玩法方向与头号风险。"""

    locked_items: List[str] = Field(default_factory=list, description="PRODUCT_BRIEF 已锁定的条目")
    open_items: List[str] = Field(default_factory=list, description="仍待定的部分")
    core_experience_goal: str = Field(
        ..., description="核心体验目标：做成与做砸时在画面和操作上分别是什么样")
    candidate_concepts: List[CandidateConcept] = Field(default_factory=list, description="候选概念")
    veto_screening: str = Field(..., description="一票否决筛查结果与核心取舍")
    selected_concept: str = Field(..., description="选定概念名与依据")
    selection_status: Literal["auto_selected", "awaiting_user"] = Field(
        ..., description="选定状态：quick 自动选定证据最扎实方案 / director 待用户拍板")
    choice_consequence: str = Field(
        ..., description="选定方向里玩家的选择如何改写走向、世界如何把后果落到实处、不可妥协的底线")
    branch_structure: Optional[str] = Field(
        None, description="narrative-led 或 hybrid 另写的分支结构与内容体量预算")

    def to_markdown(self) -> str:
        cand_parts = []
        for c in self.candidate_concepts:
            kv = _md_kv([
                ('品类', c.genre), ('experienceProfile', c.experience_profile),
                ('参考先例（借/舍）', c.reference_precedent),
                ('玩家身份与核心循环', c.player_identity_and_loop),
                ('压力与失败后果', c.pressure_and_failure),
                ('原著冲突→操作抉择', c.conflict_to_action),
                ('招牌画面', c.signature_screen),
                ('头号风险与推翻判据', c.top_risk),
                ('选择依据', c.rationale),
            ])
            cand_parts.append(f'### {c.name}\n\n{kv}\n')
        branch = f'\n## 分支结构与内容体量预算\n\n{self.branch_structure}\n' if self.branch_structure else ''
        return (
            f'# 概念选型（CONCEPT）\n\n'
            f'## 已锁定与待定\n\n已锁定：\n\n{_md_bullets(self.locked_items)}\n\n'
            f'待定：\n\n{_md_bullets(self.open_items)}\n\n'
            f'## 核心体验目标\n\n{self.core_experience_goal}\n\n'
            f'## 候选概念\n\n' + '\n'.join(cand_parts) +
            f'## 一票否决筛查与取舍\n\n{self.veto_screening}\n\n'
            f'## 选定\n\n- 选定概念：{self.selected_concept}\n- 选定状态：{self.selection_status}\n\n'
            f'## 选择如何改写走向\n\n{self.choice_consequence}\n' + branch
        )


# ──── 阶段四：玩法/系统/叙事 → design/GAME_DESIGN.md ──────


class GameDesign(BaseModel):
    """玩法、系统与叙事设计（规则优先用表格，同一件事只写一处）。"""

    experience_core_loop: str = Field(
        ..., description="体验与核心循环：玩家身份、目标情绪、experienceProfile、核心动作与循环、参考先例，原著设定如何改变操作对象/出手顺序/代价/世界反馈")
    world_rules_progression: str = Field(
        ..., description="世界规则与进程：可见与隐藏信息、行动顺序、随机因素、跨场保留状态及后文呼应、局势演进与结局触发条件")
    decision_level_beats: str = Field(
        ..., description="决策与关卡节拍：关键局面逼玩家权衡什么、选择如何改写走向、世界如何兑现后果")
    feedback_fail_restart: str = Field(
        ..., description="反馈、失败与重开；启用激励广告或抖音侧边栏复访时写明触发位置、奖励上限与无广告替代路径")
    narrative_design: Optional[str] = Field(
        None, description="叙事（仅以叙事为主时）：场景主线、人物动机与筹码、知情边界、后文回响、分支汇流与结局回收")
    language_culture_scale: str = Field(
        ..., description="语言、文化与内容尺度")
    first_minute_path: str = Field(
        ..., description="第一分钟与通关路径：开局玩家看到什么、首30秒凭什么明白自己是谁/下一步做什么；一条从初态到结局的完整路径（涉及随机时固定 seed）")
    scope: str = Field(
        ..., description="范围：可玩范围、明确不做的事项、一旦出现就必须回头改设计的失败迹象")
    extra_rules: List[Section] = Field(
        default_factory=list, description="补充规则表格或说明")

    def to_markdown(self) -> str:
        narr = f'\n## 叙事\n\n{self.narrative_design}\n' if self.narrative_design else ''
        extra = '\n'.join(f'### {s.title}\n\n{s.body}\n' for s in self.extra_rules)
        return (
            f'# 玩法与系统设计（GAME_DESIGN）\n\n'
            f'## 体验与核心循环\n\n{self.experience_core_loop}\n\n'
            f'## 世界规则与进程\n\n{self.world_rules_progression}\n\n'
            f'## 决策与关卡节拍\n\n{self.decision_level_beats}\n\n'
            f'## 反馈、失败与重开\n\n{self.feedback_fail_restart}\n'
            f'{narr}'
            f'\n## 语言、文化与内容尺度\n\n{self.language_culture_scale}\n\n'
            f'## 第一分钟与通关路径\n\n{self.first_minute_path}\n\n'
            f'## 范围\n\n{self.scope}\n'
            + (f'\n## 补充规则\n\n{extra}\n' if extra else '')
        )


# ──── 阶段五：美术/视听 → design/ART_DIRECTION.md ─────────


class AssetItem(BaseModel):
    """一条资产。"""

    name: str = Field(..., description="资产名")
    required: bool = Field(..., description="是否必需（false 为可降级）")
    load_strategy: str = Field(..., description="加载策略：首包 / 分包 / 远程")
    provenance: str = Field(..., description="来源：原创 / 外部授权")


class ArtDirection(BaseModel):
    """美术与视听方案（视听表现服务已定规则，不拿参考图反改机制）。"""

    target_finish: str = Field(..., description="targetFinish 与界定本作画风『对味』/『出戏』的视觉准则")
    camera_perspective: str = Field(
        ..., description="镜头、透视与比例，主角/目标/威胁/奖励/地标各自的识别特征")
    state_visuals: str = Field(
        ..., description="传达规则状态的色光、材质与动效，含不依赖颜色的提示与低动效替代方案")
    hud_layout: str = Field(
        ..., description="HUD 布局、主视野保护区、常驻信息清单与裁减项、禁画的冗余面板与说明墙、异形屏与小游戏右上角胶囊避让区、信息层级与操作反馈")
    key_frames: List[Section] = Field(
        default_factory=list, description="覆盖核心循环、失败与结局的关键游戏画面")
    sound_direction: str = Field(
        ..., description="声音方向：曲风、功能音效与配乐边界；角色配音仅在确有体验价值时启用，纯字幕与静音须能完整通关")
    asset_manifest: List[AssetItem] = Field(default_factory=list, description="资产清单")
    visual_risks: List[str] = Field(default_factory=list, description="待验证的视觉风险")

    def to_markdown(self) -> str:
        am_rows = [
            [a.name, '必需' if a.required else '可降级', a.load_strategy, a.provenance]
            for a in self.asset_manifest
        ]
        kf = '\n'.join(f'### {s.title}\n\n{s.body}\n' for s in self.key_frames) or '（无）'
        return (
            f'# 美术与视听（ART_DIRECTION）\n\n'
            f'## 视觉准则\n\n{self.target_finish}\n\n'
            f'## 镜头、透视与识别\n\n{self.camera_perspective}\n\n'
            f'## 规则状态的视觉传达\n\n{self.state_visuals}\n\n'
            f'## HUD 与信息层级\n\n{self.hud_layout}\n\n'
            f'## 关键游戏画面\n\n{kf}\n\n'
            f'## 声音方向\n\n{self.sound_direction}\n\n'
            f'## 资产清单\n\n{_md_table(["资产", "必需性", "加载策略", "来源"], am_rows)}\n\n'
            f'## 待验证的视觉风险\n\n{_md_bullets(self.visual_risks)}\n'
        )


# ──── 阶段六：构建方案 → build/BUILD_BRIEF.md ────────────


class BuildBrief(BaseModel):
    """构建执行方案：环境与选型、构建顺序、端到端 verify 命令。"""

    target_runtime: str = Field(..., description="目标运行时 targetRuntime")
    tested_runtime: str = Field(..., description="当前可测运行时 testedRuntime；缺目标工具链时记录替代环境")
    environment_selection: str = Field(
        ..., description="环境与选型：本机可调用的运行时/渲染库/工具链/生成服务，在批准平台内选最能做出作品味的技术方案")
    build_order: List[Section] = Field(default_factory=list, description="构建顺序步骤")
    verify_command: str = Field(
        ..., description="端到端 verify 命令：从全新初态用真实操作跑完启动/渲染/输入/核心循环/到达结局/重开回初态，支持指定输出路径、整份重写")
    free_typing_rule: Optional[str] = Field(
        None, description="接入玩家自由打字输入时：模型只解析成标准动作或润色台词，时间/资源/位置/物品/知情/承诺/胜负由固定规则判定")
    constraints: List[str] = Field(default_factory=list, description="限制与阻塞原因")

    def to_markdown(self) -> str:
        steps = '\n'.join(f'### {s.title}\n\n{s.body}\n' for s in self.build_order) or '（无）'
        fr = f'\n## 自由打字输入解析规则\n\n{self.free_typing_rule}\n' if self.free_typing_rule else ''
        cons = _md_bullets(self.constraints)
        return (
            f'# 构建方案（BUILD_BRIEF）\n\n'
            f'## 运行\n\n- targetRuntime：{self.target_runtime}\n- testedRuntime：{self.tested_runtime}\n\n'
            f'## 环境与选型\n\n{self.environment_selection}\n\n'
            f'## 构建顺序\n\n{steps}\n\n'
            f'## 端到端 verify 命令\n\n```\n{self.verify_command}\n```\n'
            f'{fr}\n## 限制\n\n{cons}\n'
        )


# ──── 阶段七：验收方案 → qa/PLAYTEST_PLAN.md ──────────────


class SixCheck(BaseModel):
    """六项盲玩检查之一。"""

    name: Literal["launch", "render", "input", "coreLoop", "outcome", "restart"] = Field(
        ..., description="检查项：启动/渲染/输入/核心循环/结局/重开")
    criteria: str = Field(..., description="通过标准")
    status: Literal["NOT_RUN", "FAIL", "PASS"] = Field(
        default="NOT_RUN", description="预期状态；固定管线未实跑一律 NOT_RUN")


class PlaytestPlan(BaseModel):
    """盲玩与通关验收方案（由独立会话实跑后生成 verification.json，本管线仅出方案）。"""

    isolation_rule: str = Field(
        ..., description="冷启动隔离：首轮盲玩结束前严禁读取源码/剧本/测试脚本/内部状态/上游设计文档，只从 BUILD_BRIEF 的『运行』节与 PRODUCT_BRIEF 读取启动命令与视口分级")
    round1_process: str = Field(
        ..., description="第一轮新玩家盲玩：全新会话从标题页打通至少一个设计结局，实测刷新存档恢复、重开回初态与手机窄屏关键路径，不注入存档/不偷看隐藏 DOM")
    round2_process: str = Field(
        ..., description="第二轮对照核实与端到端验证：盲玩跑完后再读全套设计文档，拆清『实现缺陷』与『设计边界』，在 testedRuntime 实跑 BUILD_BRIEF 声明的 verify 命令")
    six_checks: List[SixCheck] = Field(default_factory=list, description="六项检查")
    limitations: List[str] = Field(
        default_factory=list, description="未实测的范围，如实写入")

    def to_markdown(self) -> str:
        sc_rows = [
            [c.name, c.criteria, c.status] for c in self.six_checks
        ]
        return (
            f'# 盲玩与通关验收方案（PLAYTEST_PLAN）\n\n'
            f'## 冷启动隔离\n\n{self.isolation_rule}\n\n'
            f'## 第一轮 · 新玩家盲玩\n\n{self.round1_process}\n\n'
            f'## 第二轮 · 对照核实与端到端验证\n\n{self.round2_process}\n\n'
            f'## 六项检查\n\n{_md_table(["检查项", "通过标准", "状态"], sc_rows)}\n\n'
            f'> 说明：本方案由固定设计管线产出，`status` 默认 `NOT_RUN`；'
            f'正式 `qa/verification.json` 须由独立盲玩会话实跑 `verify` 命令后生成，六项全 `PASS` 方为通过。\n\n'
            f'## 未实测范围\n\n{_md_bullets(self.limitations)}\n'
        )


# ──── 工作区进度 → _progress.md ────────────────────────────


class Progress(BaseModel):
    """工作区进度记录。"""

    source: str = Field(..., description="原著来源（文件路径）")
    mode: str = Field(default="quick", description="模式（本管线为固定 quick）")
    target_finish: str = Field(..., description="当前 targetFinish")
    completed_stages: List[str] = Field(default_factory=list, description="已完成阶段")
    current_stage: str = Field(..., description="当前阶段")
    unconfirmed_assumptions: List[str] = Field(
        default_factory=list, description="未确认假设")

    def to_markdown(self) -> str:
        return (
            f'# 进度（_progress）\n\n'
            f'- 原著来源：{self.source}\n- 模式：{self.mode}\n'
            f'- targetFinish：{self.target_finish}\n'
            f'- 已完成：{"、".join(self.completed_stages) or "（无）"}\n'
            f'- 当前阶段：{self.current_stage}\n\n'
            f'## 未确认假设\n\n{_md_bullets(self.unconfirmed_assumptions)}\n'
        )
