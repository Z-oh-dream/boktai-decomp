// SPDX-License-Identifier: MPL-2.0
//! ARM-state lowering at build time. Unsupported combinations fail generation.
use super::Result;
use std::fmt::Write;

pub fn condition(code: u32) -> Result<&'static str> {
    Ok(match code {
        0 => "*p&Z!=0",
        1 => "*p&Z==0",
        2 => "*p&C!=0",
        3 => "*p&C==0",
        4 => "*p&N!=0",
        5 => "*p&N==0",
        6 => "*p&V!=0",
        7 => "*p&V==0",
        8 => "*p&(C|Z)==C",
        9 => "*p&(C|Z)!=C",
        10 => "(*p&N!=0)==(*p&V!=0)",
        11 => "(*p&N!=0)!=(*p&V!=0)",
        12 => "*p&Z==0 && (*p&N!=0)==(*p&V!=0)",
        13 => "*p&Z!=0 || (*p&N!=0)!=(*p&V!=0)",
        14 => "true",
        _ => return Err("unconditional extension not implemented".into()),
    })
}

fn reg(index: u32, pc: u32) -> String {
    if index == 15 {
        format!("{}u32", pc.wrapping_add(8))
    } else {
        format!("r[{index}]")
    }
}

fn alu_operand(w: u32, pc: u32) -> Result<String> {
    if w & (1 << 25) != 0 {
        return Ok(format!(
            "{}u32",
            (w & 255).rotate_right(((w >> 8) & 15) * 2)
        ));
    }
    if w & 16 != 0 {
        return Err("unsupported register shift".into());
    }
    let value = reg(w & 15, pc);
    let n = (w >> 7) & 31;
    Ok(match ((w >> 5) & 3, n) {
        (0, 0) => value,
        (0, _) => format!("({value}<<{n})"),
        (1, 0) => "0u32".into(),
        (1, _) => format!("({value}>>{n})"),
        (2, _) => format!(
            "((({value} as i32)>>{}) as u32)",
            if n == 0 { 31 } else { n }
        ),
        (3, 0) => format!("(((*p&C)<<2)|({value}>>1))"),
        _ => format!("{value}.rotate_right({n})"),
    })
}

fn block(w: u32) -> Result<String> {
    let rn = (w >> 16) & 15;
    let list = w & 65535;
    let load = w & (1 << 20) != 0;
    let wb = w & (1 << 21) != 0;
    let up = w & (1 << 23) != 0;
    let pre = w & (1 << 24) != 0;
    let user = w & (1 << 22) != 0;
    if rn == 15 || list == 0 || list & 32768 != 0 && (user || !load) {
        return Err("unsupported block transfer".into());
    }
    let len = list.count_ones() * 4;
    let first = match (up, pre) {
        (true, false) => 0,
        (true, true) => 4,
        (false, false) => 4u32.wrapping_sub(len),
        (false, true) => 0u32.wrapping_sub(len),
    };
    let op = if up { "add" } else { "sub" };
    let mut code = format!("let base=r[{rn}];let end=base.wrapping_{op}({len});");
    let mut off = 0;
    for i in 0..16 {
        if list & (1 << i) == 0 {
            continue;
        }
        let a = format!("base.wrapping_add({})&!3", first.wrapping_add(off));
        let seq = u32::from(off != 0);
        if load {
            if user && (8..13).contains(&i) {
                // Only FIQ banks r8-r12. In other modes the local snapshot
                // will overwrite any direct host write when this step retires.
                writeln!(
                    code,
                    "let v=read({a},4,{seq});if *p&31==17{{user_set({i},v);}}else{{r[{i}]=v;}}"
                )?;
            } else if user && i >= 13 {
                writeln!(
                    code,
                    "let v=read({a},4,{seq});if matches!(*p&31,16|31){{r[{i}]=v;}}else{{user_set({i},v);}}"
                )?;
            } else {
                writeln!(code, "r[{i}]=read({a},4,{seq});")?;
            }
        } else {
            let val = if user && i >= 8 {
                format!("user_get({i})")
            } else if wb && i == rn && off > 0 {
                "end".into()
            } else {
                format!("r[{i}]")
            };
            writeln!(code, "write({a},4,{seq},{val});")?;
        }
        off += 4;
    }
    if wb && !(load && list & (1 << rn) != 0) {
        writeln!(code, "r[{rn}]=end;")?;
    }
    code.push_str(if !load {
        "NORMAL"
    } else if list & 32768 != 0 {
        "r[15]=exchange(r[15],p);POP_PC"
    } else {
        "LOAD"
    });
    Ok(code)
}

fn transfer(w: u32, pc: u32) -> Result<String> {
    let rn = (w >> 16) & 15;
    let rd = (w >> 12) & 15;
    let load = w & (1 << 20) != 0;
    let pre = w & (1 << 24) != 0;
    let wb = !pre || w & (1 << 21) != 0;
    let up = w & (1 << 23) != 0;
    let (offset, width, signed) = if w >> 26 == 1 {
        let offset = if w & (1 << 25) != 0 {
            alu_operand(w & !(1 << 25), pc)?
        } else {
            format!("{}u32", w & 4095)
        };
        (offset, if w & (1 << 22) != 0 { 1 } else { 4 }, false)
    } else {
        let offset = if w & (1 << 22) != 0 {
            format!("{}u32", ((w >> 4) & 240) | (w & 15))
        } else if w & 0xf00 == 0 {
            reg(w & 15, pc)
        } else {
            return Err("invalid halfword offset".into());
        };
        (offset, if w & 32 != 0 { 2 } else { 1 }, w & 64 != 0)
    };
    if wb && rn == 15 || signed && !load || rd == 15 && width != 4 {
        return Err("unsupported transfer".into());
    }
    let op = if up { "add" } else { "sub" };
    let mut body = format!(
        "let base={};let addr=base.wrapping_{op}({offset});let a={};",
        reg(rn, pc),
        if pre { "addr" } else { "base" }
    );
    if load {
        let val = match (width, signed) {
            (4, _) => "read(a,4,0).rotate_right((a&3)*8)",
            (2, false) => "read(a,2,0).rotate_right((a&1)*8)",
            (2, true) => "if a&1==0 {read(a,2,0) as i16 as u32} else {read(a,2,2) as i8 as u32}",
            (1, true) => "read(a,1,0) as i8 as u32",
            _ => "read(a,1,0)",
        };
        write!(body, "r[{rd}]={val};")?;
    } else {
        let val = if rd == 15 {
            pc.wrapping_add(12).to_string()
        } else {
            format!("r[{rd}]")
        };
        write!(body, "write(a,{width},0,{val});")?;
    }
    if wb && !(load && rd == rn) {
        write!(body, "r[{rn}]=addr;")?;
    }
    body.push_str(if !load {
        "NORMAL"
    } else if rd == 15 {
        "r[15]=exchange(r[15],p);POP_PC"
    } else {
        "LOAD"
    });
    Ok(body)
}

fn data(w: u32, pc: u32) -> Result<String> {
    let rd = (w >> 12) & 15;
    let rn = (w >> 16) & 15;
    let op = (w >> 21) & 15;
    let flags = w & (1 << 20) != 0;
    let test = (8..=11).contains(&op);
    let imm = w & (1 << 25) != 0;
    let by_reg = !imm && w & 16 != 0;
    if test && (!flags || rd != 0)
        || flags && rd == 15
        || matches!(op, 13 | 15) && rn != 0
        || by_reg && (w & 128 != 0 || [w & 15, (w >> 8) & 15, rn, rd].contains(&15))
    {
        return Err("unsupported data processing encoding".into());
    }
    let a = reg(rn, pc);
    let mut body = if imm {
        let b = alu_operand(w, pc)?;
        let carry = if w & 0xf00 == 0 { "*p&C" } else { "(b&N)>>2" };
        format!("let b={b};let sh={carry};")
    } else {
        let v = reg(w & 15, pc);
        let n = if by_reg {
            format!("r[{}]&255", (w >> 8) & 15)
        } else {
            ((w >> 7) & 31).to_string()
        };
        let kind = ["lsl", "lsr", "asr", "ror"][((w >> 5) & 3) as usize];
        format!("let (b,sh)={kind}({v},{n},*p&C,{by_reg});")
    };
    let expr = match op {
        0 | 8 => format!("{a}&b"),
        1 | 9 => format!("{a}^b"),
        12 => format!("{a}|b"),
        13 => "b".into(),
        14 => format!("{a}&!b"),
        15 => "!b".into(),
        _ => {
            let (lhs, rhs, carry) = match op {
                2 | 10 => (a, "!b".into(), "1"),
                3 => ("b".into(), format!("!{a}"), "1"),
                4 | 11 => (a, "b".into(), "0"),
                5 => (a, "b".into(), "(*p>>29)&1"),
                6 => (a, "!b".into(), "(*p>>29)&1"),
                7 => ("b".into(), format!("!{a}"), "(*p>>29)&1"),
                _ => unreachable!(),
            };
            if flags {
                format!("add_flags({lhs},{rhs},{carry},p)")
            } else {
                format!("({lhs}).wrapping_add({rhs}).wrapping_add({carry})")
            }
        }
    };
    write!(body, "let v={expr};")?;
    if flags && matches!(op, 0 | 1 | 8 | 9 | 12..=15) {
        body.push_str("*p=(*p&!(N|Z|C))|nz(v)|sh;");
    }
    if rd == 15 {
        body.push_str("r[15]=v&!3;ALU_PC");
    } else {
        if !test {
            write!(body, "r[{rd}]=v;")?;
        }
        body.push_str(if by_reg { "SHIFT" } else { "NORMAL" });
    }
    Ok(body)
}

pub fn lower(cpu: u8, pc: u32, raw: u32) -> Result<String> {
    let w = raw & 0x0fff_ffff;
    let rn = (w >> 16) & 15;
    let rd = (w >> 12) & 15;
    let rs = (w >> 8) & 15;
    let rm = w & 15;
    let ret = pc.wrapping_add(4);
    if raw >> 28 == 15 {
        if cpu != 0 || w >> 25 != 5 {
            return Err("unsupported unconditional extension".into());
        }
        let target = pc
            .wrapping_add(8)
            .wrapping_add((((w << 8) as i32) >> 6) as u32)
            | ((w >> 23) & 2);
        return Ok(format!("r[14]={ret};r[15]={target};*p|=T;CALL"));
    }
    if w >> 25 == 5 {
        let target = pc
            .wrapping_add(8)
            .wrapping_add((((w << 8) as i32) >> 6) as u32);
        return Ok(if w & (1 << 24) == 0 {
            format!("r[15]={target};BRANCH")
        } else {
            format!("r[14]={ret};r[15]={target};CALL")
        });
    }
    if w & 0x0fff_fff0 == 0x012f_ff10 {
        return Ok(format!("r[15]=exchange({},p);BRANCH", reg(rm, pc)));
    }
    if cpu == 0 && w & 0x0fff_fff0 == 0x012f_ff30 && rm != 15 {
        return Ok(format!("r[15]=exchange(r[{rm}],p);r[14]={ret};CALL"));
    }
    if w >> 25 == 4 {
        return block(w);
    }
    // SUBS pc,lr,#imm returns from IRQ with the saved mode and flags.
    if w & 0x0fff_f000 == 0x025e_f000 {
        let offset = (w & 255).rotate_right(((w >> 8) & 15) * 2);
        return Ok(format!(
            "r[15]=r[14].wrapping_sub({offset});EXCEPTION_RETURN"
        ));
    }
    if w & 0x0fb0_0ff0 == 0x0100_0090 && ![rn, rd, rm].contains(&15) {
        // Read before committing Rd, including Rd == Rm. The bus charges
        // both transfers as non-sequential accesses.
        let width = if w & (1 << 22) == 0 { 4 } else { 1 };
        let rotate = if width == 4 {
            ".rotate_right((a&3)*8)"
        } else {
            ""
        };
        return Ok(format!(
            "let a=r[{rn}];let v=read(a,{width},0){rotate};write(a,{width},0,r[{rm}]);r[{rd}]=v;LOAD"
        ));
    }
    if w >> 26 == 1 || w & 0x0e00_0090 == 0x90 && w & 96 != 0 {
        return transfer(w, pc);
    }
    // ARM946E-S CP15 register transfers. Rd=PC has special flag semantics.
    if cpu == 0 && w & 0x0fe0_0f10 == 0x0e00_0f10 && rd != 15 {
        let op2 = (w >> 5) & 7;
        return Ok(if w & (1 << 20) != 0 {
            format!("r[{rd}]=unsafe{{runtime_coproc_read(15,0,{rn},{rm},{op2})}};MRC")
        } else {
            format!("unsafe{{runtime_coproc_write(15,0,{rn},{rm},{op2},r[{rd}]);}}MCR")
        });
    }
    if w >> 26 != 0 {
        return Err("unsupported ARM instruction".into());
    }
    if w & 0x0fbf_0fff == 0x010f_0000 && rd != 15 {
        let value = if w & (1 << 22) == 0 {
            "*p"
        } else {
            "unsafe{runtime_mrs_spsr()}"
        };
        return Ok(format!("r[{rd}]={value};NORMAL"));
    }
    if w & 0x0ff0_fff0 == 0x0160_f000 && rm != 15 {
        return Ok(format!("unsafe{{runtime_msr_spsr(r[{rm}],{rn});}}NORMAL"));
    }
    if w & 0x0ff0_fff0 == 0x0120_f000 && rm != 15 {
        return Ok(format!("unsafe{{runtime_msr_cpsr(r[{rm}],{rn});}}PSR"));
    }
    if cpu == 0 && w & 0x0fff_0ff0 == 0x016f_0f10 && rd != 15 && rm != 15 {
        return Ok(format!("r[{rd}]=r[{rm}].leading_zeros();NORMAL"));
    }
    if w & 0x0fc0_00f0 == 0x90 && ![rn, rd, rs, rm].contains(&15) {
        let add = if w & (1 << 21) != 0 {
            format!(".wrapping_add(r[{rd}])")
        } else {
            String::new()
        };
        let flags = if w & (1 << 20) != 0 {
            "*p=(*p&!(N|Z))|nz(v);MUL_S"
        } else {
            "MUL"
        };
        return Ok(format!(
            "let v=r[{rm}].wrapping_mul(r[{rs}]){add};r[{rn}]=v;{flags}"
        ));
    }
    if cpu == 0 && w & 0x0ff0_00f0 == 0x00e0_0090 && rn != rd && ![rn, rd, rs, rm].contains(&15) {
        return Ok(format!(
            "let acc=(r[{rn}] as u64)<<32|r[{rd}] as u64;let v=acc.wrapping_add(((r[{rm}] as i32 as i64)*(r[{rs}] as i32 as i64)) as u64);r[{rd}]=v as u32;r[{rn}]=(v>>32) as u32;MUL"
        ));
    }
    if w & 0x0fb0_00f0 == 0x0080_0090 && rn != rd && ![rn, rd, rs, rm].contains(&15) {
        let ty = if w & (1 << 22) != 0 {
            "as i32 as i64"
        } else {
            "as u64"
        };
        return Ok(format!(
            "let v=(r[{rm}] {ty})*(r[{rs}] {ty});r[{rd}]=v as u32;r[{rn}]=(v>>32) as u32;MUL"
        ));
    }
    if cpu == 0
        && matches!(w & 0x0ff0_00f0, 0x0100_0080 | 0x0160_0080)
        && ![rn, rd, rs, rm].contains(&15)
    {
        let end = if w & (1 << 22) != 0 {
            format!("r[{rn}]=m as u32;")
        } else {
            format!(
                "let (v,q)=m.overflowing_add(r[{rd}] as i32);if q{{*p|=1<<27;}}r[{rn}]=v as u32;"
            )
        };
        return Ok(format!(
            "let m=(r[{rm}] as i16 as i32)*(r[{rs}] as i16 as i32);{end}NORMAL"
        ));
    }
    data(w, pc)
}
