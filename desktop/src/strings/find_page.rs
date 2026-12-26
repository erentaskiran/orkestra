//! What was found: one row for each, with a string from the second when it happened to the line.
use super::axis::{Axis, Fold};
use super::caps::Click;
use super::find::{Found, Hit, LEAST, Sort};
use super::keys::Key;
use super::look::*;
use super::model::Time;
use super::pen::{Pen, Type};
use super::words::Inks;
use crate::format;

#[expect(clippy::too_many_arguments, reason = "what a page needs")]
pub fn draw(
    pen: &mut Pen,
    found: &Found,
    typed: &str,
    place: usize,
    axis: Axis,
    fold: &Fold,
    size: (f32, f32),
    now: Time,
    part: f32,
) {
    let k = pen.scale;
    let inks = Inks::of(&pen.look, part);
    let (x, right) = (axis.line + GUTTER * k, size.0 - MARGIN * k);
    let top = TOP * k;
    let keys = [
        (Key::Down, "choose"),
        (Key::Enter, "go there"),
        (Key::Escape, "close"),
    ];
    pen.caps(&keys, x, top + 14. * k, right, inks.caps());
    let row = (58. * k).max(46.);
    let first_row = top + 74. * k;
    let bottom = size.1 - BOTTOM * k;
    let fit = ((bottom - first_row) / row).floor().max(1.) as usize;
    if found.hits.is_empty() {
        let words = match typed.trim().chars().count() {
            0..LEAST => "Type two letters or more: code, commands, words, bugs, titles, #numbers.",
            _ => "Nothing found.",
        };
        let kind = Type::voice(text(18., k), inks.dim);
        pen.words(words, x, first_row, right - x, kind);
        return;
    }
    let first = place.saturating_sub(fit - 1);
    for (i, hit) in found.hits.iter().enumerate().skip(first).take(fit) {
        let y = first_row + (i - first) as f32 * row;
        hit_row(pen, hit, i == place, y, axis, fold, now, right, inks);
        let click = Click::Found(i);
        pen.places
            .add(axis.line, y - row * 0.4, size.0 - axis.line, row, click);
    }
    let shown = (first + fit).min(found.hits.len());
    let more = found.all - shown.min(found.all);
    if more > 0 {
        let base = first_row + (shown - first) as f32 * row;
        let words = format!("{more} more. Type on to find less.");
        let kind = Type::voice(text(15., k), inks.dim);
        pen.words(&words, x, base, right - x, kind);
    }
}

#[expect(clippy::too_many_arguments, reason = "the parts of one row")]
fn hit_row(
    pen: &mut Pen,
    hit: &Hit,
    chosen: bool,
    y: f32,
    axis: Axis,
    fold: &Fold,
    now: Time,
    right: f32,
    inks: Inks,
) {
    let k = pen.scale;
    let x = axis.line + GUTTER * k;
    let from = axis.x(fold.drawn(hit.at)).max(MARGIN * k);
    let step = if chosen { 4 } else { 1 };
    let thick = if chosen { 5. } else { 1.6 } * k;
    let color = pen.look.string[step].opacity(inks.ink.a);
    pen.stroke(from, axis.line, y - 5. * k, thick, color);
    let ink = if chosen { inks.ink } else { inks.mid };
    let kind = match hit.sort {
        Sort::Code | Sort::Command => Type::code(text(16., k), ink),
        Sort::Bug | Sort::Title | Sort::Said => Type::voice(text(17., k), ink),
    };
    pen.words(&hit.text, x, y, right - x, kind);
    let letters = |from: usize, to: usize| -> String {
        hit.text.chars().skip(from).take(to - from).collect()
    };
    let before = pen.width(&letters(0, hit.marked.0), kind);
    let wide = pen.width(&letters(hit.marked.0, hit.marked.1), kind);
    if x + before + wide < right {
        let under = y + kind.size * 0.18;
        pen.fill(x + before, under, wide, 2. * k, inks.ink);
    }
    let small = text(14., k);
    let sort = match hit.sort {
        Sort::Bug => "a bug that the reviewer found",
        Sort::Title => "a title",
        Sort::Said => "words of the agent",
        Sort::Code => "code",
        Sort::Command => "a command",
    };
    let words = format!("{}    L{}    {sort}", format::moment(hit.at, now), hit.work);
    let base = y + small * 1.45;
    pen.words(&words, x, base, right - x, Type::voice(small, inks.dim));
    if chosen {
        let height = kind.size + small * 1.8;
        pen.fill(axis.line + 1.2 * k, y - kind.size, 5. * k, height, inks.ink);
    }
}
