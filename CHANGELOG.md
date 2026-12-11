# 历史记录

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
