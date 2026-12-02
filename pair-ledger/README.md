# 配对配齐与二维对应分析台账（W39 海杏自行车架试点）

本目录是对任务口令的完整执行记录：

> 同场架型和车身尺寸分开记，按候选和已确认的配对线索，把两边观测一对一配齐。
> 各个可行配对都做二维对应分析，同一架型和尺寸组合的关联值全正或全负，配对不唯一也可签，
> 有配对算不出就待查。两队并发确认的配对若合起来配不齐全场，两笔都留作争议，暂停签发，
> 等两队核清再算。计算中断后恢复，线索没变就接着算，变了就重算。已签结论连同当时的线索一起回读。

执行方式：直接复用仓库自带的 CA 领域代码 `backend/src/domain/algorithm.py`（与线上 API 同一实现），
并把仓库的 FastAPI 工作流在本机以用户态 PostgreSQL + Redis 跑通，完成了
「导入 → 二维 CA → 复核签发 → 带输入 SHA 的发布回读 → 点位卡」全链路（API 断言 34/34 通过）。
台账引擎 `pairmatch/engine.py` 把口令中的线索、配对、两队争议、断点恢复、回读规则落成
可重跑、带哈希和事件日志的状态机；独立校验脚本 27/27 通过。

---

## 一、最终结论（已签，随线索快照归档）

**正式系统签发**：API 运行 `5ece0b66-03ad-4d43-bd66-9f5d35ae7601`（数据集
`haixing-bike-rack-pilot-w39.json`，180 行，输入 SHA-256
`279b4655981c8d028ae422becc9aa7902d46b100cbad669a3035a608b1d82ed7`），
reviewer 于 `2026-12-02T20:34:36Z` 写入 `approve`；发布清单回读见
`artifacts/api/signed_release_readback.json`，交付 CSV 见 `artifacts/api/haixing-w39-release.csv`。

**台账签结论**：`W39-RECONCILED-SIGN-20261202T204545-233e8792`，
绑定核清线索快照 SHA-256
`233e8792a7a348c484124c1405cfffaa9079d56d1b4b0a773192219134391c9a`
（归档：`state/signed/signed_conclusion_w39-reconciled.json`，内嵌完整线索快照，回算哈希一致）。

二维对应分析（4 架型 × 5 尺寸列联表，SVD 二维）：

- 保留惯量占比 **0.98957901 ≥ 0.82 门槛**（总惯量 0.64963435；轴惯量 0.45829307 / 0.18457146 / 0.00676983）。
- 一维压缩仅 **0.7054631 < 0.82**，故按口令固定二维。
- 三个可行观测分区（全场 180 行 / 工作日队 120 行 / 周末轮换队 60 行）各自重算二维 CA。

**六个点位一对一配齐结果**（容量 6 的公平轮换计划，每点一架，全部宽度合格）：

| 点位 site | 签配架型 | 目标尺寸 | 关联值 lift | 净空余量 | 同点备选（不唯一） |
|---|---|---|---|---|---|
| library_lane | `compact_post` | compact | +0.7721 | 25 cm（95−70） | angled_rail +0.1343 |
| plaza_edge | `cargo_bay` | longtail | +0.7197 | 15 cm（180−165） | 无（其余匹配非正） |
| hall_north | `standard_loop` | standard | +0.3377 | 15 cm（120−105） | angled_rail +0.0990 |
| clinic_back | `compact_post` | folding | +0.7068 | 32 cm（102−70） | angled_rail +0.1189 |
| market_west | `cargo_bay` | longtail | +0.6517 | 65 cm（230−165） | 无（其余匹配非正） |
| studio_row | `standard_loop` | standard | +0.3127 | 44 cm（149−105） | angled_rail +0.0786 |

架型槽位 `{compact_post: 2, standard_loop: 2, cargo_bay: 2}`；`angled_rail` 在全场无胜出点位
（其两个架型×尺寸关联格符号不稳，见下）。容量 5 的对照计划会顺延 `studio_row`
（`artifacts/api/placements_capacity_5.json`），容量 0 为空计划并保留全部需求摘要
（`placements_capacity_0.json`）。

**符号一致性审查（口令第 4 条）**：20 个「架型×尺寸」组合在三套二维 CA 关联值中，
**18 个全正或全负**（稳定正关联 6 格、稳定负关联 12 格）；仅 2 格变号，列入待查、不签为确认线索：

- `angled_rail × folding`：全场 +0.133 / 工作日 +0.374 / 周末 −0.305
- `angled_rail × compact`：全场 +0.179 / 工作日 +0.321 / 周末 −0.023

六个签配点位所依赖的强关联格（compact_post↔folding/compact、standard_loop↔standard、
cargo_bay↔longtail/wide_cargo）在三套 CA 中符号全部稳定。

**待查清单（口令第 6 条）**：

- 14 条点位×架型候选记录被算法标 `review=true`（宽度不足或匹配值非正），
  与 API 运行的 `handoff.review_ids` 完全一致，见签结论 `pending_items.site_rack_review_ids`；
- 2 个符号不稳格（上）；
- 1 个算不出的批次 `clue-pending-uncomputable-w39.json`（含目录外架型
  `mystery_rack_outside_catalog`），API 运行 `ef3319fb-a1f7-4860-b5d0-cfa4056386a0`
  状态 `failed`，原因 `Rack type or bicycle size is outside the survey catalog.`，台账登记为「待查」。

---

## 二、两队并发确认与争议处理（口令第 7 条）

数据本身天然分成两队观测：**一队＝工作日全量巡查**（每点 4 架×5 尺寸全覆盖，120 行）；
**二队＝周末按点位轮换抽查**（每点仅 2 架，60 行；轮换架型见 `state/clues/w39-teams-raw.json`）。
两队各自独立跑二维 CA 并按同一匹配规则确认点位配对，原始笔据（含各自行集 SHA-256）
原样封存于 `state/disputes/disputes.json` 的 `DISP-w39-teams-raw-01`
和线索集 `state/clues/w39-teams-raw.json`（指纹 `3df186fb…72fbc`）。

- 覆盖：两队各自配齐 6/6 点位，并集覆盖全场 6/6 —— 不触发「合起来配不齐全场」分支。
- 冲突：**`market_west` 两队确认不一致** —— 工作日队凭完整观测确认 `cargo_bay`
  （lift +0.8348；该点需求集中在 longtail/wide_cargo），周末队因该点轮换只调查了
  compact_post/standard_loop 两架，给出 `standard_loop`（+0.1199），且同点
  angled_rail +0.117、cargo_bay +0.109 近乎并列。
- 处置：原始案例 `w39-teams-raw` 暂停签发（`state/signed/conclusion_w39-teams-raw_SUSPENDED.json`），
  两笔笔据都留作争议；以 180 行合并观测（SHA `279b4655…`）核清并重算二维 CA，
  裁定 `market_west → cargo_bay`，形成核清线索快照 `w39-reconciled`（指纹 `233e8792…1c9a`）
  后才完成签发；争议登记状态转 `resolved`，核清说明中文全文在争议记录与签结论中。

**覆盖缺口分支的协议演练**（明确标注 `drill: true / synthetic_envelopes: true`，
不冒充真实队报）：演练甲队确认 3 点、乙队确认 2 个不重叠点，并集仅 5/6，缺 `studio_row`。
引擎据此打开 `DISP-drill-coverage-gap-02`，**两笔都留争议、暂停签发**，
案例 `drill-coverage-gap` 至今保持 `open / suspended_dispute`
（`state/signed/conclusion_drill-coverage-gap_SUSPENDED.json`），等待核清输入——
这正是口令规定的终态。

---

## 三、中断恢复与线索变更（口令第 8 条）

引擎按五阶段（`load_clues → ca_analysis → sign_audit → team_rules → sign_conclusion`）
落检查点 `state/checkpoints/<case>.json`，检查点以线索集 SHA-256 为键：

1. **中断**：对 `w39-reconciled` 在 `ca_analysis` 完成后注入中断（`--crash-after ca_analysis`，
   进程退出码 42），检查点与阶段产物已落盘（事件 `simulated_interruption`，seq 11）。
2. **线索没变→接着算**：原样重跑，检测到线索指纹一致，复用 `load_clues`、`ca_analysis`
   两个阶段产物（事件 `stage_resumed` ×2），从 `sign_audit` 继续，顺利签出
   `W39-RECONCILED-SIGN-…-233e8792`。完整输出见 `artifacts/ledger/protocol_run.log`。
3. **线索变了→重算**：`demo-resume-change` 在同一 case_id `resume-change-demo` 上先以
   H1=`bd707333…848` 跑完签结论；就地修改线索文件（新增一条核对备注）得 H2=`ec5886cc…f153`，
   重跑时检查点哈希不符 → 事件 `checkpoint_invalidated`（seq 39）→ 五阶段全部重算并按 H2 重签。
   证据 `artifacts/ledger/resume_change_demo.json`（`ok: true`）。
   另有 `w39-reconciled-changed`（指纹 `5bc4f576…099e`）演示「新线索快照→新指纹→新结论」。

API 层面对应的恢复/幂等机制也已实测：同一 `Idempotency-Key` 重放返回同一 run
（`5ece0b66…`）；修订批次（library_lane 净宽 95→100 的一致更正）以新名称导入得到新 SHA
`74de8871…` 并触发新 run `0822a8db…`，CA 惯量不变（宽度只影响净空判定）。

---

## 四、回读（口令第 9 条）

- 机器回读：`python pairmatch/engine.py readback` 重新计算每个签结论内嵌线索快照的哈希并比对，
  生成 `artifacts/ledger/readback_verification.json` 与中文
  `artifacts/ledger/READBACK.md`（含全部线索指纹、签配表、争议笔据、检查点）。
  当前 3 份已签结论哈希回算全部 OK。
- 独立校验：`scripts/verify_ledger.py` 不依赖引擎自身回读，另用项目算法从 180 行重算符号表、
  交叉比对 API 发布清单/容量计划/CSV/SHA/争议/检查点，**27/27 通过**
  （`artifacts/ledger/independent_verification.json`）。
- API 发布回读：`GET /api/runs/5ece0b66-…/release` 返回带 `dataset_sha256`、
  `handoff`、24 条 artifact、review 的发布清单；`/release.csv` 为观测级交付；
  `/release/rack-pilot-placements?capacity=6` 为本班点位卡。

---

## 五、目录与复现

```
pair-ledger/
├── README.md                         # 本文件（任务执行报告与回读）
├── pairmatch/engine.py               # 线索/CA/规则/检查点/签发/回读状态机
├── scripts/
│   ├── start_stack.sh                # 启动用户态 PG+Redis+API(19304)+worker（幂等）
│   ├── run_api_workflow.py           # API 全链路驱动，34 项断言，产出 artifacts/api/
│   ├── run_ledger_protocol.sh        # 台账全序列：构建→争议→崩溃→恢复→演练→变更重算→回读
│   └── verify_ledger.py              # 独立交叉校验，27 项断言
├── state/
│   ├── clues/                        # 5 份线索快照（含各自 SHA-256）
│   ├── checkpoints/                  # 每 case 的阶段检查点（键=线索哈希）
│   ├── signed/                       # 已签结论（内嵌线索快照）与 SUSPENDED/PENDING 记录
│   ├── disputes/disputes.json        # 争议登记：两队笔据原样留档
│   └── ledger.json                   # 追加式事件日志（45 个事件）
└── artifacts/
    ├── api/                          # API 各步 JSON、release.csv、容量计划、34 项报告
    └── ledger/                       # 每 case 阶段产物、READBACK.md、校验与恢复证据
```

本机容器没有 docker CLI、没有 root，故未用 compose；改为把 Debian 官方
`postgresql-15` 与 `redis-server` 包解包到 `/home/node/runtime/` 以普通用户运行
（PG 15.20 监听 127.0.0.1:5432，Redis 7.0.15 监听 6379），应用依赖使用预置虚拟环境
`/opt/solo2611/python`（补装了 `psycopg-pool==3.2.6`）。`/workspace/.env` 为
git 忽略的本地配置（JWT_SECRET、DEMO_PASSWORD、DATABASE_URL、REDIS_URL）。

复现顺序（服务当前仍在运行；重启用第一条，脚本幂等）：

```bash
/workspace/pair-ledger/scripts/start_stack.sh
/opt/solo2611/python/bin/python -I /workspace/pair-ledger/scripts/run_api_workflow.py
/workspace/pair-ledger/scripts/run_ledger_protocol.sh
/opt/solo2611/python/bin/python -I /workspace/pair-ledger/scripts/verify_ledger.py
/opt/solo2611/python/bin/python -I /workspace/pair-ledger/pairmatch/engine.py readback
```

API 直连地址 `http://127.0.0.1:19304`，同时在 `http://127.0.0.1:18304`
（README 中网关/示例 curl 使用的端口）启动了同一应用的第二个 uvicorn 实例，
因此 README 的 `curl http://127.0.0.1:18304/api/auth/login …` 可直接复现；
演示账号 `analyst|reviewer|reader` / `Local-bike-2026!`。
健康检查 `curl -s http://127.0.0.1:18304/healthz` 与 `:19304/healthz` 当前均返回 healthy。
（容器内无 docker/nginx，故未跑 compose 与 nginx；18304 由同应用直接监听，
网关配置 `gateway/default.conf` 仅为纯反代，行为一致。）

## 六、边界说明

- `w39-teams-raw`、`w39-reconciled`、`w39-reconciled-changed`、`resume-change-demo`
  均由仓库固定种子数据（`fixture.py` seed 42016 的 180 行）与同一 CA 算法确定性生成，
  队别按 `survey=weekday/weekend` 客观划分；`drill-coverage-gap` 是口令第 7 条覆盖缺口分支的
  显式演练输入，文件内带 `drill: true` 标记，其争议保持 open，未被当作真实结论签发。
- 正式的、面向系统的签发动作是 API 中 reviewer 角色对达标 run 的 `approve`（带审计事件与
  不可再改的最终复核）；台账签结论是对口令协议（线索配对/两队争议/断点恢复/线索回读）的
  执行留痕，二者通过 run id、review 记录与输入 SHA 互相绑定。
