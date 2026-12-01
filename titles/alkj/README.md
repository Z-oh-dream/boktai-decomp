# 我们的太阳 DS（ALKJ）

[函数入口清单](targets.tsv) 记录七处 ARM7 通信及 ARM9 资源读取入口。游戏版本为日文 ALKJ 1.0，ROM SHA-256 为 `0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c`。对战测试使用已解锁联机的 64 KiB EEPROM 存档副本。[分析摘要](analysis-summary.json)

1. 用 [prepare-ds-recomp.py](../../rom-tools/prepare-ds-recomp.py) 读取匹配的本地 ROM，并生成 ARM9、ARM7 和 overlay 的本地输入。运行器构建配置及补丁顺序见 [DS 重编译输入](../../rom-tools/README.md#ds-重编译输入)。
2. 用 [无线入口按键序列](../../rom-tools/alkj-wireless-inputs.json) 复测第 1280 帧的双屏与 CPU 状态。历史结果见 [启动对照](verified-boot.json)。
3. 用 [无线房间按键和触屏序列](../../rom-tools/alkj-relay-60s.txt) 走完原作竞技场单局。历史结果见 [双席 WebRTC 和四席 WebSocket 结算](verified-room-results.json)。
4. Windows 客户端的 [本地模式](../../rom-tools/README.md#windows-客户端的-ds-原生本地模式) 已验证输入、双屏、PCM 和存档退出。DS 原生大厅接入及跨机器实时性能待验收。
