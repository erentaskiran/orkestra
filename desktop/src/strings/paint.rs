//! Draws one work: its strings left of the line, and right of it its words and the same lines as code.
use std::borrow::Cow;

use gpui_kit::Hsla;

use super::axis::{Axis, Fold};
use super::band::{Band, Thread};
use super::hand::{Can, Hand};
use super::look::*;
use super::model::{Model, Time, Work};
use super::motion::ease;
use super::notes;
use super::past::Past;
use super::pen::{Pen, Type};
use super::river::River;
use super::row::row;
use super::space::Pose;
use super::strokes;
use super::words::{head, since, words_at};

/// The moment that a frame shows.
#[derive(Clone, Copy)]
pub struct Moment<'a> {
    pub fold: &'a Fold,
    pub model: &'a Model,
    pub past: &'a Past,
    pub axis: Axis,
    pub width: f32,
    /// The time on the line, the one that the work has reached, and the clock of the window.
    pub at: Time,
    pub reached: Time,
    pub now: f64,
    pub hand: &'a Hand,
    pub can: Can,
    pub answered: Option<Answered>,
    /// Its question lies open on its page.
    pub asked: bool,
    /// Files, new lines and lost lines of the whole change of a merged work.
    pub sums: (usize, usize, usize),
    /// The widest title in a row, in parts of the size of its letters.
    pub titles: f32,
    /// The user has put the hand on this work.
    pub chosen: bool,
    /// One work has the window for itself, this one or another.
    pub one: bool,
    /// There is no graphics card.
    pub slow: bool,
}

/// How far the answer to the question of a work has come.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Answered {
    No,
    /// ork gets it in so many seconds.
    In(f64),
    Sent,
}

/// From here on a work is no more a row of strings, but on its way to its picture.
pub const PICTURE: f32 = 0.004;

pub fn blend(from: Hsla, to: Hsla, part: f32) -> Hsla {
    from.blend(to.opacity(part.clamp(0., 1.)))
}

/// Draws a work, and returns the height of its words when it is opened.
pub fn work(pen: &mut Pen, band: &Band, river: &River, work: &Work, moment: Moment) -> Option<f32> {
    if band.shown.at.max(band.stays.at) < 0.02 {
        return None;
    }
    if band.merges.at <= PICTURE {
        if band.flows.at < 1. {
            let (top, height) = (band.top.at - 2., band.height.at + 4.);
            pen.clip(0., top, moment.axis.line, height, |pen| {
                strokes::strings(pen, band, work, moment);
            });
        }
        river.ends(pen.window, pen.look, band, moment.now);
        if band.pose != Pose::Over {
            strokes::strikes(pen, band, river.body(band.id), work, moment);
        }
    }
    let flies = band.pose == Pose::Over && band.merged.is_some() && band.merges.at < 0.6;
    let part = band.stays.words() * band.voice(pen.scale) * if flies { 0.35 } else { 1. };
    if part < 0.02 || band.height.at < WORDS_FROM * pen.scale || band.pose == Pose::Paper {
        return None;
    }
    let large = band.large.at > 0.5;
    if !large && band.height.at > SINCE_FROM * pen.scale && band.pose != Pose::Over {
        since(pen, band, work, moment, part);
    }
    let words = match large {
        true => {
            let others = part * band.large.words();
            Some(head(pen, band, work, moment, others, part))
        }
        false => {
            // The title stays while the row becomes a page. Two of them do not stand at once.
            let others = part * band.large.words_without();
            row(pen, band, work, moment, others, part);
            None
        }
    };
    if band.open.at > 0.05 && !band.silent {
        code(pen, band, work, moment, part * band.open.words());
        notes::draw(pen, band, work, moment, part * band.alone.words());
    }
    words
}

fn code(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, part: f32) {
    let k = pen.scale;
    let top = band.top.at + band.head(k) - 10. * k;
    let height = band.top.at + band.height.at - top - 4. * k;
    let line = moment.axis.line;
    let found = moment.hand.hit(work.id).and_then(|hit| hit.line);
    pen.clip(line, top, moment.width - line, height, |pen| {
        let mut source = None;
        for i in 0..band.threads.len() {
            let row = band.rows[i];
            if row.height < BARS_FROM * k || row.above > 0.3 || !band.threads[i].stands {
                continue;
            }
            if band.pose == Pose::Finished {
                bar(pen, band, moment, i, part);
            }
            if row.height < LETTERS_FROM * k {
                continue;
            }
            let end = letters(pen, band, work, moment, i, part);
            if found == Some(band.threads[i].id) {
                let (top, height) = (row.top + row.height * 0.08, row.height * 0.84);
                pen.fill(
                    line + 8. * k,
                    top,
                    5. * k,
                    height,
                    pen.look.ink.opacity(part),
                );
            }
            if row.height > band.row.at * 0.8 && source != Some(band.threads[i].source) {
                source = Some(band.threads[i].source);
                if band.pose != Pose::Finished {
                    file_name(pen, band, work, moment, i, end, part);
                }
            }
        }
    });
}

const NO_TEST: &str = "no test";

/// The size that letters have in a full row.
pub fn letter(pen: &Pen, band: &Band) -> f32 {
    let size = band.row.at * LETTER_IN_ROW;
    size.min(LETTER_MOST * pen.scale).max(LETTER_LEAST)
}

/// Stands for the letters of a line that is too low for them.
fn bar(pen: &mut Pen, band: &Band, moment: Moment, i: usize, part: f32) {
    let k = pen.scale;
    let (thread, row) = (&band.threads[i], band.rows[i]);
    let height = row.height / k;
    if height > LETTERS_FROM {
        return;
    }
    let comes = ease((height - BARS_FROM) / 3.);
    let goes = ease((LETTERS_FROM - height) / 2.);
    let letter = letter(pen, band) * ADVANCE * row.height / band.row.at;
    let from = moment.axis.line + GUTTER * k + f32::from(thread.indent) * letter;
    let to = from + f32::from(thread.letters.min(100)) * letter;
    let step = thread.proof as usize;
    let color = pen.look.string[step].opacity(comes * goes * part);
    let thick = (row.height * THICK[step] * 0.6).max(k);
    pen.stroke(from, to, row.middle(), thick, color);
}

/// Writes one line of code and returns where it ends.
fn letters(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, i: usize, part: f32) -> f32 {
    let k = pen.scale;
    let (thread, row) = (&band.threads[i], band.rows[i]);
    let step = thread.proof as usize;
    let size = letter(pen, band);
    let comes = (row.height / k - LETTERS_FROM) / (LETTERS_FULL - LETTERS_FROM);
    let comes = ease(comes) * part;
    let hot = hot_letters(thread, moment.at);
    let broken = thread.broken && band.alone.at > 0.5;
    let apart = band.pose == Pose::Finished && work.is_tried();
    let falls = thread.falls && band.lift.at > 0.5;
    let color = match thread.held {
        _ if broken || falls => pen.look.red,
        true if apart => pen.look.dim,
        false if apart && thread.out => blend(pen.look.on_paper, pen.look.ink, band.lift.at),
        false if apart => pen.look.on_paper,
        _ if pen.look.hot_behind => pen.look.code[step],
        _ => blend(pen.look.code[step], pen.look.hot, hot),
    };
    let (x, room) = words_at(pen, moment);
    let x = x - if thread.out {
        14. * k * band.lift.at
    } else {
        0.
    };
    let base = row.middle() + size * MIDDLE;
    let advance = size * ADVANCE;
    let columns = ((room - 80. * k) / advance).max(1.) as usize;
    let line = &work.lines[thread.id as usize].text;
    let shown = cut(line, columns);
    let end = x + shown.chars().count() as f32 * advance;
    if hot > 0. && pen.look.hot_behind && !broken {
        let from = x + f32::from(thread.indent) * advance - 3. * k;
        let color = pen.look.hot.opacity(comes * hot * 0.75);
        pen.fill(
            from,
            row.top + row.height * 0.08,
            end + 3. * k - from,
            row.height * 0.86,
            color,
        );
    }
    if apart && !thread.held && thread.letters > 0 {
        // What is left for the user to read lies on paper.
        let taken = if thread.out { band.lift.at * 0.75 } else { 0. };
        let color = blend(pen.look.ground, pen.look.paper, 1. - taken).opacity(comes);
        let right = x + room - moment.axis.line;
        pen.fill(
            moment.axis.line,
            row.top + 0.5 * k,
            right,
            row.height - k,
            color,
        );
        let ink = match thread.out {
            true => blend(pen.look.on_paper, pen.look.ink, band.lift.at),
            false => pen.look.on_paper,
        };
        let kind = Type::voice(text(14., k), ink.opacity(comes)).strong();
        let words = x + room - 14. * k - pen.width(NO_TEST, kind);
        pen.words(NO_TEST, words, base, f32::INFINITY, kind);
    }
    let kind = Type {
        weight: if apart {
            WEIGHT[0]
        } else {
            band.weight(thread, moment.now)
        },
        leans: step == 1,
        ..Type::code(size, color.opacity(comes))
    };
    pen.code(&shown, x, base, kind, band.row.moves());
    end
}

/// The name of the file stands beside its first line in sight.
fn file_name(
    pen: &mut Pen,
    band: &Band,
    work: &Work,
    moment: Moment,
    i: usize,
    end: f32,
    part: f32,
) {
    let k = pen.scale;
    let path = &work.sources[band.threads[i].source].path;
    let name = path.rsplit('/').next().unwrap_or(path);
    let kind = Type {
        weight: WEIGHT[0],
        ..Type::code(text(13., k), pen.look.dim.opacity(part))
    };
    let x = moment.width - MARGIN * k - pen.width(name, kind);
    if end + 20. * k < x {
        let base = band.rows[i].middle() + letter(pen, band) * MIDDLE;
        pen.words(name, x, base, f32::INFINITY, kind);
    }
}

/// Letters are yellow for a short time, and only after an edit that one can read at a glance.
pub fn hot_letters(thread: &Thread, at: Time) -> f32 {
    match thread.proof as usize {
        0 if thread.few => heat(at - thread.born, HOT_LETTERS, HOT_LETTERS_END),
        _ => 0.,
    }
}

/// At most so many letters of a line, and a sign that there is more.
pub fn cut(line: &str, letters: usize) -> Cow<'_, str> {
    match first(line, letters).len() < line.len() {
        true => Cow::Owned(format!("{}…", first(line, letters.saturating_sub(1)))),
        false => Cow::Borrowed(line),
    }
}

pub fn first(text: &str, letters: usize) -> &str {
    let end = text.char_indices().nth(letters);
    end.map_or(text, |(at, _)| &text[..at])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cut_text_keeps_letters_whole() {
        assert_eq!((first("ağaç", 2), first("ağaç", 9)), ("ağ", "ağaç"));
    }
}
