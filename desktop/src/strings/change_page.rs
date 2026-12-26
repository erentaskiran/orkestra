//! The whole change of a work, line by line. A new line reaches the line of now with its string, and one
//! that is deleted ends before it.
use super::change::{Row, rows, sums};
use super::keys::Key;
use super::look::*;
use super::model::{Proof, Work};
use super::motion::Spring;
use super::paint::{Moment, blend};
use super::pen::{Pen, Type};
use super::source::NEVER;
use super::words::{Inks, words_at};
use crate::format;

/// Returns how many lines have room.
pub fn draw(
    pen: &mut Pen,
    work: &Work,
    moment: Moment,
    top_line: &Spring,
    bottom: f32,
    part: f32,
) -> usize {
    let k = pen.scale;
    let inks = Inks::of(&pen.look, part);
    let (x, room) = words_at(pen, moment);
    let right = x + room;
    let small = text(15., k);
    let mut y = (TOP + ABOVE_ROWS) * k + text(23., k);
    let kind = Type::voice(text(23., k), inks.ink).strong();
    pen.words(&work.facts.title, x, y, room, kind);
    y += small * 1.9;
    let all = rows(work, moment.at);
    let (files, added, deleted) = sums(&all);
    let mut words = match files {
        0 => nothing(work, moment),
        _ => format!(
            "The whole change: {}, +{added} −{deleted}",
            format::count(files, "file", "files")
        ),
    };
    if let Some(record) = work.record.as_ref().filter(|r| r.missing > 0) {
        let left = record.missing.div_ceil(1000);
        words += &format!(". Its last {left} kB are too much to show here.");
    }
    pen.words(&words, x, y, room, Type::voice(small, inks.mid));
    y += small * 1.9;
    if work.merged(moment.at) {
        y = checks(pen, work, x, y, right, inks);
    }
    let height = (23. * k).max(17.);
    let end = bottom + 40. * k;
    let mut keys = Vec::new();
    if y + small * 2. + all.len() as f32 * height > end {
        keys.push((Key::Down, "scroll"));
    }
    if files > 1 {
        keys.push((Key::Enter, "next file"));
    }
    keys.push((Key::Escape, "back"));
    let top = pen.caps(&keys, x, y + 4. * k, right, inks.caps()).1 + small;

    let page = ((end - top) / height).floor().max(1.) as usize;
    let first = top_line.at;
    let code = work.code(moment.at);
    pen.clip(0., top, moment.width, end - top, |pen| {
        let shown = all.iter().enumerate();
        for (i, row) in shown.skip(first.max(0.) as usize).take(page + 2) {
            let top = top + (i as f32 - first) * height;
            let base = top + height * 0.7;
            let size = (15. * k).max(12.);
            match row {
                Row::Blank => {}
                Row::File {
                    path,
                    added,
                    deleted,
                    blind,
                    unread,
                } => {
                    let kind = Type {
                        weight: 900.,
                        ..Type::code(size, inks.ink)
                    };
                    let mut says = match (*blind, added + deleted) {
                        (true, 0) => "changed; it has no lines to show".to_owned(),
                        _ => format!("+{added} −{deleted}"),
                    };
                    if *unread > 0 {
                        says += &format!(", {unread} more are not shown here");
                    }
                    let quiet = Type::code(size, inks.dim).strong();
                    let end = pen.words_to(&says, right, base, quiet);
                    pen.words(path, x, base, end - x - 20. * k, kind);
                }
                Row::New {
                    number,
                    text: line,
                    id,
                    loose,
                } => {
                    let loose = *loose;
                    let proof = match id {
                        Some(id) => work.proof(&code, *id),
                        None => Proof::Written,
                    };
                    let look = pen.look;
                    let ink = match loose {
                        true => look.on_paper,
                        false => look.code[proof as usize],
                    }
                    .opacity(part);
                    if loose {
                        let paper = look.paper.opacity(part);
                        let wide = right - moment.axis.line;
                        pen.fill(moment.axis.line, top, wide, height - 1., paper);
                        let kind = Type::voice(text(14., k), ink).strong();
                        pen.words_to("no test", right - 14. * k, base, kind);
                    }
                    let quiet = if loose { look.on_paper_dim } else { inks.dim };
                    let kind = Type::code(size * 0.86, quiet);
                    pen.words_to(&number.to_string(), x + 34. * k, base, kind);
                    let kind = Type {
                        weight: if loose { 400. } else { WEIGHT[proof as usize] },
                        ..Type::code(size, ink)
                    };
                    pen.words("+", x + 44. * k, base, f32::INFINITY, kind);
                    let room = room - if loose { 140. } else { 64. } * k;
                    pen.words(line, x + 60. * k, base, room, kind);
                    if let Some(id) = id {
                        string(pen, work, *id, moment, top + height / 2., height, part);
                    }
                }
                Row::Old { text, id } => {
                    let kind = Type::code(size, inks.dim);
                    pen.words("−", x + 44. * k, base, f32::INFINITY, kind.strong());
                    let left = x + 60. * k;
                    let wide = pen.words(text, left, base, room - 64. * k, kind);
                    let indent = text.len() - text.trim_start().len();
                    let indent = indent as f32 * size * ADVANCE;
                    let struck = (wide - indent).max(0.);
                    pen.fill(left + indent, base - size * 0.3, struck, 1., inks.dim);
                    let Some(id) = id else {
                        continue;
                    };
                    let line = &work.lines[*id as usize];
                    // It was there from the beginning on, and ends where it was deleted.
                    let left = MARGIN * k;
                    let died = moment.axis.x(moment.fold.drawn(line.died)).max(left);
                    let middle = top + height / 2.;
                    let color = pen.look.string[4].opacity(part);
                    pen.stroke(left, died, middle, 2. * k, color);
                    pen.fill(died - k, middle - 5. * k, 2. * k, 10. * k, color);
                }
            }
        }
    });
    if all.len() > page {
        let whole = end - top;
        let part_of = |rows: f32| whole * rows / all.len() as f32;
        let (from, high) = (top + part_of(first), part_of(page as f32));
        pen.fill(moment.width - 14. * k, from, 4. * k, high, inks.dim);
    }
    page
}

/// Why no change stands here. Without the live events nobody knows that there is none.
fn nothing(work: &Work, moment: Moment) -> String {
    let over = work.merged(moment.at) || moment.hand.failed(work);
    if over {
        return match work.record {
            Some(_) => "ork kept no change of this work.".into(),
            None => "ork has not told what this work changed.".into(),
        };
    }
    if !work.units.is_empty() {
        return "Nothing is changed yet.".into();
    }
    let elsewhere = work
        .facts
        .pull
        .map(|pull| format!(" It is in the pull request #{pull}; Ctrl+I has the address."));
    let elsewhere = elsewhere.unwrap_or_default();
    format!("ork does not show the change of a running work yet.{elsewhere}")
}

/// The checks of the forge by name, with a full box for each that passed.
fn checks(pen: &mut Pen, work: &Work, x: f32, y: f32, right: f32, inks: Inks) -> f32 {
    let k = pen.scale;
    let size = text(14., k);
    let checks = work.record.as_ref().map_or(&[][..], |r| &r.checks);
    if checks.is_empty() {
        return y;
    }
    let failed = checks.iter().filter(|c| !c.1).count();
    let words = match failed {
        0 => format!(
            "{} passed at GitHub",
            format::count(checks.len(), "check", "checks")
        ),
        n => format!("{n} of {} checks failed at GitHub", checks.len()),
    };
    pen.words(
        &words,
        x,
        y,
        right - x,
        Type::voice(size, inks.ink).strong(),
    );
    let mut y = y + size * 1.5;
    let mut next = x;
    for (name, passed) in checks {
        let kind = Type::code(size, if *passed { inks.mid } else { inks.red });
        let wide = pen.width(name, kind) + 26. * k;
        if next > x && next + wide > right {
            next = x;
            y += size * 1.5;
        }
        let half = size * 0.25;
        match passed {
            true => pen.fill(next, y - size * 0.58, 2. * half, 2. * half, inks.ink),
            false => pen.cross(next + half, y - size * 0.33, half, inks.red),
        }
        pen.words(name, next + size * 0.8, y, right - next, kind);
        next += wide + 10. * k;
    }
    y + size * 1.9
}

/// The string of one line, with its proofs from the newest to the oldest.
fn string(
    pen: &mut Pen,
    work: &Work,
    id: u32,
    moment: Moment,
    middle: f32,
    height: f32,
    part: f32,
) {
    let k = pen.scale;
    let climb = work.climb(id);
    let mut to = moment.axis.line;
    for proof in Proof::ALL.into_iter().rev() {
        let i = proof as usize;
        if climb[i] == NEVER || climb[i] > moment.at {
            continue;
        }
        let from = moment.axis.x(moment.fold.drawn(climb[i])).max(MARGIN * k);
        let thick = (height * 0.45).min(ROW_OF_STRING * k) * THICK[i];
        let color = match proof {
            Proof::Written => {
                let hot = heat(moment.at - climb[0], HOT, HOT_ENDS);
                blend(pen.look.string[i], pen.look.hot, hot)
            }
            _ => pen.look.string[i],
        };
        if to - from > 0.4 {
            let thick = thick.max(0.8 * k);
            let middle = pen.on_pixels(middle, thick);
            pen.stroke(from, to, middle, thick, color.opacity(part));
        }
        to = to.min(from);
    }
}
