---
name: host-memory-tiering
description: 受限显存下的主机内存分层：KV 进内存（pinned host KV tier）与专家进内存（host experts + VRAM 专家缓存 + CPU 线程 + chunk 工作区压缩）。适用于小显存 GPU、长上下文 KV 不足、MoE 专家放不下等场景；当用户提到“小卡适配”“KV 放内存”“专家缓存”“expert cache”“pinned host”“8/12/16 GB 显存预算”时使用。
---

# 主机内存分层：KV 进内存 + 专家进内存

## 何时用 / 不适用

- **用**：显存放不下“权重 + KV + 专家”，但系统内存充足；需要让小显存卡也能跑长上下文或大 MoE；单流/低并发（c1/c2）长上下文优化。
- **不适用**：高并发（c8）下 KV 读需求超过 PCIe 有效带宽；短 prompt 场景 KV 分层反而拖慢；系统内存/CPU 带宽本身不够或与其他任务争抢时。
- 两件事可独立启用，也可组合；共用同一套显存预算方法。

## 一、KV 进内存（pinned host KV tier）

**做法**：显卡上保留部分 KV 位置（热块/固定比例），其余 KV 放在 pinned host 内存；按注意力块索引按需取回。目标是让设备上的 KV 块池更小、更连续，减少容量压力。

**收益与边界（案例实测，参考实现 `--kv-resident`）**：

| 项目 | 结果 | 说明 |
|---|---|---|
| 131K NIAH 稳态 decode | 175.4 → 191.7 tok/s（**+9.3%**） | 75% 位置驻留，130,059-token prompt + 182 token 输出，同内容哈希 |
| 262K 容量 | 省 **1.16 GiB** 显存 | 全 VRAM 29,416 → 28,256 MiB（−1,160 MiB） |
| 1M host KV 体积 | rk4v4 约 **5.5 GiB**（bf16 约 20 GiB） | 结合 4-bit KV 量化（推算/与 host 实测 5,600 MiB 一致） |
| 短 prompt（91 token） | 315.7 → 274.1 tok/s（**−13%**） | 不服务短上下文 |
| c8 并发 | 不适用 | 读需求约 55 GB/s，超过 PCIe 有效 14.6–15.8 GB/s |

**为什么长上下文能快**：只服务长上下文时，设备块池缩小/更连续，注意力选块与驻留行为更好；本质是“容量换速度”的折中，不是通用加速。高并发读量按 QSA 选块计算会超过 PCIe 带宽，因此只面向 c1/c2 长上下文。详见 `references/kv-resident.md`。

## 二、专家进内存（Host Experts + Expert Cache）

**做法**：MoE 的冷专家权重放主机内存，显存只缓存热专家（按路由访问频率的 LRU/槽位缓存）；miss 由 CPU 侧工作线程（或 CPU 推理路径）接住；prefill chunk 调小以压缩临时 workspace，把省出的显存让给专家缓存。

**主杠杆与案例数据（同一套参数扫描）**：

| 专家缓存 | 8K decode（案例） |
|---:|---:|
| 0 GiB | 32.4 tok/s |
| 2 GiB | 110.5 tok/s |
| 4 GiB | 192.1 tok/s |
| 6 GiB | 235.0 tok/s（×7.3） |

- 专家缓存容量是主要杠杆：命中率提升直接放大 decode；经验模型“命中 +1 个百分点 ≈ decode +2.1%”（案例拟合，量级用于排序，需按模型复测）。
- **chunk 压缩**：chunk 128 比 512 省约 1.4 GiB workspace，是小显存卡能塞下 1 GiB 级缓存的关键；prefill 可能略慢，需要一起测。
- **CPU 线程**：4 / 6 / 8 线程对应 55.6 / 57.4 / 51.1 tok/s（案例），6 线程最优——线程过多会争抢内存带宽/CPU 资源。
- 质量：host 执行与设备路径应保持确定性；对拍输出与基线一致。

详见 `references/expert-residency.md`。

## 小卡实测结果（案例，口径与发布材料一致）

| 显存预算 | 配置（32K 上下文，chunk128） | 整卡占用 | decode |
|---|---|---:|---:|
| **8 GB** | 专家缓存 1,024 MiB | 7,265 MiB | **100.4 tok/s** |
| **12 GB** | 专家缓存 5,120 MiB | 11,352 MiB | **263.0 tok/s** |
| **16 GB** | 专家缓存 8,192 MiB | 14,394 MiB | **366.2 tok/s** |

口径说明：
- 8/12/16 GB 是在同一张 32GB 卡上按**显存预算配置**模拟的档位（非实体小卡）；包含桌面/后台占用，整卡口径。
- 默认“8K 全显存”配方（约 400 tok/s）未改；小卡档是额外配置。
- 补充数据（不上主图）：8 GB + 1M 容量模式可启动（6,602 MiB），短 prompt decode 33.8 tok/s、prefill 101.6 tok/s（1M 长上下文与质量未测）；更极限的 6 GB 预算点（16K/chunk128/无专家缓存）整卡 6,135 MiB、32.9 tok/s，仅作边界参考。
- 证据级别：8/12/16 GB 为实测但属“模拟显存档”；不要当成实体小卡的保证值。

## 显存预算方法（先算再做）

1. **列账单**：常驻权重 + 专家缓存 + KV（每 token 字节 × 上下文）+ workspace（随 chunk 变化）+ 运行时 + 桌面/驱动余量。
2. **定目标**：给定显存红线（如整卡 N MiB），先确定必须装下的项；把余量分配给专家缓存（主收益）或 KV 驻留。
3. **砍大头**：降低 prefill chunk（省 workspace）、关闭无关功能（vision/前缀缓存/embedding 驻留视需求）、按需降 KV 精度（如 4-bit KV）。
4. **扫参数矩阵**：上下文 × chunk × 专家缓存 × CPU 线程；同时测 decode、prefill 与峰值显存。
5. **守边界**：不越显存红线；短 prompt/高并发下分别验证是否回退；记录整卡口径。
模板与公式见 `references/vram-budget.md` 与 `templates/vram-budget.md`。

## 常见坑

- 以为“缓存越大越好”而忽略显存悬崖：缓存挤掉 KV/workspace 会触发换页甚至 OOM。
- 把 8K chunk1024 的成本曲线当成能塞进 8 GB 卡的现实配置（二者不同）。
- 只看 decode 不看 prefill：chunk 变小/专家走 CPU 会影响 prefill；两边都报。
- 忽略 CPU 核数与内存带宽：CPU 专家 miss 需要算力与内存带宽，线程不是越多越好。
- 把短 prompt、c8 的负收益略去；KV 分层/专家缓存都不是普适加速。
- 把模拟显存档宣传成实体小卡实测；口径必须标注。

## 参考

- `references/kv-resident.md`：KV 分层机制、带宽账、测法与边界
- `references/expert-residency.md`：专家缓存、CPU 线程、chunk 参数与数据
- `references/vram-budget.md`：显存预算公式、扫描矩阵与模板
- 相关：`skills/inference-tuning-playbook/`、`skills/rk4v4-kv-quantization/`
