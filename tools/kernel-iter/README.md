# kernel-iter：内核算子快速迭代工装

一套 **引擎无关的框架模板**，用于把一个内核的 20–30 个候选变体与基线在同一进程里交替测量、逐字节比对、快慢两级筛，并把每轮判据写入台账。

> 本目录只保留通用部分（协议、配置、统计与筛选脚本）。原案例里与具体引擎/模型耦合的探针与候选生成器不作为通用工具分发，只把接口与经验写在文档里；你需要按自己的引擎实现一个探针（见 `templates/probe-protocol.md`）。

## 工作流

```
candidate generator → emit .inc/TU → parallel build (TU cache) + link once
→ probe (multi-arm, ABBA, byte-exact memcmp, real routing visits)
→ fast screen (eliminate only) → slow screen (robust win) → ledger / pool
→ champion 回到引擎做真实路径与质量验收
```

## 文件

| 文件 | 作用 |
|---|---|
| `config.example.json` | 可执行文件、参数、协议正则、阈值示例 |
| `measure.py` | 运行探针、解析协议行、按 visit 聚合中位比值/逐位/稳健胜/符号率 |
| `screen.py` | 快筛与慢筛规则（纯函数，也支持 CLI 读取 measure JSON） |
| `loop.py` | 一轮快筛→慢筛→ledger 的编排骨架 |
| `templates/probe-protocol.md` | 探针输出协议与伪代码 |
| `templates/candidate-space.md` | 常见可搜索维度（寄存器、tile、预取、合并等） |

## 快速开始

1. 复制 `config.example.json` 为 `config.json`，修改：
   - `probe_exe` 与 `probe_args`：探针可执行文件路径模板与命令行参数（用 `{visit_file}` `{proj}` `{base}` `{cands}` `{reps}` `{warmup}` `{batch}` 占位符）；
   - `protocol.row_regex` / `pair_regex` / `summary_regex`：匹配你探针的输出；
   - `thresholds`：快筛阈值、稳健胜次数、噪声阈值。
2. 按 `templates/probe-protocol.md` 实现探针：一次加载、多臂交替（ABBA）、真实输入 visit 集、逐字节比对、输出统计行。
3. 生成候选并编译（并行 shard + 探针 TU 源哈希缓存 + 一次链接）。
4. 运行一轮：

```bash
python measure.py --config config.json --batch batch_01 \
  --visit-file routes/visits_c1.txt --proj down --stage fast --reps 3 --warmup 2 \
  --out rounds/round_001_fast.json
python screen.py --input rounds/round_001_fast.json --stage fast
# 取 fast 通过臂后，做慢筛：
python measure.py --config config.json --batch batch_01 \
  --visit-file routes/visits_c1_full.txt --proj down --stage slow --reps 7 --warmup 2 \
  --cands armA,armB --out rounds/round_001_slow.json
python screen.py --input rounds/round_001_slow.json --stage slow
```

或用 `loop.py` 串起快筛与慢筛：

```bash
python loop.py --config config.json --batch batch_01 \
  --visit-fast routes/visits_c1.txt --visit-slow routes/visits_c1_full.txt \
  --proj down --round 1
```

## 探针协议（默认示例）

每臂每 visit 输出一行，字段可配置正则：

```
KI v=<visit> L=<layer> P=<proj> arm=<name> us=<median> lo=<min> hi=<max> \
   p10=<p10> p90=<p90> exact=<0|1> role=<base1|base2|cand>
```

配对样本行（慢筛判胜需要；缺失配对数据的候选会进入 `leaning` 待复测，不会 `passed`）：

```
KI_PAIR v=<visit> L=<layer> P=<proj> arm=<name> b=<base_us> c=<cand_us>
```

可选汇总行：

```
#KISUM visits=<n> measured=<n> total_ms=<ms> preempt=<0..1>
```

- `role=base1` 与 `role=base2` 是 ABBA 的前后两次基线；聚合时取两者均值作为基线，并用两次的 p10 漂移判定该 visit 是否稳定（默认容忍 2%）。
- `lo/hi` 为 min/max，`p10/p90` 为低/高分位；稳健胜判定用 `p90 < base_p10`（避免被抢占尖峰影响）。
- `exact` 为逐字节一致（1/0）；任一 visit 为 0 即淘汰。

## 三杠杆与案例实测

| 杠杆 | 说明 | 案例效果 |
|---|---|---|
| 单进程多臂 | 探针只加载一次权重/路由，多臂交替 | setup ≈ 7.5× |
| 并行预编译 + TU 缓存 | shard 并行 nvcc，主 TU 源哈希缓存，一次链接 | `-j6` ≈ 4.2×（6 shard 34.8 s → 8.3 s） |
| 快慢两级筛 | 快筛只淘汰，慢筛大样本 | ≈ 32×（快筛 ~13 ms/候选） |

案例耗时对比：全量引擎编译 25–30 分钟；单 TU 增量 7 目标/28 s；探针单批编译 10–12 s + 链接 1.6 s；单轮 20 候选 25–45 s；47 轮 ≈21 分钟 ≈2,170 候选/小时；单候选等效 ~1.5 s（对全量约 1000×，对单 TU 约 12–22×）。

## 判据纪律

- **逐位是硬门**：不一致立即丢弃；不能放宽成 allclose。逐位只在同输入/同路径/同舍入下成立，发货仍需引擎级验证。
- **快筛只淘汰**：默认 `fast_max_ratio=1.02`，稳定 visit 数 <3 或非逐位 → 丢弃。
- **慢筛三分支**：
  - **failed（硬淘汰）**：任一 visit 非逐位一致；稳定 visit 数 <3；中位比值缺失或 ≥1.0。
  - **leaning（待复测，`suspect=true`）**：逐位一致、稳定且中位比值 <1，但满足任一软条件：稳健胜不足 3；配对数据缺失（`no_pair_data`）；配对符号胜率 <0.55（`sign_near_half`）。待复测不是通过，调用方不得落地。
  - **passed（通过）**：逐位全同 + 稳定 visit 数 ≥3 + 中位比值 <1 + 至少 3 个 visit 稳健胜（p90 候选 < p10 基线）+ 配对符号率 ≥0.55。
- **统计范围**：中位比值、稳健胜场、配对符号率只统计稳定 visit；不稳定 visit 保留在 `visits` 明细与顶层 `unstable` 列表，不参与判定。
- **噪声**：preempt/stall >10% 标 NOISY，>20% 标 PAUSE。**PAUSE 优先于任何判定**：快筛或慢筛出现 PAUSE，`loop.py` 均返回退出码 2、写入台账 `paused: true`，并把 `slow.passed` 置空。单次尖峰不应让 visit 变“不稳定”（用 p10 漂移判断水平变化）。
- **四守卫**：0xFF 毒化输入；未写入/NaN 检查；同调用重复确定性；ulp 级正控。
- **正负控**：每次搜索都应有正控（预期稳定胜）和负控（克隆/同内核预期不显著）；案例正控 robust 43/44、符号 1.00；负控 0/88、符号 0.48–0.53。
- **退出码约定**：`screen.py` 退出码 0 仅表示筛选脚本执行成功，判定结果以 JSON（`keep` / `passed` / `leaning` / `failed`）为准；`loop.py` 退出码 0 表示本轮正常完成（仍须看 JSON），2 表示 PAUSE（噪声过高，结果不可用，须重测）。
- **不让被测服务参与 profiling**：长驻服务可能触发系统超时/驱动恢复；用独立短探针。

## 移植到你的引擎

1. 按 `templates/probe-protocol.md` 写探针：
   - 构造真实输入（真实权重形状/路由分布/实际数据），不要只测合成随机输入；
   - 加载一次，多臂 ABBA 交替；
   - 每个候选输出与基线 memcmp，打印一行协议；
   - 记录 flush 策略、warmup 次数与各 visit 汇总。
2. 把构建命令参数化到 `config.json` 或环境变量/CLI（引擎根、CUDA 根、架构、源文件/静态库路径、并行 shard 数）。不要在脚本里写死机器相关的绝对路径。
3. 候选生成器根据目标内核的参数空间改写；每次变异先过编译和 `--plan-only` 演练。
4. 用一个小批次（smoke）验证：正控能赢、负控被拒、逐位计数正确、stall 记录生效。
5. 通过 `loop.py` 跑轮次并维护 ledger；冠军再回到引擎做端到端 A/B、质量门与回归。

## 案例结果（供对照）

- 一阶段：候选冠军 `c4r_4w_mb0_t0_pf2_sk1152_h1_s1`，c1 均值 45.06 µs vs 基线 hs 48.13 µs（轮内 −5.00%，相对 hs −5.38%）；c8 97.79 vs 101.4 µs（−4.84% / −4.69%）；逐位 44/44；稳健胜 c1 27–30/44、c8 38–40/44；寄存器 96。
- 二阶段（同一工装换车型）：c1 −2.71%、c8 −2.15%，逐位 44/44；稳健胜 8/37 与 9/44；符号率 0.87/0.88；preempt 3.1–7.7%。
- 累计：931 个内核版本 / 65 轮；用于 MoE up/down、Q8_0 shared expert、BF16 GEMV 等内核的调优。
