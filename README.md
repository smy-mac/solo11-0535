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
| `drive open` | `--file FILE`，锤垫周转台账开单核单（可选，仅 `pad_pool` 种子启用） |
| `hammer show` / `soil show` / `joint show` / `drive show` | `--scenario ID [--sequence N]`，查看领域账簿和投影。`0` 表示种入时 |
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
| `drive open` | `batch_id`, `orders`。每张工单含 `order_id`、`Eset`、`pmin`、`smax`，一批 1–6 张。池式 `drive hit` 携带 `batch_id`、`order_id`，不再带 `Eset` |

种子登记 `scenario_id`、`mode`、`source_id`、`minute`。按模式填写 `hammer` 与 `pad_id`、`soil` 与连续 `layers` 和初深 `z`、`joint` 与 `joint_id` 和 `pile_id`。联合场景可用 `pad_pool`（对象数组，每项 `pad_id` 与期初 `w`）替代 `pad_id` 启用锤垫周转台账。接头台架可选配 `layers` 和 `z`，用于静测。种子配置及已用代次 ID 随场景保留。

## 单位、计算与状态

深度、压缩、贯入与沉降采用 mm。深度和单击位移为整数，深度范围 0–10000。时间是 0–1000000 min 的整数。同一分钟以数据库提交序号排序。能量为 J，阻力与静载为 N，`1 N·mm = 1/1000 J`。应力为 MPa，损伤为同量纲教学刻度。数值可输入 JSON 整数、十进制字符串或分数字符串。有理输入约分后分母至多 `10^6`，通常数值上限 `10^9`。结果采用整数或约分字符串。

- **锤垫** `READY → SPENT → RETIRED`。用击前磨耗计算 `K=K0+w×k`、`Ein=η×Eset`、`x=min(xmax,⌊Ein/K⌋)`、`P=K×x`、`B=Ein−P`。负载做功 `W` 后，`U=B−W`、`Er=ρ×U`。单击能量按效率损失、垫耗、做功、反弹及余项结清。物理击次含零贯入都使磨耗加一，到 `L` 报废。换垫建立新 `READY` 代次。
- **土层** `RUN → HOLD → RUN`，从 `RUN` 或有效试击的 `HOLD` 到底则转 `END`。冻结各层 `R=R0+a`，每层走 `min(层底−当前位置,⌊1000b/R⌋)` mm，扣 `R×距离/1000` J。实际进入的层击末清零恢复量。连续 `N_stop` 击少于 `n_min` 触发停打。只有显式登记的休止计入 `Rmin`，且按 `a'=min(H,a+g×休止分钟)` 增阻。试击不足保留已经发生的贯入，并从该击重新累计休止。
- **接头** `HEALTHY → LOCKED → RETIRED`。`σ=αB+βEr`，每击累计 `max(0,σ−Ssoft)`。`σ>Shard` 或 `d≥Dlimit` 锁闭下次冲击，双因可并存。通过绑定代次及新 ID 的检查后建立健康新接头。
- **证据** `C=Σq×max(0,min(z,层底)−层顶)`。每击和每次接头更换推进 `F`。最新同戳读数作为候选，即使补测失败也会替换之前的候选。有效窗为 `[sample_minute,sample_minute+T)`。历史复核使用截止序号可见的读数及当时训练分钟。

## 锤垫周转台账（可选）

联合种子用 `pad_pool` 替代单个 `pad_id` 时启用周转台账：登记至多三块垫的实物编号与期初已用击数（均须小于寿命 `L`），一台模拟桩共用一套锤垫参数。启用后普通击进、换垫、休止、试击等会改变模拟桩物理状态的手续一律停办，只能走 `drive open` 与池式 `drive hit`。

- **开单核单** `drive open`。一批至多六张具名工单，每张规定一击的 `Eset`、最低贯入 `pmin`、最高应力 `smax`，边界值可取。开单不消耗垫、不预写击次。台账在内存仿真投影上沿完整状态做对抗式结算：只有任意工单先叫、且任选一块能满足本击的垫后，全部余单仍能按任意先后兑现，才承诺整批。本击合格要求贯入达标、应力不超限，且土台保持 `RUN`、接头保持 `HEALTHY`。拒绝返回 `POOL_BATCH_NOT_FEASIBLE`，`details.blockers` 逐单逐垫给出 `unusable_now`（本击就不合格）或 `blocks_remaining`（附被堵死的后续工单号），且垫与桩况保持期初状态。
- **领垫实打** 池式 `drive hit` 携带 `batch_id` 与 `order_id`，台账用工单设定量选垫并实打。每办成一张，即使贯入为零，所用垫也加一击；有寿命回库存，到寿命留 `SPENT` 报废账。实击、垫磨耗与工单销账在同一事务生效，存储故障整体回滚。在所有仍能兑现原承诺的垫中按 `most_worn_first` 规则领垫（磨耗最高优先、同磨耗按编号），把全新垫的高能量本领取留给后续；响应 `selection` 给出备选垫、击后库存、报废标记，并用同一仿真引擎实测各可用垫眼下还能接本批哪类工单（`spare_capacity`），接班人可用下一批正式开单核对。
- **查询与恢复** `drive show` 可见 `pool_state`（`IDLE/OPEN/COMPLETE`）、`pool_orders`（余单与销账状态）、`pool_ledger`（每笔实击的事实号与垫编号）。请求重送返回原回执、同事实不重复扣寿命，审计重放覆盖全部台账表。

## 返回值和恢复

退出码 `0` 为正常响应或物理击次已完成后触发停打，`2` 为业务拒绝或审计定位差异，`3` 为输入或冲突，`4` 为存储故障。资格查询以 `status` 和 `reason` 表明结论。按 `JOINT_LOCKED`、`CAPACITY_LOW`、`NO_SAMPLE`、`STALE_SAMPLE`、`SAMPLE_EXPIRED`、`TEST_LOAD_LOW`、`SETTLEMENT_HIGH` 的顺序判断，全部通过为 `QUALIFIED`。

- 锤垫门槛为 `PAD_SPENT`、`PAD_NOT_SPENT`、`PAD_GENERATION`、`PAD_ID_USED`、`WORK_EXCEEDS_BUDGET`。
- 土层门槛为 `PROFILE_END`、`SOIL_HELD`、`SOIL_NOT_HELD`、`HOLD_GENERATION`、`REST_TOO_SHORT`、`REST_INTERVAL`。
- 接头门槛为 `JOINT_LOCKED`、`JOINT_NOT_LOCKED`、`JOINT_GENERATION`、`JOINT_ID_USED`、`INSPECTION_USED`、`INSPECTION_FAILED`、`REBOUND_EXCEEDS_BUDGET`。冲击锁因是 `PEAK`、`CUMULATIVE`。
- 证据写入门槛为 `READING_ID_USED`、`SAMPLE_MINUTE`、`STALE_STAMP`、`SAMPLE_PREDECESSOR`。周转台账门槛为 `POOL_NOT_ENABLED`、`POOL_BATCH_OPEN`、`POOL_BATCH_ID_USED`、`POOL_BATCH_NOT_FEASIBLE`、`POOL_NO_OPEN_BATCH`、`POOL_ORDER_UNKNOWN`、`POOL_ORDER_DONE`、`POOL_NO_PAD`、`POOL_BATCH_LOCKED`；种子与工单校验为 `POOL_MODE`、`POOL_SIZE`、`POOL_PAD_DUPLICATE`、`POOL_PAD_WORN`、`POOL_ORDER_SIZE`、`POOL_ORDER_DUPLICATE`。版本及身份冲突为 `VERSION_CONFLICT`、`REQUEST_CONFLICT`、`FACT_CONFLICT`、`SEED_CONFLICT`。倒退时间为 `TIME_REVERSED` 或 `ASSESS_TIME_REVERSED`。

版本从 0 开始，每个新接受事实加一。同请求相同规范载荷返回原响应，同事实可换请求键重放。业务拒绝保留请求响应，恢复条件后用新请求键重办。存储异常回滚整笔请求，可以用原键重试。写入采用 `BEGIN IMMEDIATE`，查询读同一事务快照。演示的静测查询绑定对应步骤的提交序号，同库重跑时可重现当时视图。

## 手算和台架入口

1. `demo --case cross-layer`。首击 12 J，垫耗 2 J，两层分别做功 6 J 和 3 J，至 4 mm，反弹 1 J，应力 12 MPa。寿命 10 的第二击垫耗 3 J，至 7 mm，应力 9 MPa。寿命 1 的分支第二击被拒，换垫后至 7 mm，应力 12 MPa。
2. `demo --case refusal`。8 J 正常贯入 2 mm。两击 4 J 均为零贯入，应力 6 与 3 MPa。休止一分钟恢复 500 N 尚不能试击，第二分钟达到 1000 N。10 J 试击以 4000 N 贯入 1 mm、做功 4 J、反弹 2 J、应力 10 MPa，复打后清除该层恢复量并再进 2 mm。7 J 失败试击零贯入、反弹 3 J，已积恢复量保留。
3. `demo --case evidence`。初深 3 mm，容量 6 N。正常冲击至 6 mm、容量 12 N，旧样本失效。补测后在第 4 分钟有效、第 5 分钟到期。两次 12 MPa 冲击的分支累计 4 点损伤，至 9 mm，容量 18 N，仍因锁闭失败。合法更换将 F 提到 3。2 mm 沉降读数失败，引用该读数并以 1 mm 补测后重新合格。

独立入口 `demo --case hammer-bench` 检查超预算、垫寿命等值及换垫。`demo --case soil-bench` 检查精确到界、余能不足、到剖面底及低贯入试击。`demo --case joint-bench` 检查健康冲击、超过峰值、等于峰值、累计锁闭、检查失败与静测不足载。`fixtures/actions.json` 提供每一步的请求载荷和预期退出码。

后续边界为多锤串联冲击、温变锤垫热记忆、斜桩横向耦合、贯入中的孔压渗流、桩群相邻扰动、应力波传感反演、分级维持荷载的蠕变试验、既有桩拔除与地层回填。
