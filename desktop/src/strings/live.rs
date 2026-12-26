//! The lines of code that stand under the words of a row: those of the last edit that say most. New ones
//! are typed while the old ones leave through the line.
use super::band::Thread;
use super::look::LINES_OF_ROW;
use super::model::Work;
use super::source::LineId;

/// Seconds for one change, how long the old lines are seen in it, and the least time between two.
const CHANGE: f64 = 0.65;
const LEAVE: f64 = 0.3;
const LEAST: f64 = 0.8;
/// Each line begins a little after the one above it.
const AFTER: f32 = 0.12;

#[derive(Default)]
pub struct Live {
    pub lines: Vec<LineId>,
    pub old: Vec<LineId>,
    since: Option<f64>,
}

impl Live {
    /// `watched` is false after a jump: then nobody saw the old lines.
    pub fn show(&mut self, lines: Vec<LineId>, now: f64, watched: bool) {
        if !watched || self.lines.is_empty() {
            self.lines = lines;
            self.old.clear();
            self.since = None;
        } else if lines != self.lines && self.since.is_none_or(|since| now - since > LEAST) {
            self.old = std::mem::replace(&mut self.lines, lines);
            self.since = Some(now);
        }
    }

    pub fn moves(&self, now: f64) -> bool {
        self.since.is_some_and(|since| now - since < CHANGE)
    }

    pub fn place(&self, line: LineId) -> Option<usize> {
        self.lines.iter().position(|l| *l == line)
    }

    fn part(&self, now: f64) -> f32 {
        let since = self.since.filter(|_| self.moves(now));
        since.map_or(1., |since| ((now - since) / CHANGE) as f32)
    }

    /// How much of a new line is typed.
    pub fn typed(&self, place: usize, now: f64) -> f32 {
        match self.part(now) {
            1.0.. => 1.,
            part => ((part - 0.5) * 2.6 - place as f32 * AFTER).clamp(0., 1.),
        }
    }

    /// How far an old line has gone. None when all are gone.
    pub fn gone(&self, place: usize, now: f64) -> Option<f32> {
        let part = self.part(now);
        let far = (part * (CHANGE / LEAVE) as f32 - place as f32 * AFTER).clamp(0., 1.);
        (part < 1. && far < 1.).then_some(far)
    }
}

/// What a line says to someone who reads only a few: names of modules and constants say little.
fn says(text: &str) -> usize {
    let text = text.trim();
    let first = text.split(' ').next().unwrap_or_default();
    let begins = ["import ", "from ", "#", "\"\"\""];
    let is_name =
        |word: &str| !word.is_empty() && word.bytes().all(|b| b.is_ascii_uppercase() || b == b'_');
    let constant = is_name(first) && text[first.len()..].starts_with(" = ");
    match text.chars().count() {
        0 => 0,
        1..4 => 4,
        _ if constant || begins.iter().any(|b| text.starts_with(b)) => 4,
        long => long.min(60),
    }
}

/// The lines for a row with room for `count`: a failing test from its name on, or the neighbours that
/// say most among the lines of the last edit that still stands.
pub fn choose(threads: &[Thread], work: &Work, count: usize) -> Vec<LineId> {
    let text = |thread: &Thread| &*work.lines[thread.id as usize].text;
    let reads = |thread: &&Thread| thread.stands && !text(thread).trim().is_empty();
    if let Some(first) = threads.iter().position(|t| t.broken) {
        let mine = threads[first..]
            .iter()
            .take_while(|t| t.source == threads[first].source);
        return mine.filter(reads).take(count).map(|t| t.id).collect();
    }
    let standing: Vec<&Thread> = threads.iter().filter(reads).collect();
    let Some(last) = standing.iter().map(|t| t.born).max_by(f64::total_cmp) else {
        return Vec::new();
    };
    let new: Vec<&Thread> = standing.into_iter().filter(|t| t.born == last).collect();
    let near = |i: usize| &new[i..(i + LINES_OF_ROW).min(new.len())];
    let sum = |i: &usize| near(*i).iter().map(|t| says(text(t))).sum::<usize>();
    let starts = 0..(new.len() + 1).saturating_sub(LINES_OF_ROW).max(1);
    // Of equals the first one.
    let best = starts.rev().max_by_key(sum).unwrap_or(0);
    let mut lines: Vec<LineId> = near(best).iter().take(count).map(|t| t.id).collect();
    // Fewer than fit: those that follow them in the file, then those before.
    let mine: Vec<LineId> = threads
        .iter()
        .filter(|t| reads(t) && t.source == near(best)[0].source)
        .map(|t| t.id)
        .collect();
    let place = |id: LineId| mine.iter().position(|m| *m == id).unwrap_or(0);
    let (first, last) = (place(lines[0]), place(lines[lines.len() - 1]));
    let room = count.saturating_sub(lines.len());
    lines.extend(mine[last + 1..].iter().take(room));
    let room = count.saturating_sub(lines.len());
    lines.splice(..0, mine[first.saturating_sub(room)..first].iter().copied());
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn old_lines_leave_before_the_new_ones_are_typed() {
        let mut live = Live::default();
        live.show(vec![1, 2], 10., true);
        assert!(!live.moves(10.));
        live.show(vec![3], 20., true);
        assert_eq!((live.typed(0, 20.1), live.typed(0, 20.65)), (0., 1.));
        assert!(live.gone(0, 20.1).is_some() && live.gone(0, 20.4).is_none());
        live.show(vec![4], 20.7, true);
        assert_eq!(live.lines, [3], "they change at most every 0.8 s");
        live.show(vec![4], 20.9, true);
        assert_eq!((&*live.lines, &*live.old), (&[4][..], &[3][..]));
        live.show(vec![5], 20.95, false);
        assert!(!live.moves(20.95));
    }

    #[test]
    fn imports_and_constants_say_little() {
        assert_eq!(says("import os"), 4);
        assert_eq!(says("RUNNER = 'a long text that nobody needs'"), 4);
        assert_eq!(says("    return self.queue(held)"), 23);
        assert_eq!(says(""), 0);
    }
}
