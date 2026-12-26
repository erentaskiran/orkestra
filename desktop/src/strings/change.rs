//! The whole change of a work: every file with its new lines and those that it lost.
use std::borrow::Cow;
use std::sync::Arc;

use super::model::{Time, Work};
use super::source::{End, LineId, Origin};

#[derive(Clone, PartialEq, Debug)]
pub enum Row {
    File {
        path: String,
        added: usize,
        deleted: usize,
        /// It is changed in a way that has no lines, as a picture is.
        blind: bool,
        /// Lines of its edits that the feed left out.
        unread: u32,
    },
    New {
        number: u32,
        text: Arc<str>,
        /// None when no event has shown how it came.
        id: Option<LineId>,
        /// No test falls without it.
        loose: bool,
    },
    Old {
        text: Arc<str>,
        id: Option<LineId>,
    },
    Blank,
}

impl Row {
    pub fn is_file(&self) -> bool {
        matches!(self, Self::File { .. })
    }
}

/// Once a work is over, its change is what ork has kept of it. Before that it is what the events have
/// shown, and without any events the newest commit.
pub fn rows(work: &Work, at: Time) -> Cow<'_, [Row]> {
    let over = work.merged(at) || work.failed(at);
    match &work.whole {
        Some(whole) if over || work.lines.is_empty() => Cow::Borrowed(whole),
        _ => Cow::Owned(seen(work, at)),
    }
}

fn seen(work: &Work, at: Time) -> Vec<Row> {
    let mut rows = Vec::new();
    for source in work.files() {
        let numbers: std::collections::HashMap<LineId, u32> = source
            .numbered(&work.lines, at)
            .map(|(number, id)| (id, number))
            .collect();
        let lines: Vec<Row> = source
            .order
            .iter()
            .filter_map(|id| {
                let line = &work.lines[*id as usize];
                let was = line.origin == Origin::Seen;
                if line.stands(at) && !was {
                    let number = numbers.get(id).copied().unwrap_or(0);
                    return Some(Row::New {
                        number,
                        text: line.text.clone(),
                        id: Some(*id),
                        loose: !line.held && !line.text.trim().is_empty(),
                    });
                }
                (was && line.end == End::Edited && line.died <= at).then(|| Row::Old {
                    text: line.text.clone(),
                    id: Some(*id),
                })
            })
            .collect();
        let blind = source.blind.is_some_and(|since| since <= at);
        if lines.is_empty() && !blind {
            continue;
        }
        if !rows.is_empty() {
            rows.push(Row::Blank);
        }
        let added = lines
            .iter()
            .filter(|r| matches!(r, Row::New { .. }))
            .count();
        rows.push(Row::File {
            path: source.path.to_string(),
            added,
            deleted: lines.len() - added,
            blind,
            unread: source.unread,
        });
        rows.extend(lines);
    }
    rows
}

/// Files, new lines and lost lines.
pub fn sums(rows: &[Row]) -> (usize, usize, usize) {
    rows.iter().fold((0, 0, 0), |sum, row| match row {
        Row::File { added, deleted, .. } => (sum.0 + 1, sum.1 + added, sum.2 + deleted),
        _ => sum,
    })
}

#[cfg(test)]
mod tests {
    use super::super::model::Model;
    use super::*;

    #[test]
    fn it_has_the_lost_lines_and_files_without_lines() {
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#,
            r#"{"k":"call","t":2,"u":"L1/u1","id":"a","do":"edit","path":"a.py"}"#,
            r#"{"k":"done","t":3,"u":"L1/u1","id":"a","do":"edit","ok":true,"diff":"@@ 4 4\n same\n-old\n+new\n+more"}"#,
            r#"{"k":"call","t":4,"u":"L1/u1","id":"b","do":"edit","path":"window.png"}"#,
            r#"{"k":"done","t":5,"u":"L1/u1","id":"b","do":"edit","ok":true}"#,
            r#"{"k":"call","t":6,"u":"L1/u1","id":"c","do":"read","path":"seen.py"}"#,
            r#"{"k":"done","t":7,"u":"L1/u1","id":"c","do":"read","ok":true}"#,
        ] {
            model.take(serde_json::from_str(event).unwrap());
        }
        let rows = rows(&model.works[0], 9.);
        assert_eq!(sums(&rows), (2, 2, 1));
        assert!(
            matches!(
                &rows[1..4],
                [
                    Row::Old { .. },
                    Row::New { number: 5, .. },
                    Row::New { number: 6, .. }
                ]
            ),
            "{rows:?}"
        );
        assert!(matches!(
            &rows[5],
            Row::File {
                blind: true,
                added: 0,
                ..
            }
        ));
        assert_eq!(super::rows(&model.works[0], 4.).len(), 4);
    }
}
