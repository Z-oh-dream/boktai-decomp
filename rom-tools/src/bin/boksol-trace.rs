// SPDX-License-Identifier: MPL-2.0
use std::fs::File;
use std::io::{self, BufReader, Read};
use std::path::Path;

const HEADER_LEN: usize = 174;
const FRAME_LEN: usize = 56;

struct Trace {
    file: BufReader<File>,
    header: [u8; HEADER_LEN],
    frames: u32,
}

impl Trace {
    fn open(path: &Path) -> io::Result<Self> {
        let mut file = BufReader::new(File::open(path)?);
        let mut header = [0; HEADER_LEN];
        file.read_exact(&mut header)?;
        if &header[..10] != b"BOKTRACE\x02\0"
            || header[10] > 2
            || header[11] > header[12]
            || !(1..=4).contains(&header[12])
            || header[13] != 0
        {
            return Err(invalid("unsupported trace header"));
        }
        Ok(Self {
            file,
            header,
            frames: 0,
        })
    }

    fn next(&mut self) -> io::Result<Option<[u8; FRAME_LEN]>> {
        let mut marker = [0];
        self.file.read_exact(&mut marker)?;
        match marker[0] {
            0 => {
                let mut count = [0; 4];
                self.file.read_exact(&mut count)?;
                if u32::from_le_bytes(count) != self.frames || self.file.read(&mut marker)? != 0 {
                    return Err(invalid("invalid or trailing trace data"));
                }
                Ok(None)
            }
            1 => {
                let mut frame = [0; FRAME_LEN];
                self.file.read_exact(&mut frame)?;
                self.frames = self
                    .frames
                    .checked_add(1)
                    .ok_or_else(|| invalid("too many frames"))?;
                if frame[..4] != self.frames.to_le_bytes() {
                    return Err(invalid("non-sequential frame number"));
                }
                Ok(Some(frame))
            }
            _ => Err(invalid("unknown frame type")),
        }
    }
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn compare(reference: &Path, candidate: &Path) -> io::Result<()> {
    let mut expected = Trace::open(reference)?;
    let mut actual = Trace::open(candidate)?;
    // Different binaries can be compared. The game, input ROM, save and entry
    // checkpoint must describe the same experiment.
    for (range, label) in [
        (10..13, "game or seat"),
        (14..46, "runtime ROM"),
        (46..78, "initial save"),
        (78..110, "entry checkpoint"),
        (110..142, "lobby configuration"),
    ] {
        if expected.header[range.clone()] != actual.header[range] {
            return Err(invalid(&format!("different {label}")));
        }
    }
    loop {
        match (expected.next()?, actual.next()?) {
            (None, None) if expected.frames > 0 => {
                println!("{} frames match", expected.frames);
                return Ok(());
            }
            (None, None) => return Err(invalid("empty trace")),
            (Some(a), Some(b)) if a == b => {}
            (Some(a), Some(b)) => {
                let reason = if a[4..16] != b[4..16] {
                    "input"
                } else if a[16..24] != b[16..24] {
                    "memory fingerprint"
                } else {
                    "raw frame"
                };
                return Err(invalid(&format!(
                    "different {reason} at frame {}",
                    expected.frames
                )));
            }
            _ => {
                return Err(invalid(&format!(
                    "different trace lengths after {} matched frames",
                    expected.frames.min(actual.frames)
                )));
            }
        }
    }
}

fn main() -> io::Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [reference, candidate] = args.as_slice() else {
        return Err(invalid(
            "usage: boksol-trace <reference.bstrace> <candidate.bstrace>",
        ));
    };
    compare(Path::new(reference), Path::new(candidate))
}
