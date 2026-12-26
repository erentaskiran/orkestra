//! Words that stand below a line of code of the opened work, between it and the next one: how many
//! tests fail, and what a review found there.
use super::band::Band;
use super::hand::Hand;
use super::look::*;
use super::model::{Bug, Time, Work};
use super::paint::{Moment, letter};
use super::pen::{Pen, Type};
use super::say;
use super::space::Pose;
use super::words::words_at;
use crate::format;

const SIZE: f32 = 15.;
/// The widest line of a sentence, and how wide a letter is in the middle, in parts of its size.
const WIDEST: f32 = 760.;
const LETTER: f32 = 0.5;
const MOST_LINES: usize = 3;
const HEAD: f32 = 24.;
const LINE: f32 = 21.;
const FOOT: f32 = 10.;

/// The bugs whose words stand in the code: all of a merged work, else the one that he looks for.
pub fn shown<'a>(
    work: &'a Work,
    hand: &'a Hand,
    pose: Pose,
    at: Time,
) -> impl Iterator<Item = &'a Bug> {
    let found = hand.hit(work.id).and_then(|hit| hit.line);
    let mine = move |bug: &&Bug| match pose {
        Pose::Finished => work.facts.findings[bug.finding].at <= at,
        Pose::Alone => found == Some(bug.line),
        _ => false,
    };
    let bugs = work.bugs.iter().filter(mine);
    bugs.filter(|bug| !work.facts.findings[bug.finding].text.is_empty())
}

/// How high its words are, for so much room beside the line of now. Without the scale.
pub fn height(work: &Work, bug: &Bug, room: f32) -> f32 {
    let finding = &work.facts.findings[bug.finding];
    let room = (room - GUTTER - MARGIN - HEAD).clamp(200., WIDEST);
    let letters = finding.text.chars().count() as f32;
    let lines = (letters * SIZE * LETTER / room).ceil() as usize;
    let more = usize::from(is_gone(work, bug)) + usize::from(finding.repaired.is_some());
    HEAD + (lines.clamp(1, MOST_LINES) + more) as f32 * LINE + FOOT
}

fn is_gone(work: &Work, bug: &Bug) -> bool {
    work.lines[bug.line as usize].died.is_finite()
}

pub fn draw(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, part: f32) {
    if part < 0.02 {
        return;
    }
    if let Some(broken) = band.threads.iter().position(|t| t.broken)
        && band.pose == Pose::Alone
    {
        let words = say::how_many_fail(work, moment.at);
        head(pen, band, moment, broken, &words, part);
    }
    let bugs: Vec<&Bug> = shown(work, moment.hand, band.pose, moment.reached).collect();
    for bug in bugs {
        if let Some(place) = band.under(bug.line) {
            self::bug(pen, band, work, moment, bug, place, part);
        }
    }
}

/// The first line of a note. Returns where the next one stands.
fn head(
    pen: &mut Pen,
    band: &Band,
    moment: Moment,
    place: usize,
    words: &str,
    part: f32,
) -> Option<(f32, f32)> {
    let k = pen.scale;
    let row = band.rows[place];
    let (x, room) = words_at(pen, moment);
    // Far from the hand the lines are hairs, and there is no room for words between them.
    if row.height < LETTERS_FROM * k {
        return None;
    }
    let red = pen.look.red.opacity(part);
    let y = row.top + row.height + 2. * k;
    pen.cross(x + 9. * k, y + 13. * k, 4.5 * k, red);
    let kind = Type::voice(text(SIZE, k), red).strong();
    pen.words(words, x + HEAD * k, y + 18. * k, room - HEAD * k, kind);
    Some((x + HEAD * k, y + (18. + LINE) * k))
}

fn bug(
    pen: &mut Pen,
    band: &Band,
    work: &Work,
    moment: Moment,
    bug: &Bug,
    place: usize,
    part: f32,
) {
    let k = pen.scale;
    let finding = &work.facts.findings[bug.finding];
    let words = say::found_at(finding.at);
    let Some((x, y)) = head(pen, band, moment, place, &words, part) else {
        return;
    };
    let room = moment.width - x - MARGIN * k;
    let size = text(SIZE, k);
    let kind = Type::voice(size, pen.look.mid.opacity(part));
    let lines = super::pen::wrap(
        pen.window,
        &finding.text,
        kind,
        room.min(WIDEST * k),
        MOST_LINES,
    );
    let mut y = y;
    for line in lines {
        pen.words(&line, x, y, room, kind);
        y += LINE * k;
    }
    if is_gone(work, bug) {
        let size = letter(pen, band);
        let kind = Type::code(size, pen.look.dim.opacity(part));
        let line = work.lines[bug.line as usize].text.trim();
        let wide = pen.words(line, x, y, room, kind);
        pen.fill(x, y - size * 0.3, wide, 1., kind.color);
        y += LINE * k;
    }
    if let Some(at) = finding.repaired {
        let words = format!("Repaired at {}.", format::clock(at));
        let kind = Type::voice(size, pen.look.mid.opacity(part));
        pen.words(&words, x, y, room, kind);
    }
}
