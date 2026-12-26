//! One line of the live feed of ork, format 1. Kinds and keys that are not known here are ignored.
use serde::Deserialize;

use super::model::Time;

/// The format that this window reads. Another one has another meaning of the same words.
pub const FORMAT: u32 = 1;

#[derive(Deserialize, Default, Clone, Debug)]
#[serde(default)]
pub struct Event {
    #[serde(rename = "k")]
    pub kind: Kind,
    #[serde(rename = "t")]
    pub at: Option<Time>,
    /// The unit, such as `L391/u20`.
    #[serde(rename = "u")]
    pub unit: String,
    #[serde(rename = "v")]
    pub format: Option<u32>,
    pub id: String,
    pub is: String,
    pub role: String,
    pub outcome: Option<String>,
    #[serde(rename = "do")]
    pub deed: String,
    pub path: Option<String>,
    pub cmd: Option<String>,
    pub what: Option<String>,
    #[serde(rename = "for")]
    pub aim: Option<String>,
    pub text: String,
    pub ok: Option<bool>,
    pub add: Option<u32>,
    pub del: Option<u32>,
    pub diff: Option<String>,
    pub left: Option<u32>,
    pub by: String,
    pub ran: u32,
    pub bad: u32,
    pub names: Vec<String>,
    /// The place behind this event, from which it can go on later.
    #[serde(rename = "at")]
    pub cursor: String,
    /// 1 when what it does must not be shown.
    pub closed: Option<u8>,
    /// Of a gap or of the end.
    pub why: String,
}

impl Event {
    /// The work of its unit.
    pub fn work(unit: &str) -> Option<u32> {
        unit.strip_prefix('L')?.split('/').next()?.parse().ok()
    }
}

#[derive(Deserialize, Default, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Hello,
    End,
    Gap,
    Unit,
    Say,
    Call,
    Done,
    Test,
    #[default]
    #[serde(other)]
    Other,
}
