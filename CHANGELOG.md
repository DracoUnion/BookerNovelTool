# 历史记录

v2026.12.23

+   新增 `gal` 子命令（小说→Galgame 视觉小说）：输入 `.epub/.txt/.md/.docx`，输出
    ① 自包含单文件 HTML 视觉小说（`html/game.html`，内嵌 Story-to-game 兼容剧本 JSON +
    紧凑运行时：线性/选项分支/场景转场/氛围特效/条件路由/flags/val/成就/多结局/自动与手动
    存档/章节选择）与 ② Ren'Py 工程（`renpy/game/*.rpy` + 占位图 + `.rproj`）与 ③ 出图任务清单
    （`images/image-tasks.json`，images 阶段一律用全局 OpenAI TTI 接口实跑）。合并 Kaleidoscope /
    novel-agent / Pulpifier / Story-to-game / LingChat 五个参考项目的工作流
+   六阶段固定管线（LLM 只产可解析声明层，渲染/接线/出图全部确定性）：
    ⓪ `ingest`（确定性切章 + `--chapters` 选章 + 全书摘要）→ ① `profile`（全局角色/场景圣经 +
    游戏元信息/主状态值/风格锚点，LLM）→ ② `script`（逐章剧本，LLM，严格校验 + 失败回填；
    场景边界/说话人归因/叙事单元三子任务折入结构化提示词）→ ③ `html` → ④ `renpy` → ⑤ `images`
+   跨章接线与结局兜底由渲染器确定性完成（端点接下一章首节点、末章非结局端点 default 路由到
    首个结局、成就/变量自动收集、进度百分比）；剧本 `script.json` 与 Story-to-game 启动器兼容
+   Ren'Py 产物：逐节点 `label` + `menu`（`if` 守卫条件选项）+ `cur_scene` 去重转场 +
    Kaleidoscope `head.rpy` 站位 transform + PIL 占位图 + 次要 NPC 自动登记为角色
+   新增 CLI：`--chapters`（选章规格如 `2-5,7`）、`--format html|renpy|both`、`--up-to`、
    `--val-name`、`--style`
+   新增 CLI `--max-fix`（LLM 输出校验失败后的最大回填修复次数，默认 3）：`profile`/`script`
    两个 LLM 阶段的回填环均由此控制，顽固章节/圣经可提高以多给修复机会
+   出图一律用 OpenAI TTI 文生图接口（全局 `-ik/-ih/-im`，OpenAI SDK `images.generate` 调
    `{TTI_BASE_URL}/images/generations`，无 `--image-backend` 开关）：`images` 阶段清掉 PIL
    占位图后逐任务生成并覆盖为真图，失败如实标记缺失；无 key 时仅出任务清单；Ren'Py 背景
    `scene ... at fullscreen_cover` 铺满适配任意比例真图
+   HTML 版嵌入图片：`html/game.html` 内嵌 `ASSETS`（背景按 `scene.id`、立绘按说话人名的
    data URI），运行时显示背景（渐隐切换+暗角）与说话人立绘（大场景切换/结局时收掉）；
   `_run_html`/`_run_images`/`run` 结束时按现存图幂等刷新嵌入（无图时保持纯文本外观）
+   新增确定性测试 `tests/test_gal.py`（LLM-free：切章/校验器/跨章接线/单文件 HTML/Ren'Py/
    可恢复/TTI 出图桩）+ `tests/_gal_js_runtime.js`（Node DOM-stub 完整游玩冒烟，有 node 时纳入 pytest）

v2026.12.12

+   `comic` 子命令补齐工作流缺口（除人工校验循环外），由七阶段扩为十阶段：
    新增 ⓪ `ingest`（源导入切章，支持 .txt/.md/.epub/.docx）、②b `portrait`（L2 立绘/参考卡任务）、
    ⑥b `compose`（格→页组版），并让 ⑦ `bind` 实际落盘（CBZ 恒可用 + PDF 需 PIL）
+   权利门禁：`adapt` 定案新增 `rights_mode`/`clean_text`，`--gate` 下 adapt 后须 `--rights <mode>` 或
    `--approve rights` 才放行（quick 模式自动放行）
+   严格校验+回填覆盖全部 LLM 阶段：adapt/bible/portrait/panels/briefs/image/letter/bind 均有
    确定性校验器 + `max_fix` 回填环（对齐 compile_chapter 风格）
+   新增 CLI：`--rights`、`--bind`/`--no-bind`、`--page-size`；`--up-to` 覆盖十阶段
+   新增确定性测试 `tests/test_comic.py`（LLM-free：切章/校验器/组版栅格/装订落盘/全管线可恢复/权利门禁）

v2026.10.29

+   新增 `metrics` 子命令与 `BookerNovelTool.metrics` 子模块：小说风格/质量评价指标（A/B/C/D 四档）
+   A 档纯规则：长度/标点/词汇丰富度/信息论/句型/语音
+   B 档传统 NLP：词性/词典/主题网络/可读性/相似度/衔接连贯
+   C 档必须 LLM：修辞/描写/叙事学/风格/全书结构
+   D 档规则 + LLM 级联：情感/主题/修辞/指代/视角/场景/对话比/描写/认知负荷/相似度
+   LLM 调用复用 `BookerNovelTool.openai`；新增依赖 numpy、jieba

v2026.10.26

+   从 BookerGptTool 迁移 `write-novel`、`gts-fiction`、`novel-anls` 三个子命令，独立建仓
+   精简通用 argparse 参数保持完整，仅注册三个子命令
