//! Minimal protobuf wire reader for QQ's `40800` message body.
//!
//! We only need fields up to nesting depth 2, so this is a tiny reader rather
//! than a full protobuf runtime.

#[derive(Debug, Clone, PartialEq)]
pub enum Value {
    Varint(u64),
    Fixed64(u64),
    Bytes(Vec<u8>),
    Fixed32(u32),
}

pub struct Reader<'a> {
    buf: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    pub fn new(buf: &'a [u8]) -> Self {
        Self { buf, pos: 0 }
    }

    pub fn is_empty(&self) -> bool {
        self.pos >= self.buf.len()
    }

    fn varint(&mut self) -> Option<u64> {
        let mut result = 0u64;
        let mut shift = 0u32;
        while shift < 64 {
            let b = *self.buf.get(self.pos)?;
            self.pos += 1;
            result |= u64::from(b & 0x7f) << shift;
            if b & 0x80 == 0 {
                return Some(result);
            }
            shift += 7;
        }
        None
    }

    /// Returns `(field_number, value)` pairs.
    pub fn fields(&mut self) -> Option<(u64, Value)> {
        let key = self.varint()?;
        let field = key >> 3;
        if field == 0 {
            return None;
        }
        let value = match key & 7 {
            0 => Value::Varint(self.varint()?),
            1 => {
                let end = self.pos.checked_add(8)?;
                let b: [u8; 8] = self.buf.get(self.pos..end)?.try_into().ok()?;
                self.pos = end;
                Value::Fixed64(u64::from_le_bytes(b))
            }
            2 => {
                let len = self.varint()? as usize;
                let end = self.pos.checked_add(len)?;
                let bytes = self.buf.get(self.pos..end)?.to_vec();
                self.pos = end;
                Value::Bytes(bytes)
            }
            5 => {
                let end = self.pos.checked_add(4)?;
                let b: [u8; 4] = self.buf.get(self.pos..end)?.try_into().ok()?;
                self.pos = end;
                Value::Fixed32(u32::from_le_bytes(b))
            }
            _ => return None,
        };
        Some((field, value))
    }
}

pub fn fields(buf: &[u8]) -> Vec<(u64, Value)> {
    let mut r = Reader::new(buf);
    let mut out = Vec::new();
    while !r.is_empty() {
        match r.fields() {
            Some(kv) => out.push(kv),
            None => break,
        }
    }
    out
}

pub fn bytes(fields: &[(u64, Value)], field: u64) -> Option<&[u8]> {
    fields
        .iter()
        .find(|(f, v)| *f == field && matches!(v, Value::Bytes(_)))
        .and_then(|(_, v)| match v {
            Value::Bytes(b) => Some(b.as_slice()),
            _ => None,
        })
}

pub fn varint(fields: &[(u64, Value)], field: u64) -> Option<u64> {
    fields.iter().find_map(|(f, v)| match v {
        Value::Varint(n) if *f == field => Some(*n),
        _ => None,
    })
}

/// First UTF-8 text field (`45101` in `MsgContent`, `47713` for system tips).
pub fn text_of(buf: &[u8], field: u64) -> Option<String> {
    for (f, v) in fields(buf) {
        if f == field {
            if let Value::Bytes(b) = v {
                if let Ok(s) = std::str::from_utf8(&b) {
                    let s = s.trim();
                    if !s.is_empty() {
                        return Some(redact_controls(s));
                    }
                }
            }
        }
    }
    None
}

fn redact_controls(s: &str) -> String {
    s.chars()
        .filter(|c| !c.is_control() || *c == '\n' || *c == '\t')
        .collect()
}

/// Extracts text from a `40800` body: all text segments joined by newline.
pub fn body_text(body: &[u8]) -> Option<String> {
    let outer = fields(body);
    let contents: Vec<&[u8]> = outer
        .iter()
        .filter_map(|(f, v)| match (f, v) {
            (40800, Value::Bytes(b)) => Some(b.as_slice()),
            _ => None,
        })
        .collect();
    let mut parts = Vec::new();
    for c in contents {
        let cf = fields(c);
        if let Some(t) = varint(&cf, 45101).and_then(|_| text_of(c, 45101)) {
            parts.push(t);
        } else if let Some(t) = text_of(c, 45101) {
            parts.push(t);
        }
        if let Some(t) = text_of(c, 47713) {
            parts.push(t);
        }
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("\n"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn varint_bytes(mut n: u64) -> Vec<u8> {
        let mut out = Vec::new();
        loop {
            let b = (n & 0x7f) as u8;
            n >>= 7;
            if n == 0 {
                out.push(b);
                return out;
            }
            out.push(b | 0x80);
        }
    }

    fn tag(field: u64, wire: u8) -> Vec<u8> {
        varint_bytes((field << 3) | u64::from(wire))
    }

    fn len_field(field: u64, payload: &[u8]) -> Vec<u8> {
        let mut out = tag(field, 2);
        out.extend(varint_bytes(payload.len() as u64));
        out.extend_from_slice(payload);
        out
    }

    #[test]
    fn parses_nested_body_text() {
        let mut content = len_field(45101, "你好".as_bytes());
        let mut v = tag(45002, 0);
        v.extend(varint_bytes(1));
        content.extend(v);
        let body = len_field(40800, &content);
        assert_eq!(body_text(&body).as_deref(), Some("你好"));
        assert_eq!(varint(&fields(&content), 45002), Some(1));
    }

    #[test]
    fn rejects_garbage_gracefully() {
        assert_eq!(body_text(&[0x82, 0x80]), None);
        assert!(fields(&[0x12]).is_empty());
    }
}
