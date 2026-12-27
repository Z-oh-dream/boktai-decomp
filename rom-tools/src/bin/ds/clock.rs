// SPDX-License-Identifier: MPL-2.0
//! DS system clock. Compile separately as a freestanding object for the
//! strict runner. All device deadlines use the ARM7 time base.
#![cfg_attr(not(test), no_std)]

#[path = "dma.rs"]
mod dma;
#[path = "events.rs"]
mod events;
#[path = "exception.rs"]
mod exception;
#[path = "ipc.rs"]
mod ipc;
#[path = "irq.rs"]
mod irq;
#[path = "timer.rs"]
mod timer;

const QUANTUM: u64 = 64;
const MARGIN: u64 = 8;
const SECOND: u64 = 33_513_982;
const RTC_HZ: u64 = 32_768;

fn rtc_after(now: u64) -> u64 {
    // A tick lands at floor(n * SECOND / RTC_HZ). Find the first such tick
    // at or after now + 1 without multiplying an unbounded timestamp.
    let phase = now % SECOND;
    let tick = ((phase + 1) * RTC_HZ).div_ceil(SECOND);
    (now - phase).saturating_add(tick * SECOND / RTC_HZ)
}

fn periodic_after(now: u64, period: u64) -> u64 {
    if period == 0 {
        return u64::MAX;
    }
    now.saturating_add(period - now % period)
}

#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_next_event(now: u64, system: u64, wifi: u64, diagnostic: u64) -> u64 {
    let x = now % 2130;
    let lcd = now.saturating_add(if x < 1584 { 1584 - x } else { 2130 - x });
    system
        .min(wifi)
        .min(lcd)
        .min(periodic_after(now, 1024))
        .min(rtc_after(now))
        .min(periodic_after(now, diagnostic))
}

fn snap(limit: u64, event: u64) -> u64 {
    if event < limit.saturating_add(MARGIN) {
        event
    } else {
        limit
    }
}

/// An idle timer interrupt becomes visible on the next 64-cycle boundary
/// relative to this round, unless a scheduled device edge intervenes.
#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_arm9_target(
    now: u64,
    event: u64,
    quantum: u64,
    timer: u64,
    idle: u32,
) -> u64 {
    let mut limit = now.saturating_add(quantum);
    if quantum > QUANTUM {
        limit = limit.min(timer);
    }
    if idle != 0 {
        let wake = if event <= timer {
            event
        } else {
            let steps = timer.saturating_sub(now).div_ceil(QUANTUM);
            snap(now.saturating_add(steps.saturating_mul(QUANTUM)), event)
        };
        limit = limit.max(wake);
    }
    snap(limit, event).saturating_mul(2)
}

/// ARM9 may finish an instruction after its target. ARM7 catches up to the
/// actual timestamp, including the overshoot, rounded down to a system tick.
#[unsafe(no_mangle)]
pub extern "C" fn boksol_ds_rendezvous(arm9: u64) -> u64 {
    arm9 >> 1
}

#[cfg(test)]
mod tests {
    use super::*;
    const NEVER: u64 = u64::MAX;

    #[test]
    fn fractional_rtc_stays_in_phase() {
        for second in [0, 1, 40_000_000] {
            let base = second * SECOND;
            for n in 1..=RTC_HZ {
                let tick = base + n * SECOND / RTC_HZ;
                let previous = base + (n - 1) * SECOND / RTC_HZ;
                assert_eq!(rtc_after(previous), tick);
                assert_eq!(rtc_after(tick - 1), tick);
            }
        }
    }

    #[test]
    fn device_edges_and_overrides() {
        let next = |now| boksol_ds_next_event(now, NEVER, NEVER, 0);
        for (now, expected) in [
            (0, 1022),
            (1022, 1024),
            (1024, 1584),
            (1584, 2045),
            (2048, 2130),
            (2130, 3068),
        ] {
            assert_eq!(next(now), expected);
        }
        assert_eq!(boksol_ds_next_event(100, 110, 109, 0), 109);
        assert_eq!(boksol_ds_next_event(100, 105, 109, 0), 105);
        assert_eq!(boksol_ds_next_event(100, 110, 109, 26), 104);
        assert_eq!(next(NEVER - 1), NEVER);
    }

    #[test]
    fn idle_fast_forward_matches_incremental_grid() {
        for now in [0, 9, 2130, 9_000_000_000] {
            for dt in [1, 63, 64, 65, 127, 128, 129, 999] {
                for de in 1..=1030 {
                    let mut t = now;
                    loop {
                        t += 64;
                        if now + de < t + 8 {
                            t = now + de;
                            break;
                        }
                        if t >= now + dt {
                            break;
                        }
                    }
                    assert_eq!(boksol_ds_arm9_target(now, now + de, 64, now + dt, 1), 2 * t);
                }
            }
        }
    }

    #[test]
    fn active_margin_and_overshoot() {
        assert_eq!(boksol_ds_arm9_target(13, 84, 64, 15, 0), 168);
        assert_eq!(boksol_ds_arm9_target(13, 85, 64, 15, 0), 154);
        assert_eq!(boksol_ds_arm9_target(13, 200, 128, 30, 0), 60);
        assert_eq!(boksol_ds_rendezvous(159), 79);
    }
}
