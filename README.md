# 击进簿

击进簿用于离线演练逐击能量分配、分层贯入、接头损伤和静测证据复核。全部数据、公式及限值均为合成教学定义，仅供离线教学，不连接真实设备，不作为施工、结构安全或工程合规依据。

## 运行

在仓库根目录使用 Python 3.11 或以上版本。只用标准库和 SQLite。

```sh
work=$(mktemp -d)
python3 -B -m pile_driving --help
python3 -B -m pile_driving --db "$work/training.sqlite" init
python3 -B -m pile_driving --db "$work/training.sqlite" demo --case all
python3 -B -m pile_driving --db "$work/training.sqlite" audit --scenario evidence-lock
python3 -B -m unittest discover -s tests -v
```

以下命令均接在 `python3 -B -m pile_driving --db PATH` 后。

| 命令 | 参数和用途 |
| --- | --- |
| `init` | 建表 |
| `seed` | `--file FILE`，登记一个种子对象或对象数组。示例见 `fixtures/seeds.json` |
| `demo` | `--case all` 或 `cross-layer`、`refusal`、`evidence`、`hammer-bench`、`soil-bench`、`joint-bench` |
| `audit` | `--scenario ID`，从种子与已提交事实重算，定位首个不同的表和实体 |
| `hammer hit` | `--file FILE`，锤台具名做功 |
| `hammer replace` | `--file FILE`，锤台或联合场景换垫 |
| `soil advance` / `soil retry` | `--file FILE`，土台普通冲击或试击 |
| `soil wait` | `--file FILE`，土台或联合场景休止 |
| `joint impact` | `--file FILE`，接头台架冲击 |
| `joint replace` / `joint sample` | `--file FILE`，接头台架或联合场景换接头、录读数 |
| `drive hit` / `drive retry` | `--file FILE`，联合场景普通冲击或试击 |
| `drive open` / `drive witness` / `drive seal` | `--file FILE`，补录单开单、同分钟见证、结单入账 |
| `hammer show` / `soil show` / `joint show` / `drive show` | `--scenario ID [--sequence N]`，查看领域账簿和投影。`0` 表示种入时 |
| `reconcile query` | `--scenario ID [--sequence N] [--policy entries\|capacity]`，查待补录单的解释、可确认分录和建议问题 |
| `reconcile forecast` | `--file FILE`，按现有解释预测下一击的终深与损伤，不写入 |
| `joint assess` | `--scenario ID [--sequence N] [--at MIN]`，复核证据并输出逐项检查 |

`--file -` 从标准输入读取。写请求统一携带 `scenario_id`、`request_id`、`expected_version`、`minute`、`fact_id`。以下命令先种入配置，再办理首击。

```sh
python3 -B -m pile_driving --db "$work/manual.sqlite" init
python3 -B -m pile_driving --db "$work/manual.sqlite" seed --file fixtures/seeds.json
python3 -B -m pile_driving --db "$work/manual.sqlite" drive hit --file - <<'JSON'
{"scenario_id":"cross-10","request_id":"r1","expected_version":0,"minute":0,"fact_id":"f1","Eset":"12"}
JSON
```

| 写命令 | 额外 JSON 字段 |
| --- | --- |
| `hammer hit` | `Eset`, `W`, `source_id` |
| `hammer replace` | `generation`, `new_id` |
| `soil advance` | `B`, `source_id` |
| `soil retry` | `B`, `source_id`, `generation` |
| `soil wait` | `generation`, `from_minute` |
| `joint impact` | `B`, `Er`, `source_id` |
| `joint replace` | `generation`, `new_id`, `inspection`。检查对象示例 `{"id":"check-1","source_id":"synthetic-inspection","passed":true,"generation":1,"new_id":"joint-2"}` |
| `joint sample` | `reading_id`, `sample_minute`, `F`, `generation`, `Ptest`, `s`, `previous_id`。同一 F 的首笔前序为 `null` |
| `drive hit` / `drive retry` | `Eset`。试击另填土停打 `generation` |
| `drive open` | `hits`、`depth`、`policy`。`hits` 为 1–8 笔 `{"fact_id","minute","Eset"}`，分钟须按非降序；`depth` 可为 `null`，也可为当时已能解释的整数终深；`policy` 为 `capacity`（默认）或 `entries` |
| `drive witness` | `hit_id`, `relation`（`before`/`after`）, `other_id`。两笔须在同一分钟 |
| `drive seal` | `depth`。开单已报深度时可不填；深度须与全部见证一致，且逐击账完全一致才入账 |
| `reconcile forecast` | `scenario_id`, `minute`, `Eset`。只读预测，不占事实号 |

补录单接在联合场景当前已提交的实绩之后，待补录期间只收 `drive witness`、`drive seal` 和只读查询；普通 `drive hit`/`retry` 及换垫、休止、换接头、录读数一律被 `RECONCILIATION_PENDING` 挡住，直到结单。`reconcile query` 同时列出：仍可能的次序与终深、逐笔可复核的已确认分录、每种次序按该终深算出的理论静载容量 `C` 与 `Q`、已经排除的次序，以及建议的下一问。容量达线只是理论静载容量，`static_test` 始终为 `NOT_PERFORMED`，不代表已通过静测。`policy=capacity` 先优先问无论怎么答都能判明是否达线的问题，再比较可确认分录数；`policy=entries` 先优先最大化两种答复下至少可确认的分录数。没有分歧的同分钟配对不再提问。结单按一条与全部见证一致、且逐击分录完全相同的次序重放，四个原始 `fact_id` 和两个实打分钟原样入账，补录日只记在结单回执上。故障中断回滚整笔结单，待补录单保持不变；重开账簿后同键或换请求键重送结单都返回原回执。

种子登记 `scenario_id`、`mode`、`source_id`、`minute`。按模式填写 `hammer` 与 `pad_id`、`soil` 与连续 `layers` 和初深 `z`、`joint` 与 `joint_id` 和 `pile_id`。接头台架可选配 `layers` 和 `z`，用于静测。联合场景包含全部三组配置。种子配置及已用代次 ID 随场景保留。

## 单位、计算与状态

深度、压缩、贯入与沉降采用 mm。深度和单击位移为整数，深度范围 0–10000。时间是 0–1000000 min 的整数。同一分钟以数据库提交序号排序。能量为 J，阻力与静载为 N，`1 N·mm = 1/1000 J`。应力为 MPa，损伤为同量纲教学刻度。数值可输入 JSON 整数、十进制字符串或分数字符串。有理输入约分后分母至多 `10^6`，通常数值上限 `10^9`。结果采用整数或约分字符串。

- **锤垫** `READY → SPENT → RETIRED`。用击前磨耗计算 `K=K0+w×k`、`Ein=η×Eset`、`x=min(xmax,⌊Ein/K⌋)`、`P=K×x`、`B=Ein−P`。负载做功 `W` 后，`U=B−W`、`Er=ρ×U`。单击能量按效率损失、垫耗、做功、反弹及余项结清。物理击次含零贯入都使磨耗加一，到 `L` 报废。换垫建立新 `READY` 代次。
- **土层** `RUN → HOLD → RUN`，从 `RUN` 或有效试击的 `HOLD` 到底则转 `END`。冻结各层 `R=R0+a`，每层走 `min(层底−当前位置,⌊1000b/R⌋)` mm，扣 `R×距离/1000` J。实际进入的层击末清零恢复量。连续 `N_stop` 击少于 `n_min` 触发停打。只有显式登记的休止计入 `Rmin`，且按 `a'=min(H,a+g×休止分钟)` 增阻。试击不足保留已经发生的贯入，并从该击重新累计休止。
- **接头** `HEALTHY → LOCKED → RETIRED`。`σ=αB+βEr`，每击累计 `max(0,σ−Ssoft)`。`σ>Shard` 或 `d≥Dlimit` 锁闭下次冲击，双因可并存。通过绑定代次及新 ID 的检查后建立健康新接头。
- **证据** `C=Σq×max(0,min(z,层底)−层顶)`。每击和每次接头更换推进 `F`。最新同戳读数作为候选，即使补测失败也会替换之前的候选。有效窗为 `[sample_minute,sample_minute+T)`。历史复核使用截止序号可见的读数及当时训练分钟。

## 返回值和恢复

退出码 `0` 为正常响应或物理击次已完成后触发停打，`2` 为业务拒绝或审计定位差异，`3` 为输入或冲突，`4` 为存储故障。资格查询以 `status` 和 `reason` 表明结论。按 `JOINT_LOCKED`、`CAPACITY_LOW`、`NO_SAMPLE`、`STALE_SAMPLE`、`SAMPLE_EXPIRED`、`TEST_LOAD_LOW`、`SETTLEMENT_HIGH` 的顺序判断，全部通过为 `QUALIFIED`。

- 锤垫门槛为 `PAD_SPENT`、`PAD_NOT_SPENT`、`PAD_GENERATION`、`PAD_ID_USED`、`WORK_EXCEEDS_BUDGET`。
- 土层门槛为 `PROFILE_END`、`SOIL_HELD`、`SOIL_NOT_HELD`、`HOLD_GENERATION`、`REST_TOO_SHORT`、`REST_INTERVAL`。
- 接头门槛为 `JOINT_LOCKED`、`JOINT_NOT_LOCKED`、`JOINT_GENERATION`、`JOINT_ID_USED`、`INSPECTION_USED`、`INSPECTION_FAILED`、`REBOUND_EXCEEDS_BUDGET`。冲击锁因是 `PEAK`、`CUMULATIVE`。
- 证据写入门槛为 `READING_ID_USED`、`SAMPLE_MINUTE`、`STALE_STAMP`、`SAMPLE_PREDECESSOR`。版本及身份冲突为 `VERSION_CONFLICT`、`REQUEST_CONFLICT`、`FACT_CONFLICT`、`SEED_CONFLICT`。倒退时间为 `TIME_REVERSED` 或 `ASSESS_TIME_REVERSED`。
- 补录门槛为 `RECONCILIATION_PENDING`、`NO_PENDING`、`SHEET_HITS`、`SHEET_HIT_USED`、`SHEET_MINUTE_ORDER`、`SHEET_MINUTE`、`SHEET_ID_USED`、`SHEET_POLICY`、`SHEET_DEPTH_REQUIRED`、`SHEET_DEPTH_CHANGED`、`SHEET_DEPTH_CONFLICT`、`DEPTH_UNEXPLAINED`、`SHEET_WITNESS_MINUTE`、`SHEET_WITNESS_INVALID`、`SHEET_WITNESS_USED`、`SHEET_AMBIGUOUS`。见证自相矛盾或与封单深度不相容时整笔被拒，已有见证与正式账不变。

版本从 0 开始，每个新接受事实加一；补录开单、见证、结单各算一个事实，`reconcile forecast` 为只读预测不计版本。同请求相同规范载荷返回原响应，同事实可换请求键重放。业务拒绝保留请求响应，恢复条件后用新请求键重办。存储异常回滚整笔请求，可以用原键重试。写入采用 `BEGIN IMMEDIATE`，查询读同一事务快照。演示的静测查询绑定对应步骤的提交序号，同库重跑时可重现当时视图。

## 手算和台架入口

1. `demo --case cross-layer`。首击 12 J，垫耗 2 J，两层分别做功 6 J 和 3 J，至 4 mm，反弹 1 J，应力 12 MPa。寿命 10 的第二击垫耗 3 J，至 7 mm，应力 9 MPa。寿命 1 的分支第二击被拒，换垫后至 7 mm，应力 12 MPa。
2. `demo --case refusal`。8 J 正常贯入 2 mm。两击 4 J 均为零贯入，应力 6 与 3 MPa。休止一分钟恢复 500 N 尚不能试击，第二分钟达到 1000 N。10 J 试击以 4000 N 贯入 1 mm、做功 4 J、反弹 2 J、应力 10 MPa，复打后清除该层恢复量并再进 2 mm。7 J 失败试击零贯入、反弹 3 J，已积恢复量保留。
3. `demo --case evidence`。初深 3 mm，容量 6 N。正常冲击至 6 mm、容量 12 N，旧样本失效。补测后在第 4 分钟有效、第 5 分钟到期。两次 12 MPa 冲击的分支累计 4 点损伤，至 9 mm，容量 18 N，仍因锁闭失败。合法更换将 F 提到 3。2 mm 沉降读数失败，引用该读数并以 1 mm 补测后重新合格。

独立入口 `demo --case hammer-bench` 检查超预算、垫寿命等值及换垫。`demo --case soil-bench` 检查精确到界、余能不足、到剖面底及低贯入试击。`demo --case joint-bench` 检查健康冲击、超过峰值、等于峰值、累计锁闭、检查失败与静测不足载。`fixtures/actions.json` 提供每一步的请求载荷和预期退出码。

## 补录训练单

`tests/test_drive_reconciliation.py` 用一张教学单核对补录：初深 0，土到 40 mm，阻力 1000 N，每毫米 1 N 静载容量，无恢复量；`n_min=1`、连续三击低贯入停打；锤垫 `K0=2`、每击 `k=1`、`xmax=1`、`L=10`、`η=ρ=1`；接头 `α=β=1`、`Ssoft=0`、`Shard=Dlimit=100`。第 0 分钟 A=2 J、B=8 J，第 1 分钟 C=4 J、D=10 J。无见证时 ABCD/A BDC/BACD/BADC 四序终深分别为 10、15、13、18 mm；`Q=14 N` 下按 `policy=capacity` 建议先问 C、D 先后（C 前只剩 10、13 mm 未达线，D 前只剩 15、18 mm 达线），按 `policy=entries` 建议先问 A、B 先后（任一答复都确认前两笔分录）。收到 B 在 A 之前的见证后只剩 13、18 mm，B 记 6 mm、A 记 8 mm；封单报 15 mm 判 `SHEET_DEPTH_CONFLICT`，报 18 mm 按 B、A、D、C 入账；随后第 2 分钟 8 J 续进至 20 mm，接头累计损伤 20。峰值限改为 5 MPa 时 B 先于 A 或 D 先于 C 都会以 6 MPa 锁闭后续击次，只剩 ABCD 一序。

后续边界为多锤串联冲击、温变锤垫热记忆、斜桩横向耦合、贯入中的孔压渗流、桩群相邻扰动、应力波传感反演、分级维持荷载的蠕变试验、既有桩拔除与地层回填。
