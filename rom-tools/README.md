# 原作配装数据读取

运行命令后，工具从本机《续・我们的太阳》U32J 日文原版或简中 2012-02-06 版提取 66 条原生武器记录，输出 JSON 到标准输出。游戏编号与 SHA-256 都须匹配。

```powershell
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-catalog -- "续我们的太阳.gba" > weapons.json
```

输出保留原生武器 ID、种类、等级、攻击力、耐久和默认词条参数。它记录 16 格对战背包及原作对战列表允许的条目，剑、矛、锤才启用锻造标记。工具从用户选择的文件读取数值元数据。

同一个命令可读取《新・我们的太阳》的 U33J 日文原版和简中 2016-07-12 版。它从 ROM 的配件类目表读取车头、车身、轮胎、特殊配件、附加配件和喷漆的可用编号。表的用途可在匹配反编译项目的 [ModifierMenu_ClampSourceId](https://github.com/moozilla/boktai3-decomp/blob/41e53aac81a1e1822593ecd8a2b4e32226cc469c/src/ui/modifier_menu/sub_08041A20.c) 查看。

```powershell
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-catalog -- "新我们的太阳.gba" > bike-parts.json
```

## DS ROM 资源

`boksol-assets` 读取玩家本地 ALKJ 1.0 ROM 的 NitroFS 文件和游戏资源目录。清单包含路径、文件偏移、长度和 SHA-256。原作使用 `filetbl.tbl` 的 16 字节记录在 `data/filedata.dat` 中查找资源。清单的 `archive` 部分保留资源键和目录第四字段原值，资源名采用 `data/filedata.dat#<八位十六进制键>`。使用 `--extract` 导出原样字节。使用 `--decode` 解开带标记的 LZ10 资源。

```powershell
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "我们的太阳DS.nds" > ds-assets.json
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "我们的太阳DS.nds" --extract filetbl.tbl extracted-filetbl.tbl
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "我们的太阳DS.nds" --extract "data/filedata.dat#02a7a78e" extracted-resource.bin
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "我们的太阳DS.nds" --decode "data/filedata.dat#060296bb" decoded-terrain.bin
```

### DS 重编译输入

`prepare-ds-recomp.py` 从匹配的 ALKJ 1.0 ROM 提取 ARM9、ARM7 和 76 个 ARM9 overlay。它解开原作 Nitro SDK 的反向压缩，输出各段的 ROM 偏移、加载地址、入口和哈希。无线对战使用的 overlay 65 提供已对照原作运行内存的入口。输出中的 `runner.toml` 将存档设备设为该版本的 64 KiB EEPROM。添加 `--coverage-layout` 可生成 `coverage-inputs/`，供 ndsrecomp 将实际执行的页按字节匹配到原作模块。

```powershell
python rom-tools/prepare-ds-recomp.py '我们的太阳DS.nds' private-alkj --coverage-layout
nds_recompile --config private-alkj/alkj_arm9_ov65.toml --bin private-alkj/alkj_arm9_ov65.bin --out private-alkj/generated --bank alkj_arm9_ov65 --validate-live-bytes --shards 6
```

生成目录包含用户 ROM 提取数据与生成源码，应保存在本机。已用 ndsrecomp 提交 `033b633` 验证代码生成和 FreeBIOS 下的 Windows 无界面启动。早期覆盖合并构建使用 64 KiB EEPROM 预置档时，前 72 帧的双屏 RGB 哈希一致，末帧的 ARM9 PC 存在差异。 [ndsrecomp 本地代码段配置](https://github.com/RetroPortingToolKit/ndsrecomp/tree/033b633#game-owned-static-banks)

`nds_runner --coverage-manifest coverage.json` 记录解释器执行过的代码页。用对应工具对照 `banks.json` 的 `rom_sha1`，将观测到的入口与原作模块关联。

```powershell
$digest = (Get-Content -Raw private-alkj/banks.json | ConvertFrom-Json).rom_sha1
python tools/ingest_coverage_manifests.py coverage.json --out private-coverage --images private-alkj/coverage-inputs --rom-sha1 $digest
```

用 `ingest-report.json` 检查模块别名和未匹配的页。比较 Windows 启动时，使用 ASCII 文件名可使工具记录的 ROM 名称与 UTF-8 清单兼容。 [覆盖清单格式](https://github.com/RetroPortingToolKit/ndsrecomp/blob/033b633/docs/coverage-submission-ingest.md)

一次启动覆盖合并后，候选构建在同样的 8000 万 ARM9 周期窗口内将 ARM9 解释执行的指令从 1639 万条降至 242 条。ARM7 仍有解释执行回退，验证用例目前覆盖启动。 [代码段绑定与原始字节校验](https://github.com/RetroPortingToolKit/ndsrecomp/blob/033b633/docs/coverage-submission-ingest.md)

```powershell
python rom-tools/verify-ds-recomp-boot.py nds_runner.exe '我们的太阳DS.nds' private-boot-check --config private-alkj/runner.toml
```

该命令通过本机调试接口分别运行代码段和强制解释模式。它在启动时和每次 VBlank 后记录 ARM7、ARM9 的周期数和寄存器，并对照双屏像素哈希。`comparison.json` 给出第一处画面差异、周期差异和寄存器差异，同时检查强制解释模式确实拦截过可编译的代码入口。两次运行使用同一份 ROM 和生成固件。通过 `--save` 指定的存档会分别复制到两次运行目录。

ALKJ 在启动时会等待 `DISPSTAT` 的 HBlank 位。上游 `033b633` 的运行器遗漏了这个位，两种执行模式都会卡在相同的空白屏幕。构建前在该版本的 ndsrecomp 源码目录应用 `rom-tools/ndsrecomp-alkj-hblank.patch`，修复后可进入原作的 WIRELESS 菜单。

Windows MSVC 构建前先应用 `ndsrecomp-windows-freebios.patch`，再依下文的顺序应用其余补丁。此前用于生成 ALKJ 代码段的 `nds_recompile` 也应带此修补，以便处理长度为零的验证表。使用上游的 FreeBIOS 配置和开放镜像，分别生成 `freebios_arm9`、`freebios_arm7` 代码段。将 `$ndsrecomp`、`$freebios`、`$recompUi` 和 `$alkj` 分别设为上游源码、FreeBIOS 输出、recomp-ui 源码和本地 ALKJ 工作目录。验证使用 recomp-ui 提交 `44f71f6`。 [FreeBIOS 生成步骤](https://github.com/RetroPortingToolKit/ndsrecomp/blob/033b633/vendor/freebios/README.md)

```powershell
$digest = (Get-Content -Raw "$alkj/banks.json" | ConvertFrom-Json).rom_sha1
cmake -S "$ndsrecomp/runner" -B private-ds-build `
    -DNDS_SDL_BACKEND=NONE -DNDS_ENABLE_COMPUTE_RENDERER=OFF `
    -DNDS_BOOTSTRAP_FIRMWARE=ON -DNDS_FREEBIOS_ONLY=ON `
    "-DNDS_GENERATED_DIR=$freebios" "-DNDS_RECOMP_UI_ROOT=$recompUi" `
    "-DNDS_TITLE_BANK_DIR=$alkj/generated" "-DNDS_TITLE_ROM_SHA1=$digest"
cmake --build private-ds-build --config Release --target nds_runner
```

```powershell
$ndsrecomp = 'C:/path/to/ndsrecomp'
$patch = (Resolve-Path rom-tools/ndsrecomp-alkj-hblank.patch).Path
git -C $ndsrecomp apply --check $patch
git -C $ndsrecomp apply $patch
```

`--inputs` 接受按帧设置输入的 JSON 数组。每个对象包含从 1 开始的 `frame`，以及 `keys`、`touch` 中至少一项。`keys` 是 12 位按下掩码，例如 8 为 Start，128 为下方向，0 为释放。`touch` 是 `[x,y]` 坐标或表示抬起的 `null`。输入状态持续到后续事件覆盖。使用 `--expect-final` 可校验最后一帧的双屏哈希，确保两种模式都到达预期画面。

```powershell
python rom-tools/verify-ds-recomp-boot.py nds_runner.exe private-alkj/ALKJ.nds private-wireless-check `
    --config private-alkj/runner.toml --save src/assets/boktaids.sav --frames 1280 `
    --inputs rom-tools/alkj-wireless-inputs.json --expect-final `
    8123c216413f82bbaa0339c27a43d9822c2a043e20662b27c97874429b996e9a `
    355d3ed2f1beb86f12039a56fa1e59edd055b1e220946a50a67eb05fbcd590da
```

这组哈希对应 Windows 无界面构建上以默认对战档进入「通信対戦」入口时的画面。本机验证中，两种模式的 1280 帧双屏、ARM7 和 ARM9 寄存器及周期数一致。此流程在启动无线连接之前结束。

修复后的 Windows 运行器也通过了本机双开对战。两个实例使用同一 `--local-wireless-port`，分别指定 `--instance-index 0` 和 `--instance-index 1`，启用 `--local-wireless on`，并使用不同的 `--identity-mac` 和各自的存档副本。用原作 DS 无线菜单完成建房和加入后，房主选择 60 秒、1 局和竞技场，两端分别选择强戈和萨巴塔。两个实例都进入原作战斗，时间到后在结算页显示 0 比 0 平局。

使用 `ndsrecomp-wireless-room.patch` 复测指定席位的 Windows 回环房间。房主给每轮无线指令分配编号，客机将回包发给该轮房主。房主按编号收集回包，客机的空回包也计入已响应席位。房主从 60 秒改为 180 秒并确认后，四端显示相同的 180 秒、1 局和竞技场。1P 在原作配装页选择萨巴塔，另外三席使用强戈，确认后四端都显示原作对战的 `READY` 画面和四个计分栏。使用该构建复测无线入口前的 1280 帧，原生与强制解释模式的双屏、寄存器和周期保持一致。

开局后推进 5600 次实际 VBlank，四席仍在原作第 1 局，倒计时均在 2 分 30 秒附近。再推进 5600 次后，四席均显示约 1 分 53 秒，脚本随后按设定退出。

另一次从标题开始验证原作的 60 秒、1 局和竞技场。房主与三名客机在原作确认规则和配装，四席均完成倒计时并在原作结算页显示四席并列第一、各 0 胜。该场在结算时累计有 24821 次房主无线回包请求，其中 12522 次触及等待期限。原生无线实跑已覆盖四席结算，运行速度和客户端接入仍待验收。

```toml
[system]
instance_index = 0

[local_wireless]
enabled = true
base_port = 36576
instance_count = 4
```

各实例使用应用同一补丁后构建的运行器，保持 `base_port` 和 `instance_count` 一致，分别指定 `instance_index` 为 `0` 至 `3`，并设置不同的 MAC 地址。`instance_count = 0` 使用原有本机发现方式。应用大厅接入和跨机器连接仍待验证。

### DS 原生房间传输验证

依次应用 `ndsrecomp-alkj-hblank.patch`、`ndsrecomp-wireless-room.patch` 和 `ndsrecomp-wireless-relay.patch`，再在本机编译独立的 Windows `nds_runner`。原生运行器、从 ROM 生成的代码段和测试存档留在本机。中继通过回环 UDP 与运行器交换原作无线数据，再由 boksol 房间的 WebRTC 数据通道或 WebSocket 中继送到各席位。正式客户端的开局入口目前仍使用原有 DS 核心。

在仓库根目录执行以下命令，使用和 Windows 客户端相同的 Roslyn 编译独立验证入口。把构建好的 `boksol_transport.dll` 放到 `DsRelayCheck.exe` 同一目录。

```powershell
$installer = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$compiler = & $installer -latest -products '*' -find 'MSBuild\**\Bin\Roslyn\csc.exe' | Select-Object -First 1
$source = (Get-ChildItem -LiteralPath src -Filter '*.cs').FullName
& $compiler /nologo /target:exe /main:DsRelayCheck /platform:x64 /optimize+ /codepage:65001 `
    /reference:System.Windows.Forms.dll /reference:System.Drawing.dll /reference:Microsoft.VisualBasic.dll `
    /out:DsRelayCheck.exe @source rom-tools/verify-ds-recomp-relay.cs

Get-Content rom-tools/alkj-relay-60s.txt | python rom-tools/verify-ds-recomp-relay.py `
    'C:/path/to/boksol-room.exe' ./DsRelayCheck.exe 'C:/path/to/nds_runner.exe' `
    'private-alkj/ALKJ.nds' 'private-alkj/boktaids.sav' 'private-relay-check' --seats 4 --transport WebSocket
```

用 `--transport WebRTC` 可检查 WebRTC 数据通道。验证程序启动本机信令服务，为测试席位分别复制存档，并用按键与触屏输入操作原作菜单。各席双屏、无线统计和 `result.json` 写入输出目录。脚本检查原作竞技场 60 秒、单局平局的结算阶段、席位掩码和胜场。

本机实跑中，Rust 信令服务下的 WebSocket 四席和 WebRTC 双席都到达同一原作结算，各席均为 0 胜。四席的房主累计发起 23356 次无线回包请求，其中 11449 次触及 25 毫秒等待期限。测试采用分批推进 VBlank，实时帧率和跨机器网络表现仍待验证。不启用中继时，原生路径与强制解释模式到无线入口的 1280 帧双屏、寄存器及周期数一致。

### Windows 客户端的 DS 原生本地模式

在房间传输补丁之后应用 `ndsrecomp-boksol-pipe.patch`，再编译 Windows `nds_runner.exe`。将本地构建放到 boksol 安装目录的 `engines/ds-recomp/<ALKJ ROM 的 SHA-256>/nds_runner.exe`。选择支持的 ALKJ 1.0 卡带进入本地游戏、练习或新建存档时，客户端使用该运行器，并在游戏页显示「DS 原生运行器」。未安装时使用随客户端提供的 DS 核心。

运行器与客户端通过继承的进程管道交换输入、上下屏 XRGB 像素及立体声 PCM。客户端正常结束时，运行器退出并写回当前游戏配置的 EEPROM 存档。原生客户端的大厅接入仍在开发。运行器和从本机卡带生成的内容独立构建并保存在本机。

`verify-ds-recomp-pipe.cs` 可与客户端源码、`src/localization` 资源一起编译。参考上节的 Roslyn 命令，将入口改成 `DsPipeCheck`，加上 `/reference:System.Web.Extensions.dll`，并按 `build.ps1` 的资源名称嵌入文本。传入私有的安装目录、带有同名 64 KiB 存档副本的 ALKJ ROM，以及 `alkj-wireless-inputs.json`。测试比较两屏像素哈希、检查按键与触屏推进原作菜单、检查 PCM，并确认 Windows 客户端从安装目录选中原生运行器。

本机使用含中文和空格的游戏目录复测。第 1280 帧的双屏、A 键进入的通信方式页和触屏进入的原作存档页与无线测试基准一致。运行器返回了 32728 Hz 的立体声样本，退出后保留了游戏存档。

## GBA ROM 资源

`boksol-assets` 支持 U32J 日文原版与简中 2012-02-06 版，以及 U33J 日文原版与简中 2016-07-12 版。清单以原作目录键和归档内资源键表示路径，格式为 `<八位目录键>/<四位资源键>`。两条相邻记录的起始位置给出前一条的字节范围。每个归档的最后一条以下一处归档的起始位置或 ROM 结尾为上界，并在清单中标记 `length_is_upper_bound`。剧情脚本以独立映像存放。 [U33J 归档格式](https://github.com/moozilla/boktai3-decomp/blob/3a7d85128cf5e3177c7de8d40c331994933bd5ea/docs/ASSETS.md)

```powershell
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "续我们的太阳.gba" > gba-assets.json
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-assets -- "续我们的太阳.gba" --decode c305e53e/0012 decoded-map.bin
```

### U32J 日文原版联机起点

使用从当前源码构建的 GBA 核心、已校验的 U32J 日文原版和默认对战档，在本机生成原作通信等待状态。工具接受原版的 8 KiB EEPROM 档，也接受尾部仅有填充字节的 32 KiB 内置档。运行过程中使用存档副本。

```powershell
python rom-tools/build-gba-cable-checkpoint.py --core native-build/Release/gds-gba.dll --rom '续我们的太阳.gba' --save src/assets/boktai2.sav --out u32j-原版联机.sgm
```

生成的 `.sgm` 用于本机验证。校验后的日文 ROM 和存档可复现进入原作通信等待状态，源码包只包含生成工具。

### 跨界对战 2 原作联机验证

`verify-crossover-rfu.py` 使用两个本地 GBA 核心，通过原作无线适配器进入跨界对战 2。输入为已经校验的日文 U33J ROM、配套的默认对战档，以及本机 Steam 合集 `exe/data/exe6.dat`。也可直接指定同一合集里的日文 BR5J 数据。工具创建临时 EXE6 玩家资料，在原作名单中检查发现结果，并验证双方接受邀请后各自到达首个对战画面。 [原版操作说明](https://www.nintendo.co.jp/data/software/manual/manual_pc4j_00.pdf)

```powershell
python rom-tools/verify-crossover-rfu.py --core native-build/Release/gds-gba.dll --boktai '新我们的太阳.gba' --exe6 '<Steam 合集>/exe/data/exe6.dat'
```

该命令通过本机回环测试原作 RFU。Saito 当前的公开客户端传输回滚输入，跨界模式需要它接入原作 RFU。 [Saito 项目说明](https://github.com/masuexe/saito/tree/b276213a14a4284c6a779e10851abde0062326da)

### GBA 重编译验证

验证程序在本机 GBARecomp 提交 `8558af5` 上构建，从指定 ROM 生成与该文件 SHA-1 绑定的代码段。使用本机准备的 BIOS 代码段和对应 BIOS。代码段与生成的程序保存在本地构建目录。 [GBARecomp](https://github.com/mstan/gbarecomp/tree/8558af5) [Cult-of-GBA BIOS](https://github.com/Cult-of-GBA/BIOS/tree/61158c3ca38e5742425c65ae3d7080c02f59df57)

GBARecomp 采用 PolyForm Noncommercial 1.0.0。Boksol 提供本地构建入口和验证脚本，运行器依赖用户准备的 GBARecomp 工作树和游戏文件。 [GBARecomp 许可证](https://github.com/mstan/gbarecomp/blob/8558af5/LICENSE)

两作在启动时写入 `WAITCNT`。ARM 解释器在写入后才读取当前指令的取指等待周期，两种模式因此从这条指令开始相差 1 周期。可在 GBARecomp 锁定的 ARM 子模块 `88263d8` 应用 `gba-arm-fetch-wait.patch`，使当前取指采用写入前的设置，后续指令采用新设置。 [ARM7TDMI 技术参考手册第 6.8 节](https://documentation-service.arm.com/static/5f4786a179ff4c392c0ff819)

`gba-runtime-fallback-timing.patch` 为回退解释路径补上 BIOS 预取锁存，并使两种解释路径共用计时器等 I/O 的访问逻辑。补丁应用于单独的 GBARecomp 工作树。

`gba-waitstate-regression.patch` 可应用到 GBARecomp 主工作树，为 `interpreter_smoke` 加入 WAITCNT 定向测试。未修复的版本给当前取指计 5 周期。修复后测试期望当前指令为 6 周期，下一条取指按新设置执行。

```powershell
$gba = 'C:/path/to/gbarecomp'
$patch = (Resolve-Path rom-tools/gba-arm-fetch-wait.patch).Path
git -C "$gba/external/arm-recomp-core" apply --check $patch
git -C "$gba/external/arm-recomp-core" apply $patch
$patch = (Resolve-Path rom-tools/gba-runtime-fallback-timing.patch).Path
git -C $gba apply --check $patch
git -C $gba apply $patch
cmake -S rom-tools/gba-recomp-probe -B private-gba-u33j `
    "-DBOKSOL_GBARECOMP_SOURCE=$gba" "-DBOKSOL_GBA_ROM=$((Resolve-Path '新我们的太阳-汉.gba').Path)" `
    "-DGBARECOMP_GENERATED_BIOS_DIR=$((Resolve-Path 'private-gba-bios-code').Path)"
cmake --build private-gba-u33j --config Release --target boksol_gba_probe
python rom-tools/verify-gba-recomp-boot.py private-gba-u33j/Release/boksol_gba_probe.exe `
    '新我们的太阳-汉.gba' bios.bin private-gba-check --save src/assets/boktai3.sav --frames 360
```

工具固定启动时钟和光照，分别复制存档，在每次实际 VBlank 锁存时记录游戏画面摘要。旧测试按 TCP 步进次数比较，同一次步进可能跨过多次 VBlank。工具按 ROM 摘要为简中 U32J 启用 32 KiB SRAM，日文 U32J 和 U33J 使用 8 KiB EEPROM。可传入 `--inputs` 复放 GBARecomp 的按键脚本，每行格式为帧号加按键名，`-` 表示释放。可用 `--expect-final` 校验流程终点的画面摘要。

两款简中 ROM 在空存档的固定启动测试中各完成约 1.01 亿周期的对照，两种模式在同一组检查点的 CPU、内存和设备摘要一致。改用各自的默认存档，并启用太阳感应器后，前 360 帧画面逐帧一致。

简中 U32J 使用默认存档的 32 KiB SRAM 后，候选原生运行器可跳过首次设置，按 `u32j-link-inputs.txt` 的操作进入原作通信等待画面。该过程的 2384 帧在重编译和强制解释模式下逐帧一致。使用简中 2012-02-06 版复现时，可在启动验证命令中指定 `--frames 2384 --inputs rom-tools/u32j-link-inputs.txt --expect-final a70c0a9855b276d0396b6e0b7661edb226308dd5 --timeout 900`。

简中 U33J 使用默认 EEPROM 存档时，可以用 `u33j-link-inputs.txt` 从标题页进入原作摩托车对战等待画面。该过程的 2100 帧在重编译和强制解释模式下逐帧一致。使用简中 2016-07-12 版复现时，指定 `--frames 2100 --inputs rom-tools/u33j-link-inputs.txt --expect-final bfe8c76071e3fe095393b045c19ddbe69d4bf853 --timeout 900`。

### GBA 本机多人验证

在上述 GBARecomp 工作树继续应用 `gba-multiplayer-replay.patch`。候选运行器会为 U32J 和 U33J 保存固定光照下的感应器读数和边沿状态。遇到静态代码未覆盖的指令时，先让各席位的设备同步到同一时刻，再解释执行一条指令。解释执行共用原生路径的调用返回和 IRQ 恢复记录。

`gba-multiplayer-performance.patch` 缓存每帧的严格静态执行配置。原生分段切换到解释执行时，通过正常函数返回交还调度器。该补丁在上述多人补丁之后应用。启用 `GBARECOMP_STRICT_STATIC=1` 时，验证程序仍会在首处需要解释执行的指令停止。

使用已为简中 U32J 完成单机验证的构建目录。`gba_link_probe` 使用单机验证生成的相同代码段，启动时校验 ROM 和 BIOS。下面的命令在 Visual Studio Developer PowerShell 中运行。

```powershell
$patch = (Resolve-Path rom-tools/gba-multiplayer-replay.patch).Path
git -C $gba apply --check $patch
git -C $gba apply $patch
$patch = (Resolve-Path rom-tools/gba-multiplayer-performance.patch).Path
git -C $gba apply --check $patch
git -C $gba apply $patch
$build = (Resolve-Path 'private-gba-u32j').Path
$rom = (Resolve-Path '续我们的太阳-汉.gba').Path
$sha = (Get-FileHash -Algorithm SHA1 -LiteralPath $rom).Hash.ToLowerInvariant()
cmake -S rom-tools/gba-recomp-probe -B $build "-DGBARECOMP_LINK_PROBE_GENERATED=$build/cart-$sha" `
    "-DGBARECOMP_LINK_PROBE_SHA1=$sha" '-DGBARECOMP_LINK_PROBE_PROGRAM=boksol-u32j-zh'
msbuild "$build/gbarecomp/gba_link_probe.vcxproj" /p:Configuration=Release /p:Platform=x64
$env:BOKSOL_GBA_LINK_BIOS_SHA1 = (Get-FileHash -Algorithm SHA1 -LiteralPath bios.bin).Hash.ToLowerInvariant()
$env:RECOMP_SOLAR_FIXED = '0'
$env:GBARECOMP_SELFHEAL_RECOMPILE = '0'
$env:GBARECOMP_IDLE_ELISION = '0'
$env:GBA_LINK_PROBE_SLICES = '1'
$env:GBA_LINK_PROBE_REPLAY_RUN = '1'
& "$build/gbarecomp/Release/gba_link_probe.exe" $rom bios.bin 180 sram `
    src/assets/boktai2.sav src/assets/boktai2.sav
```

双机从上电开始运行 180 帧后，逐指令和分段两种调度的 19 个检查点、最终快照及双方画面一致。两种调度分别从初始状态完整重放，终点快照一致。简中 U32J 已通过两席和四席的模拟通信线开局测试。房主确认规则后，各席位进入 60 秒的原作对战，画面读取到相同的倒计时。

从同一个双人对战快照复放 120 帧，应用性能补丁前后的 13 个检查点、最终快照和双方画面一致。Windows 测试机上的处理速度从 4.71 提升至 42.54 帧每秒。继续运行至结算的 3800 帧中，两版本的 381 个检查点、终点快照与双方画面一致。简中 U32J 完成双人和四人对战，所有席位均以 16 分并列第一。

简中 U33J 的两台实例通过原作通信线匹配。房主选择庭院街道，双方确认摩托车配装并完成比赛。两端显示 `66.439` 秒、40 分，判定为平局。两作的运行器已覆盖本机原作开局和计分，实时性能和客户端接入仍待验收。

### GBA 本机会话库

在同一 GBARecomp 工作树应用 `gba-session-solar.patch`。会话库接收明确的初始时钟和固定光照。恢复快照时，各席位恢复原来的光照设置及感应器状态。

在已配置的单机验证构建中，将 `BOKSOL_GBA_BIOS` 指向生成 `GBARECOMP_GENERATED_BIOS_DIR` 时使用的同一份 BIOS。每个 ROM 版本使用单独的构建目录。以下命令沿用上一节里的 `$gba`、`$build` 和 `$rom`。

```powershell
$patch = (Resolve-Path rom-tools/gba-session-solar.patch).Path
git -C $gba apply --check $patch
git -C $gba apply $patch
$bios = (Resolve-Path bios.bin).Path
cmake -S rom-tools/gba-recomp-probe -B $build "-DBOKSOL_GBA_BIOS=$bios"
cmake --build $build --config Release --target boksol_gba_session
python rom-tools/verify-gba-recomp-session.py "$build/Release/boksol_gba_session.dll" `
    $rom $bios src/assets/boktai2.sav --seats 4
```

`gba-recomp-probe/session.h` 声明 `boksol_gba_v1_*` C 接口。会话库校验 ROM 和 BIOS 的 SHA-1，自行保有输入数据，每帧接收全部席位的按键。调用方可按席位读取 240×160 画面和带采样率的立体声音频。快照涵盖全部主机和通信线状态，供同一构建在本机恢复使用。简中 U32J 使用 32 KiB SRAM。日文 U32J 和 U33J 验证版本使用 8 KiB EEPROM。会话库当前支持 U32J 的两到四席和 U33J 的两席。

Windows 本机构建中，简中 U32J 的两席、四席和简中 U33J 的两席均通过 180 帧启动及 12 帧快照重放。U32J 两席在第 180 帧的画面与独立运行器逐像素一致。快照重放产生相同的状态、各席位画面和音频。错误的 ROM、BIOS、存档长度或截断快照均被拒绝。会话库使用本机构建产物，客户端大厅仍需接入逐帧输入同步及开局流程。

用 `--inputs` 传入多人验证的按键脚本，按从 0 开始的帧号记录全部席位的按键。`--reference-prefix` 指向独立运行器同条件生成的 PPM 文件前缀，验证脚本会逐席比对画面。简中 U33J 从启动回放 2260 帧后，两席均到达原作摩托车对战的通信等待页。两席与独立运行器的画面逐像素一致，从该页继续重放也通过快照、画面和音频对照。独立单机入口在两种执行模式下的前 360 帧仍逐帧一致。

`boksol_gba_v1_battle` 从原作会话读取准备中、对战中和已结算状态。结算数据沿用现有核心读取的原作顺序，U32J 返回各席积分，U33J 返回各席完赛计时。恢复本机快照后可立即读取对应状态。验证工具的 `--restore` 接收同一会话库及房间配置的快照，`--expect-battle` 校验总计时和各席数值。简中 U32J 四席从原作对战快照运行 3800 帧至结算，均读取到 3600 计时单位和四席各 16 分。简中 U33J 双席复放 2700 帧至结算，双方均读取到两席各 3986 计时单位。两作恢复准备、对战和结算快照时，各席阶段一致。

现有 Windows 核心继续通过简中 U32J 和日文 U33J 的本地 WebRTC 客户端回归。U32J 四席使用大厅配装，按房主选择的 90 秒规则完成原作对战，四端都返回 5400 计时单位及各 16 分。U33J 双席完成原作摩托车对战，均返回两席各 3986 计时单位。

`boksol_gba_v1_start_battle` 在所有席位到达原作通信等待页后接收现有大厅的配装格式。U32J 使用各席 `B2L1`，初始席位决定时限和场地。U33J 使用各席 `B3G3`，初始席位选赛道。U33J 空配置沿用原作车库。该接口按原作菜单进入正式对战，超时会恢复全部席位和通信线的开局前快照。

验证工具的 `--lobby-profile` 按房间顺序接收每席配置文件，首项为房主。使用 `--inputs rom-tools/u32j-four-cable-inputs.txt --frames 2448 --seats 4` 或 `--inputs rom-tools/u33j-two-cable-inputs.txt --frames 2260 --seats 2`，可用各自的简中 ROM 和内置存档从上电复现原作等待页。U33J 可用 `-` 表示保留该席原作车库。`--after-start` 指定开局后继续验证的帧数。

两作均通过从上电至大厅配装开局的验证。U32J 的四席角色和 90 秒时限写入原作会话，四席在结算读取到同一份 `16、16、16、0` 积分。U33J 两席的喷漆和配件均与预设一致，保留原作车库的路径也通过。改变房主的场地或赛道时，所有席位的原作画面都随之改变。单独修改客机的场地或赛道选项，快照及画面保持一致。无效配装和模拟开局超时均通过状态回归。

Windows 客户端可在本机安装上述 DLL 及其对应 BIOS 以启用 GBA 原生房间。将 `boksol_gba_session.dll` 和 `bios.bin` 放到客户端目录下的 `engines/gba-recomp/<有效 ROM 的 SHA-256>/`。目前支持两作测试过的简中 ROM 和内置对战存档。房间要求 BOKSOL7 信令支持及各席都安装匹配的本机核心。两作在原生房间使用统一的房主时钟和固定光照。安装目录中的本地生成文件不随源码分发。

原生房间的各端在本机重放等待页和大厅配装开局，核对首个对战快照后开始接收逐帧按键。按键提前 8 帧送到房主，由房主按席位广播。各端每 300 帧核对一次状态。使用自选存档、缺少本机原生核心或开启逐帧诊断的房间使用现有核心。 [BOKSOL7 协议](https://github.com/Z-oh-dream/boksol-private/blob/a61d878f38dc3aa57634bfdf13f8daf5fb982f0a/server-rust/README.md#boksol7)

Windows 客户端释放大厅配对对象后，两作仍通过 WebRTC 完成整局。U33J 双席均确认两位玩家各 3986 个计时单位。U32J 四席打完 60 秒，各端确认四席各 16 分。U32J 四席还通过 WebSocket 中继运行到第 340 帧，双席通过内置局域网房间运行到第 340 帧。缺少一端原生库的双席房间继续使用现有 GBA 核心。`verify-gba-room-input.cs` 可与 Windows 客户端源码一起编译并以 `GbaRoomInputCheck` 为入口运行，检查 704 帧的四席输入顺序及状态不一致或乱序输入的处理。

## 逐帧对照

启动 Windows 客户端前设置环境变量 `BOKSOL_TRACE_DIRECTORY`。客户端在每个有画面的帧后记录按键、太阳强度或触屏坐标、原作 RAM 指纹与原始帧 SHA-256。联机的各席位各写一个 `.bstrace` 文件。正常结束后会写入帧数与结束标记。

```powershell
$env:BOKSOL_TRACE_DIRECTORY = Join-Path (Get-Location) 'trace'
./stage/boksol.exe
cargo run --release --manifest-path rom-tools/Cargo.toml --bin boksol-trace -- reference.bstrace candidate.bstrace
```

比较工具逐帧读取文件，并报出第一处输入、RAM 或画面差异。比较前校验作品、席位、ROM、存档、起点和大厅配置相同。不同核心的二进制指纹会记录在各自文件中。以相同操作和连线条件采集基线和候选版本。
