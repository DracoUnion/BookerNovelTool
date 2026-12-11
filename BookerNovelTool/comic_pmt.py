# -*- coding: utf-8 -*-
# 提示词模板（`comic` 子命令：小说→漫画管线）。
# 渲染使用 util.render_prompt（正则替换 {占位符}），字面量花括号写成 {{ }}。
# JSON 输出包含在三个反引号（```）中；非 JSON 用 [content]...[/content]。
# 上游文档以 JSON 字符串传入。只做漫画，不涉及视频/音频。


# ──── 阶段 1：速览原著与定案 → AdaptPlan ────

ADAPT_PMT = '''
你是一位漫画改编主编，负责「速览原著并定案」阶段。通读原著节选，定案改编目标与体量，切出章节切片，给出改编计划（话数、场景、桥段、节奏）。不提前写逐格台词。输出 JSON（三个反引号 ``` 包裹），字段与 AdaptPlan 一致。

## 原著名称
{novel_title}

## 原著文本（节选）
[content]
{novel_text}
[/content]

## 要求
1. 定案 target_finish、画风、话数与每话页数；未定项写入 open_decisions（不得让下游擅自默认），已定项写入 locked_decisions。
2. 定案 rights_mode（private_experiment/licensed_commercial/public_domain）与 clean_text（是否洁本，须与权利模式一致；未定则写入 open_decisions，下游不得擅自默认）。
3. chapters 按连续章回切分，每段写清出处（source_span）与剧情白描；关键桥段挑出多步试探/拉锯/取舍的可玩切片候选，纯身世揭晓或一次性情感爆发标为单次演出。
4. 把原著冲突转化为读者跟着追的画面与抉择，不按章回顺序搬成只能翻页看戏的过场。
5. 记录底本版本、授权或洁本说明（source_provenance）。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "novel_title": "...",
  "source_provenance": "...",
  "rights_mode": "private_experiment",
  "clean_text": true,
  "target_finish": "graybox|comic-slice|finished-comic|serialized",
  "art_style": "...",
  "episode_count": 1,
  "pages_per_episode": 4,
  "target_pages_total": 4,
  "chapters": [{{ "chapter_range": "...", "source_span": "...", "summary": "...", "key_beats": ["..."] }}],
  "adaptation_plan": "...",
  "locked_decisions": ["..."],
  "open_decisions": ["..."]
}}
```
'''


# ──── 阶段 2：三圣经 + 别名审查 → BiblesBundle ────

BIBLE_PMT = '''
你是一位漫画设定专家。基于改编计划与原著，产出故事圣经、角色圣经（含 L1 外观硬描述）、视觉圣经（单一事实源），并列出疑似同人异名的别名变体供人工审查。只记原著事实，不塞下游数值或代码。输出 JSON（三个反引号 ``` 包裹），字段与 BiblesBundle 一致。

## 改编计划
[content]
{plan}
[/content]

## 原著文本（节选）
[content]
{novel_text}
[/content]

## 要求
1. 故事圣经：核心驱动力与根本矛盾、按作品结构切出的主线阶段、高光桥段（标 source_span 与是否可玩切片）。
2. 角色圣经：每个出场角色一张卡，写清 l1_prompt（外观硬描述，生图逐格内嵌保证跨格一致）、首次出场、已合并的同人异名；拿不准是否同一人的分开记。
3. 别名审查：把疑似同人异名（同名/异名/称呼）列成 alias_review，action 一律 pending，绝不静默合并。
4. 视觉圣经（单一事实源）：画风定调、配色、线条、页面/面板比例、版面布局、视觉目标参照；下游生图与嵌字只引用这里，不另起炉灶。
5. 原著语言、文化背景、目标市场与界面语言分开考虑，不拿流行元素冲淡原著时代气息。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "story": {{
    "core_drive": "...",
    "main_arcs": ["..."],
    "key_scenes": [{{ "scene": "...", "source_span": "...", "stakes": "...", "playable": false }}]
  }},
  "characters": {{
    "characters": [{{ "id": "char_001", "name": "...", "role": "主角", "l1_prompt": "...", "reference_image": null, "first_appearance": "第1章", "aliases": [], "notes": "..." }}],
    "alias_review": [{{ "alias": "...", "canonical": "char_001", "evidence": "...", "action": "pending" }}]
  }},
  "visual": {{
    "style_statement": "...",
    "palette": "...",
    "line_work": "...",
    "aspect": "...",
    "page_layout": "...",
    "visual_targets": ["..."]
  }},
  "alias_review": [{{ "alias": "...", "canonical": "...", "evidence": "...", "action": "pending" }}]
}}
```
'''


# ──── 阶段 2b：L2 立绘/参考卡任务 → PortraitTaskList ────

PORTRAIT_PMT = '''
你是一位漫画角色设定师。为角色圣经中的每个角色生成一张「L2 立绘/参考卡」出图任务：正面全身、固定站姿的参考卡，供后续一格一张图时作 img2img 参考（L2 参考源），保证跨格跨话一致性。提示词把角色 L1 外观硬描述与视觉圣经定调合成，负向提示词必须排除文字/对白/水印。出图后端缺失时 backend 一律 none（只出清单，不臆造已出图）。输出 JSON（三个反引号 ``` 包裹），字段与 PortraitTaskList 一致。

## 视觉圣经（单一源，画风/比例/配色以此为准）
[content]
{visual}
[/content]

## 角色圣经（逐角色 L1 外观硬描述）
[content]
{characters}
[/content]

## 出图后端可用情况
{backends}

## 要求
1. 每个角色一条 PortraitTask：char_id/name 原样取角色圣经，l1_prompt 内嵌该角色 L1 描述，portrait_prompt 写正面全身参考卡（含画风/配色/比例/材质，不含台词动作）。
2. negative 必须含「文字、对白、水印、logo」；有视觉目标图的把路径写进 reference_locks。
3. 出图后端为 none 时，逐条 backend 一律 none。
4. 仅输出一个 PortraitTaskList JSON，包含在三个反引号 ``` 中。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "characters": [
    {{"char_id": "char_001", "name": "...", "l1_prompt": "...", "portrait_prompt": "...", "backend": "none", "size": "1024x1024", "seed": 0, "negative": "文字、对白、水印、logo", "reference_locks": ["visual-bible/characters/char_001/ref.png"]}}
  ]
}}
```
'''


# ──── 阶段 3：分镜脚本（严格 JSON，校验回填）→ panels/epNNN.json ────

PANELS_PMT = '''
你是一位漫画分镜师。基于视觉圣经与角色圣经，为第 {episode} 话写分镜脚本：逐页逐格。对白不进生图提示词（后续由嵌字程序叠上），画面描述只写镜头与动作；坐标统一用归一化 [x0,y0,x1,y1]（0~1，相对本页）；出镜角色只写角色 id（引用角色圣经，不写外观，避免编造）。每格标 source_span，改编新增的格标 adapted=true 并在 source_span 写「改编新增」。输出 JSON（三个反引号 ``` 包裹），字段与 PanelScript 一致。

## 改编计划
[content]
{plan}
[/content]

## 视觉圣经（单一源，画风/比例/布局以此为准）
[content]
{visual}
[/content]

## 角色圣经（出镜角色 id 与 L1 描述）
[content]
{characters}
[/content]

## 本话要覆盖的章节切片
[content]
{chapter_slice}
[/content]

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 要求
1. 每一格：panel_type（single/split/bleed）、shot、characters（id 列表，须全部存在于角色圣经）、action（画面，不含对白）、dialogue（speaker 为角色 id）、box（归一化 [x0,y0,x1,y1]，满足 x0<x1 且 y0<y1，均在 0~1）、source_span。
2. 首格/首话须在前 1/3 页建立场景视觉焦点与主角身份，不靠大段旁白开局。
3. 页数与格数贴合改编计划节奏；冲突最集中的桥段给更多格。
4. 仅输出一个 PanelScript JSON，包含在三个反引号 ``` 中。

## 输出格式
```
{{
  "episode": {episode},
  "pages": [
    {{
      "page_no": 1,
      "panels": [
        {{"panel_no": 1, "panel_type": "single", "shot": "中景", "characters": ["char_001"], "action": "...", "dialogue": [{{"speaker": "char_001", "text": "..."}}], "sfx": null, "box": [0.0, 0.0, 1.0, 1.0], "source_span": "第X章…", "adapted": false}}
      ]
    }}
  ]
}}
```
'''


# ──── 阶段 4：整页导演简报 → briefs/epNNN.json ────

BRIEFS_PMT = '''
你是一位漫画导演。把第 {episode} 话的分镜脚本转成逐页「整页导演简报」：锁定参考（角色卡/参考图路径）、版面与逐格导演指令、本页台词清单、以及一段已剥离对白的生图提示词（画面描述，对白绝不进图）。输出 JSON（三个反引号 ``` 包裹），字段与 BriefsBundle 一致。

## 视觉圣经（画风单一源）
[content]
{visual}
[/content]

## 角色圣经（参考锁定用）
[content]
{characters}
[/content]

## 分镜脚本（本话）
[content]
{panels}
[/content]

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 要求
1. 每页一条 brief：reference_locks（引用的角色卡/参考图路径，锁定跨格一致性）、layout（版面/格布局）、panel_directives（逐格镜头/构图/情绪指令）、lettering（本页全部台词，嵌字用）、image_prompt（整页/分格画面描述，已剥离对白与文字）。
2. 生图提示词不得包含对白文字；对白只在 lettering 中记录，由嵌字程序叠上。
3. 有视觉目标图的，把目标图路径写进 reference_locks 供并排比对。
4. 仅输出一个 BriefsBundle JSON，包含在三个反引号 ``` 中。

## 输出格式
```
{{
  "episode": {episode},
  "briefs": [
    {{
      "page_no": 1,
      "reference_locks": ["visual-bible/characters/char_001/ref.png"],
      "layout": "...",
      "panel_directives": ["第1格：...", "第2格：..."],
      "lettering": [{{"speaker": "char_001", "text": "..."}}],
      "image_prompt": "...",
      "notes": ""
    }}
  ]
}}
```
'''


# ──── 阶段 5：一格一张图 → image/image-tasks.json ────

IMAGE_PMT = '''
你是漫画出图调度。把逐页导演简报展开成「一格一张图」任务清单：每格一条出图任务，提示词只写画面（对白绝不进图），并给出负向提示词（排除文字/对白/水印）与种子。若本机无 ComfyUI/Agnes 出图后端，backend 一律 none（只出清单，不臆造后端）。输出 JSON（三个反引号 ``` 包裹），字段与 ImageTaskList 一致。

## 逐页导演简报（本话）
[content]
{briefs}
[/content]

## 出图后端可用情况
{backends}

## 要求
1. 每个画格一条 ImageTask：episode/page_no/panel_no/prompt（画面，不含对白）/backend/size/seed/negative。
2. negative 必须含「对白、文字、水印、logo」等，确保台词不进画面。
3. 参考图（reference_locks）作为 img2img 条件（L2），主角与关键演出优先消耗生成额度。
4. 仅输出一个 ImageTaskList JSON，包含在三个反引号 ``` 中。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "tasks": [
    {{"episode": {episode}, "page_no": 1, "panel_no": 1, "prompt": "...", "backend": "none", "size": "1024x1024", "seed": 0, "negative": "对白、文字、水印、logo"}}
  ]
}}
```
'''


# ──── 阶段 6：嵌字 → lettering/epNNN.json ────

LETTER_PMT = '''
你是漫画嵌字师。把逐页导演简报里的台词，落成每页的对白框坐标（对白当 OCR 文本叠上，不进生图图）。坐标用归一化 0~1（相对本页），框大小适中、不遮挡关键画面，尾巴指向说话人。输出 JSON（三个反引号 ``` 包裹），字段与 LetteringPlan 一致。

## 逐页导演简报（本话）
[content]
{briefs}
[/content]

## 要求
1. 每页一条 PageLettering：page_no + boxes（text/x/y/w/h/tail_to，归一化坐标）。
2. 对白全部来自简报的 lettering，不新增不改写台词；tail_to 指向说话人角色 id。
3. 纯字幕与静音必须也能读通，不依赖配音。
4. 仅输出一个 LetteringPlan JSON，包含在三个反引号 ``` 中。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "episode": {episode},
  "pages": [
    {{"page_no": 1, "boxes": [{{"text": "...", "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.12, "tail_to": "char_001"}}]}}
  ]
}}
```
'''


# ──── 阶段 7：装订 → bind/MANIFEST.json ────

BIND_PMT = '''
你是漫画装订执行者。根据已完成的话数、总页数与页面目录，给出装订清单（PDF/CBZ/条漫），并如实记录限制（如出图后端未就绪时页面目录可能仍为空，装订须待页面就绪后执行）。输出 JSON（三个反引号 ``` 包裹），字段与 BindManifest 一致。

## 改编计划
[content]
{plan}
[/content]

## 出图任务清单
[content]
{image_tasks}
[/content]

## 要求
1. 写清 episodes、total_pages、formats、pages_dir（页面图片所在目录）与装订说明。
2. 如实判定 bound（是否已具备可装订的页面图）与 rendered_pages（参与装订的实存页面图数）；出图后端为 none 时 bound=false，notes 标注「页面未生成，装订待页面就绪后执行」。
3. output_files 由装订执行者按实际落盘结果回填，本阶段留空即可；不得臆造已存在的文件。
4. 仅输出一个 BindManifest JSON，包含在三个反引号 ``` 中。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "episodes": {episode},
  "total_pages": 0,
  "formats": ["cbz"],
  "pages_dir": "pages",
  "bound": false,
  "rendered_pages": 0,
  "output_files": [],
  "notes": "..."
}}
```
'''
