# 业务接口与发布契约

`POST /playback` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。运营端 `GET /checkouts` 返回各许可证当前设备占用。
`POST /playback/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /playback/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。

## 发布与回滚

`POST /publications` 需要 `expected_cursor`、`effective` 和 `patch`。
`records` 用于全量档案，`changes` 接收包含 `action`、`id`、`at` 的记录级事件。`upsert` 另带 `record`。
档案记录需要 `id`、`label`，可带 `begin`、`until`、`updated`、`text`、`tags`、`roles` 与 `meta`。
发布游标单调递增。SQLite 事务并发比较当前游标。冲突返回 409，运营员可查看 `GET /versions` 后重提。
回滚请求提供 `expected_cursor`、`generation`、`effective`。回滚产生新游标，保留中间发布历史。
回执包含游标、来源摘要、原因码、匹配证据和实际业务行动。需要转人工时 `status` 为 `manual-review`。

## 身份与部署

`OPERATOR_KEY` 提供运营密钥。`READER_KEYS` 为 JSON 对象，键是读取密钥，值形如 `{"id":"reader-01","roles":["membership"]}`。
`--sample` 会加载演示角色和固定时钟，供本机操作。服务接收最大 512 KB 的请求体。持久化文件启用 SQLite WAL。
具体的档案字段、查询、变更与业务状态可以查看本工程自带的数据文件。

## 多轨交接单与设备名额

当 `context` 同时携带未来时刻 `showtime`（UTC Unix 秒）与非空 `tracks` 时，`POST /playback` 走多轨交接单链路。
每个 `tracks` 元素给出 `language`、可选 `accessibility`（如 `sdh`、`ad`）与可选 `cut`（剪辑版）。
另可携带 `rehearsal_cut`、`screening_id`、`min_lead_seconds`，时间码阈值沿用 `max_drift_ms`。

各轨独立选包，交接单上的全部轨道合起来必须覆盖每个需求语种与无障碍用途；任一需求无合规轨道时
`status` 为 `manual-review`，回执的 `uncovered` 列出缺口。包声明的 `cut` 与需求剪辑版不同即视为借来的跨剪辑版搭配：
其 `drift_ms` 超过 `max_drift_ms` 时该搭配一律不签发。时间还够彩排（`config.screening.rehearsal_lead_seconds`）
时选择换放映版本并重走彩排（`switch-version-rehearse`）；来不及换版但够重新校时
（`retime_lead_seconds`，可取包级 `meta.retime_lead_seconds` 覆盖）时保留原版、给借来的字幕重校时
（`keep-version-retime`）；两者都不够则转人工。

档案 `meta` 支持 `cut`、`accessibility`、`retime_lead_seconds`。发布补丁可带 `licenses`，是
`许可证号 -> 设备名额` 的对象；未列入的许可证不限制名额。成功签发的交接单按 `screening_id` 在 SQLite 内
原子预留设备，同许可证的并发场次串行化，超过名额返回 409（原因码 `licence-quota-exceeded`）。
同一 `screening_id` 重新签发会先释放旧预留再占位，不重复占用。运营端可通过 `GET /checkouts` 查看当前占用。
预留带过期时间，过期占位在下一次预留时自动回收。
