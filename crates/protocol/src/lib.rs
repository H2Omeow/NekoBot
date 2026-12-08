//! NekoBot event protocol.
//!
//! The watcher turns rows of `nt_msg.db` into [`Event`]s. The core consumes the
//! JSONL stream. Messages are identified by the database `40001` id; the UI
//! layer never guesses identity from screen position.

use serde::{Deserialize, Serialize};

pub mod pb;

/// Which conversation a message belongs to.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ChatId {
    Group { group: i64 },
    Private { uid: String, qq: Option<i64> },
}

impl ChatId {
    pub fn key(&self) -> String {
        match self {
            ChatId::Group { group } => format!("group:{group}"),
            ChatId::Private { qq, uid } => match qq {
                Some(qq) => format!("private:{qq}"),
                None => format!("private:{uid}"),
            },
        }
    }
}

/// Direction of a message as recorded by QQ (`40013`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Direction {
    Incoming,
    Outgoing,
    System,
}

impl Direction {
    pub fn from_code(code: i64) -> Direction {
        match code {
            1 | 2 => Direction::Outgoing,
            3 => Direction::System,
            _ => Direction::Incoming,
        }
    }
}

/// One message event.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Event {
    pub msg_id: i64,
    pub chat: ChatId,
    pub ts: i64,
    pub direction: Direction,
    pub sender_qq: Option<i64>,
    pub sender_uid: Option<String>,
    pub sender_name: Option<String>,
    pub seq: Option<i64>,
    pub reply_seq: Option<i64>,
    pub kind: String,
    pub text: String,
}

impl Event {
    /// Stable dedupe key: `msg_id` is globally unique in QQ's database.
    pub fn dedupe_key(&self) -> String {
        self.msg_id.to_string()
    }

    pub fn mentions(&self, names: &[&str], uids: &[&str]) -> bool {
        if self.text.contains('@')
            && names
                .iter()
                .any(|n| !n.is_empty() && self.text.contains(&format!("@{n}")))
        {
            return true;
        }
        uids.iter().any(|u| {
            !u.is_empty()
                && (self.sender_uid.as_deref() == Some(*u)
                    || self.text.contains(&format!("<@{u}>")))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chat_key_is_stable() {
        assert_eq!(ChatId::Group { group: 42 }.key(), "group:42");
        assert_eq!(
            ChatId::Private {
                uid: "u_x".into(),
                qq: Some(10001)
            }
            .key(),
            "private:10001"
        );
    }

    #[test]
    fn direction_codes() {
        assert_eq!(Direction::from_code(0), Direction::Incoming);
        assert_eq!(Direction::from_code(2), Direction::Outgoing);
        assert_eq!(Direction::from_code(3), Direction::System);
    }

    #[test]
    fn event_roundtrip() {
        let e = Event {
            msg_id: 0,
            chat: ChatId::Group { group: 10004 },
            ts: 1796500000,
            direction: Direction::Incoming,
            sender_qq: Some(10003),
            sender_uid: None,
            sender_name: Some("neko".into()),
            seq: Some(7),
            reply_seq: None,
            kind: "text".into(),
            text: "@NekoBot 在吗".into(),
        };
        let s = serde_json::to_string(&e).unwrap();
        let back: Event = serde_json::from_str(&s).unwrap();
        assert_eq!(back.msg_id, e.msg_id);
        assert_eq!(back.dedupe_key(), "0");
        assert!(back.mentions(&["NekoBot"], &[]));
    }
}
