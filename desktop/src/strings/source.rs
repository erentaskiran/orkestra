//! One file of a work: every line that the feed has shown of it, also the dead ones, in their order
//! from top to bottom. The feed shows a file only where an agent edits it, so most files have holes.
use std::sync::Arc;

use super::diff::{Hunk, Side};
use super::model::Time;

pub type LineId = u32;
pub const NEVER: Time = Time::INFINITY;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Origin {
    /// An edit of this work brought it.
    Written,
    /// It stood beside an edit. Older than the work or made by a shell command: the feed cannot tell.
    Seen,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum End {
    Lives,
    Edited,
    /// Something that the feed does not show took it away, some time before `died`.
    Unseen,
}

#[derive(Clone, Debug)]
pub struct Line {
    pub text: Arc<str>,
    pub born: Time,
    pub died: Time,
    pub origin: Origin,
    pub end: End,
    /// False once ork found that no test falls without this line.
    pub held: bool,
    /// Lines of the file right above this one that the feed never showed.
    hidden: u32,
}

impl Line {
    pub fn let_in(text: &str, born: Time) -> Self {
        Self {
            text: text.into(),
            born,
            died: NEVER,
            origin: Origin::Written,
            end: End::Lives,
            held: true,
            hidden: 0,
        }
    }

    pub fn stands(&self, at: Time) -> bool {
        self.born <= at && at < self.died
    }

    /// A line that was only seen late has been in the file before.
    fn counts(&self, at: Time) -> bool {
        at < self.died && (self.born <= at || self.origin == Origin::Seen)
    }
}

pub struct Source {
    pub path: Arc<str>,
    pub order: Vec<LineId>,
    /// Lines of edits that the feed cut off.
    pub unread: u32,
    /// Since when it is changed in a way that has no lines.
    pub blind: Option<Time>,
}

/// A place between two lines of `order`: `count` lines of the file lie above it.
struct Place {
    index: usize,
    count: u32,
}

impl Source {
    pub fn new(path: Arc<str>) -> Self {
        Self {
            path,
            order: Vec::new(),
            unread: 0,
            blind: None,
        }
    }

    /// The lines that stand at a time, with their number in the file.
    pub fn numbered<'a>(
        &'a self,
        lines: &'a [Line],
        at: Time,
    ) -> impl Iterator<Item = (u32, LineId)> + 'a {
        let mut count = 0;
        self.order.iter().filter_map(move |&id| {
            let line = &lines[id as usize];
            count += line.hidden;
            line.counts(at).then(|| {
                count += 1;
                (count, id)
            })
        })
    }

    /// Takes one hunk in. `unread` is how many new lines at its end the feed left out.
    pub fn change(&mut self, lines: &mut Vec<Line>, hunk: &Hunk, at: Time, unread: u32) {
        if hunk.whole {
            self.forget(lines, at);
        }
        self.move_to_fit(lines, hunk, at);
        let mut number = hunk.first;
        let mut place = Place { index: 0, count: 0 };
        for &(side, text) in &hunk.rows {
            match side {
                Side::New => {
                    let above = self.reach(lines, &mut place, number - 1, at);
                    self.insert(lines, &mut place, text, Origin::Written, at, above);
                }
                Side::Same | Side::Old => {
                    let id = self.old_line(lines, &mut place, number, text, at);
                    if side == Side::Old {
                        lines[id as usize].died = at;
                        lines[id as usize].end = End::Edited;
                    }
                    number += 1;
                }
            }
        }
        self.unread += unread;
        if let Some(&below) = self.order.get(place.index) {
            lines[below as usize].hidden += unread;
        }
    }

    /// The file is written anew as a whole.
    fn forget(&mut self, lines: &mut [Line], at: Time) {
        for &id in &self.order {
            let line = &mut lines[id as usize];
            if line.died == NEVER {
                line.died = at;
                line.end = End::Edited;
            }
        }
    }

    /// Goes down until `count` lines lie above, and returns how many of them are hidden ones that
    /// still belong to the line below.
    fn reach(&self, lines: &[Line], place: &mut Place, count: u32, at: Time) -> u32 {
        while let Some(&id) = self.order.get(place.index) {
            let line = &lines[id as usize];
            if place.count + line.hidden >= count {
                break;
            }
            place.count += line.hidden + u32::from(line.counts(at));
            place.index += 1;
        }
        count.saturating_sub(place.count)
    }

    fn insert(
        &mut self,
        lines: &mut Vec<Line>,
        place: &mut Place,
        text: &str,
        origin: Origin,
        at: Time,
        above: u32,
    ) -> LineId {
        let id = lines.len() as LineId;
        if let Some(&below) = self.order.get(place.index) {
            let below = &mut lines[below as usize];
            below.hidden = below.hidden.saturating_sub(above);
        }
        lines.push(Line {
            text: text.into(),
            born: at,
            died: NEVER,
            origin,
            end: End::Lives,
            held: true,
            hidden: above,
        });
        self.order.insert(place.index, id);
        place.index += 1;
        place.count += above;
        id
    }

    /// The line that the edit found at `number`. A line that was not known is added, and a known one
    /// that says something else is dead already.
    fn old_line(
        &mut self,
        lines: &mut Vec<Line>,
        place: &mut Place,
        number: u32,
        text: &str,
        at: Time,
    ) -> LineId {
        let mut above = self.reach(lines, place, number - 1, at);
        while let Some(&id) = self.order.get(place.index) {
            let line = &mut lines[id as usize];
            if line.hidden > above {
                break;
            }
            if !line.counts(at) {
                place.index += 1;
                place.count += line.hidden;
                above -= line.hidden;
                continue;
            }
            place.index += 1;
            place.count = number;
            if *line.text == *text {
                return id;
            }
            line.died = at;
            line.end = End::Unseen;
            return self.insert(lines, place, text, Origin::Seen, at, 0);
        }
        let hides = self.order.get(place.index).is_some();
        let id = self.insert(lines, place, text, Origin::Seen, at, above);
        if hides {
            let below = self.order[place.index];
            lines[below as usize].hidden -= 1;
        }
        place.count = number;
        id
    }

    /// Commands of the shell change files too, and the feed does not say so. When the hunk fits
    /// better some lines higher or lower, lines were added or taken away above it.
    fn move_to_fit(&mut self, lines: &mut [Line], hunk: &Hunk, at: Time) {
        let old = hunk.rows.iter().filter(|(side, _)| *side != Side::New);
        let old: Vec<&str> = old.map(|(_, text)| *text).collect();
        let first = hunk.first;
        let known: Vec<(u32, LineId)> = self.numbered(lines, at).collect();
        let fits = |by: i64| {
            let mut same = 0;
            let mut other = 0;
            for &(number, id) in &known {
                let row = i64::from(number) - by - i64::from(first);
                let Some(text) = usize::try_from(row).ok().and_then(|r| old.get(r)) else {
                    continue;
                };
                match *lines[id as usize].text == **text {
                    true if text.trim().len() > 3 => same += 1,
                    true => {}
                    false => other += 1,
                }
            }
            (same, other)
        };
        let (same, other) = fits(0);
        if other == 0 && same > 0 {
            return;
        }
        let mut best = (same, 0_i64, None);
        for &(number, id) in &known {
            let text = &lines[id as usize].text;
            if text.trim().len() <= 3 {
                continue;
            }
            for (row, _) in old.iter().enumerate().filter(|(_, t)| ***t == **text) {
                let by = i64::from(number) - i64::from(first) - row as i64;
                let (same, _) = fits(by);
                if same > best.0 || same == best.0 && best.2.is_some() && by.abs() < best.1.abs() {
                    best = (same, by, Some(id));
                }
            }
        }
        let (_, by, Some(id)) = best else {
            return;
        };
        self.shift(lines, id, -by);
    }

    /// Adds hidden lines above `id`, or takes them away as far as there are any.
    fn shift(&self, lines: &mut [Line], id: LineId, by: i64) {
        if by >= 0 {
            lines[id as usize].hidden += by as u32;
            return;
        }
        let mut rest = by.unsigned_abs() as u32;
        let end = self.order.iter().position(|&i| i == id).unwrap_or(0);
        for &above in self.order[..=end].iter().rev() {
            let line = &mut lines[above as usize];
            let gone = line.hidden.min(rest);
            line.hidden -= gone;
            rest -= gone;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::diff::hunks;
    use super::*;

    struct File {
        source: Source,
        lines: Vec<Line>,
    }

    impl File {
        fn new() -> Self {
            Self {
                source: Source::new("a.py".into()),
                lines: Vec::new(),
            }
        }

        fn edit(&mut self, at: Time, diff: &str) -> &mut Self {
            for hunk in hunks(diff, false) {
                self.source.change(&mut self.lines, &hunk, at, 0);
            }
            self
        }

        fn at(&self, at: Time) -> Vec<(u32, &str)> {
            let numbered = self.source.numbered(&self.lines, at);
            let standing = numbered.filter(|(_, id)| self.lines[*id as usize].stands(at));
            standing
                .map(|(n, id)| (n, &*self.lines[id as usize].text))
                .collect()
        }
    }

    #[test]
    fn a_new_file_and_an_edit_of_it() {
        let mut file = File::new();
        file.edit(1., "@@ 0 1\n+one line\n+two line\n+three line")
            .edit(
                2.,
                "@@ 1 1\n one line\n-two line\n+2a line\n+2b line\n three line",
            );
        assert_eq!(file.at(0.), []);
        assert_eq!(
            file.at(1.),
            [(1, "one line"), (2, "two line"), (3, "three line")]
        );
        let now = [
            (1, "one line"),
            (2, "2a line"),
            (3, "2b line"),
            (4, "three line"),
        ];
        assert_eq!(file.at(2.), now);
        assert_eq!(file.lines[1].end, End::Edited);
    }

    #[test]
    fn lines_around_an_edit_have_an_unknown_origin() {
        let mut file = File::new();
        file.edit(1., "@@ 10 10\n old above\n-old gone\n+new here\n old below");
        assert_eq!(
            file.at(1.),
            [(10, "old above"), (11, "new here"), (12, "old below")]
        );
        let origin = |text| {
            let line = file.lines.iter().find(|l| &*l.text == text).unwrap();
            (line.origin, line.end)
        };
        assert_eq!(origin("old above"), (Origin::Seen, End::Lives));
        assert_eq!(origin("old gone"), (Origin::Seen, End::Edited));
        assert_eq!(origin("new here"), (Origin::Written, End::Lives));
    }

    #[test]
    fn an_edit_above_moves_the_numbers_below_from_then_on() {
        let mut file = File::new();
        file.edit(1., "@@ 20 20\n old below\n+new below")
            .edit(2., "@@ 5 5\n old above\n+first\n+second");
        assert_eq!(file.at(1.), [(20, "old below"), (21, "new below")]);
        let now = [
            (5, "old above"),
            (6, "first"),
            (7, "second"),
            (22, "old below"),
            (23, "new below"),
        ];
        assert_eq!(file.at(2.), now);
    }

    #[test]
    fn an_edit_between_two_known_places_fills_the_hole() {
        let mut file = File::new();
        file.edit(
            1.,
            "@@ 1 1\n line number 1\n+x one\n@@ 9 10\n line number 9\n+x two",
        )
        .edit(2., "@@ 5 5\n line number 4\n-line number 5\n line number 6");
        let now = file.at(2.);
        assert_eq!(now[0], (1, "line number 1"));
        assert_eq!(now[2], (5, "line number 4"));
        assert_eq!(now[3], (6, "line number 6"));
        assert_eq!(now[4], (9, "line number 9"));
    }

    #[test]
    fn a_change_that_the_feed_did_not_show_is_not_guessed() {
        let mut file = File::new();
        file.edit(1., "@@ 0 1\n+alpha line\n+beta line\n+gamma line")
            .edit(
                2.,
                "@@ 1 1\n alpha line\n BETA line\n-gamma line\n+delta line",
            );
        assert_eq!(
            file.at(2.),
            [(1, "alpha line"), (2, "BETA line"), (3, "delta line")]
        );
        let beta = &file.lines[1];
        assert_eq!((beta.end, beta.died), (End::Unseen, 2.));
        let new = file.lines.iter().find(|l| &*l.text == "BETA line").unwrap();
        assert_eq!(new.origin, Origin::Seen);
    }

    #[test]
    fn lines_that_a_command_added_above_move_the_known_ones() {
        let mut file = File::new();
        file.edit(1., "@@ 0 1\n+alpha line\n+beta line\n+gamma line")
            .edit(
                2.,
                "@@ 11 11\n alpha line\n beta line\n-gamma line\n+delta line",
            );
        assert_eq!(
            file.at(2.),
            [(11, "alpha line"), (12, "beta line"), (13, "delta line")]
        );
        assert!(file.lines.iter().all(|l| l.end != End::Unseen));
    }

    #[test]
    fn a_file_written_anew_ends_all_its_lines() {
        let mut file = File::new();
        file.edit(1., "@@ 0 1\n+alpha line")
            .edit(2., "@@ 0 1\n+beta line");
        assert_eq!(file.at(2.), [(1, "beta line")]);
    }

    #[test]
    fn lines_that_were_cut_off_still_count() {
        let mut file = File::new();
        file.edit(1., "@@ 1 1\n top line\n@@ 5 5\n end line");
        let hunk = &hunks("@@ 1 1\n top line\n+new line", false)[0];
        file.source.change(&mut file.lines, hunk, 2., 7);
        assert_eq!(
            file.at(2.),
            [(1, "top line"), (2, "new line"), (13, "end line")]
        );
        assert_eq!(file.source.unread, 7);
    }
}
