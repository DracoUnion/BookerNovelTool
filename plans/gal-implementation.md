# 计划：实现 `gal` 子命令（gal-parse / gal-play）

## Context（为什么做）

用户要求按 `doc/任务书_Galgame_20261121.md` 在 BookerNovelTool 中新增 `gal` 能力：把小说（EPUB/纯文本）离线解构为结构化游戏资产包，再通过状态化运行时引擎，用 OpenAI API 驱动可交互中文文字游戏。需要 `gal-parse`（资产抽取）和 `gal-play`（交互运行时）两个子命令，并完成测试、提交、推送。

现有最接近参照：`comic.py`/`comic_agent.py`/`comic_models.py`/`comic_pmt.py`（“小说转文字游戏”）、`novel_anls.py`（EPUB 拆章，可复用）、`util.py`（render_prompt/json_dump_model/read_yaml_model/write_yaml_model/md5）、`openai.py`（OpenAIClient/call_llm_retry/ask_chatgpt_retry）。

## 设计决定（仅推荐方案，不罗列备选）

1. 按 AGENTS.md 子命令约定：`gal-parse` → `gal_parse.py`（`GalParseOrchestrator`、`reg_subparser`、`gal_parse` 入口），`gal-play` → `gal_play.py`（`GalPlayOrchestrator`）。共享逻辑下沉到 `gal_agent.py`/`gal_engine.py`/`gal_models.py`/`gal_pmt.py`；`__main__.py` 分别注册 `reg_gal_parse`、`reg_gal_play`。
2. 提示词与模型遵循 AGENTS.md：`{XXX}_PMT` 全局多行字符串常量，中文，JSON 输出强调用 triple backtick 包裹；Pydantic v2 字段均带 `Field(..., description=...)`。
3. 结构化输出：在 `openai.OpenAIClient` 新增 `call_llm_structured(msgs, model_name, schema, ...)`（任务书 M0 前置），内部 `response_format`/Pydantic 解析并带重试；`GalAgent` 复用它（parse 步骤另加 YAML 文件缓存，复用 `read_yaml_model`/`write_yaml_model`，策略同 `comic_agent`/`metrics`）。
4. 结构化输出对本地模型易碎：`GalAgent` 的 LLM 客户端强制 `stream=False`、`no_think=True`（系统 memory：流式/思考模式会导致空 content/解析失败），其余参数仍从 args 继承。
5. 运行时：LLM 只负责生成 `TurnResult`（叙事 + 变更建议），`GameEngine` 在 Python 侧硬校验并显式应用（scene_change 目标地点必须存在；item_delta 物品必须在当前地点或背包；relationship 裁剪到 [-1,1]；非法字段丢弃并 warning，一次修正重试，仍失败则降级为“仅叙事、不改状态”）。
6. 记忆预算：每轮组装 rolling_summary（全量）→ 当前地点+在场角色卡 → 最近 K 轮逐字历史（新至旧，填满 token 预算）→ 状态摘要 → 玩家输入；超预算则调用 `summarize_history` 折叠旧历史（tiktoken 可用则用，否则 `len//2` 近似，预算留 20% 余量）。
7. 存档/读档：`SaveFile` = GameState + history_window + assets_hash；读档时校验与 manifest.json 的 assets_hash 一致，不一致则拒绝。
8. CLI 严格按任务书 §6：`gal-parse <input> -o <out> [-c chapters] [--max-chars] [--skip-existing] [--concurrency] [--no-merge]`；`gal-play <assets_dir> [-s/--save] [--ui plain|rich] [--max-turns] [--script] [--log]`；REPL 元命令 `/save /load /state /quit /help`。
9. `pyproject.toml` 新增 `[project.optional-dependencies] gal = ["rich", "tiktoken"]`（代码内导入失败时降级，不强制安装）。
10. 所有 LLM 调用在测试中 mock（复用 `tests/test_integration.py` 模式），不依赖网络/本地端点。

## 关键文件

- 新建 `BookerNovelTool/gal_models.py`：Relationship/CharacterCard/Location/SceneElement/Scene/WorldBook/GameState/TurnResult/SummaryResult/AssetsBundle/SaveFile
- 新建 `BookerNovelTool/gal_pmt.py`：PMT_EXTRACT_CHARACTERS / PMT_EXTRACT_SCENES / PMT_EXTRACT_LOCATIONS / PMT_MERGE_ENTITIES / PMT_RUNTIME_DIRECTOR / PMT_RUNTIME_SUMMARY
- 新建 `BookerNovelTool/gal_agent.py`：`GalAgent(args)`，每个 LLM 调用一个方法（extract_characters/scenes/locations/merge_entities/director_turn/summarize_history）
- 新建 `BookerNovelTool/gal_engine.py`：`GameEngine`（纯 Python：状态机、记忆组装、apply 校验；不直接调 LLM）
- 新建 `BookerNovelTool/gal_parse.py`：`GalParseOrchestrator`（step_load_source/step_extract_chapter/并发/step_merge_entities/step_build_initial_state/step_save_assets），输出 worldbook.json/scenes.json/initial_state.json/manifest.json，支持 --skip-existing（source_hash 命中则跳过）
- 新建 `BookerNovelTool/gal_play.py`：`GalPlayOrchestrator`（资产加载、存档读档与 hash 校验、REPL 元命令、--script/--max-turns/--log/--ui，plain 为默认，rich 缺失则降级）
- 修改 `BookerNovelTool/openai.py`：新增 `call_llm_structured`
- 修改 `BookerNovelTool/__main__.py`：注册两个子命令
- 修改 `pyproject.toml`：新增 optional-dependencies gal
- 修改 `README.md`：增补 gal-parse/gal-play 子命令说明
- 新建 `tests/test_gal.py`：模型校验、engine 状态校验（非法场景跳转/物品/关系裁剪）、记忆预算折叠、存档读档与 hash 校验、--script 20 轮无异常、gal-parse 编排器端到端（mock LLM）、skip-existing 缓存命中

## 验证方式

- `pytest tests/test_gal.py -q` 全部通过（离线 mock，无网络依赖）
- `pytest` 全量回归不损坏现有子命令
- 可选：`python -m BookerNovelTool gal-parse -h` / `gal-play -h` 参数注册正确

## 交付后步骤

用户批准后：按上述文件实现 → 跑测试 → 提交 → 推送到 origin master。