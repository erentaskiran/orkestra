//! The day: what was merged stands as the picture of its text, and beside it what ended otherwise.
use super::band::Band;
use super::caps::Click;
use super::ended;
use super::hand::{Hand, Pick};
use super::keys::Key;
use super::look::*;
use super::model::{Hit, Model, Time, Work};
use super::motion::ease;
use super::past::Sum;
use super::pen::{Pen, Type, wrap};
use super::say;
use super::words::Inks;
use crate::format;

/// What the whole scene needs to know.
#[derive(Clone, Copy)]
pub struct Day<'a> {
    pub model: &'a Model,
    pub hand: &'a Hand,
    pub at: Time,
    pub line: f32,
    pub right: f32,
    /// Below the last question, and above the foot of the window.
    pub top: f32,
    pub bottom: f32,
    pub chosen: Option<u32>,
    /// Each picture is wide enough for the title of its work.
    pub named: bool,
    pub part: f32,
}

pub fn are_named<'a>(bands: impl Iterator<Item = &'a Band>, scale: f32) -> bool {
    let wide = bands.filter_map(|b| b.picture).map(|p| p.width);
    wide.fold(f32::INFINITY, f32::min) > (76. * scale).max(74.)
}

/// The time above a standing picture, what the reviewer found in it, and its title below.
pub fn picture(pen: &mut Pen, band: &Band, work: &Work, day: &Day) {
    let k = pen.scale;
    let part = band.stands.words() * band.shown.at * band.merges.at;
    let part = part * ease((band.built - 0.7) / 0.3);
    let (Some(picture), Some(end), true) = (band.picture, work.facts.ended, part > 0.02) else {
        return;
    };
    let (x, top, wide) = (band.left.at, band.floor.at, picture.width);
    let inks = Inks::of(&pen.look, part);
    let chosen = day.chosen == Some(work.id);
    if chosen {
        pen.fill(x, top - 10. * k, wide, 3. * k, inks.ink);
    }
    let hits: Vec<&Hit> = work.hits.iter().filter(|h| h.is_found()).collect();
    for hit in &hits {
        found(pen, band, hit, x, top, inks);
    }
    if wide > 44. * k || chosen && !day.named {
        let kind = Type {
            weight: if chosen { 900. } else { 600. },
            ..Type::code(text(14., k), if chosen { inks.ink } else { inks.dim })
        };
        let left = if hits.is_empty() { 0. } else { 10. * k };
        let clock = format::clock(end);
        pen.words(&clock, x + left, top - 20. * k, f32::INFINITY, kind);
    }
    if !day.named {
        return;
    }
    let size = text(15., k);
    let seen = day.hand.has_seen(work.id);
    let kind = Type::voice(size, if seen { inks.dim } else { inks.ink });
    let kind = if chosen { kind.strong() } else { kind };
    let mut base = top + (DAY_HEIGHT + 22.) * k;
    for line in wrap(pen.window, &work.facts.title, kind, wide - 4. * k, 5) {
        pen.words(&line, x, base, wide, kind);
        base += size * 1.3;
    }
    let kind = Type::code(text(13., k), inks.dim).strong();
    let money = format::money(work.usd(end));
    pen.words(&money, x, base + 4. * k, f32::INFINITY, kind);
}

/// A red stroke from above down to the line that was repaired.
fn found(pen: &mut Pen, band: &Band, hit: &Hit, x: f32, top: f32, inks: Inks) {
    let k = pen.scale;
    let Some(picture) = band.picture else {
        return;
    };
    let threads = &band.threads;
    let Some(place) = threads.iter().position(|t| hit.lines.contains(&t.id)) else {
        let x = x - 4. * k;
        return pen.cross(x, top - 34. * k, 4.2 * k, inks.red);
    };
    // The line itself is gone. What was written for it stands next to it.
    let near = |(i, _): &(usize, _)| i.abs_diff(place);
    let standing = || threads.iter().enumerate().filter(|(_, t)| t.stands);
    let new = standing().filter(|(_, t)| t.born > hit.at).min_by_key(near);
    let Some((line, _)) = new.or_else(|| standing().min_by_key(near)) else {
        return;
    };
    let above = threads[..line].iter().filter(|t| t.stands).count();
    let left = x + (above / picture.rows) as f32 * picture.column - 4. * k;
    let y = top + (above % picture.rows) as f32 * DAY_ROW * k;
    let from = top - 34. * k;
    pen.fill(left - k, from, 2. * k, y + k - from, inks.red);
    let wide = (picture.column * 0.5).max(14. * k) + 4. * k;
    pen.fill(left, y - k, wide, 4. * k, inks.red);
    pen.cross(left, from, 4.2 * k, inks.red);
}

/// Where the pictures are too narrow: the chosen one or the newest, in one line below all.
pub fn title(pen: &mut Pen, work: &Work, day: &Day) {
    let k = pen.scale;
    let inks = Inks::of(&pen.look, day.part);
    let Some(end) = work.facts.ended else {
        return;
    };
    let base = (TOP + 62. + DAY_HEIGHT + 22.) * k + text(18., k);
    let mut x = MARGIN * k;
    let kind = Type {
        weight: 900.,
        ..Type::code(text(18., k), inks.ink)
    };
    x += pen.words(&format::clock(end), x, base, f32::INFINITY, kind) + 14. * k;
    let kind = Type::voice(text(18., k), inks.ink).strong();
    let most = day.line - x - 100. * k;
    x += pen.words(&work.facts.title, x, base, most, kind) + 14. * k;
    let kind = Type::code(text(14., k), inks.dim).strong();
    let money = format::money(work.usd(end));
    pen.words(&money, x, base, f32::INFINITY, kind);
}

/// Right of the line: what ended without a merge, what the reviewer found, and the money.
pub fn beside(pen: &mut Pen, day: &Day, works: usize, sum: Sum) {
    let k = pen.scale;
    let inks = Inks::of(&pen.look, day.part);
    let (x, right) = (day.line + GUTTER * k, day.right);
    let room = right - x;
    let (small, size) = (text(15., k), text(16., k));
    let mut y = day.top + small;
    let ended = day.hand.ended(day.model);
    if !ended.is_empty() {
        let kind = Type::voice(small, inks.dim);
        let next = x + pen.words("Ended without a merge", x, y, room, kind) + 24. * k;
        if !day.hand.undecided(day.model).is_empty() && day.hand.film.is_none() {
            let keys: &[_] = match ended.iter().any(|w| day.chosen == Some(w.id)) {
                true => &[(Key::Enter, "decide"), (Key::X, "put it away")],
                false => &[(Key::Down, "choose one")],
            };
            pen.caps(keys, next, y, right, inks.caps());
        }
        y += size * 1.8;
        let row = size * 3.4;
        let fit = (((day.bottom - 40. * k - y) / row).ceil() as usize).max(1);
        let place = ended.iter().position(|w| day.chosen == Some(w.id));
        let above = place.map_or(0, |place| (place + 1).saturating_sub(fit));
        for work in ended.iter().skip(above).take(fit) {
            one_ended(pen, work, day, x, y, inks);
            y += row;
        }
        let below = ended.len().saturating_sub(above + fit);
        if above + below > 0 {
            let kind = Type::voice(small, inks.mid).strong();
            pen.words(&super::frame::beyond(above, below), x, y, room, kind);
            y += size * 2.;
        }
        y += 6. * k;
    }
    let merged =
        |w: &&Work| w.merged(day.at) && w.facts.ended.is_some_and(|end| end > day.at - DAY);
    let merged = day.model.works.iter().filter(merged);
    let bugs = merged.filter(|w| w.hits.iter().any(Hit::is_found)).count();
    if bugs > 0 && y < day.bottom - 60. * k {
        pen.cross(x + 5. * k, y - size * 0.32, 4. * k, inks.red);
        let words = format!(
            "In {} of the merged the reviewer found a bug first. All are repaired.",
            say::number(bugs).to_lowercase()
        );
        let kind = Type::voice(size, inks.mid);
        y = pen.paragraph(&words, x + 18. * k, y, room - 18. * k, 3, kind) + 10. * k;
    }
    let kind = Type::voice(size, inks.dim);
    if y < day.bottom - 20. * k {
        let words = match works {
            0 => "Nothing at work.".to_owned(),
            n => format!("{} at work.", say::number(n)),
        };
        pen.words(&words, x, y, room, kind);
        let place = (day.line, y - 20. * k, right - day.line, 34. * k);
        pen.places
            .add(place.0, place.1, place.2, place.3, Click::Key(Key::Escape));
        y += size * 2.4;
    }
    if y < day.bottom - 10. * k {
        let words = match sum.merged {
            0 => "Nothing merged today.".to_owned(),
            n => format!("{n} merged today, for ${:.0}.", sum.of_merged),
        };
        let words = format!("{words} Spent today, all works: ${:.0}.", sum.of_all);
        pen.words(&words, x, y, room, kind);
    }
}

fn one_ended(pen: &mut Pen, work: &Work, day: &Day, x: f32, y: f32, inks: Inks) {
    let k = pen.scale;
    let size = text(16., k);
    let room = day.right - x;
    if day.chosen == Some(work.id) {
        pen.fill(day.line + 1.2 * k, y - size, 5. * k, size * 2.6, inks.ink);
    }
    let ink = if day.hand.has_seen(work.id) {
        inks.dim
    } else {
        inks.ink
    };
    let kind = Type::voice(text(17., k), ink).strong();
    pen.words(&work.facts.title, x, y, room, kind);
    let below = y + size * 1.5;
    let next = x + 18. * k;
    let (words, color) = match day.hand.way(work.id) {
        Some(way) => (ended::chosen(way).to_owned(), inks.mid),
        None => {
            pen.cross(x + 5. * k, below - size * 0.32, 4. * k, inks.red);
            (ended::ending(work, day.hand, day.at).0, inks.red)
        }
    };
    let kind = Type::voice(size, color);
    pen.words(&words, next, below, room - 18. * k, kind);
    let click = Click::Pick(Pick::Work(work.id));
    let place = (day.line, y - size * 1.3, day.right - day.line, size * 3.1);
    pen.places.add(place.0, place.1, place.2, place.3, click);
}
