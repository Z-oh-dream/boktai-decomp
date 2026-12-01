// SPDX-License-Identifier: MPL-2.0
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::error::Error;
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::ops::Range;
use std::path::Path;

const ALKJ_SHA256: &str = "0918875a071382be3155be36de8a7cd34613eba250e0b32bc3be20b8998b550c";
const ALKJ_SIZE: u64 = 128 * 1024 * 1024;
const GBA_SIZE: u64 = 16 * 1024 * 1024;
const USAGE: &str = "usage: boksol-assets <U32J, U33J or ALKJ ROM> [(--extract|--decode) <asset name> <new output file>]";

#[path = "assets/gba.rs"]
mod gba;
#[path = "assets/lz10.rs"]
mod lz10;

#[derive(Serialize)]
struct Asset<'a> {
    name: &'a str,
    offset: usize,
    length: usize,
    sha256: String,
}

#[derive(Serialize)]
struct Manifest<'a> {
    game: &'a str,
    source_sha256: &'a str,
    files: Vec<Asset<'a>>,
    archive: Vec<ArchiveAsset<'a>>,
}

#[derive(Serialize)]
struct ArchiveAsset<'a> {
    #[serde(flatten)]
    asset: Asset<'a>,
    key: u32,
    table_value: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    decoded_length: Option<usize>,
}

struct ArchiveEntry {
    name: String,
    range: Range<usize>,
    key: u32,
    table_value: u32,
    decoded_length: Option<usize>,
}

fn integer<const N: usize>(bytes: &[u8], at: usize) -> Result<[u8; N], &'static str> {
    bytes
        .get(at..at + N)
        .and_then(|field| field.try_into().ok())
        .ok_or("truncated NitroFS field")
}

fn word(bytes: &[u8], at: usize) -> Result<usize, &'static str> {
    Ok(u32::from_le_bytes(integer(bytes, at)?) as usize)
}

fn short(bytes: &[u8], at: usize) -> Result<usize, &'static str> {
    Ok(usize::from(u16::from_le_bytes(integer(bytes, at)?)))
}

fn header_table(rom: &[u8], at: usize) -> Result<&[u8], &'static str> {
    let offset = word(rom, at)?;
    let length = word(rom, at + 4)?;
    let end = offset.checked_add(length).ok_or("invalid NitroFS size")?;
    rom.get(offset..end)
        .ok_or("NitroFS table is outside the ROM")
}

fn inventory(rom: &[u8]) -> Result<BTreeMap<String, Range<usize>>, Box<dyn Error>> {
    let names = header_table(rom, 0x40)?;
    let allocations = header_table(rom, 0x48)?;
    let directory_count = short(names, 6)?;
    let table_size = directory_count * 8;
    if !(1..=0x1000).contains(&directory_count)
        || table_size > names.len()
        || allocations.len() % 8 != 0
    {
        return Err("invalid NitroFS directory or allocation table".into());
    }
    let mut directories = vec![(0, 0, String::new())];
    let mut visited = vec![false; directory_count];
    let mut files = BTreeMap::new();
    let mut allocated = vec![false; allocations.len() / 8];
    while let Some((index, parent, prefix)) = directories.pop() {
        let seen = visited
            .get_mut(index)
            .ok_or("invalid NitroFS directory ID")?;
        if std::mem::replace(seen, true) {
            return Err("repeated NitroFS directory ID".into());
        }
        let entry = index * 8;
        let mut offset = word(names, entry)?;
        let mut file = short(names, entry + 4)?;
        if offset < table_size || (index != 0 && short(names, entry + 6)? != parent + 0xf000) {
            return Err("invalid NitroFS directory record".into());
        }
        loop {
            let tag = *names
                .get(offset)
                .ok_or("missing NitroFS directory terminator")?;
            offset += 1;
            if tag == 0 {
                break;
            }
            let length = usize::from(tag & 0x7f);
            let name_end = offset + length;
            let component = std::str::from_utf8(
                names
                    .get(offset..name_end)
                    .ok_or("truncated NitroFS name")?,
            )?;
            if component.is_empty()
                || component == "."
                || component == ".."
                || component.contains(['/', '\\', ':'])
                || component.chars().any(char::is_control)
            {
                return Err("invalid NitroFS path component".into());
            }
            offset = name_end;
            let name = format!("{prefix}{component}");
            if tag & 0x80 != 0 {
                let child = short(names, offset)?
                    .checked_sub(0xf000)
                    .ok_or("invalid NitroFS child ID")?;
                directories.push((child, index, name + "/"));
                offset += 2;
            } else {
                let used = allocated.get_mut(file).ok_or("invalid NitroFS file ID")?;
                if std::mem::replace(used, true) {
                    return Err("repeated NitroFS file ID".into());
                }
                let start = word(allocations, file * 8)?;
                let end = word(allocations, file * 8 + 4)?;
                if rom.get(start..end).is_none() || files.insert(name, start..end).is_some() {
                    return Err("invalid NitroFS file range or duplicate name".into());
                }
                file += 1;
            }
        }
    }
    Ok(files)
}

fn archive(
    rom: &[u8],
    files: &BTreeMap<String, Range<usize>>,
) -> Result<Vec<ArchiveEntry>, Box<dyn Error>> {
    let table = &rom[files
        .get("filetbl.tbl")
        .ok_or("missing ALKJ resource table")?
        .clone()];
    let data = files
        .get("data/filedata.dat")
        .ok_or("missing ALKJ resource archive")?;
    if table.len() % 16 != 0 {
        return Err("truncated ALKJ resource table".into());
    }
    let mut entries = Vec::with_capacity(table.len() / 16);
    let mut previous = None;
    for record in table.chunks_exact(16) {
        let key = u32::from_le_bytes(integer(record, 0)?);
        let start = word(record, 4)?;
        let length = word(record, 8)?;
        let end = start
            .checked_add(length)
            .ok_or("invalid ALKJ resource length")?;
        if previous.is_some_and(|previous| key <= previous) || end > data.len() {
            return Err("invalid ALKJ resource order or offset".into());
        }
        let table_value = u32::from_le_bytes(integer(record, 12)?);
        let range = data.start + start..data.start + end;
        let decoded_length = if length == table_value as usize {
            None
        } else {
            let packed = rom[range.clone()]
                .strip_prefix(b"\x1d\xda\x42\0")
                .ok_or("invalid ALKJ compressed resource marker")?;
            let expected = lz10::length(packed)?;
            if expected != table_value as usize {
                return Err("ALKJ resource length does not match LZ10 header".into());
            }
            Some(expected)
        };
        entries.push(ArchiveEntry {
            name: format!("data/filedata.dat#{key:08x}"),
            range,
            key,
            table_value,
            decoded_length,
        });
        previous = Some(key);
    }
    Ok(entries)
}

fn asset<'a>(name: &'a str, range: &Range<usize>, rom: &[u8]) -> Asset<'a> {
    Asset {
        name,
        offset: range.start,
        length: range.len(),
        sha256: format!("{:x}", Sha256::digest(&rom[range.clone()])),
    }
}

struct Extract {
    name: String,
    path: OsString,
    decode: bool,
}

fn write_new(path: &OsString, bytes: &[u8]) -> Result<(), Box<dyn Error>> {
    let mut output = OpenOptions::new().write(true).create_new(true).open(path)?;
    output.write_all(bytes)?;
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args_os().skip(1);
    let rom_path = args.next().ok_or(USAGE)?;
    let extract = match args.next() {
        None => None,
        Some(flag) if flag == "--extract" || flag == "--decode" => {
            let name = args.next().ok_or(USAGE)?.into_string().map_err(|_| USAGE)?;
            let path = args.next().ok_or(USAGE)?;
            if args.next().is_some() {
                return Err(USAGE.into());
            }
            Some(Extract {
                name,
                path,
                decode: flag == "--decode",
            })
        }
        _ => return Err(USAGE.into()),
    };
    let path = Path::new(&rom_path);
    let metadata = fs::metadata(path)?;
    if !metadata.is_file() || !matches!(metadata.len(), ALKJ_SIZE | GBA_SIZE) {
        return Err("expected a supported cartridge ROM".into());
    }
    let rom = fs::read(path)?;
    let hash = format!("{:x}", Sha256::digest(&rom));
    if metadata.len() == GBA_SIZE {
        return gba::run(&rom, &hash, extract);
    }
    if rom.get(0x0c..0x10) != Some(b"ALKJ") || hash != ALKJ_SHA256 {
        return Err("ROM hash does not match ALKJ 1.0".into());
    }
    let files = inventory(&rom)?;
    let archive = archive(&rom, &files)?;
    if let Some(extract) = extract {
        let entry = archive.iter().find(|entry| entry.name == extract.name);
        if extract.decode {
            let entry = entry
                .filter(|entry| entry.decoded_length.is_some())
                .ok_or("asset does not have a verified ALKJ compression header")?;
            let decoded = lz10::decode(&rom[entry.range.start + 4..entry.range.end])?;
            write_new(&extract.path, &decoded)?;
        } else {
            let range = files
                .get(&extract.name)
                .or_else(|| entry.map(|entry| &entry.range))
                .ok_or("asset name is absent from the ROM")?;
            write_new(&extract.path, &rom[range.clone()])?;
        }
    } else {
        let manifest = Manifest {
            game: "ALKJ",
            source_sha256: &hash,
            files: files
                .iter()
                .map(|(name, range)| asset(name, range, &rom))
                .collect(),
            archive: archive
                .iter()
                .map(|entry| ArchiveAsset {
                    asset: asset(&entry.name, &entry.range, &rom),
                    key: entry.key,
                    table_value: entry.table_value,
                    decoded_length: entry.decoded_length,
                })
                .collect(),
        };
        serde_json::to_writer_pretty(std::io::stdout().lock(), &manifest)?;
    }
    Ok(())
}
