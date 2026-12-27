// SPDX-License-Identifier: MPL-2.0
//! Thumb-1 lowering. ARM7 currently uses only the software interrupt stubs.
use super::Result;
use std::fmt::Write;

pub fn lower(cpu: u8, w: u32) -> Result<String> {
    if cpu <= 1 && (0xdf00..=0xdfff).contains(&w) {
        return Ok("SWI".into());
    }
    if cpu == 1 && w <= 0xffff {
        return match w {
            0x4770 => Ok("r[15]=exchange(r[14],p);BRANCH".into()),
            _ => Err("unsupported ARM7 Thumb instruction".into()),
        };
    }
    if cpu != 0 || w > 0xffff {
        return Err("unsupported Thumb CPU or width".into());
    }
    let rd = w & 7;
    let rs = (w >> 3) & 7;
    if w & 0xfe00 == 0x1c00 {
        return Ok(format!(
            "r[{rd}]=add_flags(r[{rs}],{},0,p);NORMAL",
            (w >> 6) & 7
        ));
    }
    if w & 0xf800 == 0x2000 {
        let rd = (w >> 8) & 7;
        return Ok(format!(
            "r[{rd}]={};*p=(*p&!(N|Z))|nz(r[{rd}]);NORMAL",
            w & 255
        ));
    }
    if w & 0xf800 == 0 {
        let n = (w >> 6) & 31;
        let carry = if n == 0 {
            String::new()
        } else {
            format!("*p=(*p&!C)|(((r[{rs}]>>{})&1)<<29);", 32 - n)
        };
        return Ok(format!(
            "{carry}r[{rd}]=r[{rs}]<<{n};*p=(*p&!(N|Z))|nz(r[{rd}]);NORMAL"
        ));
    }
    if w & 0xffc0 == 0x4240 {
        return Ok(format!("r[{rd}]=add_flags(0,!r[{rs}],1,p);NORMAL"));
    }
    if w & 0xff87 == 0x4700 && (w >> 3) & 15 != 15 {
        return Ok(format!("r[15]=exchange(r[{}],p);BRANCH", (w >> 3) & 15));
    }
    if w & 0xf800 == 0xc000 {
        let base = (w >> 8) & 7;
        if w & 255 == 0 || w & (1 << base) != 0 {
            return Err("unsupported Thumb STMIA list".into());
        }
        let mut body = String::new();
        let mut off = 0;
        for i in 0..8 {
            if w & (1 << i) != 0 {
                writeln!(
                    body,
                    "write(r[{base}].wrapping_add({off})&!3,4,{},r[{i}]);",
                    u32::from(off != 0)
                )?;
                off += 4;
            }
        }
        write!(body, "r[{base}]=r[{base}].wrapping_add({off});NORMAL")?;
        return Ok(body);
    }
    Err("unsupported Thumb instruction".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_ambiguous_writeback_and_invalid_encodings() {
        for w in [0xc000, 0xc204, 0x4778, 0x12000, 0xffff] {
            assert!(lower(0, w).is_err());
        }
        assert!(lower(1, 0x2000).is_err());
        assert!(lower(0, 0xc103).is_err());
        assert_eq!(lower(0, 0xc006).unwrap().matches("write(").count(), 2);
    }
}
