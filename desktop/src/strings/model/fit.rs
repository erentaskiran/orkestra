//! Lays the change that ork has kept over the lines that the live events have shown, so that each line
//! of it has its string, and marks the pieces that ork has tried to do without.
use std::sync::Arc;

use super::super::change::Row;
use super::super::diff::{Side, patch};
use super::super::source::{End, LineId, Origin};
use super::take::short_name;
use super::*;
use crate::model::{Record, Tried};

/// Above so many pairs of lines nobody looks which of them are the same.
const MOST_PAIRS: usize = 4_000_000;

impl Work {
    pub fn keep(&mut self, record: Record) {
        self.record = Some(Arc::new(record));
        self.fitted = None;
        self.fit();
    }

    /// Does it again when there are new events.
    pub fn fit(&mut self) {
        let Some(record) = self.record.clone() else {
            return;
        };
        if self.fitted == Some(self.edition) {
            return;
        }
        self.whole = record.patch.as_ref().map(|p| self.rows_of(p, &record));
        self.pieces.clear();
        for line in &mut self.lines {
            line.held = true;
        }
        for tried in &record.pieces {
            let lines = self.lines_in(tried);
            for id in &lines {
                self.lines[*id as usize].held = tried.held;
            }
            if !lines.is_empty() {
                let fails = tried.tests.iter().map(|n| short_name(n).into()).collect();
                self.pieces.push(Piece { lines, fails });
            }
        }
        self.edition += 1;
        self.fitted = Some(self.edition);
    }

    fn rows_of(&self, text: &str, record: &Record) -> Vec<Row> {
        let mut files = patch(text);
        // As everywhere: the tests stand below the code that they check.
        files.sort_by_key(|f| f.path.contains("test"));
        let mut rows = Vec::new();
        for file in files {
            if !rows.is_empty() {
                rows.push(Row::Blank);
            }
            let of = |side| file.rows.iter().filter(move |r| r.0 == side);
            rows.push(Row::File {
                path: file.path.clone(),
                added: of(Side::New).count(),
                deleted: of(Side::Old).count(),
                blind: file.rows.is_empty(),
                unread: 0,
            });
            let [mut new, mut old] = [Side::New, Side::Old].map(|side| {
                let texts: Vec<&str> = of(side).map(|r| r.2).collect();
                self.known(&file.path, side, &texts).into_iter()
            });
            let pieces: Vec<&Tried> = record
                .pieces
                .iter()
                .filter(|p| p.file == file.path && !p.held)
                .collect();
            rows.extend(file.rows.iter().filter_map(|&(side, number, text)| {
                let blank = text.trim().is_empty();
                let text = text.into();
                match side {
                    Side::Same => None,
                    Side::Old => Some(Row::Old {
                        text,
                        id: old.next().flatten(),
                    }),
                    Side::New => Some(Row::New {
                        number,
                        text,
                        id: new.next().flatten(),
                        loose: !blank && pieces.iter().any(|p| has(p, number)),
                    }),
                }
            }));
        }
        rows
    }

    /// Which lines of the events these are: the new ones of a file in their order, or its lost ones.
    fn known(&self, path: &str, side: Side, texts: &[&str]) -> Vec<Option<LineId>> {
        let source = self.sources.iter().find(|s| *s.path == *path);
        let lines = source.into_iter().flat_map(|s| &s.order).copied();
        let mine = |id: &LineId| {
            let line = &self.lines[*id as usize];
            match side {
                Side::Old => line.origin == Origin::Seen && line.end == End::Edited,
                _ => line.origin == Origin::Written && line.end == End::Lives,
            }
        };
        let ids: Vec<LineId> = lines.filter(mine).collect();
        let known: Vec<&str> = ids.iter().map(|i| &*self.lines[*i as usize].text).collect();
        let places = same(texts, &known);
        places.into_iter().map(|p| p.map(|p| ids[p])).collect()
    }

    fn lines_in(&self, tried: &Tried) -> Vec<LineId> {
        let Some(whole) = &self.whole else {
            let at = self.facts.ended.unwrap_or(f64::MAX);
            let source = self.sources.iter().find(|s| *s.path == *tried.file);
            let numbered = source.into_iter().flat_map(|s| s.numbered(&self.lines, at));
            let mine = numbered.filter(|(number, id)| has(tried, *number) && self.own(*id));
            return mine.map(|(_, id)| id).collect();
        };
        let mut here = false;
        let mut lines = Vec::new();
        for row in whole {
            match row {
                Row::File { path, .. } => here = *path == tried.file,
                Row::New { number, id, .. } if here && has(tried, *number) => lines.extend(*id),
                _ => {}
            }
        }
        lines
    }

    /// ork has tried which of its pieces a test holds.
    pub fn is_tried(&self) -> bool {
        self.record.as_ref().is_some_and(|r| !r.pieces.is_empty())
    }

    /// How many of its lines no test checks.
    pub fn loose_lines(&self, at: Time) -> usize {
        if let Some(whole) = &self.whole {
            let loose = |row: &&Row| matches!(row, Row::New { loose: true, .. });
            return whole.iter().filter(loose).count();
        }
        let lines = self.code(at).lines;
        let lines = lines.iter().map(|id| &self.lines[*id as usize]);
        lines
            .filter(|l| !l.held && !l.text.trim().is_empty())
            .count()
    }
}

fn has(piece: &Tried, number: u32) -> bool {
    (piece.lines.0..=piece.lines.1).contains(&number)
}

/// For each of `texts` its place in `known`: the longest row of equal lines in the same order.
fn same(texts: &[&str], known: &[&str]) -> Vec<Option<usize>> {
    let mut places = vec![None; texts.len()];
    let pairs = texts.iter().zip(known);
    let head = pairs.take_while(|(a, b)| a == b).count();
    let ends = texts[head..].iter().rev().zip(known[head..].iter().rev());
    let tail = ends.take_while(|(a, b)| a == b).count();
    for (i, place) in places.iter_mut().enumerate().take(head) {
        *place = Some(i);
    }
    for i in 1..=tail {
        places[texts.len() - i] = Some(known.len() - i);
    }
    let (a, b) = (
        &texts[head..texts.len() - tail],
        &known[head..known.len() - tail],
    );
    if a.len() * b.len() > MOST_PAIRS {
        return places;
    }
    let wide = b.len() + 1;
    // How long the row is from these two places on.
    let mut long = vec![0_u32; (a.len() + 1) * wide];
    for i in (0..a.len()).rev() {
        for j in (0..b.len()).rev() {
            long[i * wide + j] = match a[i] == b[j] {
                true => long[(i + 1) * wide + j + 1] + 1,
                false => long[(i + 1) * wide + j].max(long[i * wide + j + 1]),
            };
        }
    }
    let (mut i, mut j) = (0, 0);
    while i < a.len() && j < b.len() {
        if a[i] == b[j] {
            places[head + i] = Some(head + j);
            (i, j) = (i + 1, j + 1);
        } else if long[(i + 1) * wide + j] >= long[i * wide + j + 1] {
            i += 1;
        } else {
            j += 1;
        }
    }
    places
}

#[cfg(test)]
mod tests {
    use super::super::super::change::{rows, sums};
    use super::*;

    const PATCH: &str = "diff --git a/a.py b/a.py\nindex 1..2 100644\n--- a/a.py\n+++ b/a.py\n\
        @@ -3,3 +3,4 @@ def x():\n same\n-old\n+by a command\n+new\n+more\n";

    fn work() -> Model {
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#,
            r#"{"k":"call","t":2,"u":"L1/u1","id":"a","do":"edit","path":"a.py"}"#,
            r#"{"k":"done","t":3,"u":"L1/u1","id":"a","do":"edit","ok":true,"diff":"@@ 3 3\n same\n-old\n+new\n+more"}"#,
        ] {
            model.take(serde_json::from_str(event).unwrap());
        }
        model.work(1).tell(Facts {
            ended: Some(9.),
            merged: true,
            ..Facts::default()
        });
        model
    }

    fn record(lines: (u32, u32), held: bool) -> Record {
        Record {
            patch: Some(PATCH.into()),
            pieces: vec![Tried {
                file: "a.py".into(),
                lines,
                held,
                tests: vec!["t.py::test_a".into()],
            }],
            ..Record::default()
        }
    }

    #[test]
    fn a_kept_change_knows_its_strings() {
        let mut model = work();
        let work = model.work(1);
        work.keep(record((6, 6), false));
        let all = rows(work, 10.);
        assert_eq!(sums(&all), (1, 3, 1), "with what a command wrote");
        let ids: Vec<Option<u32>> = all
            .iter()
            .filter_map(|r| match r {
                Row::New { id, .. } | Row::Old { id, .. } => Some(*id),
                _ => None,
            })
            .collect();
        assert!(ids[0].is_some() && ids[1].is_none());
        assert!(ids[2].is_some() && ids[3].is_some());
        assert_eq!(sums(&rows(work, 5.)), (1, 2, 1), "the past is as it was");
        assert_eq!((work.loose_lines(10.), work.pieces.len()), (1, 1));
        assert!(!work.lines[ids[3].unwrap() as usize].held);
        assert!(work.lines[ids[2].unwrap() as usize].held);
    }

    #[test]
    fn a_new_try_takes_the_place_of_the_old_one() {
        let mut model = work();
        let work = model.work(1);
        work.keep(record((4, 6), false));
        work.keep(record((4, 6), true));
        assert_eq!((work.loose_lines(10.), work.pieces.len()), (0, 1));
        assert_eq!(work.pieces[0].fails, ["test_a"]);
        assert!(work.lines.iter().all(|l| l.held) && work.is_tried());
    }

    #[test]
    fn a_change_without_events_can_be_read_too() {
        let mut model = Model::default();
        let work = model.work(1);
        work.keep(record((6, 6), false));
        assert_eq!(sums(&rows(work, 5.)), (1, 3, 1));
        assert_eq!((work.loose_lines(5.), work.pieces.len()), (1, 0));
    }

    #[test]
    fn equal_lines_keep_their_order() {
        assert_eq!(
            same(&["a", "}", "b"], &["a", "x", "}", "b"]),
            [Some(0), Some(2), Some(3)]
        );
        assert_eq!(same(&["a", "n", "b"], &["x", "a"]), [Some(1), None, None]);
        assert_eq!(same(&["a"], &[]), [None]);
    }
}
