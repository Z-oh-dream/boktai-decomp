// SPDX-License-Identifier: MPL-2.0
//! Link directly with the local ALKJ Rust object. This checks the first
//! instruction of the intermittent rematch callback without scheduling a room.
use std::sync::Mutex;

const BASE: u32 = 0x020b1280;
const PC: u32 = 0x02105258;
static WRITES: Mutex<Vec<(u32, u32, u32, u32)>> = Mutex::new(Vec::new());

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_write(address: u32, width: u32, sequential: u32, value: u32) {
    WRITES
        .lock()
        .unwrap()
        .push((address, width, sequential, value));
}

// All unrelated host services must remain unused on this path.
macro_rules! unexpected {
    ($name:ident($($arg:ident),*) -> $ret:ty) => {
        #[unsafe(no_mangle)]
        pub extern "C" fn $name($($arg: u32),*) -> $ret {
            std::process::abort()
        }
    };
}
unexpected!(boksol_ds_read(_a, _b, _c) -> u32);
unexpected!(runtime_coproc_read(_a, _b, _c, _d, _e) -> u32);
unexpected!(runtime_coproc_write(_a, _b, _c, _d, _e, _f) -> ());
unexpected!(runtime_read_user_reg(_a) -> u32);
unexpected!(runtime_write_user_reg(_a, _b) -> ());
unexpected!(runtime_msr_spsr(_a, _b) -> ());
unexpected!(runtime_mrs_spsr() -> u32);
unexpected!(runtime_msr_cpsr(_a, _b) -> ());

unsafe extern "C" {
    fn boksol_ds_step(cpu: u32, pc: u32, raw: u32, regs: *mut [u32; 16], flags: *mut u32) -> u32;
}

fn main() {
    let mut args = std::env::args_os().skip(1);
    let data = std::fs::read(args.next().expect("expected ALKJ ARM9 overlay 65")).unwrap();
    let expect_miss = match args.next() {
        None => false,
        Some(s) if s == "--expect-miss" => true,
        _ => panic!("unexpected argument"),
    };
    assert!(args.next().is_none());
    let word = |pc| {
        let i = (pc - BASE) as usize;
        u32::from_le_bytes(data[i..i + 4].try_into().unwrap())
    };
    assert_eq!(word(0x021053d4), PC, "wrong callback literal");
    let mut expected = [0u32; 16];
    expected[3] = 123;
    expected[13] = 0x1000;
    expected[14] = 456;
    expected[15] = PC;
    let mut regs = expected;
    let mut flags = 0x1f;
    // SAFETY: the ABI receives distinct, initialized buffers of the declared sizes.
    let ret = unsafe { boksol_ds_step(0, PC, word(PC), &mut regs, &mut flags) };
    let writes = WRITES.lock().unwrap();
    if expect_miss {
        assert_eq!(ret, 0);
        assert!(writes.is_empty());
    } else {
        assert_eq!(ret, 1);
        expected[15] += 4;
        expected[13] -= 8;
        assert_eq!(*writes, [(0xff8, 4, 0, 123), (0xffc, 4, 1, 456)]);
    }
    assert_eq!(regs, expected);
    assert_eq!(flags, 0x1f);
    println!(
        "Callback {PC:#010x}: dispatch={ret}, writes={}",
        writes.len()
    );
}
