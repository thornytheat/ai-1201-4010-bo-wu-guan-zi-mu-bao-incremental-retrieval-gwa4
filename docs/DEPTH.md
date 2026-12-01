# 业务模块与运行边界

## 功能模块

| 模块 | 业务模块 | 功能 | 核心代码 | 单元测试 |
|---|---|---|---|---|
| M1 | projection_query | 解析请求、约束与可检索词 | `src/captionshelf/projection_query/interpretation.py` | `tests/test_projection_query.py` |
| M2 | subtitle_deltas | 按发布时钟选择当前版本 | `src/captionshelf/subtitle_deltas/selection.py` | `tests/test_subtitle_deltas.py` |
| M3 | script_postings | 编制候选与来源证据 | `src/captionshelf/script_postings/ranking_signals.py` | `tests/test_script_postings.py` |
| M4 | usage_rights | 过滤不符合执行约束的记录 | `src/captionshelf/usage_rights/restrictions.py` | `tests/test_usage_rights.py` |
| M5 | sync_order | 择优与明确降级 | `src/captionshelf/sync_order/ordering.py` | `tests/test_sync_order.py` |
| M6 | playback_inventory | 产出操作回执并汇总 | `src/captionshelf/playback_inventory/outcome.py` | `tests/test_playback_inventory.py` |
| M7 | screening_handoff | 多轨交接单、跨剪辑版校时与覆盖校验 | `src/captionshelf/screening_handoff/planning.py` | `tests/test_screening_handoff.py` |

## 多轨交接退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| SCREEN-1 | 多语种/无障碍轨道需求 | 单记录门限误杀、各轨无法集体覆盖 | 多轨模式放宽逐条门限，按轨选包后统一核算覆盖并列出缺口 | `screening_handoff/planning.py` | `test_multi_track_jointly_covers_languages_and_accessibility` |
| SCREEN-2 | 离开场时间变化 | 换版/保留原版的选择错乱 | 按剩余时间比较彩排与重校时提前量，给出明确策略或转人工 | `screening_handoff/planning.py` | `test_far_from_showtime_switches_version_and_rehearse` |
| SCREEN-3 | 跨剪辑版搭配且校时超差 | 超差字幕仍被签发 | 跨剪辑版 `drift_ms` 超 `max_drift_ms` 一律否决，不进入交接单 | `screening_handoff/planning.py` | `test_cross_cut_drift_outside_tolerance_never_issues` |
| SCREEN-4 | 多场次并发领用同一许可证 | 签出设备超过许可名额 | SQLite 写事务串行预留，超额返回 409，同场次重发先释放旧占位 | `ledger.py::reserve_devices` | `test_quota_enforcement_is_serialised_under_race` |
| SCREEN-5 | 多轨请求按单一顶层语种召回 | 非顶层语种的轨道无候选 | 多轨模式按任一需求语种召回，逐轨再做严格语种判定 | `script_postings/ranking_signals.py` | `test_missing_language_leaves_explicit_uncovered_need` |

## 退化边界

| 边界 | 输入 | 风险 | 处理 | 代码位置 | 测试 |
|---|---|---|---|---|---|
| TRAP-45 | 组合字符、全角符号与 Emoji 混排 | 重写前后无法定位原文 | 保留原文 Unicode 区间 | `src/captionshelf/projection_query/service.py` | `tests/test_projection_query.py::TestRequest::test_unicode_offsets` |
| TRAP-42 | 未来记录已到达但还未生效 | 提前参与结果 | 在读视图和候选来源按事件时间裁剪 | `src/captionshelf/subtitle_deltas/selection.py` | `tests/test_subtitle_deltas.py::TestEdition::test_future_record_is_absent_at_query_time` |
| TRAP-26 | 旧游标与新游标竞争发布 | 覆盖当班变更 | 事务内对比游标并拒绝旧写入 | `src/captionshelf/subtitle_deltas/service.py` | `tests/test_subtitle_deltas.py::TestEdition::test_stale_publication_is_rejected` |
| TRAP-54 | 规则或档案切换后复用旧检索结果 | 用旧来源生成新回执 | 当前来源摘要与可见列表共同标识，发布和回滚重算 | `src/captionshelf/subtitle_deltas/selection.py` | `tests/test_subtitle_deltas.py::TestEdition::test_version_replay_restores_old_index` |
| TRAP-43 | 召回源空集 | 除零或误发一个兜底条目 | 明确零覆盖与空召回 | `src/captionshelf/script_postings/service.py` | `tests/test_script_postings.py::TestCandidate::test_empty_corpus_remains_defined` |
| TRAP-23 | 临时限制结束时刻 | 相邻窗口被重复禁用 | 使用半开窗口 | `src/captionshelf/usage_rights/contracts.py` | `tests/test_usage_rights.py::TestGate::test_half_open_control_window` |
| TRAP-19 | 全局和单记录限制同时命中 | 规则顺序改变处理结果 | 统一按阶段过滤并对结果归因 | `src/captionshelf/usage_rights/service.py` | `tests/test_usage_rights.py::TestGate::test_overlapping_rules_are_order_independent` |
| TRAP-53 | 长短和空查询混合批请求 | 候选统计相互影响 | 独立计算候选和排序证据 | `src/captionshelf/playback_inventory/service.py` | `tests/test_playback_inventory.py::TestWorkflow::test_online_and_separate_batch_agree` |

运营员可使用 inspect 查看切换前后的诊断。人工处理、禁售和权限缺失由服务使用同一套查询链路产生。
