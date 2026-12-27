# boksol 三作重编译资源

这里集中维护《续・我们的太阳》《新・我们的太阳》和《我们的太阳 DS》的重编译源码、补丁、分析入口及复测记录。客户端、信令服务与开发交接见私有仓库的 [Relay-main](https://github.com/Z-oh-dream/boksol-private/tree/Relay-main)。初始资源以源码提交 [a61d878](https://github.com/Z-oh-dream/boksol-private/commit/a61d878f38dc3aa57634bfdf13f8daf5fb982f0a) 为基准，三作的函数入口表来自工作区先前整理的重编译包。

| 作品 | 入口与本机复现 |
| --- | --- |
| 续・我们的太阳（U32J） | [配置、输入脚本与通信线测试](titles/u32j/README.md) |
| 新・我们的太阳（U33J） | [配置、输入脚本与摩托车对战测试](titles/u33j/README.md) |
| 我们的太阳 DS（ALKJ） | [Rust 静态重编译、无线与客户端测试](titles/alkj/README.md) |

## 工具入口

- [U33J 日文原版摩托战 Rust AOT](titles/u33j/jp-aot/README.md) 提供 4,828 个重编译区间、直接调用表和从本地 ROM 生成 Rust 库的命令。
- [原版 ROM 提取与 GoldenTrace](rom-research/README.md) 给出三作资源导出、实际双席对战录制、逐帧比较及校验命令。
- [重编译、资源提取和逐帧验证说明](rom-tools/README.md) 列出上游锁定版本、补丁顺序和各验证命令。
- `rom-tools/gba-recomp-probe/` 构建两款 GBA 共用的验证运行器和本机会话库。每个 ROM 版本使用独立构建目录。
- `rom-tools/prepare-ds-recomp.py` 从本机 ALKJ ROM 生成代码段输入与校验清单。DS 使用独立的 ndsrecomp 运行器。
- 各作品目录的 `targets.tsv` 列出原作入口地址、指令集和分析范围，`analysis-summary.json` 记录 Ghidra 的指令与控制流统计。可用匹配的本地 ROM 重新生成分析内容。

工具的 Rust 测试可以直接在本分支执行。需要编译 Windows 客户端验证程序时，在 `Relay-main` 工作树中配合 `src/` 运行 [构建与复测命令](https://github.com/Z-oh-dream/boksol-private/blob/a61d878f38dc3aa57634bfdf13f8daf5fb982f0a/rom-tools/README.md)。

```powershell
cargo test --locked --manifest-path rom-tools/Cargo.toml
```

本次整理中，`boksol-assets` 使用三份本机日文原版 ROM 成功生成资源目录。

原作 ROM、BIOS、存档、原作代码导出、ROM 重建载荷和本机生成产物由各开发者在本机准备。boksol 自有源码使用 [MPL-2.0](LICENSE)，GBARecomp 采用 PolyForm Noncommercial 1.0.0，ndsrecomp 采用 GPL-3.0-or-later。
