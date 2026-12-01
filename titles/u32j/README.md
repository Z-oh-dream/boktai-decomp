# 续・我们的太阳（U32J）

[函数入口清单](targets.tsv) 记录五处通信线发送与资源目录查询函数。地址适用于日文原版。[分析摘要](analysis-summary.json)

| 版本 | ROM SHA-256 |
| --- | --- |
| 日文原版 | `65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3` |
| 简中 2012-02-06 | `f555858d6e3b70c8b4a86e5fa10d9385bca1e6bb5a67581863114756790665a3` |

在 [GBA 重编译验证](../../rom-tools/README.md#gba-重编译验证) 按说明构建本机会话库。日文原版使用 8 KiB EEPROM。已验证的简中版使用 32 KiB SRAM。需要复现简中通信等待页时，使用 [2384 帧按键序列](../../rom-tools/u32j-link-inputs.txt)。四席大厅开局从 [2448 帧通信线输入](../../rom-tools/u32j-four-cable-inputs.txt) 开始。

[双席逐帧结果](verified-result.json) 保留 3800 帧、381 个检查点及双方 16 分的计分和终点指纹。Windows 原生房间也曾通过 WebRTC 跑完四席 60 秒对战，四席各 16 分。见 [本机会话库测试](../../rom-tools/README.md#gba-本机会话库)。
