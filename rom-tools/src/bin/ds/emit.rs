// SPDX-License-Identifier: MPL-2.0
use super::{ROM, Result, arm, main_bank, overlay, span, thumb, word};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, fmt::Write as _, fs, io::Write as _, path::Path};

#[derive(Deserialize)]
struct Event {
    cpu: u8,
    phase: u8,
    thumb: u8,
    pc: u32,
    raw: u32,
}

pub fn generate(
    rom: &[u8],
    traces: &[std::ffi::OsString],
    out: &Path,
    audit: bool,
    expand: bool,
) -> Result<()> {
    if format!("{:x}", Sha256::digest(rom)) != ROM {
        return Err("expected ALKJ 1.0".into());
    }
    let fat = span(rom, word(rom, 0x48)?, word(rom, 0x4c)?)?;
    let table = span(rom, word(rom, 0x50)?, word(rom, 0x54)?)?;
    let (nine, code9) = main_bank(rom, "arm9", 0x20)?;
    let (seven, code7) = main_bank(rom, "arm7", 0x30)?;
    let mut banks = vec![
        (0, nine.load_address, code9),
        (1, seven.load_address, code7),
    ];
    let mut wireless = None;
    for row in table.as_chunks::<32>().0 {
        let (b, data) = overlay(rom, fat, row)?;
        if word(row, 0)? == 65 {
            wireless = Some(banks.len());
        }
        banks.push((0, b.load_address, data));
    }
    // The input list is explicit so a stale capture cannot silently join a run.
    let mut unique = BTreeSet::new();
    let mut inputs = Vec::new();
    let mut entries = BTreeSet::new();
    for trace in traces {
        let path = Path::new(trace);
        let input = fs::read(path)?;
        if path
            .file_name()
            .is_some_and(|f| f == "alkj_arm7_alias_027cfc08_dispatch.c")
        {
            let pcs = arm7_entries(std::str::from_utf8(&input)?)?;
            inputs.push(serde_json::json!({"sha256":format!("{:x}", Sha256::digest(&input)),"arm7_static_entries":pcs.len()}));
            entries.extend(pcs);
            continue;
        }
        let events = parse(&input).map_err(|e| format!("{}: {e}", path.display()))?;
        let before = unique.len();
        let n = collect(&mut unique, events).map_err(|e| format!("{}: {e}", path.display()))?;
        inputs.push(serde_json::json!({"sha256":format!("{:x}", Sha256::digest(&input)), "events":n, "added":unique.len()-before}));
    }
    let mut issues = std::collections::BTreeMap::<String, usize>::new();
    let mut sites = BTreeSet::new();
    // A literal may occur at the same PC in many overlays. Only seed
    // traversal from sites whose instruction bytes identify one image.
    let mut seeds = vec![BTreeSet::new(); banks.len()];
    let mut ambiguous = 0usize;
    let mut isa = [[0usize; 2]; 2];
    for (cpu, thumb, pc, raw) in unique {
        let e = Event {
            cpu,
            thumb,
            pc,
            raw,
            phase: 1,
        };
        if e.cpu > 1 || e.thumb > 1 || e.pc & (3 >> e.thumb) != 0 || (e.thumb == 1 && e.raw > 65535)
        {
            return Err(format!("unsupported mode/CPU at {:#010x}", e.pc).into());
        }
        let mut matches_bank =
            banks
                .iter()
                .enumerate()
                .filter_map(|(index, (cpu, base, bytes))| {
                    // ALKJ 1.0 copies sections to ITCM and WRAM. These offsets were
                    // inferred from contiguous matches. Validate every word and never
                    // apply a main binary relocation to overlays.
                    let matches = |at: usize| {
                        (e.pc as usize).checked_sub(at).and_then(|off| {
                            if e.thumb == 0 {
                                word(bytes, off).ok()
                            } else {
                                Some(
                                    u16::from_le_bytes(span(bytes, off, 2).ok()?.try_into().ok()?)
                                        as usize,
                                )
                            }
                        }) == Some(e.raw as usize)
                    };
                    (*cpu == e.cpu
                        && (matches(*base)
                            || match (index, e.pc) {
                                (0, 0x01ff8000..=0x01ff8fff) => matches(0x01f9d540),
                                (1, 0x027e0000..=0x027f82b7) => matches(0x027cfc08),
                                (1, 0x037f8000..=0x0380ffff) => matches(0x037f7e50),
                                _ => false,
                            }))
                    .then_some(index)
                });
        let Some(index) = matches_bank.next() else {
            if !audit {
                return Err(format!("no matching ROM code at {:#010x}", e.pc).into());
            }
            *issues
                .entry(format!(
                    "CPU{} unmatched ROM page {:#010x}",
                    e.cpu,
                    e.pc & !4095
                ))
                .or_default() += 1;
            continue;
        };
        isa[cpu as usize][thumb as usize] += 1;
        let site = (cpu, thumb, pc, raw);
        if matches_bank.next().is_none() {
            seeds[index].insert(site);
        } else {
            ambiguous += 1;
        }
        sites.insert(site);
    }
    // Static migration seeds are not observations. Read instruction bits
    // from the pinned input image, never from the legacy generated C.
    let observed = sites.len();
    for pc in entries {
        let raw = word(&banks[1].2, (pc - 0x027cfc08) as usize)? as u32;
        sites.insert((1, 0, pc, raw));
    }
    let imported = sites.len() - observed;
    if sites.is_empty() && issues.is_empty() {
        return Err("empty instruction trace".into());
    }
    let seed_counts: Vec<_> = seeds.iter().map(BTreeSet::len).collect();
    let mut expansion = std::collections::BTreeMap::new();
    if expand {
        for (i, (_, base, bytes)) in banks.iter().enumerate().skip(2) {
            if seeds[i].is_empty() {
                continue;
            }
            let initial = seeds[i].len();
            let mut callbacks = 0;
            let mut switches = 0;
            let stops = loop {
                let (_, stops) = super::reach::expand(
                    &mut seeds[i],
                    0,
                    *base as u32,
                    bytes,
                    *base as u32,
                    (*base + bytes.len()) as u32,
                );
                if wireless != Some(i) {
                    break stops;
                }
                let new = super::reach::wireless_callbacks(&mut seeds[i], *base as u32, bytes);
                let cases = super::reach::wireless_switches(&mut seeds[i], *base as u32, bytes);
                switches += cases;
                if new + cases == 0 {
                    break stops;
                }
                callbacks += new;
            };
            let added = seeds[i].len() - initial;
            let before = sites.len();
            sites.append(&mut seeds[i]);
            expansion.insert(
                format!("overlay_{}", i - 2),
                serde_json::json!({
                    "reachable_added": added,
                    "callback_entries_added": callbacks,
                    "switch_branches_added": switches,
                    "distinct_added": sites.len() - before,
                    "boundaries": stops,
                }),
            );
        }
        for (name, cpu, base, start, end) in [
            (
                "arm9",
                0,
                nine.load_address as u32,
                nine.load_address as u32,
                (nine.load_address + banks[0].2.len()) as u32,
            ),
            (
                "arm7",
                1,
                seven.load_address as u32,
                seven.load_address as u32,
                (seven.load_address + banks[1].2.len()) as u32,
            ),
            ("arm9_itcm", 0, 0x01f9d540, 0x01ff8000, 0x01ff9000),
            ("arm7_ram", 1, 0x027cfc08, 0x027e0000, 0x027f82b8),
            ("arm7_wram", 1, 0x037f7e50, 0x037f8000, 0x03810000),
        ] {
            let (added, stops) =
                super::reach::expand(&mut sites, cpu, base, &banks[cpu as usize].2, start, end);
            expansion.insert(
                name.to_string(),
                serde_json::json!({"added":added,"boundaries":stops}),
            );
        }
    }
    let (mut src, counts) = compile(sites, audit, issues)?;
    if audit {
        let mut report: serde_json::Value = serde_json::from_str(&src)?;
        report["expansion"] = serde_json::to_value(expansion)?;
        report["observed"] = serde_json::json!({
            "arm9": {"arm": isa[0][0], "thumb": isa[0][1]},
            "arm7": {"arm": isa[1][0], "thumb": isa[1][1]},
            "ambiguous": ambiguous,
            "unique_main9": seed_counts[0],
            "unique_main7": seed_counts[1],
            "unique_overlay": &seed_counts[2..],
        });
        report["imported_additional_arm7_sites"] = imported.into();
        report["inputs"] = serde_json::Value::Array(inputs);
        report["rom_sha256"] = ROM.into();
        src = serde_json::to_string_pretty(&report)?;
    }
    fs::File::create_new(out)?.write_all(src.as_bytes())?;
    println!("Lowered sites: ARM9 {}, ARM7 {}", counts[0], counts[1]);
    Ok(())
}

fn compile(
    sites: BTreeSet<(u8, u8, u32, u32)>,
    audit: bool,
    mut issues: std::collections::BTreeMap<String, usize>,
) -> Result<(String, [usize; 2])> {
    let mut src = String::from(include_str!("runtime.rs"));
    src.push_str(r#"
/// # Safety
/// regs and flags point to distinct, initialized copies of the register file and CPSR.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn boksol_ds_step(cpu:u32,pc:u32,raw:u32,regs:*mut [u32;16],flags:*mut u32)->u32 {
    let (r,p)=unsafe {(&mut *regs,&mut *flags)};
    if r[15]!=pc {return 0;}
    match (cpu,(*p&T)>>5,pc>>9) {
"#);
    let mut pages = std::collections::BTreeMap::new();
    let mut counts = [0usize; 2];
    let mut unsupported = Vec::new();
    for (cpu, mode, pc, raw) in sites {
        let result = if mode == 1 {
            thumb::lower(cpu, raw).map(|body| ("true", body))
        } else {
            arm::condition((raw >> 28).min(14))
                .and_then(|cond| Ok((cond, arm::lower(cpu, pc, raw)?)))
        };
        let (cond, body) = match result {
            Ok(x) => x,
            Err(e) if audit => {
                unsupported.push(serde_json::json!({
                    "cpu":cpu, "thumb":mode, "pc":pc, "raw":raw, "reason":e.to_string()
                }));
                *issues
                    .entry(format!("CPU{cpu} mode {mode} {e}"))
                    .or_default() += 1;
                continue;
            }
            Err(e) => return Err(format!("at {pc:#010x} ({raw:#010x}): {e}").into()),
        };
        counts[cpu as usize] += 1;
        if !audit {
            writeln!(
                pages
                    .entry((cpu, mode, pc >> 9))
                    .or_insert_with(String::new),
                "({pc},{raw})=>{{r[15]={};if {cond} {{{body}}}else{{NORMAL}}}},",
                pc.wrapping_add(4 >> mode)
            )?;
        }
    }
    if audit {
        src = serde_json::to_string_pretty(
            &serde_json::json!({"lowered":counts,"issues":issues,"unsupported":unsupported}),
        )?;
    } else {
        let mut bodies = String::new();
        for ((cpu, mode, page), code) in pages {
            let name = format!("page_{cpu}_{mode}_{page}");
            writeln!(src, "({cpu},{mode},{page})=>{name}(pc,raw,r,p),")?;
            writeln!(
                bodies,
                "#[inline(never)] fn {name}(pc:u32,raw:u32,r:&mut [u32;16],p:&mut u32)->u32{{match (pc,raw){{{code}_=>0}}}}"
            )?;
        }
        src.push_str("_=>0,\n}\n}\n");
        src.push_str(&bodies);
    }
    Ok((src, counts))
}

fn arm7_entries(text: &str) -> Result<BTreeSet<u32>> {
    const START: &str = "const NdsDispatchEntry g_dispatch_alkj_arm7_alias_027cfc08[] = {";
    const LEN: &str = "const unsigned g_dispatch_alkj_arm7_alias_027cfc08_len = ";
    let mut lines = text.lines().map(str::trim);
    if !lines.any(|line| line == START) {
        return Err("missing ARM7 dispatch table".into());
    }
    let mut pcs = BTreeSet::new();
    for line in lines.by_ref() {
        if line == "};" {
            break;
        }
        let (address, tail) = line
            .strip_prefix("{0x")
            .and_then(|s| s.split_once("u, 0u, alkj_arm7_alias_027cfc08_afunc_"))
            .ok_or("invalid ARM7 dispatch row")?;
        let pc = u32::from_str_radix(address, 16)?;
        if !tail.ends_with("},")
            || pc & 3 != 0
            || !(0x027e0000..0x027f82b8).contains(&pc)
            || !pcs.insert(pc)
        {
            return Err("invalid or duplicate ARM7 dispatch address".into());
        }
    }
    let declared: usize = lines
        .next()
        .and_then(|s| s.strip_prefix(LEN))
        .and_then(|s| s.strip_suffix("u;"))
        .ok_or("missing ARM7 dispatch count")?
        .parse()?;
    if pcs.is_empty() || declared != pcs.len() {
        return Err("incomplete ARM7 dispatch table".into());
    }
    Ok(pcs)
}

fn collect(unique: &mut BTreeSet<(u8, u8, u32, u32)>, events: Vec<Event>) -> Result<usize> {
    let mut n = 0;
    for e in events {
        // 0 entry, 1 before step, 2 after step, 3 exit
        if e.phase > 3 {
            return Err("unknown trace phase".into());
        }
        if e.phase == 1 {
            unique.insert((e.cpu, e.thumb, e.pc, e.raw));
            n += 1;
        }
    }
    if n == 0 {
        return Err("no instruction events in trace".into());
    }
    Ok(n)
}

fn parse(input: &[u8]) -> Result<Vec<Event>> {
    if input.iter().find(|x| !x.is_ascii_whitespace()) == Some(&b'[') {
        Ok(serde_json::from_slice(input)?)
    } else {
        Ok(serde_json::Deserializer::from_slice(input)
            .into_iter()
            .collect::<serde_json::Result<_>>()?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unsupported_cp15_forms_are_reported_and_cannot_be_emitted() {
        let cases = BTreeSet::from([
            (0, 0, 4, 0xee11ff10),  // MRC into PC updates flags
            (1, 0, 8, 0xee110f10),  // ARM7 has no CP15
            (0, 0, 12, 0xee110e10), // other coprocessor
        ]);
        let (report, counts) = compile(cases.clone(), true, Default::default()).unwrap();
        let report: serde_json::Value = serde_json::from_str(&report).unwrap();
        assert_eq!(counts, [0, 0]);
        let evidence = report["unsupported"].as_array().unwrap();
        assert_eq!(evidence.len(), cases.len());
        for ((cpu, mode, pc, raw), row) in cases.iter().zip(evidence) {
            assert_eq!(row["cpu"], *cpu);
            assert_eq!(row["thumb"], *mode);
            assert_eq!(row["pc"], *pc);
            assert_eq!(row["raw"], *raw);
            assert!(row["reason"].is_string());
            assert!(
                compile(
                    BTreeSet::from([(*cpu, *mode, *pc, *raw)]),
                    false,
                    Default::default()
                )
                .is_err()
            );
        }
    }

    #[test]
    fn validates_static_entries() {
        let sample = "const NdsDispatchEntry g_dispatch_alkj_arm7_alias_027cfc08[] = {\n{0x027E0000u, 0u, alkj_arm7_alias_027cfc08_afunc_027E0000, &v},\n};\nconst unsigned g_dispatch_alkj_arm7_alias_027cfc08_len = 1u;";
        assert_eq!(arm7_entries(sample).unwrap(), BTreeSet::from([0x027e0000]));
        for bad in [
            sample.replace("1u;", "2u;"),
            sample.replace("027E0000", "027E0001"),
            sample.replace("0u, 0u", "0u, 1u"),
        ] {
            assert!(arm7_entries(&bad).is_err());
        }
    }
    #[test]
    fn traces() {
        let e = r#"{"phase":1,"cpu":1,"pc":4,"raw":42,"thumb":0}"#;
        assert_eq!(parse(format!(" [{e}]").as_bytes()).unwrap()[0].raw, 42);
        assert_eq!(parse(format!("{e}\n{e}").as_bytes()).unwrap().len(), 2);
        assert!(parse(format!("{e}\n{{").as_bytes()).is_err());
        let mut sites = BTreeSet::new();
        assert_eq!(
            collect(&mut sites, parse(format!("{e}\n{e}").as_bytes()).unwrap()).unwrap(),
            2
        );
        assert_eq!(sites.len(), 1);
        // Entry and exit records may surround valid single-step events.
        let exit = e.replace("\"phase\":1", "\"phase\":3");
        assert_eq!(
            collect(
                &mut sites,
                parse(format!("[{e},{exit}]").as_bytes()).unwrap()
            )
            .unwrap(),
            1
        );
        assert!(
            collect(
                &mut sites,
                parse(exit.replace("\"phase\":3", "\"phase\":4").as_bytes()).unwrap()
            )
            .is_err()
        );
        assert!(collect(&mut sites, vec![]).is_err());
        assert!(
            collect(
                &mut sites,
                vec![Event {
                    cpu: 1,
                    phase: 0,
                    thumb: 0,
                    pc: 0,
                    raw: 0
                }]
            )
            .is_err()
        );
    }

    #[test]
    fn compile_and_execute_synthetic_sites() {
        use std::process::Command;
        let (mut src, counts) = compile(
            BTreeSet::from([
                (0, 0, 4, 0xe2b10001),   // ADCS r0,r1,#1
                (0, 0, 8, 0x03a00002),   // MOVEQ r0,#2
                (0, 1, 8, 0x2100),       // MOVS r1,#0
                (1, 0, 8, 0xe12fff1e),   // BX lr
                (0, 0, 512, 0xe8a00006), // STMIA r0!, {r1,r2}
                (0, 0, 516, 0xe9300006), // LDMDB r0!, {r1,r2}
                (0, 0, 520, 0xe0c31294), // SMULL r1,r3,r4,r2
                (1, 1, 16, 0xdf03),      // SWI 3
                (1, 1, 18, 0x4770),      // BX lr
                (1, 0, 20, 0xe25ef004),  // SUBS pc,lr,#4
                (1, 0, 24, 0xe1010090),  // SWP r0,r0,[r1]
                (1, 0, 28, 0xe8d10100),  // LDMIA r1,{r8}^
                (1, 0, 32, 0xe8c10100),  // STMIA r1,{r8}^
                (0, 0, 36, 0xee010f10),  // MCR p15,0,r0,c1,c0,0
                (0, 0, 40, 0xee112f10),  // MRC p15,0,r2,c1,c0,0
                (0, 0, 44, 0xe0e72494),  // SMLAL r2,r7,r4,r4
                (0, 1, 48, 0x1c08),      // ADDS r0,r1,#0
                (0, 1, 50, 0xdf09),      // SWI 9
                (0, 0, 524, 0xe12fff3e), // BLX lr (target must be read first)
            ]),
            false,
            Default::default(),
        )
        .unwrap();
        assert_eq!(counts, [12, 7]);
        src.push_str(
            r#"
mod bus {
    use core::sync::atomic::{AtomicU32, Ordering::Relaxed};
    static CONTROL:AtomicU32=AtomicU32::new(0);
    #[unsafe(no_mangle)]
    extern "C" fn runtime_coproc_read(cp:u32,o:u32,n:u32,m:u32,k:u32)->u32{
        if (cp,o,n,m,k)==(15,0,1,0,0){CONTROL.load(Relaxed)}else{0}
    }
    #[unsafe(no_mangle)]
    extern "C" fn runtime_coproc_write(cp:u32,o:u32,n:u32,m:u32,k:u32,value:u32){
        if (cp,o,n,m,k)==(15,0,1,0,0){CONTROL.store(value,Relaxed);}
    }
    static USER_R8:AtomicU32=AtomicU32::new(0);
    #[unsafe(no_mangle)]
    extern "C" fn runtime_write_user_reg(i:u32,v:u32){
        if i==8 { USER_R8.store(v,Relaxed); }
    }
    #[unsafe(no_mangle)]
    extern "C" fn runtime_read_user_reg(i:u32)->u32{
        if i==8 {USER_R8.load(Relaxed)}else{0}
    }
    static WORDS:[AtomicU32;2]=[AtomicU32::new(0),AtomicU32::new(0)];
    #[unsafe(no_mangle)]
    extern "C" fn boksol_ds_read(a:u32,width:u32,seq:u32)->u32 {
        if a!=seq*4 || width!=4 {return 0;}
        WORDS[seq as usize].load(Relaxed)
    }
    #[unsafe(no_mangle)]
    extern "C" fn boksol_ds_write(a:u32,width:u32,seq:u32,v:u32){
        if a==seq*4 && width==4 {WORDS[seq as usize].store(v,Relaxed);}
    }
}
#[test]
fn shifts(){
    assert_eq!(lsl(1,32,0,true),(0,C));
    assert_eq!(lsr(N,0,0,false),(0,C));
    assert_eq!(lsr(N,0,0,true),(N,0));
    assert_eq!(asr(N,255,0,true),(u32::MAX,C));
    assert_eq!(ror(1,0,C,false),(N,C));
    assert_eq!(ror(N,32,0,true),(N,C));
}
#[test]
fn execute(){
    let mut r=[0u32;16];let mut p=C|31;r[15]=4;r[1]=0x7fff_fffe;
    let step=|cpu,pc,raw,r:&mut [u32;16],p:&mut u32|unsafe{boksol_ds_step(cpu,pc,raw,r,p)};
    assert_eq!(step(0,4,0xe2b10001,&mut r,&mut p),NORMAL);
    assert_eq!((r[0],p,r[15]),(N,N|V|31,8));
    let before=r;
    for (cpu,raw) in [(1,0x03a00002),(0,0x2100),(0,0x03a00003)]{
        assert_eq!(step(cpu,8,raw,&mut r,&mut p),0);
        assert_eq!(r,before);assert_eq!(p,N|V|31);
    }
    assert_eq!(step(0,8,0x03a00002,&mut r,&mut p),NORMAL);
    assert_eq!((r[0],r[15]),(N,12));
    r[15]=8;r[14]=9;
    assert_eq!(step(1,8,0xe12fff1e,&mut r,&mut p),BRANCH);
    assert_eq!(step(0,8,0x2100,&mut r,&mut p),NORMAL);
    assert_eq!((r[1],p,r[15]),(0,Z|V|T|31,10));
    p=31;r[15]=512;r[0]=0;r[1]=15;r[2]=7;
    assert_eq!(step(0,512,0xe8a00006,&mut r,&mut p),NORMAL);
    assert_eq!(r[0],8);r[1]=0;r[2]=0;
    assert_eq!(step(0,516,0xe9300006,&mut r,&mut p),LOAD);
    assert_eq!((r[0],r[1],r[2]),(0,15,7));
    r[4]=u32::MAX;
    assert_eq!(step(0,520,0xe0c31294,&mut r,&mut p),MUL);
    assert_eq!((r[1],r[3]),((-7i32) as u32,u32::MAX));
    r[14]=0x101;
    assert_eq!(step(0,524,0xe12fff3e,&mut r,&mut p),CALL);
    assert_eq!((r[14],r[15],p),(528,0x100,T|31));
    r[15]=16;r[14]=20;
    assert_eq!(step(1,16,0xdf03,&mut r,&mut p),SWI);
    assert_eq!(r[15],18);
    assert_eq!(step(1,18,0x4770,&mut r,&mut p),BRANCH);
    assert_eq!((p,r[15]),(31,20));
    p=0x92;r[14]=28;
    assert_eq!(step(1,20,0xe25ef004,&mut r,&mut p),EXCEPTION_RETURN);
    assert_eq!((r[15],p),(24,0x92));
    r[1]=0;r[0]=42;
    assert_eq!(step(1,24,0xe1010090,&mut r,&mut p),LOAD);
    assert_eq!(r[0],15);
    // IRQ shares r8 with user mode, FIQ has a private r8.
    assert_eq!(step(1,28,0xe8d10100,&mut r,&mut p),LOAD);
    assert_eq!(r[8],42);
    p=0x11;r[15]=28;r[8]=88;
    assert_eq!(step(1,28,0xe8d10100,&mut r,&mut p),LOAD);
    assert_eq!(r[8],88);
    write(0,4,0,99);
    assert_eq!(step(1,32,0xe8c10100,&mut r,&mut p),NORMAL);
    assert_eq!(read(0,4,0),42);
    r[0]=u32::MAX;
    assert_eq!(step(0,36,0xee010f10,&mut r,&mut p),MCR);
    assert_eq!(step(0,40,0xee112f10,&mut r,&mut p),MRC);
    assert_eq!(r[2],u32::MAX);
    r[7]=u32::MAX;r[4]=u32::MAX;
    assert_eq!(step(0,44,0xe0e72494,&mut r,&mut p),MUL);
    assert_eq!((r[7],r[2]),(0,0));
    p=31|C|V|T;r[1]=0;
    assert_eq!(step(0,48,0x1c08,&mut r,&mut p),NORMAL);
    assert_eq!((r[0],p),(0,31|T|Z));
    assert_eq!(step(0,50,0xdf09,&mut r,&mut p),SWI);
    assert_eq!(r[15],52);
}
"#,
        );
        let dir = std::env::current_exe()
            .unwrap()
            .parent()
            .unwrap()
            .join(format!("emit_test_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let code = dir.join("test.rs");
        let exe = dir.join(format!("test{}", std::env::consts::EXE_SUFFIX));
        fs::write(&code, src).unwrap();
        assert!(
            Command::new("rustc")
                .args(["--test", "--edition=2024"])
                .arg(code)
                .arg("-o")
                .arg(&exe)
                .status()
                .unwrap()
                .success()
        );
        assert!(Command::new(exe).status().unwrap().success());
        fs::remove_dir_all(dir).unwrap();
    }
}
