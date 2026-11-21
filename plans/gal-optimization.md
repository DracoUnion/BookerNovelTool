# 计划：按《任务书_文游融合方案_20261121.md》优化 `gal` 子命令

## Context（为什么做）

`gal` 子命令（`gal-parse` / `gal-play`）已按《任务书_Galgame_20261121.md》实现并推送（commit `5a58b5a`），覆盖了短期方案中的“状态与叙事分离”“滚动摘要+记忆预算”“输入指纹缓存失效”。本次优化落实《任务书_文游融合方案_20261121.md》剩余的短期零依赖改进与部分中期能力，使 `gal` 从“最小可运行原型”迈向“可审计、可恢复、可人工核准”的文游引擎。

用户口中的 `cgal` 即仓库中已有的 `gal`（`gal-parse` / `gal-play`），无此名子命令，按 `gal` 实施。

## 设计决定（仅推荐方案）

### Phase 1：短期零依赖（本次实施）

**1.1 章节 splitter 丰富（`gal_parse.py` `_split_text_into_chapters`）**
- 现状：只识别 `第…章` 行标题。
- 改进：按优先级依次尝试 `第…章` → Markdown `#`/`##` 标题 → 数字点号 `1.` / `13、`（数字≤3位，后不紧跟数字，标题≤38字，参考 `rpg-roleplay-platform` splitter）→ 方括号 `[(1)]`。
- 保持：全文无标题时视为单章；章节范围过滤与截断逻辑不变。

**1.2 `--validate` 验收步骤（`gal_parse.py` 新增 `step_validate_assets()`）**
- 对已保存资产包执行 ~13 项确定性检查，失败列出清单供人工修复，`--validate` 标志控制是否执行：
  1. 场景数 ≥ 章节数 × 4（3000 字/章基准）
  2. 角色卡去重：同名角色仅出现一次（`PMT_MERGE_ENTITIES` 生效）
  3. 场景引用的 `location_id` 必须存在于世界书
  4. 场景元素 `type` 必须在 `action/dialogue/transition/reveal` 中
  5. 闪回场景不得为概括性单元素（元素内容长度下限）
  6. 场景中 `characters_present` 角色 ID 必须存在于世界书
  7. `initial_state.player_location` 必须存在于世界书地点
  8. `initial_state.present_characters` 角色 ID 必须存在于世界书
  9. `inventory` 物品必须存在于某地点 `items`（初始一致性）
  10. `worldbook.rules` 非空（世界硬规则）
  11. `manifest.json` 的 `source_hash` 与实际计算一致
  12. 无空场景（elements 非空）
  13. 对话元素必须带 `speaker_id`
- 返回通过/失败清单，失败时 `gal_parse` 以非零退出码结束（不进入运行时）。

**1.3 `--approve-worldbook` 审批门禁（`gal_parse.py`）**
- 参考 `comic.py` 的 `_confirm_worldbook()`：`step_merge_entities` 产出 worldbook 后，若设置 `--approve-worldbook`，打印世界书摘要（角色/地点/规则/场景数），交互式询问用户确认。
- 确认后继续保存全部资产包；拒绝后仅保留 `worldbook.json`（便人工复核），提示“已暂停于世界书审批”并退出。

**1.4 相位标记文件（`gal_parse.py` / `gal_play.py` 新增 `gal-state.json`）**
- 参考 `comic.py` `_write_state_marker()`：每个阶段写入 `gal-state.json`（`phase`、`detail`、`turn`、`updated_at`），供 `--resume` 续跑与审核锁使用。
- `gal-parse` 阶段：`loaded` / `extracted` / `merged` / `validated` / `saved`
- `gal-play` 阶段：`state_initialized` / `running` / `turn_N` / `finished`

### Phase 2：中期（本次若时间允许，否则下一轮）

**2.1 `ValidationResult` 模型 + `PMT_VALIDATE_CHANGE` 裁判提示词（`gal_models.py` / `gal_pmt.py`）**
- `ValidationResult(valid, reason, fixes)`：硬规则裁判结果。
- `PMT_VALIDATE_CHANGE`：LLM 裁判提示词，输入 `worldbook/state/change`，输出是否合规、失败原因与修复要点。

**2.2 `validate_turn_result()` 代理方法（`gal_agent.py`）**
- 调用 `PMT_VALIDATE_CHANGE`，返回 `ValidationResult`，供运行时校验回填使用（补充 Python 侧 `engine.apply()` 的硬校验，提供更丰富的修复反馈）。

**2.3 `gal_tools.py` 工具循环（新增）**
- 参照 AGENTS.md“为子命令添加工具”章节：`GalTools(ToolsMixin)` + `_TOOL_PARAMS` 类属性，暴露 `tool_approve_worldbook()` / `tool_validate_assets()` / `tool_export_save()` 等 `tool_*` 方法，每个方法带文件缓存（`read_yaml_model`/`write_yaml_model`），实现开放工具调用循环。

## 关键文件

- 修改 `BookerNovelTool/gal_parse.py`： splitter 丰富、`--validate`、`--approve-worldbook`、`gal-state.json` 标记
- 修改 `BookerNovelTool/gal_play.py`：`gal-state.json` 标记写入
- 新增 `BookerNovelTool/gal_tools.py`：`GalTools(ToolsMixin)` 工具类
- 修改 `BookerNovelTool/gal_models.py`：新增 `ValidationResult`
- 新增 `BookerNovelTool/gal_pmt.py`：`PMT_VALIDATE_CHANGE`（追加常量，不改现有）
- 修改 `BookerNovelTool/__main__.py`：注册新增参数已在 `reg_subparser` 内处理，无需额外改动
- 修改 `BookerNovelTool/tests/test_gal.py`：补充 splitter、validate、approve-worldbook 测试
- 修改 `README.md`：增补 `--validate` / `--approve-worldbook` 参数说明

## 验证方式

- `pytest tests/test_gal.py -q` 全部通过（离线 mock，无网络依赖）
- `pytest` 全量回归不损坏现有子命令
- `python -m py_compile` 新模块无语法错误
- 可选：`novel-tool gal-parse -h` / `gal-play -h` 参数注册正确

## 交付后步骤

用户批准后：按上述文件实现 → 跑测试 → 提交 → 推送到 origin master。