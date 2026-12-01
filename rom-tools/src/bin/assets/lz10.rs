// SPDX-License-Identifier: MPL-2.0
pub(super) fn length(input: &[u8]) -> Result<usize, &'static str> {
    let Some([0x10, lo, mid, hi]) = input.get(..4) else {
        return Err("expected a Nintendo LZ10 header");
    };
    let length = usize::from(*lo) | (usize::from(*mid) << 8) | (usize::from(*hi) << 16);
    if length == 0 {
        return Err("empty Nintendo LZ10 resource");
    }
    Ok(length)
}

pub(super) fn decode(input: &[u8]) -> Result<Vec<u8>, &'static str> {
    let size = length(input)?;
    let mut output = Vec::with_capacity(size);
    let mut input = input[4..].iter().copied();
    while output.len() < size {
        let flags = input.next().ok_or("truncated Nintendo LZ10 flag byte")?;
        for bit in (0..8).rev() {
            if output.len() == size {
                break;
            }
            let first = input.next().ok_or("truncated Nintendo LZ10 data")?;
            if flags & (1 << bit) == 0 {
                output.push(first);
                continue;
            }
            let second = input.next().ok_or("truncated Nintendo LZ10 match")?;
            let distance = ((usize::from(first & 15) << 8) | usize::from(second)) + 1;
            let count = usize::from(first >> 4) + 3;
            if distance > output.len() || count > size - output.len() {
                return Err("invalid Nintendo LZ10 match");
            }
            for _ in 0..count {
                output.push(output[output.len() - distance]);
            }
        }
    }
    Ok(output)
}
