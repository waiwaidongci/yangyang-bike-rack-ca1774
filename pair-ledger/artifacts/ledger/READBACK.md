# 配对台账·已签结论与当时线索回读

回读时间（UTC）：2026-12-02T20:45:45Z

## 1. 线索快照指纹（当时的线索）

| 线索集 case | SHA-256 | 说明 |
|---|---|---|
| `drill-coverage-gap` | `879efdbbd54fb17678c233e272d993550046644e338f09c0f9abdafe904ae2da` | 演练：两队并发确认合起来配不齐全场 |
| `resume-change-demo` | `ec5886cc898a0b983a148b981c2b2e349d44a03e0d3e30d92fdfbf32151af153` | 中断恢复·线索变更演练（第2版） |
| `w39-reconciled-changed` | `5bc4f576ab0881c4411226d8f2dd00d0f6dcc90d275403e8f2e27b5fa7ea099e` | W39 核清线索快照（补充核对说明·哈希变更演练） |
| `w39-reconciled` | `233e8792a7a348c484124c1405cfffaa9079d56d1b4b0a773192219134391c9a` | W39 两队核清后的 reconcile 线索快照 |
| `w39-teams-raw` | `3df186fbf6fae27a4e322ad5d154c00402936ff5398db953047a87e3eed72fbc` | W39 两队并发确认线索（原始） |

## 2. 已签结论（连同线索快照归档于 state/signed/）

### RESUME-CHANGE-DEMO-SIGN-20261202T204545-ec5886cc（case `resume-change-demo`）

- 线索指纹：`ec5886cc898a0b983a148b981c2b2e349d44a03e0d3e30d92fdfbf32151af153`；嵌入快照回算校验：**通过**
- 二维 CA 保留惯量：`0.98957901`（门槛 ≥ 0.82）
- 一对一配齐结果（每点一架）：

| 点位 site | 签配架型 rack | 关联值 lift | 净空余量 cm |
|---|---|---|---|
| library_lane | compact_post | +0.7721 | 25 |
| plaza_edge | cargo_bay | +0.7197 | 15 |
| hall_north | standard_loop | +0.3377 | 15 |
| clinic_back | compact_post | +0.7068 | 32 |
| market_west | cargo_bay | +0.6517 | 65 |
| studio_row | standard_loop | +0.3127 | 44 |

### W39-RECONCILED-CHANGED-SIGN-20261202T204545-5bc4f576（case `w39-reconciled-changed`）

- 线索指纹：`5bc4f576ab0881c4411226d8f2dd00d0f6dcc90d275403e8f2e27b5fa7ea099e`；嵌入快照回算校验：**通过**
- 二维 CA 保留惯量：`0.98957901`（门槛 ≥ 0.82）
- 一对一配齐结果（每点一架）：

| 点位 site | 签配架型 rack | 关联值 lift | 净空余量 cm |
|---|---|---|---|
| library_lane | compact_post | +0.7721 | 25 |
| plaza_edge | cargo_bay | +0.7197 | 15 |
| hall_north | standard_loop | +0.3377 | 15 |
| clinic_back | compact_post | +0.7068 | 32 |
| market_west | cargo_bay | +0.6517 | 65 |
| studio_row | standard_loop | +0.3127 | 44 |

### W39-RECONCILED-SIGN-20261202T204545-233e8792（case `w39-reconciled`）

- 线索指纹：`233e8792a7a348c484124c1405cfffaa9079d56d1b4b0a773192219134391c9a`；嵌入快照回算校验：**通过**
- 二维 CA 保留惯量：`0.98957901`（门槛 ≥ 0.82）
- 一对一配齐结果（每点一架）：

| 点位 site | 签配架型 rack | 关联值 lift | 净空余量 cm |
|---|---|---|---|
| library_lane | compact_post | +0.7721 | 25 |
| plaza_edge | cargo_bay | +0.7197 | 15 |
| hall_north | standard_loop | +0.3377 | 15 |
| clinic_back | compact_post | +0.7068 | 32 |
| market_west | cargo_bay | +0.6517 | 65 |
| studio_row | standard_loop | +0.3127 | 44 |

## 3. 争议与暂停签发记录（两笔均留档）

### DISP-w39-teams-raw-01（case `w39-teams-raw`，状态 resolved）
- 原因：choice_conflict: teams confirm different racks for the same site(s)
- 打开：2026-12-02T20:45:44Z
- 留档笔据 **team_weekday**（一队·工作日全量巡查班）：market_west→cargo_bay, library_lane→compact_post, hall_north→standard_loop, clinic_back→compact_post, plaza_edge→cargo_bay, studio_row→standard_loop
- 留档笔据 **team_weekend**（二队·周末轮换抽查班）：plaza_edge→cargo_bay, clinic_back→compact_post, hall_north→standard_loop, library_lane→compact_post, studio_row→standard_loop, market_west→standard_loop
- 核清结论：以180行全场合并观测为准重算二维CA：market_west 配 cargo_bay（全场 lift=+0.652、工作日队 +0.835；cargo_bay×longtail/wide_cargo 在三种CA中同正且强）；周末队因该点轮换仅调查 compact_post/standard_loop 两架，其 standard_loop(+0.120)/angled_rail(+0.117)/cargo_bay(+0.109) 近似并列，证据不足，原笔据保留于争议登记。（2026-12-02T20:45:45Z）

### DISP-drill-coverage-gap-02（case `drill-coverage-gap`，状态 open）
- 原因：coverage_gap: union covers 5/6 sites; missing=['studio_row']
- 打开：2026-12-02T20:45:45Z
- 留档笔据 **drill_team_alpha**（演练甲队）：library_lane→compact_post, hall_north→standard_loop, market_west→cargo_bay
- 留档笔据 **drill_team_beta**（演练乙队）：plaza_edge→cargo_bay, clinic_back→compact_post

## 4. 暂停/待查结论

- `drill-coverage-gap`：suspended_dispute DISP-drill-coverage-gap-02 — coverage_gap: union covers 5/6 sites; missing=['studio_row']
- `w39-teams-raw`：suspended_pending_reconciliation DISP-w39-teams-raw-01 — choice_conflict: teams confirm different racks for the same site(s)

## 5. 计算检查点（中断恢复依据）

| case | 线索 SHA-256 前16 | 已完成阶段 | 更新时间 |
|---|---|---|---|
| `drill-coverage-gap` | `879efdbbd54fb176` | ca_analysis, load_clues, sign_audit, sign_conclusion, team_rules | 2026-12-02T20:45:45Z |
| `resume-change-demo` | `ec5886cc898a0b98` | ca_analysis, load_clues, sign_audit, sign_conclusion, team_rules | 2026-12-02T20:45:45Z |
| `w39-reconciled-changed` | `5bc4f576ab0881c4` | ca_analysis, load_clues, sign_audit, sign_conclusion, team_rules | 2026-12-02T20:45:45Z |
| `w39-reconciled` | `233e8792a7a348c4` | ca_analysis, load_clues, sign_audit, sign_conclusion, team_rules | 2026-12-02T20:45:45Z |
| `w39-teams-raw` | `3df186fbf6fae27a` | ca_analysis, load_clues, sign_audit, sign_conclusion, team_rules | 2026-12-02T20:45:44Z |
