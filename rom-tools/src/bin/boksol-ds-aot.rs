// SPDX-License-Identifier: MPL-2.0
//! Private ALKJ 1.0 static recompilation inputs. No cartridge bytes are embedded.
use serde::Serialize;
use sha1::Sha1;
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, error::Error, fs, path::Path};

#[path = "ds/arm.rs"]
mod arm;
#[cfg(test)]
#[path = "ds/clock.rs"]
mod clock;
#[path = "ds/emit.rs"]
mod emit;
#[path = "ds/reach.rs"]
mod reach;
#[path = "ds/thumb.rs"]
mod thumb;
type Result<T> = std::result::Result<T, Box<dyn Error>>;
const ROM: &str = "0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c";
const WIRELESS: [usize; 5] = [0x020f9378, 0x020f9c48, 0x02100234, 0x021006d0, 0x02101314];

fn span(data: &[u8], at: usize, size: usize) -> Result<&[u8]> {
    data.get(at..)
        .and_then(|s| s.get(..size))
        .ok_or_else(|| "truncated ALKJ section".into())
}

fn word(data: &[u8], at: usize) -> Result<usize> {
    Ok(u32::from_le_bytes(span(data, at, 4)?.try_into()?) as usize)
}

// Nitro's backwards stream may end with a partial flag group. References can
// overlap their destination, so copy from high to low one byte at a time.
fn blz(data: &[u8]) -> Result<Vec<u8>> {
    let footer = data.len().checked_sub(8).ok_or("missing BLZ footer")?;
    let descriptor = word(data, footer)?;
    let (header, packed) = (descriptor >> 24, descriptor & 0xffffff);
    let extra = word(data, footer + 4)?;
    if header < 8
        || header > packed
        || packed > data.len()
        || !(1..=4 * 1024 * 1024).contains(&extra)
    {
        return Err("invalid BLZ footer".into());
    }
    let stop = data.len() - packed;
    let mut source = data[stop..data.len() - header].iter().rev().copied();
    let mut out = data.to_vec();
    let mut dest = data.len() + extra;
    out.resize(dest, 0);
    while dest > stop {
        let flags = source.next().ok_or("missing BLZ flags")?;
        for bit in (0..8).rev() {
            if dest == stop {
                break;
            }
            let byte = source.next().ok_or("missing BLZ token")?;
            if flags & (1 << bit) == 0 {
                dest -= 1;
                out[dest] = byte;
            } else {
                let token =
                    u16::from_be_bytes([byte, source.next().ok_or("truncated BLZ reference")?])
                        as usize;
                let (len, delta) = ((token >> 12) + 3, (token & 4095) + 3);
                if len > dest - stop || delta > out.len() - dest {
                    return Err("invalid BLZ reference".into());
                }
                for _ in 0..len {
                    dest -= 1;
                    out[dest] = out[dest + delta];
                }
            }
        }
    }
    if source.next().is_some() {
        return Err("unused BLZ input".into());
    }
    Ok(out)
}

#[derive(Serialize)]
struct Bank {
    bank: String,
    cpu: &'static str,
    load_address: usize,
    entry_points: BTreeSet<usize>,
    rom_offset: usize,
    stored_size: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    overlay: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    bss_size: Option<usize>,
    decoded_size: usize,
    sha1: String,
    sha256: String,
}

#[derive(Serialize)]
struct Manifest {
    rom_sha256: &'static str,
    rom_sha1: String,
    banks: Vec<Bank>,
}
#[derive(Serialize)]
struct Overlay {
    file: String,
    load_address: String,
}

impl Bank {
    fn config(&self) -> Option<String> {
        let first = *self.entry_points.first()? & !1;
        let name = &self.bank;
        let isa = if self.cpu == "arm9" {
            "armv5te"
        } else {
            "armv4t"
        };
        let mut text = format!(
            "[program]\nname = \"{name}\"\nid = \"{name}\"\ncpu = \"{}\"\nisa = \"{isa}\"\nload_address = {:#010x}\nsize = {:#x}\nentry_pc = {first:#010x}\n\n[identity]\nsha1 = \"{}\"\n",
            self.cpu, self.load_address, self.decoded_size, self.sha1
        );
        for &addr in &self.entry_points {
            let mode = if addr & 1 == 0 { "arm" } else { "thumb" };
            text.push_str(&format!(
                "\n[[entry_point]]\naddr = {:#010x}\nmode = \"{mode}\"\n",
                addr & !1
            ));
        }
        Some(text)
    }
}

fn main_bank(rom: &[u8], cpu: &'static str, at: usize) -> Result<(Bank, Vec<u8>)> {
    let offset = word(rom, at)?;
    let entry = word(rom, at + 4)?;
    let load = word(rom, at + 8)?;
    let size = word(rom, at + 12)?;
    let stored = span(rom, offset, size)?;
    let data = if cpu == "arm9" {
        let marker = stored
            .windows(8)
            .position(|s| s == [0x21, 6, 0xc0, 0xde, 0xde, 0xc0, 6, 0x21])
            .ok_or("missing Nitro module")?;
        if marker < 28 || word(stored, marker - 8)? != load + size {
            return Err("invalid ARM9 compressed range".into());
        }
        blz(stored)?
    } else {
        stored.to_vec()
    };
    let bank = Bank {
        bank: format!("alkj_{cpu}_main"),
        cpu,
        load_address: load,
        entry_points: BTreeSet::from([entry]),
        rom_offset: offset,
        stored_size: size,
        overlay: None,
        bss_size: None,
        decoded_size: data.len(),
        sha1: format!("{:x}", Sha1::digest(&data)),
        sha256: format!("{:x}", Sha256::digest(&data)),
    };
    Ok((bank, data))
}

fn overlay(rom: &[u8], fat: &[u8], row: &[u8]) -> Result<(Bank, Vec<u8>)> {
    let id = word(row, 0)?;
    let load = word(row, 4)?;
    let size = word(row, 8)?;
    let init = word(row, 16)?;
    let end = word(row, 20)?;
    let file = word(row, 24)?;
    let flags = word(row, 28)?;
    if file >= fat.len() / 8
        || flags >> 24 != 1
        || init < load
        || end < init
        || end > load + size
        || !(end - init).is_multiple_of(4)
    {
        return Err("invalid overlay descriptor".into());
    }
    let offset = word(fat, 8 * file)?;
    let stored = flags & 0xffffff;
    if word(fat, 8 * file + 4)? != offset + stored {
        return Err("overlay length mismatch".into());
    }
    let data = blz(span(rom, offset, stored)?)?;
    if data.len() != size {
        return Err("overlay size mismatch".into());
    }
    let mut entries = BTreeSet::new();
    for pos in (init..end).step_by(4) {
        let addr = word(&data, pos - load)?;
        if (load..load + size).contains(&(addr & !1)) {
            entries.insert(addr);
        }
    }
    if id == 65 {
        for addr in WIRELESS {
            if addr < load || addr + 4 > load + size {
                return Err("invalid wireless entry".into());
            }
            entries.insert(addr);
        }
    }
    let bank = Bank {
        bank: format!("alkj_arm9_ov{id:02}"),
        cpu: "arm9",
        load_address: load,
        entry_points: entries,
        rom_offset: offset,
        stored_size: stored,
        overlay: Some(id),
        bss_size: Some(word(row, 12)?),
        decoded_size: size,
        sha1: format!("{:x}", Sha1::digest(&data)),
        sha256: format!("{:x}", Sha256::digest(&data)),
    };
    Ok((bank, data))
}

fn save_json(path: &Path, value: &impl Serialize) -> Result<()> {
    fs::write(path, serde_json::to_string_pretty(value)? + "\n")?;
    Ok(())
}

fn prepare(rom: &[u8], out: &Path, layout: bool) -> Result<()> {
    if rom.len() != 128 * 1024 * 1024
        || &rom[12..16] != b"ALKJ"
        || format!("{:x}", Sha256::digest(rom)) != ROM
    {
        return Err("expected ALKJ 1.0".into());
    }
    let fat = span(rom, word(rom, 0x48)?, word(rom, 0x4c)?)?;
    let table = span(rom, word(rom, 0x50)?, word(rom, 0x54)?)?;
    if table.len() != 76 * 32 || !fat.len().is_multiple_of(8) {
        return Err("invalid table size".into());
    }
    let mut manifest = Manifest {
        rom_sha256: ROM,
        rom_sha1: format!("{:x}", Sha1::digest(rom)),
        banks: Vec::new(),
    };
    let mut ids = BTreeSet::new();
    let inputs = out.join("coverage-inputs");
    let mut overlays = Vec::new();
    fs::create_dir(out)?;
    if layout {
        fs::create_dir_all(inputs.join("overlays"))?;
    }
    let mains = [main_bank(rom, "arm9", 0x20), main_bank(rom, "arm7", 0x30)];
    for item in mains.into_iter().chain(
        table
            .as_chunks::<32>()
            .0
            .iter()
            .map(|r| overlay(rom, fat, r)),
    ) {
        let (bank, data) = item?;
        if !ids.insert(bank.bank.clone()) {
            return Err("duplicate bank".into());
        }
        fs::write(out.join(format!("{}.bin", bank.bank)), &data)?;
        if let Some(text) = bank.config() {
            fs::write(out.join(format!("{}.toml", bank.bank)), &text)?;
            if layout && bank.overlay.is_none() {
                fs::write(inputs.join(format!("{}.toml", bank.cpu)), text)?;
            }
        }
        if layout {
            if let Some(id) = bank.overlay {
                let file = format!("overlay_{id:03}.bin");
                fs::write(inputs.join("overlays").join(&file), &data)?;
                overlays.push(Overlay {
                    file,
                    load_address: format!("{:#010x}", bank.load_address),
                });
            } else {
                fs::write(inputs.join(format!("{}.bin", bank.cpu)), &data)?;
            }
        }
        manifest.banks.push(bank);
    }
    if layout {
        save_json(&inputs.join("overlays.json"), &overlays)?;
    }
    fs::write(
        out.join("runner.toml"),
        "[cartridge]\nsave_type = \"eeprom\"\nsave_size = 65536\n",
    )?;
    save_json(&out.join("banks.json"), &manifest)
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let expand = args.first().is_some_and(|arg| arg == "--expand");
    let args = &args[usize::from(expand)..];
    if args.len() >= 4 && (args[0] == "--emit" || args[0] == "--audit") {
        return emit::generate(
            &fs::read(&args[1])?,
            &args[2..args.len() - 1],
            Path::new(args.last().unwrap()),
            args[0] == "--audit",
            expand,
        );
    }
    if expand
        || !(2..=3).contains(&args.len())
        || args.get(2).is_some_and(|s| s != "--coverage-layout")
    {
        return Err("usage: boksol-ds-aot <ALKJ.nds> <new directory> [--coverage-layout] OR boksol-ds-aot [--expand] --emit|--audit <ALKJ.nds> <trace.json[l]> [more traces...] <new output>".into());
    }
    let path = Path::new(&args[0]);
    if fs::metadata(path)?.len() != 128 * 1024 * 1024 {
        return Err("invalid ALKJ size".into());
    }
    prepare(&fs::read(path)?, Path::new(&args[1]), args.len() == 3)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reverse_overlap() {
        let mut input = vec![42, 0, 0xf0, 3, 2, 1, 0x10];
        input.extend_from_slice(&[14, 0, 0, 8, 7, 0, 0, 0]);
        let data = blz(&input).unwrap();
        assert_eq!(data[0], 42);
        assert_eq!(&data[1..], [3, 2, 1].repeat(7));
    }

    #[test]
    fn rejects_bad_streams() {
        for len in 0..9 {
            assert!(blz(&vec![0; len]).is_err());
        }
        assert!(blz(&[0, 0, 128, 11, 0, 0, 8, 1, 0, 0, 0]).is_err());
        assert!(blz(&[0, 9, 0, 0, 8, 1, 0, 0, 0]).is_err());
        assert!(span(&[0], usize::MAX, 1).is_err());
    }

    #[test]
    fn rejects_wrong_title_without_writing() {
        assert!(prepare(&[], Path::new("unused"), true).is_err());
    }
}
