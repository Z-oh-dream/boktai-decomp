# U33J 日文原版摩托战的 Rust AOT

这份索引来自摩托战构建中实际使用的 Thumb 和 ARM 分发表，包含卡带代码和从卡带复制到 IWRAM 的代码。已按运行地址、指令集、指令值和控制流标签逐项核对。固件的 949 个 ARM 位置不在此表内。

## 从本机 ROM 重建

在仓库根目录使用 Python 3.11 或更高版本。生成器只读匹配[清单](manifest.json)中长度和 SHA-256 的日文原版。无需 BIOS、存档、第三方 Python 包或客户端。

```powershell
python -B rom-tools/u33j-aot/generate.py "D:\ROM\U33J-jp.gba" --compile
```

去掉 `--compile` 可只生成 Rust，保留该选项需要 PATH 中可用的 `rustc`（已用 1.100.1 验证）。[生成器](../../../rom-tools/u33j-aot/generate.py) 按区间表从 ROM 读取指令，以运行地址计算 PC 相对寻址，复核直接调用和入口覆盖表，再检查三份 Rust 文本的 SHA-256（统一 LF）。结果写入已忽略的 `target/u33j-jp-aot/`。

| 本机输出 | 用途 |
| --- | --- |
| `u33j_thumb_generated.rs` | 按 PC 分页的 Thumb 指令实现 |
| `u33j_arm_generated.rs` | ARM 指令实现，同一指令值共用实现 |
| `u33j_dispatch_generated.rs` | 运行地址、指令值和控制流标签，用于分派和 IWRAM 校验 |
| `libu33j_jp_cart.rlib` | 可选的 Rust 库，包含重编译代码和 [CPU 辅助函数](../../../rom-tools/u33j-aot/rust/) |

库通过 `boksol_full_aot_contains` 查询入口。运行时仍需宿主提供寄存器、访存、时序和系统调用等 `boksol_aot_*` 回调。库不能独立启动游戏。生成文件含原作指令或其翻译，只在本机使用。

## 结果与计数

| 模式 | 连续区间 | ROM 位置 | IWRAM 位置 | 合计 | 其中已观测 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Thumb | 4,802 | 189,730 | 173 | 189,903 | 38,103 |
| ARM | 26 | 1,057 | 1,025 | 2,082 | 430 |
| 合计 | 4,828 | 190,787 | 1,198 | 191,985 | 38,533 |

- [区间表](ranges.tsv) 是重编译输入。`start` 至 `end_exclusive` 为左闭右开的运行地址区间。`rom_offset` 是起点在 ROM 文件中的字节偏移。Thumb 每个位置 2 字节，长调用按两半计，ARM 每个位置 4 字节。按运行位置合计 388,134 字节，按 ROM 文件偏移去重后为 383,688 字节。
- `observed_sites` 记录原摩托战观测范围落在区间内的位置数。原有 77,926 字节全部在表中。静态展开的位置可能未经执行，覆盖率只针对这组已知范围。
- [直接调用表](direct-calls.tsv) 记录 10,183 处可静态解析的 BL 和 2,095 个不同目标。Thumb 的 `call_start` 指向长调用的第一半。所有目标在相应模式的分发表中。间接调用不计入此表。

## 与原仓库对照

原仓库的 [5 个分析入口](../targets.tsv) 中有 4 个出现在日版分发表内。[逐入口对照](target-coverage.tsv) 的分母是分析窗口内的半字位置数。窗口可能包含常量、填充或长指令，不能用这个比值推算 [Ghidra 函数](../analysis-summary.json) 的执行覆盖率。

| 入口 | AOT 入口命中 | 窗口内已编译位置 |
| --- | --- | ---: |
| `serial_send_step` | 否 | 0 / 168 |
| `serial_start` | 是 | 6 / 8 |
| `archive_lookup` | 是 | 44 / 44 |
| `resource_directory_lookup` | 是 | 27 / 28 |
| `name_index_lookup` | 是 | 29 / 30 |

保留 `serial_send_step` 的原始分析记录。当前分发表无法证明该入口已重编译或在摩托战中执行。原有 [2,260 帧双席输入](../../../rom-tools/u33j-two-cable-inputs.txt) 与本地版本一致。[会话复测记录](../verified-session.json) 对应简中版 `zh-2016-07-12`，其结果不用于验证日版 AOT。
