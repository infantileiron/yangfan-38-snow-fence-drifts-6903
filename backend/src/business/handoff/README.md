# 测绳队同轮交接合单

米制轮队与英尺轮队分段提交同一轮风雪后的走线记录，本模块把两段记录归并成**同轮证据**，
并以**只追加账本**管理交接单与补充单。设计目标直接对应现场交接的几条硬约束。

## 现场约束到实现

| 现场说法 | 实现规则 |
|---|---|
| 英尺轮 / 米制两套单位 | `units.py` 按 1 ft = 0.3048 m、1 in = 2.54 cm 归一到米 / 厘米，原始单位与读数原样保留 |
| 两份差不到 2 厘米、都在误差内 | 同桩位雪深极差 ≤ `tolerance_cm`（默认 2 cm）判为一致，`within_tolerance` 标注；超差只标记不丢数据 |
| 交界桩位与已签点重合 | 优先按 `stake_id` 归并；无桩号在 2 cm 空间容差内按网格邻域归并 |
| 先到略低于深雪线、后到刚过线 | 深雪判定取**保守并集**：任一来源达线即「深雪点」；线下方 2 cm 守卫带内为「临线复核」 |
| 米制认出走廊、英尺推成空白样带 | 空白读数（`depth` 为空）保留但不参与结论；整簇无实测读数才标「空白样带」 |
| 两份合起来才覆盖全段 | 按来源并集，`coverage` 标 `dual_source` / `single_source:*` / `blank_only`，并按样线统计覆盖 |
| 合成同轮证据、导出保留原始读数 | 证据包内嵌每条 `readings`（含 `raw` 原始 dict）；CSV 的 `raw_readings` 列可逐条还原 |
| 原签发记录不能改，可另发补充单 | 单据写入即 `frozen` 并带校验和；修正只能 `supplement`，补充单以 `supersedes` 引用原单 |
| 重复送达 / 重试不新增证据 | 证据按 `idem_key` 幂等，重试返回同一 `evidence_id`，`replayed=true`，无新写入 |
| 怕同桩位多跑一趟 | `open_tasks` 跨单据去重；补充单自动剔除原单已派桩位 |
| 怕漏掉埋人的深雪点 | 保守并集 + 临线守卫带 + 空白样带保留，三类都不会静默消失 |

## 合单判定

每个证据桩位（簇）输出：

- `classification`：`深雪点` / `临线复核` / `空白样带` / `常规点`
- `deep_snow`、`near_line`：便于下游直接过滤的布尔位
- `coverage`：`dual_source` / `single_source:metric` / `single_source:imperial` / `blank_only`
- `within_tolerance`：双源雪深极差是否在 2 cm 内
- `position_conflict`：同桩号坐标是否超出容差（数据自相矛盾的告警）
- `readings`：支撑该桩位的全部原始读数，**合单前后条数严格相等（零丢失）**

归并用「按样线分桶 + 容差边长网格 + 3×3 邻域」实现，中心 / 跨度 / 极差在 `Cluster.add`
中增量维护，整体为线性时间，避免同簇读数很多时退化成 O(n²)。

## HTTP 接口

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| POST | `/api/handoff/evidence/csv` | analyst | 分段交接 CSV 合单（幂等） |
| POST | `/api/handoff/evidence` | analyst | 结构化记录合单（幂等） |
| GET | `/api/handoff/evidence/{id}` | 登录 | 读取证据包 |
| POST | `/api/handoff/documents` | reviewer | 签发交接单，写入即冻结 |
| POST | `/api/handoff/documents/{id}/supplement` | reviewer | 对冻结原单另发补充单 |
| GET | `/api/handoff/documents` | 登录 | 列出交接单与补充单 |
| GET | `/api/handoff/documents/{id}` | 登录 | 读取单份单据 |
| GET | `/api/handoff/documents/{id}/csv` | 登录 | 导出含原始读数的交接 CSV |
| GET | `/api/handoff/tasks` | 登录 | 跨单据去重后的待办 |

合单、签发、补充均写入既有审计表（`handoff_*` / `evidence_replayed` 动作）。
账本状态原子落盘到 `ARTIFACTS_DIR/handoff/ledger.json`，API 进程内用线程锁保护。

## CSV 字段（`business/handoff/profile.json`）

`reading_id, team(metric/imperial), survey_round, transect, segment, stake_id(可空),
along, downwind, depth(空白样带留空), coord_unit(m/ft), depth_unit(m/in), idem_key(可空)`

## 验证与性能

```bash
python3 -m unittest discover -s tests           # 单元 + HTTP 集成测试
python3 -m scripts.bench_handoff                # 4800 点性能与零丢失基准
```

4800 条混合测点实测：一次合单约 0.5 s（预算 15 s）、进程峰值 RSS 约 50 MB（预算 512 MB）、
`lost_readings = 0`；同簇退化布局（4800 点挤进同一容差单元）也在 0.04 s 内完成。
