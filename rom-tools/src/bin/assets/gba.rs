// SPDX-License-Identifier: MPL-2.0
use super::{Asset, Extract, asset, integer, lz10, short, word, write_new};
use serde::Serialize;
use std::error::Error;
use std::ops::Range;

const U32J_CN: &str = "f555858d6e3b70c8b4a86e5fa10d9385bca1e6bb5a67581863114756790665a3";
const U32J_JP: &str = "65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3";
const U33J_CN: &str = "9b1ca6a6007c3278dd265d42a3a91ed1380fda155b6692958fae66f9c9b9d3aa";
const U33J_JP: &str = "0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f";
const ROM_BASE: usize = 0x08000000;

struct Entry {
    name: String,
    range: Range<usize>,
    directory_key: u32,
    archive_key: u16,
    length_is_upper_bound: bool,
}

#[derive(Serialize)]
struct Record<'a> {
    #[serde(flatten)]
    asset: Asset<'a>,
    directory_key: u32,
    archive_key: u16,
    length_is_upper_bound: bool,
}

#[derive(Serialize)]
struct Manifest<'a> {
    game: &'a str,
    source_sha256: &'a str,
    archive: Vec<Record<'a>>,
}

fn directory(rom: &[u8], table: usize) -> Result<Vec<(u32, usize)>, &'static str> {
    let mut archives = Vec::new();
    for index in 0..16 {
        let record = table + index * 8;
        let key = u32::from_le_bytes(integer(rom, record)?);
        if key == 0 {
            if archives.is_empty() {
                return Err("empty GBA archive directory");
            }
            archives.sort_unstable_by_key(|archive: &(u32, usize)| archive.1);
            return Ok(archives);
        }
        let ptr = word(rom, record + 4)?;
        let start = ptr
            .checked_sub(ROM_BASE)
            .ok_or("invalid GBA archive pointer")?;
        if !(table..rom.len()).contains(&start)
            || archives
                .iter()
                .any(|entry| entry.0 == key || entry.1 == start)
        {
            return Err("invalid or overlapping GBA archive pointer");
        }
        archives.push((key, start));
    }
    Err("missing GBA archive directory terminator")
}

fn entries(rom: &[u8], table: usize) -> Result<Vec<Entry>, &'static str> {
    let mut output = Vec::new();
    let archives = directory(rom, table)?;
    for (index, &(directory_key, base)) in archives.iter().enumerate() {
        // Both revisions store the compiled scene script image separately.
        if directory_key >> 16 == 0xa8d9 {
            continue;
        }
        let limit = archives.get(index + 1).map_or(rom.len(), |entry| entry.1);
        let archive = &rom[base..limit];
        let count = word(archive, 0)?;
        let names = word(archive, 4)?;
        let offsets = word(archive, 8)?;
        let data = word(archive, 12)?;
        if !(1..=65536).contains(&count)
            || names < 16
            || names.checked_add(count * 2).is_none_or(|end| end > offsets)
            || offsets.checked_add(count * 4).is_none_or(|end| end > data)
            || data >= archive.len()
        {
            return Err("invalid GBA archive table");
        }
        let mut previous = None;
        for i in 0..count {
            let key = short(archive, names + i * 2)? as u16;
            if previous.is_some_and(|last| key <= last) {
                return Err("invalid GBA archive key order");
            }
            let start = word(archive, offsets + i * 4)?;
            let last = i + 1 == count;
            let end = if last {
                archive.len()
            } else {
                word(archive, offsets + (i + 1) * 4)?
            };
            if start < data || start >= end || end > archive.len() {
                return Err("invalid GBA asset range");
            }
            output.push(Entry {
                name: format!("{directory_key:08x}/{key:04x}"),
                range: base + start..base + end,
                directory_key,
                archive_key: key,
                length_is_upper_bound: last,
            });
            previous = Some(key);
        }
    }
    Ok(output)
}

pub(super) fn run(rom: &[u8], hash: &str, extract: Option<Extract>) -> Result<(), Box<dyn Error>> {
    let (game, directory) = match (rom.get(0xac..0xb0), hash) {
        (Some(b"U32J"), U32J_CN) => ("U32J", 0x5b0ce4),
        (Some(b"U32J"), U32J_JP) => ("U32J", 0x5b0d90),
        (Some(b"U33J"), U33J_CN | U33J_JP) => ("U33J", 0x614d6c),
        _ => return Err("GBA ROM hash does not match a supported archive layout".into()),
    };
    let entries = entries(rom, directory)?;
    if let Some(extract) = extract {
        let record = entries
            .iter()
            .find(|entry| entry.name == extract.name)
            .ok_or("asset name is absent from the ROM")?;
        let raw = &rom[record.range.clone()];
        if extract.decode {
            write_new(&extract.path, &lz10::decode(raw)?)?;
        } else {
            write_new(&extract.path, raw)?;
        }
    } else {
        let manifest = Manifest {
            game,
            source_sha256: hash,
            archive: entries
                .iter()
                .map(|entry| Record {
                    asset: asset(&entry.name, &entry.range, rom),
                    directory_key: entry.directory_key,
                    archive_key: entry.archive_key,
                    length_is_upper_bound: entry.length_is_upper_bound,
                })
                .collect(),
        };
        serde_json::to_writer_pretty(std::io::stdout().lock(), &manifest)?;
    }
    Ok(())
}
