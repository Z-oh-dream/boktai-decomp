// SPDX-License-Identifier: MPL-2.0
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::error::Error;
use std::path::Path;

const U32J_JP_SHA256: &str = "65856f9d2eff795ae2aa5c3162e6a5f093dad40bedcb148be5a7d72c8d8ee7e3";
const U32J_ZH_SHA256: &str = "f555858d6e3b70c8b4a86e5fa10d9385bca1e6bb5a67581863114756790665a3";
const U33J_JP_SHA256: &str = "0b170fc99def2ca5bdebbfd642327e135304adba1e3e0bfd5d66cdd298adb90f";
const U33J_ZH_SHA256: &str = "9b1ca6a6007c3278dd265d42a3a91ed1380fda155b6692958fae66f9c9b9d3aa";
const WEAPON_RECORD: usize = 36;
const WEAPON_COUNT: usize = 66;
const BIKE_LIMITS: usize = 0x6058d0;
const BIKE_CATEGORIES: [&str; 6] = ["head", "body", "wheels", "special", "attachment", "paint"];

#[derive(Clone, Copy, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Kind {
    Sword,
    Spear,
    Hammer,
    Other,
    Gun,
}

impl Kind {
    fn read(raw: u8) -> Result<Self, String> {
        match raw {
            0 => Ok(Self::Sword),
            1 => Ok(Self::Spear),
            2 => Ok(Self::Hammer),
            3 => Ok(Self::Other),
            4 => Ok(Self::Gun),
            _ => Err(format!("unknown weapon kind {raw}")),
        }
    }

    fn can_forge(self) -> bool {
        matches!(self, Self::Sword | Self::Spear | Self::Hammer)
    }
}

#[derive(Clone, Copy, Serialize)]
struct Effect {
    id: u8,
    value: u32,
}

#[derive(Serialize)]
struct Weapon {
    id: u8,
    kind: Kind,
    rank: u8,
    level: u8,
    attack: u8,
    durability: u8,
    listable_in_battle: bool,
    can_forge: bool,
    default_effects: [Effect; 3],
}

#[derive(Serialize)]
struct Catalog {
    game: &'static str,
    source_sha256: String,
    battle_bag_slots: u8,
    weapons: Vec<Weapon>,
}

fn read_weapons(rom: &[u8], hash: String) -> Result<Catalog, String> {
    let start = match hash.as_str() {
        U32J_JP_SHA256 => 0xDA9E68,
        U32J_ZH_SHA256 => 0xDA9DBC,
        _ => return Err(format!("unsupported U32J revision (SHA-256 {hash})")),
    };
    let table = rom
        .get(start..start + WEAPON_COUNT * WEAPON_RECORD)
        .ok_or("incomplete weapon table")?;
    let mut weapons = Vec::with_capacity(WEAPON_COUNT);
    for (index, record) in table.chunks_exact(WEAPON_RECORD).enumerate() {
        let id = record[0];
        if usize::from(id) != index {
            return Err(format!("weapon {index} has inconsistent ID {id}"));
        }
        let kind = Kind::read(record[1])?;
        let default_effects = std::array::from_fn(|slot| {
            let offset = 24 + slot * 4;
            let raw = u32::from_le_bytes(record[offset..offset + 4].try_into().unwrap());
            Effect {
                id: raw as u8,
                value: raw >> 8,
            }
        });
        let listable = !matches!(id, 0 | 58 | 62..=65);
        weapons.push(Weapon {
            id,
            kind,
            rank: record[2],
            level: record[3],
            attack: record[4],
            durability: record[5],
            listable_in_battle: listable,
            can_forge: listable && kind.can_forge(),
            default_effects,
        });
    }
    Ok(Catalog {
        game: "boktai2",
        source_sha256: hash,
        battle_bag_slots: 16,
        weapons,
    })
}

#[derive(Serialize)]
struct BikeCategory {
    kind: &'static str,
    ids: Vec<u32>,
}

#[derive(Serialize)]
struct BikeCatalog {
    game: &'static str,
    source_sha256: String,
    categories: Vec<BikeCategory>,
}

fn read_bike_catalog(rom: &[u8], hash: String) -> Result<BikeCatalog, String> {
    if hash != U33J_JP_SHA256 && hash != U33J_ZH_SHA256 {
        return Err(format!("unsupported U33J revision (SHA-256 {hash})"));
    }
    let table = rom
        .get(BIKE_LIMITS..BIKE_LIMITS + 4 * BIKE_CATEGORIES.len())
        .ok_or("incomplete bike category table")?;
    let mut categories = Vec::with_capacity(BIKE_CATEGORIES.len());
    for (kind, bytes) in BIKE_CATEGORIES.into_iter().zip(table.chunks_exact(4)) {
        let count = u32::from_le_bytes(bytes.try_into().expect("four-byte category"));
        if !(1..=32).contains(&count) {
            return Err(format!("invalid {kind} category size {count}"));
        }
        categories.push(BikeCategory {
            kind,
            ids: (0..count).collect(),
        });
    }
    Ok(BikeCatalog {
        game: "boktai3",
        source_sha256: hash,
        categories,
    })
}

fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args_os().skip(1);
    let Some(rom) = args.next() else {
        return Err("usage: boksol-catalog <U32J or U33J ROM path>".into());
    };
    if args.next().is_some() {
        return Err("usage: boksol-catalog <U32J or U33J ROM path>".into());
    }
    let path = Path::new(&rom);
    if !std::fs::metadata(path)?.is_file() || std::fs::metadata(path)?.len() != 16 * 1024 * 1024 {
        return Err("expected a 16 MiB GBA ROM".into());
    }
    let rom = std::fs::read(path)?;
    let hash = format!("{:x}", Sha256::digest(&rom));
    let output = std::io::stdout().lock();
    match rom.get(0xac..0xb0) {
        Some(b"U32J") => serde_json::to_writer_pretty(output, &read_weapons(&rom, hash)?)?,
        Some(b"U33J") => serde_json::to_writer_pretty(output, &read_bike_catalog(&rom, hash)?)?,
        _ => return Err("unsupported game code (expected U32J or U33J)".into()),
    }
    Ok(())
}
