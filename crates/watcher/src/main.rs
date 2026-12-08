//! nekobot-watcher: tail a decrypted QQ message database and emit JSONL.
//!
//! MVP scope: reads a plaintext (already decrypted) nt_msg.db, tracks a
//! (timestamp, msg_id) cursor and emits message events on stdout / to --jsonl.
//! SQLCipher decryption is provided by the companion qqnt-export pipeline and
//! will be linked in-repo in a later milestone.

use std::collections::HashSet;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::PathBuf;
use std::thread;
use std::time::Duration;

use serde_json::json;

#[derive(Debug, Clone)]
struct Args {
    db: PathBuf,
    jsonl: Option<PathBuf>,
    poll: f64,
    start_ts: i64,
    once: bool,
    self_id: i64,
}

fn parse_args() -> Result<Args, String> {
    let mut args = Args {
        db: PathBuf::new(),
        jsonl: None,
        poll: 1.0,
        start_ts: 0,
        once: false,
        self_id: 0,
    };
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--db" => args.db = PathBuf::from(it.next().ok_or("--db expects a path")?),
            "--jsonl" => {
                args.jsonl = Some(PathBuf::from(it.next().ok_or("--jsonl expects a path")?))
            }
            "--poll" => {
                args.poll = it
                    .next()
                    .ok_or("--poll expects seconds")?
                    .parse()
                    .map_err(|_| "bad --poll")?
            }
            "--start-ts" => {
                args.start_ts = it
                    .next()
                    .ok_or("--start-ts expects epoch")?
                    .parse()
                    .map_err(|_| "bad --start-ts")?
            }
            "--self-id" => {
                args.self_id = it
                    .next()
                    .ok_or("--self-id expects qq")?
                    .parse()
                    .map_err(|_| "bad --self-id")?
            }
            "--once" => args.once = true,
            "--help" | "-h" => {
                println!("nekobot-watcher --db <plain nt_msg.db> [--jsonl out] [--poll 1.0] [--start-ts 0] [--self-id QQ] [--once]");
                std::process::exit(0);
            }
            other => return Err(format!("unknown arg: {other}")),
        }
    }
    if args.db.as_os_str().is_empty() {
        return Err("missing --db".into());
    }
    Ok(args)
}

fn main() {
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("nekobot-watcher: {e}");
            std::process::exit(2);
        }
    };
    if let Err(e) = run(args) {
        eprintln!("nekobot-watcher: {e}");
        std::process::exit(1);
    }
}

fn run(args: Args) -> Result<(), String> {
    let conn =
        rusqlite::Connection::open_with_flags(&args.db, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
            .map_err(|e| format!("open {}: {e}", args.db.display()))?;
    let mut out: Box<dyn Write> = match &args.jsonl {
        Some(p) => Box::new(
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(p)
                .map_err(|e| format!("open {}: {e}", p.display()))?,
        ),
        None => Box::new(std::io::stdout()),
    };
    if args.self_id > 0 {
        emit(
            &mut out,
            &json!({"kind":"self","user_id":args.self_id,"nickname":""}),
        )?;
    }
    let mut cursor_ts = args.start_ts;
    let mut cursor_id = 0i64;
    let mut seen: HashSet<i64> = HashSet::new();
    loop {
        let batch = poll(&conn, cursor_ts, cursor_id)?;
        for (ts, id, line) in batch {
            if seen.insert(id) {
                emit(&mut out, &line)?;
            }
            cursor_ts = ts;
            cursor_id = id;
        }
        if args.once {
            break;
        }
        thread::sleep(Duration::from_secs_f64(args.poll.max(0.1)));
    }
    Ok(())
}

fn emit(out: &mut Box<dyn Write>, value: &serde_json::Value) -> Result<(), String> {
    let line = serde_json::to_string(value).map_err(|e| e.to_string())?;
    writeln!(out, "{line}").map_err(|e| e.to_string())?;
    out.flush().map_err(|e| e.to_string())
}

fn poll(
    conn: &rusqlite::Connection,
    cursor_ts: i64,
    cursor_id: i64,
) -> Result<Vec<(i64, i64, serde_json::Value)>, String> {
    let mut rows = Vec::new();
    let group_sql = "SELECT \"40001\",\"40030\",\"40050\",\"40013\",\"40033\",\"40090\",\"40093\",\"40003\",\"40800\" \
                     FROM group_msg_table WHERE \"40050\" > ?1 OR (\"40050\" = ?1 AND \"40001\" > ?2) \
                     ORDER BY \"40050\", \"40001\" LIMIT 500";
    {
        let mut stmt = conn.prepare(group_sql).map_err(|e| e.to_string())?;
        let mut q = stmt
            .query([cursor_ts, cursor_id])
            .map_err(|e| e.to_string())?;
        while let Some(r) = q.next().map_err(|e| e.to_string())? {
            let id: i64 = r.get(0).map_err(|e| e.to_string())?;
            let group: i64 = r.get(1).map_err(|e| e.to_string())?;
            let ts: i64 = r.get(2).map_err(|e| e.to_string())?;
            let dir: i64 = r.get(3).unwrap_or(0);
            let qq: Option<i64> = r.get(4).ok();
            let card: Option<String> = r.get(5).ok();
            let nick: Option<String> = r.get(6).ok();
            let seq: Option<i64> = r.get(7).ok();
            let body: Vec<u8> = r.get(8).unwrap_or_default();
            let text = nekobot_protocol::pb::body_text(&body).unwrap_or_default();
            let name = card.filter(|s| !s.is_empty()).or(nick).unwrap_or_default();
            rows.push((
                ts,
                id,
                msg_line("group", group, id, ts, dir, qq, &name, seq, &text),
            ));
        }
    }
    let c2c_sql = "SELECT \"40001\",\"40027\",\"40050\",\"40013\",\"40033\",\"40090\",\"40093\",\"40003\",\"40800\" \
                   FROM c2c_msg_table WHERE \"40050\" > ?1 OR (\"40050\" = ?1 AND \"40001\" > ?2) \
                   ORDER BY \"40050\", \"40001\" LIMIT 500";
    {
        let mut stmt = conn.prepare(c2c_sql).map_err(|e| e.to_string())?;
        let mut q = stmt
            .query([cursor_ts, cursor_id])
            .map_err(|e| e.to_string())?;
        while let Some(r) = q.next().map_err(|e| e.to_string())? {
            let id: i64 = r.get(0).map_err(|e| e.to_string())?;
            let peer: i64 = r.get(1).unwrap_or(0);
            let ts: i64 = r.get(2).map_err(|e| e.to_string())?;
            let dir: i64 = r.get(3).unwrap_or(0);
            let qq: Option<i64> = r.get(4).ok();
            let card: Option<String> = r.get(5).ok();
            let nick: Option<String> = r.get(6).ok();
            let seq: Option<i64> = r.get(7).ok();
            let body: Vec<u8> = r.get(8).unwrap_or_default();
            let text = nekobot_protocol::pb::body_text(&body).unwrap_or_default();
            let name = card.filter(|s| !s.is_empty()).or(nick).unwrap_or_default();
            rows.push((
                ts,
                id,
                msg_line("private", peer, id, ts, dir, qq, &name, seq, &text),
            ));
        }
    }
    rows.sort_by_key(|(ts, id, _)| (*ts, *id));
    Ok(rows)
}

#[allow(clippy::too_many_arguments)]
fn msg_line(
    chat_type: &str,
    chat_id: i64,
    message_id: i64,
    time: i64,
    direction: i64,
    qq: Option<i64>,
    name: &str,
    seq: Option<i64>,
    text: &str,
) -> serde_json::Value {
    json!({
        "kind": "message",
        "message_id": message_id,
        "chat_type": chat_type,
        "chat_id": chat_id,
        "time": time,
        "direction": direction,
        "seq": seq.unwrap_or(0),
        "sender": {"user_id": qq.unwrap_or(0), "nickname": name},
        "segments": [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
    })
}
