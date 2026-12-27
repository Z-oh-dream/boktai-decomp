# ALKJ 内存映射

[提取器](../../rom-tools/src/bin/boksol-ds-aot.rs)按 128 MiB、ALKJ 和整卡 SHA-256 校验版本。用其输出的 banks.json 核对[清单](overlays.tsv)。ARM9 和 ARM7 主镜像入口分别为 0x02000800 和 0x02380000，来自各自的 entry_points。区间左闭右开，末端为装载地址加解压长度，不含 BSS。

76 个 ARM9 Overlay 均列作地址归属参考，只有进入无线场景的路径纳入验收。ov62 单独落在 [0x01ff8c60, 0x01fff500)，不可按普通主内存窗口检查。不同镜像可共用地址。例如 ov65 为 [0x020b1280, 0x02111300)，跟随 42,432 字节 BSS。没有装载证据时，单凭 PC 不能确定镜像。ram 行指运行时数据，不能当作代码入口。
