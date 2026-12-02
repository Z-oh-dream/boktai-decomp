# 原版 ROM 提取与 GoldenTrace

工具使用三作的本机日文原版 ROM。提取结果、各席的初始存档与快照，以及 `.bstrace` 均写入本机 `outputs/`。本目录保留提取代码、已验证的地址和复测摘要。组织方式参考《洛克人 EXE》逆向仓库。 [地址证据](symbols.tsv) · [参考仓库](https://github.com/masuexe/rockmanexe-reverse)

## 资源提取

| 作品 | 图像、地图与音频 | 配装 |
| --- | --- | --- |
| U32J | 5,707 张精灵帧、279 张地图、1,000 项 MP2K 序列、324 个 WAV | 66 条武器、37 条防具、48 条默认词条 |
| U33J | 8,275 张精灵帧、287 张地图、1,483 项 MP2K 序列、401 个 WAV | 60 个摩托车配件编号，其中 48 条带参数，另有 97 条剑与饰品名称 |
| ALKJ | 1,301 张 DSTX 纹理、75 个解压场景包、1,039 个 SWAV 及对应 WAV | 8 个对战武器候选编号、两份场景脚本的 14 条配装记录 |

精灵帧使用原版 OBJ 默认调色板。同一原作哈希存在多条记录时，输出目录附精灵池序号。GBA 地图 JSON 含按行排列的 metatile 网格。音频 WAV 对应波形样本，序列、声部和样本区也可直接提取。DS 场景包附脚本资源索引，DS 武器战斗数值和剧情装备表仍待定位。 [整批校验](evidence/verification.json) · [配装统计](evidence/catalogs.json)

在本分支的根目录执行。需要 Python 3.11 或更新版本和 Rust 工具链。把 `$gba2`、`$gba3`、`$ds` 设为对应的本机 ROM 路径。

```powershell
$gba2 = 'C:/path/to/U32J.gba'
$gba3 = 'C:/path/to/U33J.gba'
$ds = 'C:/path/to/ALKJ.nds'
$output = 'outputs/rom-research'
$assets = "$output/assets-jp"

python -B rom-research/unpack.py $gba2 $gba3 $ds --out $assets
python -B rom-research/analyze_assets.py --research $assets
python -B rom-research/export_media.py --research $assets $gba2 $gba3
python -B rom-research/export_sprites.py $assets
python -B rom-research/export_maps.py $assets
cargo build --release --locked --manifest-path rom-tools/Cargo.toml --bin boksol-catalog

$catalog = @('--research', $assets, '--catalog-tool', 'rom-tools/target/release/boksol-catalog.exe',
  '--u32j-glyphs', 'rom-research/glyphs/u32j-jp.tsv', '--u33j-glyphs', 'rom-research/glyphs/u33j-jp.tsv')
python -B rom-research/export_catalogs.py @catalog $gba2 $gba3
```

需要反编译输入时运行 `python -B rom-research/prepare_decompile.py $gba2 $gba3 --research $assets`。附加 `--asm` 可用 Capstone 导出反汇编窗口。

## GoldenTrace

三份日文原版分别以 VBA-M 通信线或 melonDS 无线完成原作双席结算。六份记录均校验了运行时 ROM 和开局文件，从开战到结算的每帧均有原作控制器快照。复测摘要保留 ROM、核心、起点配置和录制哈希。 [U32J 60 秒 16 比 16](../titles/u32j/golden-trace-summary.json) · [U33J 两席均为 3,986](../titles/u33j/golden-trace-summary.json) · [ALKJ 60 秒单局 0 比 0](../titles/alkj/golden-trace-summary.json)

准备一个单独的 `Relay-main` 工作树，将 `$client` 设为它的路径。按下表为客户端基线选补丁，在 `$client` 中执行 `git -c core.whitespace=cr-at-eol apply --check $patch` 后执行 `git -c core.whitespace=cr-at-eol apply $patch`。现有原作运行结果来自首行对应的源码。第二行适配了更新的对战起点和原生无线分支。

| `Relay-main` 基线 | 补丁 |
| --- | --- |
| [`f56bdda`](https://github.com/Z-oh-dream/boksol-private/commit/f56bdda) | [已实跑基线](../rom-tools/boksol-golden-trace.patch) |
| [`0355a55`](https://github.com/Z-oh-dream/boksol-private/commit/0355a55) | [当前分支兼容版](../rom-tools/boksol-golden-trace-relay-0355a55.patch) |

根据客户端 `native/README.md` 构建含补丁的两个模拟器核心。把 `boksol-room.exe`、`boksol_transport.dll` 以及 `engines/gds-gba.dll`、`engines/gds-ds.dll` 放在工具目录。准备客户端 `src/assets/` 下的对战档和 DS 无线开局文件，DS 开局文件可用客户端的 `rom-tools/build-ds-wireless-checkpoints.py` 生成。U32J 日文原版使用 `0355a55` 时还要在工具目录准备绑定该 GBA DLL 的通信等待快照。

```powershell
$tools = 'outputs/rom-research/tools'
$u32 = (Get-FileHash -Algorithm SHA256 -LiteralPath $gba2).Hash.ToLowerInvariant()
$core = "$tools/engines/gds-gba.dll"
$start = "$tools/engines/gba-cable/$u32/8515522f4c4793ce43b94e24437ff5d5c866f78e054506bf0bfc4bbdffe1be84"
# 仅对 0355a55 运行下列三行
New-Item -ItemType Directory -Force $start | Out-Null
python -B rom-tools/build-gba-cable-checkpoint.py --core $core --rom $gba2 --save "$client/src/assets/boktai2.sav" --out "$start/waiting.sgm"
(Get-FileHash -Algorithm SHA256 -LiteralPath $core).Hash.ToLowerInvariant() | Set-Content -Encoding Ascii "$start/core.sha256"

./rom-research/build_golden_battle.ps1 -Repo $client -Out "$tools/GoldenBattle.exe"
python -B rom-research/record_battle.py --tools $tools --rom $gba2 --out "$output/golden/U32J"
python -B rom-research/record_battle.py --tools $tools --rom $gba3 --out "$output/golden/U33J"
python -B rom-research/record_battle.py --tools $tools --rom $ds --out "$output/golden/ALKJ"

$trace = (Get-ChildItem "$output/golden/ALKJ/seat-1" -Filter '*.bstrace' -File).FullName
python -B rom-research/export_catalogs.py @catalog --alkj-trace $trace $gba2 $gba3
python -B rom-research/verify_outputs.py $output $gba2 $gba3 $ds
python -B rom-research/golden_trace.py --dump-jsonl $trace
```

手动录制可在启动 Windows 客户端前同时设置 `BOKSOL_TRACE_DIRECTORY` 和 `BOKSOL_TRACE_SNAPSHOTS=1`。比较两个同场景、同席位的记录时，将两条路径传给 `golden_trace.py`。各席帧号从各自核心开始推进时计数，跨引擎重放仍需对齐开局和联机时序。 [二进制格式与快照字段](golden-trace-format.md)
