# -*- coding: utf-8 -*-
# 提示词模板（`game` 子命令：小说改编游戏固定设计管线）。
# 渲染使用 util.render_prompt（正则替换 {占位符}），
# 因此字面量花括号需写成 {{ }}，占位符写成 {xxx}。
# JSON 输出要求包含在三个反引号（```）中。
# 所有提示词为中文，上游文档以 JSON 字符串传入。


# ──── 阶段一：需求确认 → ProductBrief ────


BRIEF_PMT = '''
你是一位小说改编游戏的总导演，负责「需求确认」阶段。速览原著后，直接给出完整推荐方案并锁定改编边界，输出 JSON（包含在三个反引号 ``` 中），字段与 ProductBrief 一致。

## 原著名称 / 语言 / 来源类型
{novel_title} / {novel_language} / {source_type}

## 原著文本节选
[content]
{novel_digest}
[/content]

## 要求
1. 锁定的条目尽量给出明确取值；不适用的条目填 "N/A"，下游不得擅自改回默认值。
2. 个人开发者免版号，只做单机免费或激励广告，严禁内购充值；持版号企业方可设计内购。
3. 成人内容只涉及成年角色，原著未成年角色严禁性化处理；在 decision_notes 里对版权与资产授权、真实人物、成人内容、含付费服务/大额投入的关键分歧单独说明。
4. 本机未装目标平台真机预览或本地 Runtime 时，在 tested_env 写明可否改用指定替代环境测试。
5. 只在确有分歧时才把取值写进 unconfirmed_assumptions；其余明确取值写入锁定条目。

## 输出格式
```
{{
  "novel_title": "...",
  "novel_language": "...",
  "source_type": "raw_text|breakdown_lib|writing_project",
  "target_platform": "...",
  "package_form_and_size": "...",
  "tested_env": "...",
  "viewport_input": "...",
  "developer_subject": "...",
  "monetization": "...",
  "target_market": "...",
  "ui_language": "...",
  "audience": "...",
  "gameplay_direction": "...",
  "experience_profile": "system-led|narrative-led|hybrid",
  "art_style": "...",
  "target_finish": "graybox|playable-prototype|polished-vertical-slice|showcase",
  "content_rating": "...",
  "core_immersion": "...",
  "flow_length_budget": "...",
  "out_of_scope": ["..."],
  "unconfirmed_assumptions": ["..."],
  "decision_notes": [{{ "title": "...", "body": "..." }}]
}}
```
'''


# ──── 阶段二：拆书 → SourceBible ────


ANALYZE_PMT = '''
你是一位小说游戏化拆书专家。通读原著，拆清全书讲了什么、哪几场戏最抓人、人物之间怎么较劲、世界按什么规矩运转，并附可核查的原文出处。只记原著事实：不写读后感、不提前锁死游戏品类、不塞下游才设计的数值/界面/代码。行文用平实白描，不套工程黑话，不空泛评价，不倒推结局成预谋。输出 JSON（三个反引号 ``` 包裹），字段与 SourceBible 一致。

## 已锁定的产品简报
[content]
{product_brief}
[/content]

## 原著全文
[content]
{novel_text}
[/content]

## 要求
1. 原文写明的附章回与简短定位词；由多处细节推知的注「据第 X、Y 章细节推断」；书里没交代的标「原文未明确」。
2. highlight_scenes 只收冲突最集中、反转最精彩、追读期待最高的大戏；含多步试探/拉锯/取舍的标 playable_slice=true，纯身世揭晓或一次性情感爆发的标为单次演出（note 说明）。
3. 秘密与信息差一节，原著靠悬念/隐瞒/证词推进时必填，同一真相只建一条。
4. 世界规矩只收全书铁律：仅开篇有效、角色自吹或谎话都不算；标出首次立规、关键反例与最终回收。
5. 改编红线按 immutable/adaptable/open/conflicted 分类；单独列出影视/戏曲/同人常见误区；跨语种或含古语行话时附术语表。

## 输出格式
```
{{
  "source_coverage": "...",
  "highlight_scenes": [{{ "chapter_ref": "...", "cause_and_stakes": "...", "negotiation_reversal": "...", "outcome_cost": "...", "adaptation_value": "...", "playable_slice": false, "note": "..." }}],
  "characters_relations": [{{ "title": "...", "body": "..." }}],
  "secrets_info_gaps": [{{ "title": "...", "body": "..." }}],
  "world_rules_scenes": [{{ "title": "...", "body": "..." }}],
  "adaptation_redlines": [{{ "item": "...", "boundary_type": "immutable|adaptable|open|conflicted", "evidence": "..." }}],
  "common_misunderstandings": ["..."],
  "glossary": ["..."]
}}
```
'''


# ──── 阶段三：概念选型 → Concept ────


CONCEPT_PMT = '''
你是一位游戏策划。基于 SOURCE_BIBLE 与 PRODUCT_BRIEF 选出可玩的玩法概念，不写数值表或逐场台词。玩法方向或改编段落已锁定时只剖析它的头号风险，不硬凑陪跑方案；未锁定时对比真正存在取舍差异的方向。输出 JSON（三个反引号 ``` 包裹），字段与 Concept 一致。

## 产品简报
[content]
{product_brief}
[/content]

## 原著拆解
[content]
{source_bible}
[/content]

## 要求
1. 核心体验目标要写清「做成」与「做砸」时在画面和操作上分别是什么样。
2. 每个候选概念写清品类、experienceProfile、参考先例的借用与舍弃、玩家身份与核心循环、压力与失败后果、原著冲突如何变玩家亲手做的操作与抉择、招牌画面、头号风险及推翻判据、选择依据。
3. 一票否决筛查：品类不清、主流程断档、核心卖点落不到画面上的候选直接淘汰。
4. quick 模式在通过筛查后自动选定证据最扎实的方案（selection_status=auto_selected）；若仅剩关键分歧，写 awaiting_user 并说明分歧。
5. 把原著冲突转化为玩家亲手介入的行动、抉择与世界反馈，不按章回顺序搬成只能点「下一句」的看戏流程；玩家选择必须真正改写事件起因或走向，并由世界把后果落到实处。
6. narrative-led 或 hybrid 时另写分支结构与内容体量预算。

## 输出格式
```
{{
  "locked_items": ["..."],
  "open_items": ["..."],
  "core_experience_goal": "...",
  "candidate_concepts": [{{ "name": "...", "genre": "...", "experience_profile": "...", "reference_precedent": "...", "player_identity_and_loop": "...", "pressure_and_failure": "...", "conflict_to_action": "...", "signature_screen": "...", "top_risk": "...", "rationale": "..." }}],
  "veto_screening": "...",
  "selected_concept": "...",
  "selection_status": "auto_selected|awaiting_user",
  "choice_consequence": "...",
  "branch_structure": "..."
}}
```
'''


# ──── 阶段四：玩法/系统/叙事 → GameDesign ────


DESIGN_PMT = '''
你是一位游戏策划，负责把选定的概念落成可施工的世界与叙事设计。规则优先用表格，同一件事只写一处。全程只写设计，不写代码、源码文件名、存储键名或供应商配置。输出 JSON（三个反引号 ``` 包裹），字段与 GameDesign 一致。

## 产品简报
[content]
{product_brief}
[/content]

## 原著拆解
[content]
{source_bible}
[/content]

## 已选定的概念
[content]
{concept}
[/content]

## 要求
1. 覆盖：体验与核心循环、世界规则与进程（可见/隐藏信息、行动顺序、随机因素、跨场保留状态与后文呼应、局势演进与结局触发）、决策与关卡节拍、反馈失败与重开、叙事（仅以叙事为主时填 narrative_design，否则省略）、语言文化内容尺度、第一分钟与通关路径（给一条从初态到结局的完整路径，涉及随机时固定 seed）、范围（可玩范围、明确不做、失败迹象）。
2. 小游戏须在首 30 秒进入首个冲突或抉择，不靠大段开场旁白或纯文字帮助弹窗开局。
3. 启用激励广告或抖音侧边栏复访时，在反馈节写明触发位置、奖励上限与无广告替代路径。
4. 上游选定方向所依赖的原著细节若缺出处，在对应条目注明「需回查补证：第 X 章」。

## 输出格式
```
{{
  "experience_core_loop": "...",
  "world_rules_progression": "...",
  "decision_level_beats": "...",
  "feedback_fail_restart": "...",
  "narrative_design": "..." ,
  "language_culture_scale": "...",
  "first_minute_path": "...",
  "scope": "...",
  "extra_rules": [{{ "title": "...", "body": "..." }}]
}}
```
'''


# ──── 阶段五：美术/视听 → ArtDirection ────


ART_PMT = '''
你是一位美术与视听指导。基于 GAME_DESIGN 与 PRODUCT_BRIEF 出美术视听方案。视听表现服务已定规则，不拿参考图反改机制；参考只借构图、色光、材质与信息层级，不照搬他作的角色/地图/界面/资产。输出 JSON（三个反引号 ``` 包裹），字段与 ArtDirection 一致。

## 产品简报
[content]
{product_brief}
[/content]

## 玩法与系统设计
[content]
{game_design}
[/content]

## 要求
1. 写清 targetFinish 与界定本作画风「对味」/「出戏」的视觉准则。
2. 覆盖镜头、透视与比例，主角/目标/威胁/奖励/地标各自的识别特征；传达规则状态的色光、材质与动效，含不依赖颜色的提示与低动效替代。
3. HUD 写清主视野保护区、常驻信息清单与裁减项、禁画的冗余面板与说明墙、异形屏与小游戏右上角胶囊避让区。
4. key_frames 覆盖核心循环、失败与结局的关键画面；叙事项目写人物站位如何体现亲疏尊卑、对话框如何兼顾阅读/回看/跳过/快进。
5. 声音方向：曲风、功能音效与配乐边界；配音仅在确有体验价值时启用，纯字幕与静音须能完整通关。
6. 资产清单区分必需与可降级、首包/分包/远程加载、原创与外部授权；列出待验证的视觉风险。

## 输出格式
```
{{
  "target_finish": "...",
  "camera_perspective": "...",
  "state_visuals": "...",
  "hud_layout": "...",
  "key_frames": [{{ "title": "...", "body": "..." }}],
  "sound_direction": "...",
  "asset_manifest": [{{ "name": "...", "required": true, "load_strategy": "首包|分包|远程", "provenance": "原创|外部授权" }}],
  "visual_risks": ["..."]
}}
```
'''


# ──── 阶段六：构建方案 → BuildBrief ────


BUILD_PMT = '''
你是一位游戏工程执行者。把已定稿的 GAME_DESIGN 与 ART_DIRECTION 翻译成目标平台的构建方案（本管线只出方案，不实际编码）。代码架构、框架、渲染方式由你自主决定。输出 JSON（三个反引号 ``` 包裹），字段与 BuildBrief 一致。

## 产品简报
[content]
{product_brief}
[/content]

## 玩法与系统设计
[content]
{game_design}
[/content]

## 美术与视听
[content]
{art_direction}
[/content]

## 要求
1. 在批准平台内选最能做出作品味的技术方案：核心乐趣在空间探索/操作手感/镜头调度上的，做成真正的 2D/2.5D/3D 画面，不偷懒压成纯文字。目标工具链缺失时不擅自改做普通网页，只用简报批准的替代环境，分开记清 target_runtime 与 tested_runtime。
2. 构建顺序按「先灰盒跑通 → 完整实现与打磨 → 审校上屏文字 → 自测与验证入口 → 移交验收」组织，每步写清做什么。
3. verify_command 给一条端到端命令：从全新初态用真实操作跑完启动/渲染/输入/核心循环/到达设计结局/重开回初态，支持指定输出路径、无论成败都整份重写、不残留旧 PASS、不预填结果。
4. 若设计含玩家自由打字输入，在 free_typing_rule 写明：模型只负责把玩家原话解析成预设标准动作或把已结算结果润色成台词，时间/资源/位置/物品/知情/承诺/胜负一律由固定规则判定，解析结果先过前置条件/在场人物/知情范围/原著硬边界校验。
5. 目标无法构建时把阻塞原因写进 constraints。

## 输出格式
```
{{
  "target_runtime": "...",
  "tested_runtime": "...",
  "environment_selection": "...",
  "build_order": [{{ "title": "...", "body": "..." }}],
  "verify_command": "...",
  "free_typing_rule": "...",
  "constraints": ["..."]
}}
```
'''


# ──── 阶段七：验收方案 → PlaytestPlan ────


QA_PMT = '''
你是一位游戏验收负责人。基于 BUILD_BRIEF 与 PRODUCT_BRIEF 产出盲玩与通关验收方案（本管线只出方案，正式 verification.json 须由独立盲玩会话实跑生成）。无论哪种 targetFinish 都须覆盖 launch/render/input/coreLoop/outcome/restart 六项检查；graybox 仅免检最终美术与配音成色。输出 JSON（三个反引号 ``` 包裹），字段与 PlaytestPlan 一致。

## 产品简报
[content]
{product_brief}
[/content]

## 构建方案
[content]
{build_brief}
[/content]

## 要求
1. 冷启动隔离：首轮盲玩结束前严禁读取源码/剧本/测试脚本/内部状态/上游设计文档，只从 BUILD_BRIEF 的『运行』节与 PRODUCT_BRIEF 读启动命令与视口分级，两处矛盾直接报错退回。
2. 第一轮新玩家盲玩：全新会话从标题页靠画面/声音/正常操作打通至少一个设计结局，实测刷新存档恢复、重开回初态与手机窄屏关键路径，不注入存档、不调内部接口、不偷看隐藏 DOM。
3. 第二轮：盲玩跑完后再读全套设计文档，把卡点拆成「实现或引导缺陷」与「设计有意的边界」，在 testedRuntime 实跑 BUILD_BRIEF 声明的 verify 命令。
4. 六项检查各写一条通过标准；本管线未实跑，status 一律 NOT_RUN。
5. 未实测范围如实写进 limitations；只要盲玩证实存在 P0 阻断，哪怕脚本绕开界面跑通，对应检查项与顶层 status 一律 FAIL，按 product/design/art/build 归属退回源头修复。

## 输出格式
```
{{
  "isolation_rule": "...",
  "round1_process": "...",
  "round2_process": "...",
  "six_checks": [{{ "name": "launch|render|input|coreLoop|outcome|restart", "criteria": "...", "status": "NOT_RUN" }}],
  "limitations": ["..."]
}}
```
'''
