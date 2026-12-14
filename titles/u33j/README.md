# 新・我们的太阳（U33J）

[函数入口清单](targets.tsv) 记录五处通信线发送与资源目录查询函数。地址适用于日文原版。[分析摘要](analysis-summary.json)

[日文原版摩托战 Rust AOT](jp-aot/README.md) 收录 191,985 个卡带及 IWRAM 指令位置，附原有入口的[覆盖对照](jp-aot/target-coverage.tsv)和本机重建命令。

| 版本 | ROM SHA-256 |
| --- | --- |
| 日文原版 | `0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f` |
| 简中 2016-07-12 | `9b1ca6a6007c3278dd265d42a3a91ed1380fda155b6692958fae66f9c9b9d3aa` |

两种验证版本均使用 8 KiB EEPROM。按 [GBA 重编译验证](../../rom-tools/README.md#gba-重编译验证) 准备本地 GBARecomp、对应 BIOS 和存档。单机 [2100 帧按键序列](../../rom-tools/u33j-link-inputs.txt) 到达原作摩托车对战等待画面。[2260 帧双席输入](../../rom-tools/u33j-two-cable-inputs.txt) 用于本机会话库复放。

[简中版本机会话复测](verified-session.json) 确认两席第 2260 帧画面与独立运行器逐像素一致，12 帧快照重放也一致。此前 Windows 原生房间通过 WebRTC 完成双席摩托车对战，两端都读取到两席各 3986 计时单位。测试还覆盖预设配件、赛道选择和保留原作车库。见 [本机会话库测试](../../rom-tools/README.md#gba-本机会话库)。
