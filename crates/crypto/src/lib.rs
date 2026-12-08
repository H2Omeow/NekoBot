//! Clean-room SQLCipher decryption for NTQQ message databases.
//!
//! NTQQ stores `nt_msg.db` as a standard SQLCipher 4 database behind a
//! 1024-byte proprietary header. Page layout (verified against SQLCipher 4.21):
//!
//! * `page[0..4048]`   ciphertext (AES-256-CBC, no padding)
//! * `page[4048..4064]` IV
//! * `page[4064..4084]` HMAC-SHA1 over `page[..4064] || pgno_le`
//! * page 1 starts at offset 16 (a plaintext `SQLite format 3\0` header sits there)
//!
//! Keys: PBKDF2-HMAC-SHA512(passphrase, salt, 4000, 32) -> encryption key;
//! PBKDF2-HMAC-SHA512(enc_key, salt^0x3a, 2, 32) -> HMAC key.

use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;

use aes::Aes256;
use cbc::cipher::{BlockDecryptMut, KeyIvInit};
use hmac::{Hmac, Mac};
use pbkdf2::pbkdf2_hmac;
use sha1::Sha1;
use sha2::Sha512;

pub const PAGE: usize = 4096;
pub const NT_HEADER: usize = 1024;
pub const CIPHER_END: usize = 4048;
pub const IV_END: usize = 4064;
pub const MAC_END: usize = 4084;
pub const KDF_ITER: u32 = 4000;

type HmacSha1 = Hmac<Sha1>;
type Aes256CbcDec = cbc::Decryptor<Aes256>;

#[derive(Clone, Copy)]
pub struct Keys {
    pub enc: [u8; 32],
    pub mac: [u8; 32],
}

pub fn derive_keys(passphrase: &[u8], salt: &[u8]) -> Keys {
    let mut enc = [0u8; 32];
    pbkdf2_hmac::<Sha512>(passphrase, salt, KDF_ITER, &mut enc);
    let mut hmac_salt = [0u8; 16];
    for (i, b) in salt.iter().take(16).enumerate() {
        hmac_salt[i] = b ^ 0x3a;
    }
    let mut mac = [0u8; 32];
    pbkdf2_hmac::<Sha512>(&enc, &hmac_salt, 2, &mut mac);
    Keys { enc, mac }
}

pub fn read_salt(db: &[u8]) -> Result<[u8; 16], String> {
    if db.len() < NT_HEADER + 16 {
        return Err("database too small".into());
    }
    let mut salt = [0u8; 16];
    salt.copy_from_slice(&db[NT_HEADER..NT_HEADER + 16]);
    Ok(salt)
}

/// Decrypt one 4096-byte page. Returns the plaintext page of length `PAGE`.
pub fn decrypt_page(page: &[u8], pgno: u32, keys: &Keys) -> Result<Vec<u8>, String> {
    if page.len() != PAGE {
        return Err(format!(
            "page {pgno}: expected {PAGE} bytes, got {}",
            page.len()
        ));
    }
    let header = if pgno == 1 { 16 } else { 0 };

    let mut mac = HmacSha1::new_from_slice(&keys.mac).map_err(|e| e.to_string())?;
    mac.update(&page[header..IV_END]);
    mac.update(&pgno.to_le_bytes());
    let expected = &page[IV_END..MAC_END];
    let got = mac.finalize().into_bytes();
    if got.as_slice() != expected {
        return Err(format!(
            "page {pgno}: HMAC mismatch (wrong key or corrupted page)"
        ));
    }

    let iv = &page[IV_END - 16..];
    let mut iv_arr = [0u8; 16];
    iv_arr.copy_from_slice(&iv[..16]);
    let cipher = Aes256CbcDec::new_from_slices(&keys.enc, &iv_arr).map_err(|e| e.to_string())?;
    let ct = &page[header..CIPHER_END];
    let mut out = vec![0u8; PAGE];
    if pgno == 1 {
        out[..16].copy_from_slice(b"SQLite format 3\0");
    }
    let mut buf = ct.to_vec();
    let plain = cipher.decrypt_padded_mut::<cbc::cipher::block_padding::NoPadding>(&mut buf);
    match plain {
        Ok(p) => out[header..header + p.len()].copy_from_slice(p),
        Err(e) => return Err(format!("page {pgno}: decrypt failed: {e}")),
    }
    Ok(out)
}

pub fn looks_encrypted(path: &Path) -> bool {
    let mut f = match fs::File::open(path) {
        Ok(f) => f,
        Err(_) => return false,
    };
    let mut buf = [0u8; 40];
    if f.read_exact(&mut buf).is_err() {
        return false;
    }
    &buf[32..40] == b"QQ_NT DB"
}

pub fn read_key_file(path: &Path) -> Result<Vec<u8>, String> {
    let text = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    let trimmed = text.trim();
    if let Some(hex) = trimmed
        .strip_prefix("x'")
        .and_then(|s| s.strip_suffix('\''))
    {
        return hex_decode(hex);
    }
    let bytes = trimmed.as_bytes();
    if bytes.len() == 16 {
        return Ok(bytes.to_vec());
    }
    if bytes.len() == 32 && trimmed.chars().all(|c| c.is_ascii_hexdigit()) {
        return hex_decode(trimmed);
    }
    Err("key file must contain 16 raw bytes or 32 hex chars".into())
}

fn hex_decode(hex: &str) -> Result<Vec<u8>, String> {
    let clean: String = hex.chars().filter(|c| !c.is_whitespace()).collect();
    if !clean.len().is_multiple_of(2) {
        return Err("odd-length hex key".into());
    }
    (0..clean.len() / 2)
        .map(|i| u8::from_str_radix(&clean[i * 2..i * 2 + 2], 16).map_err(|e| e.to_string()))
        .collect()
}

pub struct WalApplied {
    pub frames: u32,
    pub wal_offset: u64,
    /// Pages whose HMAC did not verify (written as zeros). QQ sometimes leaves
    /// unused pages as garbage; a handful is normal, a whole database is not.
    pub bad_pages: u64,
}

/// Decrypt a header-prefixed database and replay committed WAL frames.
///
/// SQLCipher encrypts pages before they reach the pager, so WAL frames contain
/// encrypted pages: we decrypt each frame with its page number and write the
/// plaintext page over the decrypted output.
pub fn decrypt_db_with_wal(
    src: &Path,
    wal: Option<&Path>,
    dst: &Path,
    passphrase: &[u8],
    progress: &mut dyn FnMut(u64, u64),
) -> Result<WalApplied, String> {
    let _pause = PausedQQ::try_new();
    let data = fs::read(src).map_err(|e| format!("{}: {e}", src.display()))?;
    if data.len() < NT_HEADER + PAGE {
        return Err("database smaller than header + one page".into());
    }
    let salt = read_salt(&data)?;
    let keys = derive_keys(passphrase, &salt);
    let pages = (data.len() - NT_HEADER) / PAGE;
    if pages == 0 {
        return Err("no pages after header".into());
    }

    let mut out = fs::File::create(dst).map_err(|e| format!("{}: {e}", dst.display()))?;
    out.set_len((pages * PAGE) as u64)
        .map_err(|e| e.to_string())?;
    let mut bad = 0u64;
    for i in 0..pages {
        let pgno = (i + 1) as u32;
        let page = &data[NT_HEADER + i * PAGE..NT_HEADER + (i + 1) * PAGE];
        let plain = match decrypt_page(page, pgno, &keys) {
            Ok(p) => p,
            Err(_) => {
                bad += 1;
                eprintln!("nekobot-crypto: page {pgno} failed HMAC");
                vec![0u8; PAGE]
            }
        };
        out.seek(SeekFrom::Start((i * PAGE) as u64))
            .map_err(|e| e.to_string())?;
        out.write_all(&plain).map_err(|e| e.to_string())?;
        if i % 2048 == 0 {
            progress(i as u64, pages as u64);
        }
    }
    if bad == pages as u64 {
        return Err("all pages failed to decrypt (wrong key?)".into());
    }
    if bad > 0 {
        eprintln!("nekobot-crypto: {bad} page(s) failed HMAC (left as zeros)");
    }

    let mut applied = WalApplied {
        frames: 0,
        wal_offset: 0,
        bad_pages: bad,
    };
    if let Some(path) = wal {
        if path.exists() {
            let wal_bytes = fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
            let (frames, wal_offset, committed_len) =
                replay_wal_pages(&mut out, &wal_bytes, &keys)?;
            applied.frames = frames;
            applied.wal_offset = wal_offset;
            if committed_len > 0 {
                out.set_len(committed_len).map_err(|e| e.to_string())?;
            }
            if frames > 0 {
                eprintln!("nekobot-crypto: replayed {frames} WAL frame(s)");
            }
        }
    }
    progress(pages as u64, pages as u64);
    Ok(applied)
}

/// Replay committed WAL frames (encrypted pages) onto a decrypted database.
fn replay_wal_pages(
    out: &mut fs::File,
    wal: &[u8],
    keys: &Keys,
) -> Result<(u32, u64, u64), String> {
    if wal.len() < 32 {
        return Ok((0, 0, 0));
    }
    let magic = u32::from_be_bytes([wal[0], wal[1], wal[2], wal[3]]);
    if magic != 0x377f0682 && magic != 0x377f0683 {
        return Err(format!("bad WAL magic {magic:#x}"));
    }
    let page_size = u32::from_be_bytes([wal[8], wal[9], wal[10], wal[11]]) as usize;
    if page_size != PAGE {
        return Err(format!("unsupported WAL page size {page_size}"));
    }
    let stored_hdr_ck = (
        u32::from_be_bytes([wal[24], wal[25], wal[26], wal[27]]),
        u32::from_be_bytes([wal[28], wal[29], wal[30], wal[31]]),
    );
    let mut big_endian = true;
    let mut ck = wal_checksum(&wal[..24], (0, 0), true);
    if ck != stored_hdr_ck {
        let ck_le = wal_checksum(&wal[..24], (0, 0), false);
        if ck_le == stored_hdr_ck {
            big_endian = false;
            ck = ck_le;
        } else {
            return Err("WAL header checksum mismatch".into());
        }
    }
    let salt_bytes = [
        wal[16], wal[17], wal[18], wal[19], wal[20], wal[21], wal[22], wal[23],
    ];
    let mut frames = 0u32;
    let mut off = 32usize;
    let mut committed_len = 0u64;
    while off + 24 + page_size <= wal.len() {
        let hdr = &wal[off..off + 24];
        let pgno = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]);
        let db_size = u32::from_be_bytes([hdr[4], hdr[5], hdr[6], hdr[7]]);
        let fsalt = [
            hdr[8], hdr[9], hdr[10], hdr[11], hdr[12], hdr[13], hdr[14], hdr[15],
        ];
        if fsalt != salt_bytes {
            break;
        }
        let page = &wal[off + 24..off + 24 + page_size];
        let want0 = u32::from_be_bytes([hdr[16], hdr[17], hdr[18], hdr[19]]);
        let want1 = u32::from_be_bytes([hdr[20], hdr[21], hdr[22], hdr[23]]);
        let got = wal_checksum(&wal[off..off + 8], ck, big_endian);
        let got = wal_checksum(page, got, big_endian);
        if got != (want0, want1) {
            break;
        }
        ck = got;
        if pgno > 0 {
            match decrypt_page(page, pgno, keys) {
                Ok(plain) => {
                    out.seek(SeekFrom::Start(((pgno as usize - 1) * PAGE) as u64))
                        .map_err(|e| e.to_string())?;
                    out.write_all(&plain).map_err(|e| e.to_string())?;
                }
                Err(_) => eprintln!("nekobot-crypto: WAL page {pgno} failed HMAC (skipped)"),
            }
        }
        if db_size != 0 {
            committed_len = db_size as u64 * page_size as u64;
        }
        frames += 1;
        off += 24 + page_size;
    }
    Ok((frames, off as u64, committed_len))
}

fn wal_checksum(data: &[u8], mut s: (u32, u32), big_endian: bool) -> (u32, u32) {
    for chunk in data.chunks(8) {
        if chunk.len() < 8 {
            break;
        }
        let w = |b: &[u8]| {
            if big_endian {
                u32::from_be_bytes([b[0], b[1], b[2], b[3]])
            } else {
                u32::from_le_bytes([b[0], b[1], b[2], b[3]])
            }
        };
        let x0 = w(&chunk[0..4]);
        let x1 = w(&chunk[4..8]);
        s.0 = s.0.wrapping_add(x0).wrapping_add(s.1);
        s.1 = s.1.wrapping_add(x1).wrapping_add(s.0);
    }
    s
}

pub fn replay_wal(plain: &fs::File, wal: &Path) -> Result<WalApplied, String> {
    let mut dat = Vec::new();
    fs::File::open(wal)
        .and_then(|mut f| f.read_to_end(&mut dat))
        .map_err(|e| format!("{}: {e}", wal.display()))?;
    if dat.len() < 32 {
        return Ok(WalApplied {
            frames: 0,
            wal_offset: 0,
            bad_pages: 0,
        });
    }
    let magic = u32::from_be_bytes([dat[0], dat[1], dat[2], dat[3]]);
    if magic != 0x377f0682 && magic != 0x377f0683 {
        return Err(format!("bad WAL magic {magic:#x}"));
    }
    let page_size = u32::from_be_bytes([dat[8], dat[9], dat[10], dat[11]]) as usize;
    if page_size == 0 || page_size > 65536 {
        return Err("unsupported WAL page size".into());
    }
    let salt_bytes = [
        dat[16], dat[17], dat[18], dat[19], dat[20], dat[21], dat[22], dat[23],
    ];
    let stored_hdr_ck = (
        u32::from_be_bytes([dat[24], dat[25], dat[26], dat[27]]),
        u32::from_be_bytes([dat[28], dat[29], dat[30], dat[31]]),
    );
    let mut big_endian = true;
    let mut ck = wal_checksum(&dat[..24], (0, 0), true);
    if ck != stored_hdr_ck {
        let ck_le = wal_checksum(&dat[..24], (0, 0), false);
        if ck_le == stored_hdr_ck {
            big_endian = false;
            ck = ck_le;
        }
    }
    let mut max_pgno = 0u32;
    let mut committed_len = 0u64;

    let mut frames = 0u32;
    let mut off = 32usize;
    while off + 24 + page_size <= dat.len() {
        let hdr = &dat[off..off + 24];
        let pgno = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]);
        let db_size = u32::from_be_bytes([hdr[4], hdr[5], hdr[6], hdr[7]]);
        let fsalt = [
            hdr[8], hdr[9], hdr[10], hdr[11], hdr[12], hdr[13], hdr[14], hdr[15],
        ];
        let page = &dat[off + 24..off + 24 + page_size];
        let want0 = u32::from_be_bytes([hdr[16], hdr[17], hdr[18], hdr[19]]);
        let want1 = u32::from_be_bytes([hdr[20], hdr[21], hdr[22], hdr[23]]);
        if fsalt != salt_bytes {
            break;
        }
        let got = wal_checksum(&dat[off..off + 8], ck, big_endian);
        let got = wal_checksum(page, got, big_endian);
        if got != (want0, want1) {
            break;
        }
        ck = got;
        max_pgno = max_pgno.max(pgno);
        if db_size != 0 {
            committed_len = db_size as u64 * page_size as u64;
        }
        if page.len() == PAGE && pgno > 0 {
            let mut f = plain.try_clone().map_err(|e| e.to_string())?;
            f.seek(SeekFrom::Start(((pgno as usize - 1) * PAGE) as u64))
                .map_err(|e| e.to_string())?;
            f.write_all(page).map_err(|e| e.to_string())?;
        }
        frames += 1;
        off += 24 + page_size;
    }
    let _ = max_pgno;
    if committed_len > 0 {
        plain.set_len(committed_len).map_err(|e| e.to_string())?;
    }
    Ok(WalApplied {
        frames,
        wal_offset: off as u64,
        bad_pages: 0,
    })
}

/// Best-effort SIGSTOP of the running QQ client so the .db/.db-wal pair we read
/// is consistent. Dropped (SIGCONT) on scope exit.
struct PausedQQ {
    pids: Vec<u32>,
}

impl PausedQQ {
    fn try_new() -> PausedQQ {
        let mut pids = Vec::new();
        if let Ok(entries) = fs::read_dir("/proc") {
            for entry in entries.flatten() {
                let name = entry.file_name();
                let Some(pid) = name.to_str().and_then(|s| s.parse::<u32>().ok()) else {
                    continue;
                };
                let comm = fs::read_to_string(entry.path().join("comm")).unwrap_or_default();
                if comm.trim() != "qq" {
                    continue;
                }
                let cmdline = fs::read(entry.path().join("cmdline")).unwrap_or_default();
                if cmdline.windows(6).any(|w| w == b"--type") {
                    continue;
                }
                let _ = std::process::Command::new("kill")
                    .args(["-STOP", &pid.to_string()])
                    .stderr(std::process::Stdio::null())
                    .stdout(std::process::Stdio::null())
                    .status();
                pids.push(pid);
            }
        }
        PausedQQ { pids }
    }
}

impl Drop for PausedQQ {
    fn drop(&mut self) {
        for pid in &self.pids {
            let _ = std::process::Command::new("kill")
                .args(["-CONT", &pid.to_string()])
                .stderr(std::process::Stdio::null())
                .stdout(std::process::Stdio::null())
                .status();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use aes::cipher::BlockEncryptMut;
    use cbc::cipher::KeyIvInit;

    fn encrypt_page(plain: &[u8], pgno: u32, keys: &Keys, iv: &[u8; 16]) -> Vec<u8> {
        let header = if pgno == 1 { 16usize } else { 0 };
        let mut page = vec![0u8; PAGE];
        let cipher = cbc::Encryptor::<Aes256>::new_from_slices(&keys.enc, iv).unwrap();
        let mut buf = plain[header..CIPHER_END].to_vec();
        cipher
            .encrypt_padded_mut::<cbc::cipher::block_padding::NoPadding>(
                &mut buf,
                CIPHER_END - header,
            )
            .unwrap();
        page[header..CIPHER_END].copy_from_slice(&buf);
        page[IV_END - 16..IV_END].copy_from_slice(iv);
        let mut mac = HmacSha1::new_from_slice(&keys.mac).unwrap();
        mac.update(&page[header..IV_END]);
        mac.update(&pgno.to_le_bytes());
        let tag = mac.finalize().into_bytes();
        page[IV_END..MAC_END].copy_from_slice(&tag);
        page
    }

    #[test]
    fn roundtrip_pages() {
        let salt = [7u8; 16];
        let keys = derive_keys(b"0123456789abcdef", &salt);
        for pgno in [1u32, 2, 3] {
            let mut plain = vec![0u8; PAGE];
            if pgno == 1 {
                plain[..16].copy_from_slice(b"SQLite format 3\0");
            }
            plain[100..104].copy_from_slice(&pgno.to_le_bytes());
            let iv = [pgno as u8; 16];
            let page = encrypt_page(&plain, pgno, &keys, &iv);
            let back = decrypt_page(&page, pgno, &keys).unwrap();
            assert_eq!(&back[..CIPHER_END], &plain[..CIPHER_END]);
        }
    }

    fn build_wal(salt: &[u8; 16], frames: &[(u32, u32, Vec<u8>)]) -> Vec<u8> {
        let mut hdr = vec![0u8; 32];
        hdr[..4].copy_from_slice(&0x377f0682u32.to_be_bytes());
        hdr[4..8].copy_from_slice(&3007000u32.to_be_bytes());
        hdr[8..12].copy_from_slice(&(PAGE as u32).to_be_bytes());
        hdr[12..16].copy_from_slice(&1u32.to_be_bytes());
        hdr[16..32].copy_from_slice(salt);
        let ck = wal_checksum(&hdr[..24], (0, 0), true);
        hdr[24..28].copy_from_slice(&ck.0.to_be_bytes());
        hdr[28..32].copy_from_slice(&ck.1.to_be_bytes());
        let mut out = hdr;
        let mut ck = ck;
        for (pgno, db_size, page) in frames {
            let mut fh = vec![0u8; 24];
            fh[..4].copy_from_slice(&pgno.to_be_bytes());
            fh[4..8].copy_from_slice(&db_size.to_be_bytes());
            fh[8..24].copy_from_slice(salt);
            let got = wal_checksum(&fh[..8], ck, true);
            let got = wal_checksum(page, got, true);
            fh[16..20].copy_from_slice(&got.0.to_be_bytes());
            fh[20..24].copy_from_slice(&got.1.to_be_bytes());
            ck = got;
            out.extend_from_slice(&fh);
            out.extend_from_slice(page);
        }
        out
    }

    #[test]
    fn replays_committed_wal_frames() {
        let salt = [9u8; 16];
        let keys = derive_keys(b"0123456789abcdef", &salt);
        let mut plain1 = vec![0u8; PAGE];
        plain1[..16].copy_from_slice(b"SQLite format 3\0");
        let mut p1 = encrypt_page(&plain1, 1, &keys, &[1u8; 16]);
        p1[..16].copy_from_slice(&salt);
        let mut plain2 = vec![0u8; PAGE];
        plain2[..8].copy_from_slice(b"PAGE-002");
        let p2 = encrypt_page(&plain2, 2, &keys, &[2u8; 16]);

        let mut plain2_new = vec![0u8; PAGE];
        plain2_new[..8].copy_from_slice(b"NEWPAGE2");
        let p2_new = encrypt_page(&plain2_new, 2, &keys, &[5u8; 16]);
        let mut plain4 = vec![0u8; PAGE];
        plain4[..8].copy_from_slice(b"PAGE-004");
        let p4 = encrypt_page(&plain4, 4, &keys, &[4u8; 16]);

        let mut db = vec![0u8; NT_HEADER];
        db[..16].copy_from_slice(b"SQLite header 3\0");
        db.extend_from_slice(&p1);
        db.extend_from_slice(&p2);
        let wal = build_wal(&salt, &[(2, 0, p2_new), (4, 4, p4)]);

        let dir = std::env::temp_dir().join(format!("nk-crypto-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let src = dir.join("x.db");
        let walp = dir.join("x.db-wal");
        let dst = dir.join("x.plain.db");
        fs::write(&src, &db).unwrap();
        fs::write(&walp, &wal).unwrap();
        let mut progress = |_, _| {};
        let r = decrypt_db_with_wal(&src, Some(&walp), &dst, b"0123456789abcdef", &mut progress)
            .unwrap();
        assert_eq!(r.frames, 2);
        let out = fs::read(&dst).unwrap();
        assert_eq!(out.len(), 4 * PAGE);
        assert_eq!(&out[PAGE..PAGE + 8], b"NEWPAGE2");
        assert_eq!(&out[3 * PAGE..3 * PAGE + 8], b"PAGE-004");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_wrong_key() {
        let keys = derive_keys(b"0123456789abcdef", &[7u8; 16]);
        let plain = vec![utest_byte(); PAGE];
        let page = encrypt_page(&plain, 2, &keys, &[1u8; 16]);
        let other = derive_keys(b"fedcba9876543210", &[7u8; 16]);
        assert!(decrypt_page(&page, 2, &other).is_err());
    }

    fn utest_byte() -> u8 {
        0x5a
    }

    #[test]
    fn key_file_parsing() {
        let dir = std::env::temp_dir().join(format!("nekobot-crypto-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let raw = dir.join("raw.key");
        fs::write(&raw, b"0123456789abcdef").unwrap();
        assert_eq!(read_key_file(&raw).unwrap().len(), 16);
        let hex = dir.join("hex.key");
        fs::write(&hex, "0123456789abcdef0123456789abcdef").unwrap();
        assert_eq!(read_key_file(&hex).unwrap().len(), 16);
        fs::remove_dir_all(&dir).ok();
    }
}
