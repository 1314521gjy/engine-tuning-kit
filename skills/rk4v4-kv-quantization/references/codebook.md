# Lloyd-Max 4-bit 码表与编解码（rk4v4 参考）

## 1. 重建点（单位 = 64 值分组的 RMS）

对称 16 档（正负各 8 档，无独立零档）：

| 幅值索引 m | 重建值 L_m | INT8 展开码 round(L_m/L_7×127) |
|---:|---:|---:|
| 0 | 0.1284 | 6 |
| 1 | 0.3881 | 18 |
| 2 | 0.6568 | 31 |
| 3 | 0.9424 | 44 |
| 4 | 1.2562 | 58 |
| 5 | 1.6181 | 75 |
| 6 | 2.0690 | 96 |
| 7 | 2.7326 | 127 |

- 负值取负号：INT8 码 ±{6, 18, 31, 44, 58, 75, 96, 127}。
- 4-bit 索引 = 1 位符号 + 3 位幅值（0..7）；`index = (sign_bit << 3) | m`。

## 2. 判定阈值（相邻重建点中点）

| 边界 | 阈值（× 组 RMS） | 含义 |
|---|---:|---|
| T0 | 0.25825 | 0.1284 与 0.3881 之间 |
| T1 | 0.52245 | 0.3881 与 0.6568 之间 |
| T2 | 0.79960 | 0.6568 与 0.9424 之间 |
| T3 | 1.09930 | 0.9424 与 1.2562 之间 |
| T4 | 1.43715 | 1.2562 与 1.6181 之间 |
| T5 | 1.84355 | 1.6181 与 2.0690 之间 |
| T6 | 2.40080 | 2.0690 与 2.7326 之间 |

编码时：对归一化后的 `z`，取 `a = |z|`，找第一个满足 `a <= T_k` 的档位（用有序阈值表和比较，不查浮点区间）；若 `a > T6` 落到最外档 `m=7`。`z == 0` 或极小值落到 `m=0`，符号按确定性规则（例如非负）。

## 3. 编码/反量化伪代码

```text
# ---- K path (per token block, head-dim 256) ----
x = bf16_to_fp32(K_block)                 # 256 values
r = hadamard_normalized(x)                # orthogonal, 1/sqrt(256) scaling (1/16)
for g in groups(z, G=64):
    rms = sqrt(mean(g^2) + eps)
    z = g / rms
    idx[64] = []
    for v in z:
        sign = v < 0
        a = abs(v)
        m = first index where a <= T[m] else 7
        idx.append((sign<<3) | m)
    # 最小二乘 FP16 尺度：拟合原值 g 与查表重建值 q_m * rms 的幅值
    # 常见做法：把 rms 先作为归一化，再拟合 scale（或把两者合并成一个 FP16）
    scale_fp16 = ls_fit_scale(g, idx)
    store(idx, scale_fp16)

# ---- Q rotation at attention ----
Q_rot = hadamard_normalized(Q)             # same orthogonal transform as K
# QK dot in rotated space equals original dot

# ---- attention / dequant ----
for idx, scale in groups(K_quant):
    code_int8 = SIGN[idx] * INT8_MAG[m]   # ±{6,18,31,44,58,75,96,127}
    k_approx = code_int8 * (scale * 127_LUT_FACTOR)
# feed code_int8 into existing INT8 QK kernel, fold scale into output
```

说明：
- 参考实现用 16 级重建点做标量量化，解码展开为 INT8 码后走已有 INT8 注意力核；若你的引擎直接支持 4-bit 反量化，也可直接按 `LUT[m] * rms * scale` 还原，不需要 INT8 中转。
- `ls_fit_scale` 的具体归一化写法（是否把 RMS 与幅值 scale 合并）可按硬件/内核选择；关键是每组一个 FP16 尺度，保证跨组幅值范围被吸收。
- 参考实现分组：K 为 64 值/组，V 为 32 值/组，每值 FP16 尺度开销分别为 0.25 bit 与 0.5 bit，总 4.375 bits/值。

## 4. Hadamard 旋转

- 归一化 Sylvester Hadamard：`H_n = H_1 ⊗ H_{n/2}`，每行/列正交，`H H^T = n I`，缩放 `1/sqrt(n)`（n=256 时 1/16）。
- 若引擎头维不是 256：可选用 `log2(d)` 的 Hadamard（要求 d 为 2 的幂），或按固定块大小分块旋转；核心要求是**正交 + 对 Q/K 使用同一个变换**。
- 旋转不改变内积；量化误差被均匀摊开而不是集中在少数大通道上。

## 5. V 路径（G32 absmax INT4）

```text
for g in groups(V_block, G=32):
    amax = max(abs(g))
    scale = amax / 7                         # 对称 4-bit 整数范围 [-7, 7]
    q = round(g / scale) clamp [-7, 7]
    store(signed_int4[q], scale_fp16)
dequant: v ≈ q * scale
```

- V 不旋转；分组更小（32）以吸收局部幅值变化。
- 也可按引擎能力改成其他分组/码型，但需重新量化和做质量门。

## 6. 边界与故障排查

| 现象 | 可能原因 | 检查 |
|---|---|---|
| PPL 明显变差 | Q 未同步旋转 / 旋转缩放错 / 分组跨头 | 验证 `(RQ)·(RK)` 等价；打印 K 分布和码本直方图 |
| 少数层崩 | 尺度溢出 FP16 / RMS 为 0 | 加 eps；检查极小组；检查 NaN/Inf |
| prefill 变慢很多 | 反量化写回/布局转换未融合 | 把 dequant 融进 attention 读取路径；对齐打包 |
| 解码输出与参考对不上 | 码表索引符号位顺序 / INT8 映射不一致 | 对照上表逐档验证；用单值枚举测试编解码 |
| 长上下文检索变差 | 码本档位与分布不匹配（未旋转/非高斯） | 检查旋转是否真的应用；评估换正交变换或分组大小 |

## 7. 总结一句话

K 先正交打散离群值，再用 64 值组尺度 + 16 档 Lloyd-Max 落在最接近的档位；V 用 32 值组 absmax INT4；解码查表进 INT8/注意力核。体积约 bf16 的 1/3.7，质量需按矩阵验证，不承诺逐位无损。
