# ALKJ 1.0 Rust 静态编译实验

已支持从联机采集记录生成两核 Rust 静态代码，在不链接旧游戏库的运行器上复测。调度、总线和音视频仍使用现有运行器。ARM9、ARM7 和 Thumb 支持均不完整。禁止把 ROM、存档、采集记录、生成源码或目标文件提交到仓库。

## 运行器及验证依赖

基础环境见 [DS 重编译输入](README.md#ds-重编译输入)。房间测试中的 verify-native-client-room.cs 是另行准备的客户端侧测试入口。公开仓库内的 Python 检查器接受已编译的验证客户端。保留本地生成文件和完整日志在被忽略的 private/ds 目录。

## 本地复现

在已应用本项目原有补丁的 ndsrecomp 033b633 工作副本上，应用 ndsrecomp-boksol-rust-aot.patch。测试同会话重赛时，再应用 ndsrecomp-boksol-rematch.patch。先保持 BOKSOL_DS_OBJECT 为空构建 nds_runner。用独立的运行目录，在进程环境设置 BOKSOL_DS_COLLECT=1 后运行目标路径。单机写入 ds-sites.jsonl，同步房间按进程写入 ds-sites-<PID>.jsonl。每轮使用新目录，核对每席进程和退出状态，显式传入各文件。接入 Rust 后采集仅包含仍进入 Tier 3 的位点，重建前要保留并合并先前输入。

在仓库根目录执行以下 PowerShell 命令。变量 $rom 指向本地日版镜像，$trace 指向采集文件，$out 指向仓库外的空目录。也可使用调试器导出的事件数组，仅处理 phase 为 1 的记录。

```powershell
cargo test --locked --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot
cargo run --locked --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot -- --audit $rom $trace "$out/issues.json"
cargo run --locked --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot -- --emit $rom $trace "$out/sites.rs"
rustc --edition 2024 --crate-type lib --emit obj -C panic=abort -O -A unused_parens "$out/sites.rs" -o "$out/sites.obj"
```

审计报告中的 CPU0 为 ARM9，CPU1 为 ARM7。生成器遇到不匹配的 ROM 字节或不支持的指令会报错，不会自动删去失败位点。输出路径必须尚不存在。将绝对路径参数 `-DBOKSOL_DS_OBJECT:FILEPATH=<sites.obj>` 追加至原有 x64 MSVC CMake 配置，再构建 nds_runner。更换对象后须确认重新链接。

关闭采集并设置 BOKSOL_DS_STRICT=1。任何 Tier 3 入口都会停机并记录 CPU、PC 和 Thumb 状态。检查实际完成的 VBlank 数、terminal、static_coverage、dispatch_stats 中的 rust_insns9 和 rust_insns7。强制解释对照需在另一个关闭严格模式的进程执行。逐帧比较双屏、寄存器、周期和 PCM，另行检查派发失败和业务结果。零回退不能证明所有代码已由 Rust 执行。

## 扩展与验证

将多份采集和本地静态入口表路径放入 PowerShell 数组 $sources。可选的 alkj_arm7_alias_027cfc08_dispatch.c 只提供入口地址。指令字从已校验的镜像读取。--expand 沿 ARM 直接分支扩展，遇到无法确定的跳转停止该分支。只有能唯一匹配代码区的观察位点才用于扩展 overlay。匹配指令字不能证明运行时加载了哪个 overlay。

```powershell
cargo run --locked --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot -- --expand --audit $rom @sources "$out/expanded.json"
cargo run --locked --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot -- --expand --emit $rom @sources "$out/expanded.rs"
python -B rom-tools/test-ds-aot-verifiers.py
```

用上述方法编译 expanded.rs 并重新链接。以下 $runner 为新运行器，$config 和 $save 为本地配置与对战存档。验证器为静态和强制解释执行分别创建目录，保存输入时间轴与文件摘要。可追加 --expect-final 指定已知的双屏摘要。输入脚本只负责重放操作，实际无线任务状态由 build-ds-native-checkpoints.py 检查。

```powershell
python -B rom-tools/verify-ds-recomp-boot.py $runner $rom "$out/boot" --strict-aot --config $config --save $save --frames 72
python -B rom-tools/verify-ds-recomp-boot.py $runner $rom "$out/menu" --strict-aot --config $config --save $save --frames 1594 --wireless-entry
```

用同一个运行器重建各席起点。给 verify-native-client-room.py 的房间参数追加 `--seats 2 --ds-duel --ds-stage 1 --ds-strict-aot --transport WebRTC`。工厂地图使用阶段 2，构建该运行器前在 Rust 补丁之后应用 ndsrecomp-boksol-world-position-audit.patch。验证器要求所有副本记录比赛及原作结果，拒绝缺失日志、计数倒退、未解析派发和解释执行。60 秒 --ds-duel 还须在每个副本连续观察到从 3,600 到 0 的全部倒计时值，允许同一值重复出现。

## 复查已保存的严格运行

房间验证器在启动前写入 inputs.json，包含运行器、ROM、存档、各席起点、验证客户端和脚本摘要。结束时重新读取输入，只有文件未变且原作对局和严格检查都通过才写 verified.json，其中记录每个副本的比赛与派发日志摘要。中断的目录不算通过。已有旧记录只支持原有普通复查，不能事后补造运行前的清单。

下例核对第 0 张地图的双人计时局。$room 为房间输出目录，$menu 为上述 1,594 帧启动输出目录。只复查房间时可省略 --ds-boot-reference 及其参数。联机复查可传入同一局各端的目录。跨端须使用一致的运行器、起点、ROM、存档和规则。

```powershell
python -B rom-tools/verify-native-client-room.py --compare-ds-outputs $room --seats 2 --ds-stage 0 --ds-strict-aot --ds-boot-reference $menu
```

带启动目录时会重新读取两份逐帧记录，核对无线入口操作时间轴、双屏、两核寄存器、周期、PCM 和严格计数，再核对运行器、ROM 和存档摘要。这项关联检查不证明冷启动与起点的设备状态完全相同。角色摘要统一按回合和时钟排序。旧版 --ds-duel 的摘要省略回合号，须从原始记录重新计算后再比较。

实测结果、反例和未完成项见 [DS 任务看板](DS-STATUS.md)。

## 同会话重赛验证

使用上面两份补丁构建运行器，重新生成与运行器摘要匹配的无线起点。把客户端源码与 verify-native-client-room.cs 一起编译成验证客户端。只对本机双席测试启用，正式客户端不自动接受重赛。

```text
python verify-native-client-room.py SERVER CLIENT CLIENT_ROOT ROM SAVE OUTPUT --transport WebRTC --seats 2 --ds-replicas --ds-audit-timed --ds-stage 0 --ds-rematch --ds-strict-aot
python verify-native-client-room.py --compare-ds-outputs OUTPUT --seats 2 --ds-stage 0 --ds-strict-aot
```

两局各为单回合 60 秒。首局结果出现后，验证客户端确认原作重赛菜单。原作回合号归零后，种子和按键消息使用独立的第二局编号。送入原作时还原为本局回合号。运行器在任务池中匹配唯一的规则或配装回调及其布局。无法识别时不得写入猜测地址。

复查四个进程的启动、两次结算及中间归零记录，核对最后一次结算与客户端公布的结果。严格运行同时要求两次从 3600 计时到零、每局 591 个角色状态采样点一致、派发计数连续、无解释或未解析入口。报告绑定客户端日志和副本轨迹。这个脚本只验证同会话重赛，不覆盖回厅重开、跨设备和真机。

### 重赛菜单的计时

验证客户端按每个本地副本首局实际读到的有效计时帧数 `liveFrames` 调整重赛规则页的触摸与确认。60 秒单回合从 3,541 开始报告有效时钟。每个菜单显示帧（从 0 开始）对应脚本时刻 `1 + floor(frame * 3541 / clamp(liveFrames, 3541, 7082))`。首次触摸、首次确认和停止等待分别为脚本时刻 180、300 和 1,801。该换算仅用于确认重赛后至第二局首次有效时钟之间，包含开局倒计时。结算页操作、网络开场超时、种子和对战输入仍按原规则处理。

复测时检查验证客户端每个副本的 `DS menu` 记录和两次结算，核对以下边界。表内显示帧从 1 开始。首局节奏仅用于估算下一次菜单节奏，发生变化时仍需复查。

| 首局有效帧数 | 首次触摸 | 首次确认 | 首次超出等待上限 |
| --- | ---: | ---: | ---: |
| 3,541 | 180 | 300 | 1,801 |
| 5,315 | 270 | 450 | 2,703 |
| 7,082 及以上 | 359 | 599 | 3,601 |

## 排除旧 ARM7 游戏库

在 Rust AOT 补丁后应用 `ndsrecomp-boksol-rust-arm7.patch`。保留参考构建，在实验构建中设置 `-DBOKSOL_RUST_ARM7=ON` 和 `-DBOKSOL_DS_OBJECT=目标文件绝对路径`。只接受一个 ALKJ 源码组，禁用预编译归档、原生 ARM7 和离线 ARM7。该选项在验证注册顺序后移除 ARM7 游戏函数和派发表，保留 ARM9 游戏库和两核 FreeBIOS。关闭开关可恢复原构建。

1. 用上次目标文件重新链接并采集启动和对战。起点必须由本次运行器生成。在旧游戏库被移除后，允许采集模式记录空缺。仅严格运行可计入零回退。
2. 把新增的两席启动和四份房间轨迹与先前输入一同传给 `--expand --emit`。重新编译对象和链接。Thumb 软件中断及异常返回使用新旧运行器不共享的返回码，必须同步更新 Rust 生成器和宿主补丁。
3. 核对生成的 title_bank_registry.cpp 和 nds_banks.vcxproj 中没有 `alkj_arm7`。用 MSVC 的 `lib /list nds_banks.lib` 核查实际归档。第 27 版含 41 个 ARM9 游戏对象和 4 个 FreeBIOS 对象。生成器仍读旧 ARM7 重定位派发表中的入口地址，指令取自固定镜像。
4. 重建起点后，用相同运行器和存档执行严格启动及联机检查。移除旧库本身不能证明没有使用解释器。

## 移除两核旧游戏库

第 30 版使用内置对战存档。保留各次采集的原始输入，尤其需要完整的结算及重赛，提前截取的房间轨迹会遗漏结算分支。用同一日版镜像、配置和存档单独采集强制解释启动路径，替代旧 ARM7 派发表入口。以下命令在仓库根执行，`$traces` 为此前逐轮采集的 JSON 或 JSONL 路径数组，包含两核撤去旧游戏库后重建两席起点及四个运行器的整局采集，排除旧 C 派发表。每一步使用独立输出目录。

```powershell
python -B rom-tools/verify-ds-recomp-boot.py $referenceRunner $rom $capture --config $config --save $save --wireless-entry --frames 1594 --collect-reference-sites
cargo run --locked --offline --manifest-path rom-tools/Cargo.toml --bin boksol-ds-aot -- --expand --emit $rom @traces "$capture/ds-sites.jsonl" "$out/sites30.rs"
rustc --edition 2024 --crate-type lib --emit obj -C panic=abort -C opt-level=1 -A unused_parens "$out/sites30.rs" -o "$out/sites30.obj"
```

编译运行器时保留原有 FreeBIOS 和宿主配置，设置 BOKSOL_DS_OBJECT 指向新对象。将 BOKSOL_RUST_ARM7 设为 OFF，该开关仅用于保留 ARM9 游戏库的过渡构建。清空 NDS_TITLE_BANK_DIR、NDS_TITLE_BANK_DIRS、NDS_TITLE_ROM_SHA1、NDS_TITLE_ROM_SHA1S 和 NDS_PREBUILT_BANK_ARCHIVE。确认关闭原生及离线 ARM7、Dynarmic 和其他游戏专用优化。重新生成起点并核对部署的运行器摘要。

```powershell
python -B rom-tools/verify-ds-bank-build.py $build --run $boot --run $room
python -B rom-tools/verify-native-client-room.py --compare-ds-outputs $room --ds-strict-aot --ds-boot-reference $boot --seats 2 --ds-stage 0
```

第一项读取 Windows MSVC Release 构建的 CMake 缓存、注册表源码、COFF 库成员和链接读写记录，核对 Rust 对象、四个 FreeBIOS 对象及运行器摘要。该检查针对当前构建布局，不能证明任意第三方库内容或解释器已经从二进制移除。第二项复查原始启动和对局证据。无旧游戏库时，强制解释没有旧表命中可丢弃，旧报告中 native_path_exercised 为 false。此时须逐核核对编译侧 Rust 指令总数与强制解释侧指令总数相同且非零，复核强制模式、回退和未解析计数，以及双屏、寄存器、周期、PCM。原报告保留，采集与验收分开运行。

## 分离严格运行器与参考运行器

在上节无游戏库的构建中，先将可强制解释的运行器另存为 `$ref`。最后应用 `ndsrecomp-boksol-static-only.patch`，保留同一 Rust 对象和 FreeBIOS 配置，重新配置 CMake 时追加 `-DBOKSOL_STATIC_ONLY=ON` 并重建 Release 的 nds_runner。该目标以 boksol_static.cpp 代替 tier3.cpp，取消链接 nds_armv4t。未覆盖位点计入对应 CPU 的未解析次数并停机。关闭该选项可重建参考运行器。

以下示例用内置档，运行目录须为新目录。用严格版重新生成两席起点，按同会话重赛步骤生成 `$room`。满级测试档需要在生成起点和启动对照两处都加 `--slot-delay 160`，启动帧数改为 1754，房间也要使用同一份存档。

```powershell
$runner = Join-Path $build Release/nds_runner.exe
python -B rom-tools/verify-ds-recomp-boot.py $runner $rom $boot --config $config --save $save --frames 1594 --wireless-entry --strict-aot --reference-runner $ref
python -B rom-tools/verify-ds-bank-build.py $build --static-only --reference-runner $ref --run $boot --run $room
python -B rom-tools/verify-native-client-room.py --compare-ds-outputs $room --seats 2 --ds-stage 0 --ds-strict-aot --ds-boot-reference $boot
```

第一步校验两个不同的运行器摘要、严格版标记及两核执行计数。第二步核对 MSVC 工程和实际链接输入，可保留未参与链接的旧构建文件。第三步复查启动逐帧记录、房间采样和结算。严格版单独传入强制解释参数应在第一帧完成前停机。该构建仍需 C++ 宿主及 FreeBIOS。

## 无线任务回调验证

第 31 版满级档偶发重赛停机地址为 `0x02105258`。第 32 版在 `--expand` 时，仅对 ALKJ 1.0 的 ARM9 overlay 65 识别传给 `0x020102e0` 的回调对。要求同一镜像内连续可达的两条无条件 ARM PC 相对字加载分别写入 r1、r2，下一条 BL 指向注册函数。两个字面量和两个入口都必须对齐且位于镜像内。沿新增入口继续遍历，直至没有新入口。`--audit` 的 `callback_entries_added` 只统计额外发现的入口，不表示运行时执行次数。

本地独立测试直接链接交给运行器的 Rust 对象。用提取器输出的 `alkj_arm9_ov65.bin`，读取回调地址和首条指令。测试检查分派结果、全部寄存器、状态字和两次栈写入。以下命令在仓库根目录运行，路径均指向本地实验目录。

```powershell
rustc --edition 2024 -C "link-arg=$object" rom-tools/verify-ds-wireless-callback.rs -o "$work/check-callback.exe"
if ($LASTEXITCODE) { throw "callback probe build failed" }
& "$work/check-callback.exe" "$banks/alkj_arm9_ov65.bin"
if ($LASTEXITCODE) { throw "callback probe failed" }
```

负对照可链接第 31 版对象，再向测试程序追加 `--expect-miss`。该模式要求派发失败且没有写入和寄存器变化。两种测试都不能取代双席重赛。若要证明某次实战实际执行了该回调，还需该次运行的指令级证据。

## 双席同房重赛逐帧对照

在已应用前述补丁的本地运行器源码上，应用 `ndsrecomp-boksol-frame-tape.patch`。Windows 混合行尾工作副本使用 `git -c core.autocrlf=true apply`。在两个独立 MSVC Release 构建目录中使用相同的 Rust 对象、FreeBIOS 和无旧游戏库配置，严格版开启 BOKSOL_STATIC_ONLY，参考版关闭。补丁使用 Windows 的 BCrypt 计算 SHA-256。原无线实现的默认应答与确认缓冲区改为清零初始化，避免未赋值字节进入网络。两版都需此修复。

先用严格版重建双席起点。以下命令在仓库根目录使用本地受信任的运行器、ROM、存档及起点，房间和回放各使用一个新目录。仅在采集命令期间设置录制环境变量。每个副本会在自己的游戏数据目录生成 `qa-seatN.bkt`。运行器和参考程序都保留在本地。回放目录包含 ROM 副本、存档、起点、输入和网络载荷，不得入库或分发。

```powershell
$env:BOKSOL_QA_TAPE = "record"
try {
    python -B rom-tools/verify-native-client-room.py $server $client $clientRoot $rom $save $room --transport WebRTC --seats 2 --ds-replicas --ds-audit-timed --ds-stage 0 --ds-rematch --ds-strict-aot
    if ($LASTEXITCODE) { throw "room recording failed" }
} finally {
    Remove-Item Env:BOKSOL_QA_TAPE
}
python -B rom-tools/verify-ds-room-tape.py $build $referenceBuild $room $clientRoot $rom $save $replay
if ($LASTEXITCODE) { throw "reference replay failed" }
python -B rom-tools/verify-ds-room-tape.py --review-radio $replay
```

- 第一步保留原客户端的按键、触摸、规则、种子和无线数据。每次轮询记录通过验证的数据包及轮询结束位置，记录等待结果并校验发送数据。第二次结算时先封存记录再通知客户端，避免较早完成的进程在排空队列时被终止导致尾部缺失。
- 第二步核对构建、原房间证据、起点、每次结算及结算时两核累计指令数。每个参考进程加载同席起点后重新启用强制解释，离线读入该副本的输入与无线记录，不建立本机无线连接。可以用 `--jobs 1` 顺序执行。所有副本正常结束并完整消费记录后才写出 verified.json。
- 每个 VBlank 比较双屏像素及 PCM 摘要、采样数、CPU 可见和分组寄存器、状态字、周期、指令数、调度及设备事件计数、原作状态、种子与回合。当前模式的寄存器取自 R 数组，按运行器 bank_out 的规则将当前组备份同步到比较副本，保留未激活组和各组 SPSR。没有修改运行状态。事件计数涵盖 DMA、定时器、IPC、SPI 和中断等，未比较全部设备内部状态或全部 RAM。
- 第三步重新读取本地副本和参考日志，检查摘要及两个客户端内四个方向的直连无线数据包。要求数量、顺序和内容逐包一致。该检查不替代跨设备网络测试。

## Rust 联机时钟回归

完成上节的独立参考对照后，保留整个回放目录。在已加录制补丁的源码上应用 `ndsrecomp-boksol-rust-clock.patch`。从仓库根目录执行以下命令，`$work` 指向本地实验目录。为候选运行器使用新的 MSVC Release x64 构建目录 `$clockBuild`，沿用严格版的游戏对象和配置，增加 `"-DBOKSOL_DS_CLOCK_OBJECT=$clockObject"`，保留 `-DBOKSOL_STATIC_ONLY=ON`。参考构建保留 C++ 时钟，不指定该对象。

```powershell
$clockObject = Join-Path $work "clock.obj"
rustc --edition 2024 --crate-type lib --emit obj -C panic=abort -C opt-level=3 rom-tools/src/bin/ds/clock.rs -o $clockObject
if ($LASTEXITCODE) { throw "clock compile failed" }
# 另行完成上述 CMake 配置和编译，随后核对链接和回放。
python -B rom-tools/verify-ds-bank-build.py $clockBuild --static-only
if ($LASTEXITCODE) { throw "clock link check failed" }
python -B rom-tools/verify-ds-room-tape.py --check-clock $clockBuild $replay $save $newOutput
if ($LASTEXITCODE) { throw "clock replay failed" }
```

`$newOutput` 必须是新目录。工具复查基线的无线包、参考日志、游戏对象、ROM、存档和各席起点。只在离线回归时复用原录制起点，实际开房须重新生成匹配新运行器的起点。候选进程使用 `check-clock`，每帧检查静态派发，四份记录均完整通过才生成 `clock.json`。强制解释回放单独使用 `replay` 和 `verified.json`。两个模式的完成标记互不通用。

第 35 版 Rust 代码计算 LCD、SPU、RTC、系统和无线事件中的最早时刻、空闲定时器唤醒边界、ARM9 目标与 ARM7 追赶时间。设备提供的期限、空闲判定、实际推进和事件派发仍由 C++ 完成。离线记录重现已测输入，无法验证新运行器在实时网络下的到包时序。

## 同一客户端结束对战后重新建房

先按本文顺序应用帧录制、Rust 时钟和[定时器补丁](#rust-定时器)，再应用 `ndsrecomp-boksol-radio-drain.patch`。重新构建严格运行器并生成对应起点，用本版 `verify-native-client-room.cs` 重新编译验证客户端。使用独立的本机中继，`$room` 必须是新目录。测试自动录制。房间码仅供本次运行使用。

```powershell
python -B rom-tools/verify-native-client-room.py $server $client $clientRoot $rom $save $room --transport WebRTC --seats 2 --ds-replicas --ds-audit-timed --ds-stage 0 --ds-rematch --ds-strict-aot --ds-reopen
if ($LASTEXITCODE) { throw "lobby run failed" }
python -B rom-tools/verify-ds-room-tape.py --review-lobby $room
if ($LASTEXITCODE) { throw "lobby evidence mismatch" }
```

- 两个验证客户端各自沿用同一个进程和游戏数据目录。首间房完成对战、原房重赛、结果同步和会话释放后，仅归档验证录制及日志。房主再用新码建房，客人等房主注册后加入，再次完成两局。每间房内部核对四个进程的连续性，重开后核对四个新进程。正式大厅的窗口切换和按钮操作仍需另测。
- 首间房证据位于 `$room`，第二间房位于 `$room/reopen`。复核命令比对未拆分的客户端日志、两间房的规则与存档摘要、四个副本的开局配置及首帧、原作时钟采样、派发计数、结算和两个方向的无线包。首帧包括输入、无线轮询、PCM、双屏、种子、两核及设备计数。每次绑定的本机 UDP 端口可改变。首帧一致不能证明未观察的内部队列全部清空。
- 单席第二次结算时封存 `qa-seatN.bkt`，同一进程仍可能继续响应对端。第 38 版把封存后的直连收发另写到 `qa-seatN.bkd`。每个文件以席位号、封存帧号和收发计数开头。按方向拼接收发摘要，要求截至任一端结算已观察到的每个包都有精确对应，且双方共同记录的后续包内容和次序一致。仅一方在自身封存后继续观察到的尾包单列，不能据此证明全部后续包送达。复核时检查两类文件哈希。旧录制缺少后续证据时，`--review-radio` 仍要求原始收发序列完全一致。
- 如需独立解释逐帧对照，分别以上述两个目录为房间输入执行“双席同房重赛逐帧对照”的回放步骤，各用新的输出目录。保留整个证据目录在本地。

## Rust 定时器

第 37 版在 Rust 时钟补丁之后追加 `ndsrecomp-boksol-rust-timers.patch`。按“Rust 联机时钟回归”重新编译 `clock.rs`，其中已包含 `timer.rs`。旧版时钟对象不含定时器入口。构建检查输出的 `clock_sources` 应包含 `io.cpp`、`scheduler.cpp`、`wifi_net.cpp` 和 `boksol_pipe.cpp`。只有后三项时仍是第 35 版的迁移范围。

每核四个定时器按顺序推进，Rust 计算下一溢出时间、分频余数、重载及向下一级传递的溢出次数。级联通道依靠前一通道推进。C++ 保留计时器寄存器存储、总线读写、系统周期换算和中断派发。使用 `cargo test --locked --offline --manifest-path rom-tools/Cargo.toml` 检查逐周期模型与批量推进，再按上节时钟回归步骤执行严格回放。

在 MSVC x64 开发环境中还可用实际链接的 Rust 对象直接复验。以下命令从本地可信的已打补丁源码提取两个分支，以相同的中断记录函数分别执行。输出目录必须不存在，生成的源码和程序保留在本地。

```powershell
python -B rom-tools/verify-ds-timers.py "$runnerSource/src/io.cpp" $clockObject "$work/timer-check"
if ($LASTEXITCODE) { throw "timer comparison failed" }
```

固定种子生成 100 万组状态，包含两个 CPU、停用通道、分频、连锁溢出和大跨度推进。检查寄存器、分频余数、溢出统计、中断请求顺序和下一溢出时间。此处没有调用真实中断控制器，需另用完整运行器验证。

## Rust 中断控制与唤醒

在第 38 版补丁之后应用 `ndsrecomp-boksol-rust-irq.patch`。沿用 Rust 时钟构建步骤，重新编译 `clock.rs` 得到含 `irq.rs` 和 `timer.rs` 的新对象，并在新构建目录链接严格运行器。参考运行器不传入 Rust 时钟对象。沿用本地可信的已打补丁源码，在 MSVC x64 环境中使用未占用的输出目录。

```powershell
python -B rom-tools/verify-ds-irq.py "$runnerSource/src/io.cpp" $clockObject "$work/irq-check"
if ($LASTEXITCODE) { throw "IRQ comparison failed" }
```

工具从同一份 io.cpp 提取两个编译分支，用固定种子连续执行 100 万次设备请求、清除、IME/IE 写入和 IF 确认。每步比较两核寄存器、中断缓存、唤醒条件、执行期限失效次数和 FIFO 检查次数。模拟 FIFO 条件持续成立时会重新发出请求，验证回调写入没有被旧状态覆盖。此测试单独验证控制逻辑，完整回归仍须执行无线入口和双席录制回放。

ARM7 允许在 IME 关闭时唤醒，真正投递中断仍需要 IME。ARM9 的唤醒也受 IME 控制，且仅 ARM9 支持 IF 高半字确认。保存与加载仍由 C++ 管理寄存器，恢复后重新计算两核的派生缓存。中断向量进入、设备回调和调度期限失效仍由宿主执行。

## 第 40 版异常处理复验

在第 39 版 IRQ 补丁之后应用 `ndsrecomp-boksol-rust-exception.patch`。按前文步骤重编 `clock.rs`，确保新对象包含 `exception.rs`。使用新构建目录链接严格运行器，保留独立的 C++ 参考运行器。在 MSVC x64 环境运行以下命令，输出目录应未被占用。

```powershell
python -B rom-tools/verify-ds-exception.py $runnerSource $clockObject "$work/exception-check"
if ($LASTEXITCODE) { throw "Exception comparison failed" }
```

完成 100 万次操作对照后，复跑满级档无线入口与双席录制。实时建房需单独验证。

## 第 41 版双核 IPC FIFO 与单局复验

在第 40 版异常处理补丁之后应用 `ndsrecomp-boksol-rust-ipc.patch`。Windows 建议使用 LF 源文件和 `git -c core.autocrlf=false apply`，避免行尾转换影响逐字节复验。重编 clock.rs 并在独立目录构建严格运行器。只有定义 BOKSOL_DS_RUST_CLOCK 的 io.cpp 走 Rust FIFO。队列数组仍由运行器持有，保持快照布局，发送计数和诊断在真正入队前更新。

在 MSVC x64 环境执行以下命令。输入为本地可信的已打补丁源码和同次构建的时钟对象，输出目录须为新路径。

```powershell
python -B rom-tools/verify-ds-ipc.py "$runnerSource/src/io.cpp" $clockObject "$work/ipc-check"
if ($LASTEXITCODE) { throw "IPC comparison failed" }
```

测试从同一个 io.cpp 提取两种实现，替换诊断和 IRQ 回调以观察调用顺序、参数及发生时的队列状态。固定序列覆盖禁用发送、满写、空读、清空、写一清错、双中断及环形回绕，随后用固定种子补足 100 万次操作。回调采样不包含调度器周期，联机时序还需整局对照。

### 双席林地单局

按前文步骤从本版严格运行器生成两席起点。使用满级档第 3 槽，延迟 160 帧确认。沿用验证客户端的录制环境和位置参数，启用 `--seats 2 --ds-replicas --ds-rounds 1 --ds-seconds 60 --ds-audit-timed --ds-strict-aot --ds-stage 1 --transport WebRTC`。不要同时传入重赛或回厅参数。输出目录中应有每席的 AOT 计数和两份 BKT2 录制。

```powershell
python -B rom-tools/verify-ds-room-tape.py --single $build $referenceBuild $room $clientRoot $rom $save $replay
if ($LASTEXITCODE) { throw "Single match replay failed" }
python -B rom-tools/verify-ds-room-tape.py --review-radio $replay
if ($LASTEXITCODE) { throw "Radio comparison failed" }
```

默认模式仍要求连续两局。单局模式要求清单和所有录制都未开启重赛，每个副本只出现一次原作结算，核对所属客户端的成绩和首次结算时的双核计数。不得将单局通过计入回厅重开或重赛覆盖。

## 系统事件、IPCSYNC 和 DMA

在 FIFO 补丁之后应用 `ndsrecomp-boksol-rust-events.patch`，重编 clock.rs。严格构建使用该对象，独立参考不传该对象。使用可信源码与 MSVC x64 环境，在私有工作区执行以下组件回归。输出目录应未被占用。

```powershell
foreach ($name in 'sync', 'events', 'dma') {
    python -B "rom-tools/verify-ds-$name.py" "$runnerSource/src/io.cpp" $clockObject "$work/$name" *> "$work/$name.log"
    if ($LASTEXITCODE) { throw "$name failed" }
}
```

按前文重新执行 --expand --audit 和 --expand --emit。overlay 65 的连续 CMP、ADDLS 和完整无条件分支表须在同一镜像，所有目标在界内。switch_branches_added 是新增分支位点数。重新编译生成对象，重新链接运行器，再用 build-ds-native-checkpoints.py 的 --jobs 4 并行准备四席起点，默认仍串行。满级档第 3 槽加 --slot-delay 160。

三四席使用 verify-native-client-room.py 的 --ds-replicas --ds-audit-timed --ds-strict-aot --ds-rounds 1 --ds-seconds 60 和对应 --seats。关闭仅支持双席的 BOKSOL_QA_TAPE。分别统计发送方和接收方各自结算后的包，不能由局部顺序推断另一席的结算时间。
