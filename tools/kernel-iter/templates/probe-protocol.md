# 探针协议与实现模板（Probe Protocol）

## 目标

一个独立进程（探针）加载一次真实输入，按 ABBA（base1 → 候选若干 → 候选若干 → base2 或交错）执行基线与候选内核，逐字节比对输出，打印协议行供统计与筛选。

## 必须打印的字段

```text
KI v=<visit_id> L=<layer> P=<proj> arm=<arm_name> us=<median_us> lo=<min> hi=<max> \
   p10=<p10> p90=<p90> exact=<0|1> role=<base1|base2|cand>
```

- `visit`：真实输入样本编号；`P`：投影/算子名（如 down/up/gate/qkv）；`L`：层号可填 0。
- `us`：单次调用（或内核自身）中位耗时；`lo/hi`：min/max；`p10/p90`：低/高分位。
- `exact`：候选输出与基线 memcmp（或同参数逐位）是否一致；基线自身可为 1。
- `role`：`base1`/`base2` 为 ABBA 前后两次基线（用于估计漂移与稳定性），候选为 `cand`。
- 配对样本行（慢筛判胜必需，用于符号检验；缺失时该候选会进入 `leaning` 待复测，不会被判 `passed`）：

```text
KI_PAIR v=<visit_id> L=<layer> P=<proj> arm=<arm_name> b=<base_us> c=<cand_us>
```

- 可选汇总行（记录抢占/停顿，便于噪声判定）：

```text
#KISUM visits=<n> measured=<n> total_ms=<ms> preempt=<0..1>
```

## 伪代码

```cpp
load_model_and_weights();
build_real_inputs(visit_set);       // 真实形状/真实路由/真实分布，不要只用随机矩阵
for (visit : visit_set) {
  for (cand : candidates) {
    // 预热
    run_kernel(BASE, visit); run_kernel(CAND, visit);
    // ABBA 交错：base1, cand, cand, base2
    auto b1 = time_kernel(BASE, visit, flush=false);
    auto x1 = run_and_time(CAND, visit);
    auto x2 = run_and_time(CAND, visit);
    auto b2 = time_kernel(BASE, visit, flush=false);
    // 逐字节比较：候选输出 vs 基线参考
    bool exact = memcmp(ref_out, cand_out, out_bytes) == 0;
    emit_row(visit, arm, summary_stats(x1, x2), exact, role="cand");
    emit_row(visit, "base", summary_stats(b1, b2), true, role="base1/2");
  }
}
emit_summary(total_ms, preempt_frac);
```

## 计时与防坑

- 每个时间点用多次重复的分布（中位 + p10/p90 + min/max），不要只报单次最快值。
- 候选与基线使用同一 flush/L2 清理策略、同一 stream 同步点；同调用重复两次确认确定性。
- 先跑 `--plan-only` 检查编译与参数；无 GPU 时用 stub 验证协议输出格式。
- 四守卫：0xFF 毒化输入、未写入/NaN 检测、同调用重复确定性、ulp 级正控。
- 不要让长驻线上服务参与测量；超时/抢占尖峰记录到 preempt，超过阈值标 NOISY/暂停。
- 逐位比较只证明同路径等价；交付前仍要做引擎级正确性与质量门。

## 适配到新引擎

1. 把 `config.example.json` 中的 `probe_exe` 和 `probe_args` 替换为你的探针路径与命令行模板，并保留占位符 `{visit_file}`、`{proj}`、`{base}`、`{cands}`、`{reps}`、`{warmup}`、`{batch}`。
2. 探针的 `--base` 与 `--cands` 按名字选择内核变体；候选集合由你的生成器/注册表提供。
3. 真实 visit 集来自实际模型路由/请求分布；不同并发/负载可各存一个 visit 文件。
4. 将 `protocol.*_regex` 改成你的输出格式（必须包含同名命名分组），或直接复用上面命令格式。
