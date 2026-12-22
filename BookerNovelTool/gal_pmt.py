# -*- coding: utf-8 -*-
# 提示词模板（`gal` 子命令：小说→Galgame 管线）。
# 渲染使用 util.render_prompt（正则替换 {占位符}），字面量花括号写成 {{ }}。
# JSON 输出包含在三个反引号（```）中；非 JSON 用 [content]...[/content] 包裹输入。

# ──── 阶段 1：全局圣经（角色/场景/游戏元信息/风格锚点）→ ProfileBundle ────

PROFILE_PMT = '''
你是一位视觉小说（Galgame）改编主编，负责「全局圣经」阶段：基于原著摘要与选定章节，定案整部游戏的元信息、角色圣经、场景圣经与叙事定调。不写逐段台词。输出 JSON（三个反引号 ``` 包裹），字段与 ProfileBundle 一致。

## 原著名称
{novel_title}

## 全书摘要（节选）
[content]
{digest}
[/content]

## 选入改编的章节（原文节选）
[content]
{chapters_text}
[/content]

## 用户参数
- 主状态值名称（variable_name）：{val_name}
- 风格锚点要求（可空）：{style}
- 改编章数：{episode_count}（最后一章须设计结局）

## 要求
1. meta：定案游戏标题（可沿用/再创作原标题）、简介（气质一句话，不复述剧情流水账）、默认氛围（none/rain/wind/tide/sea/heat/static）、封面短标签与气质短句、主状态值名称与初始值（0-100；主状态是「体验质感调节器」，不作结局主判定）。
2. characters：每个关键角色一张卡。id 只用小写字母/数字/下划线（供 Ren'Py 标签用，如 li_ming）；name 是文中显示名；appearance 写外观硬描述（年龄/性别/时代/体貌/着装，跨章一致），拿不准是否同一人的分开记，异名记入 aliases。
3. scenes：场景圣经，全书可复用场景池（>=3 个）。id 只用小写字母/数字/下划线；description 写稳定环境（光线/声音/空间关系），不写人物；大场景 type=major，一闪而过的地点 type=transient；ambient 与场景气质匹配。
4. tone：叙事定调一句话（温度/节奏/视角，旁白用第二人称「你」）；style_anchor：视觉风格锚点（画风/光影/配色一句话，出图提示词合成用）。
5. 未定项写入 open_decisions，下游不得擅自默认。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "meta": {{
    "title": "...", "author": "...", "version": "1.0.0", "description": "...",
    "ambient": "none", "cover_label": "...", "cover_tagline": "...",
    "variable_name": "...", "initial_variable": 50
  }},
  "characters": [
    {{"id": "li_ming", "name": "李明", "role": "主角", "appearance": "...", "notes": "...", "aliases": []}}
  ],
  "scenes": [
    {{"id": "old_apartment", "name": "旧公寓", "scene_type": "major", "description": "...", "ambient": "none"}}
  ],
  "tone": "...",
  "style_anchor": "...",
  "open_decisions": []
}}
```
'''


# ──── 阶段 2：逐章剧本（严格 JSON，校验回填）→ script/chNNN.json ────

SCRIPT_PMT = '''
你是一位视觉小说（Galgame）剧本作家，负责把原著章节改编为可玩剧本。按原著顺序写，不增删主干情节；对白/旁白短句化（一两句一行），互动节奏 1-5 句给玩家一次选项（单选项推进也算互动）。输出 JSON（三个反引号 ``` 包裹），字段与 GalChapter 一致。

## 改编圣经（角色/场景/定调，引用其中 id 与 name，不新增角色）
[content]
{profile}
[/content]

## 上一章末尾节点（续写衔接，勿重复其内容；无则忽略）
[content]
{previous_tail}
[/content]

## 原著本章原文
[content]
{chapter_text}
[/content]

## 本章参数
- 改编章序号 chapter_no：{chapter_no}（共 {episode_count} 章）
- 是否最后一章（须含结局节点）：{is_last}
- 允许分支（choices）：{allow_branch}

## 规则
1. nodes 线性排列：每节点 1-6 个 segments（对白写 speaker=角色名，叙述/旁白 speaker 省略或写「旁白」），节点末可给 choices（>=2 个选项，text 暴露玩家态度而非真假题；next 指同章节点 id）或 next（自动跳转，指同章节点 id）。
2. 首节点是章入口；scene 用场景圣经的 id（或 major 场景名），同场景连续节点保持相同 scene；场景切换时换 scene。
3. 选项 changes 可选：val 增量（±N，不作结局主判定）、set（直接赋值）、add_flag/important_flag（关键决定；important_flag 可用「id｜label」带玩家可读标签）；unlock_achievement 可选。
4. 特效 effect 只给关键瞬间（shake/flash/glitch/blackout/heartbeat/drown 等），不每句都加；节点可给 ambient 覆盖。
5. 节点 id 用 ASCII（小写字母/数字/下划线，如 s01），章内唯一；末节点不留 next（渲染器接下一章）。
6. 最后一章（is_last=true）：至少一个结局节点（is_ending=true，ending 必填：title 结局标题、ending_type 用 TRUE ENDING 或 NORMAL ENDING、description 写发生了什么、closing 写收束语；可带 achievement）；不同结局应对应不同行动/代价/世界状态，不能只换一句总结。非最后一章禁止 is_ending。
7. 分支（allow_branch=true）时：关键节点给 2-4 个真实选项，各 next 不同；选项 condition 可用（如 "val >= 60"、"!hasFlag 'xxx'"、"default"），但同一节点至少一个无条件（default 或无 condition）选项。选项 next 可用特殊值 NEXT_CHAPTER 表示「继续到下一章」（渲染器接线；最后一章禁止使用 NEXT_CHAPTER）。
8. 仅输出一个 GalChapter JSON，包含在三个反引号 ``` 中。

## 校验反馈（如有，请据此修复）
[content]
{repair}
[/content]

## 输出格式
```
{{
  "chapter_no": {chapter_no},
  "title": "第X章 章名",
  "nodes": [
    {{"id": "s01", "scene": "old_apartment", "segments": [{{"speaker": "李明", "text": "..."}}, {{"text": "..."}}], "choices": [{{"text": "继续听下去", "next": "s02"}}]}},
    {{"id": "s09", "is_ending": true, "ending": {{"title": "结局：潮声", "ending_type": "TRUE ENDING", "description": "...", "closing": "...", "achievement": "ach_tide"}}}}
  ],
  "notes": ""
}}
```
（示例中的 s09 结局节点仅最后一章输出；非最后一章 nodes 全为普通节点。）
'''
