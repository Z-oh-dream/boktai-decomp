// SPDX-License-Identifier: MPL-2.0
//! DS timers use system ticks on both CPUs. The host passes one bank of
//! four in hardware order. IRQ delivery stays between successive updates.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(C)]
pub struct Timer {
    reload: u16,
    counter: u16,
    ctrl: u16,
    accum: u64,
}

impl Timer {
    fn shift(&self) -> u32 {
        [0, 6, 8, 10][usize::from(self.ctrl & 3)]
    }

    fn deadline(&self, last: u64) -> u64 {
        if self.ctrl & 0x84 != 0x80 {
            return u64::MAX;
        }
        let span = (65536 - u64::from(self.counter)) << self.shift();
        last.wrapping_add(span).wrapping_sub(self.accum)
    }

    fn advance(&mut self, delta: u64, carry: u64) -> u64 {
        if self.ctrl & 0x80 == 0 {
            return 0;
        }
        let ticks = if self.ctrl & 4 != 0 {
            carry
        } else {
            let shift = self.shift();
            let elapsed = self.accum.wrapping_add(delta);
            self.accum = elapsed & ((1 << shift) - 1);
            elapsed >> shift
        };
        let first = 65536 - u64::from(self.counter);
        if ticks < first {
            self.counter += ticks as u16;
            return 0;
        }
        let remaining = ticks - first;
        let period = 65536 - u64::from(self.reload);
        self.counter = self.reload + (remaining % period) as u16;
        1 + remaining / period
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_timer_deadline(bank: &[Timer; 4], last: u64) -> u64 {
    bank.iter()
        .fold(u64::MAX, |best, t| best.min(t.deadline(last)))
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_timer_step(timer: &mut Timer, delta: u64, carry: u64) -> u64 {
    timer.advance(delta, carry)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deadlines_exclude_cascaded_and_disabled_timers() {
        let mut bank = [Timer::default(); 4];
        bank[0].ctrl = 0x84;
        assert_eq!(boksol_ds_timer_deadline(&bank, 123), u64::MAX);
        bank[1] = Timer {
            ctrl: 0xc1,
            counter: 65534,
            accum: 63,
            reload: 0,
        };
        assert_eq!(boksol_ds_timer_deadline(&bank, 123), 188);
        bank[3] = Timer {
            ctrl: 0x80,
            counter: 65535,
            ..Timer::default()
        };
        assert_eq!(boksol_ds_timer_deadline(&bank, 123), 124);
    }

    #[test]
    fn batched_matches_single_cycle_model() {
        for (index, divisor) in [1, 64, 256, 1024].into_iter().enumerate() {
            for reload in [0, 17, 65530, 65535] {
                let mut timer = Timer {
                    reload,
                    counter: 65534,
                    ctrl: 0xc0 | index as u16,
                    accum: divisor - 1,
                };
                let mut model = timer;
                for delta in [1, 2, 63, 64, 65, 1000, 65536, 131100] {
                    let mut count = 0;
                    for _ in 0..delta {
                        model.accum += 1;
                        if model.accum == divisor {
                            model.accum = 0;
                            if model.counter == u16::MAX {
                                model.counter = reload;
                                count += 1;
                            } else {
                                model.counter += 1;
                            }
                        }
                    }
                    assert_eq!(boksol_ds_timer_step(&mut timer, delta, 99), count);
                    assert_eq!(timer, model);
                }
            }
        }
    }

    #[test]
    fn cascades_propagate_all_overflows_until_disabled() {
        let mut bank = [Timer {
            ctrl: 0x84,
            reload: 65534,
            counter: 65534,
            accum: 0,
        }; 4];
        bank[0].ctrl = 0x80;
        bank[2].ctrl = 0;
        let mut carry = 0;
        for (timer, expected) in bank.iter_mut().zip([50, 25, 0, 0]) {
            carry = boksol_ds_timer_step(timer, 101, carry);
            assert_eq!(carry, expected);
        }
        assert_eq!(bank[3].counter, 65534);
    }
}
