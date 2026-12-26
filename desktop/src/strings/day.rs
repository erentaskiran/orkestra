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
    let left = if hits.is_empty() { 0. } else { 10. * k };
    if wide > 44. * k + left {
        let kind = Type {
            weight: if chosen { 900. } else { 600. },
            ..Type::code(text(14., k), if chosen { inks.ink } else { inks.dim })
        };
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
        let reason = |work: &&Work| match day.hand.way(work.id) {
            Some(_) => None,
            None => Some(ended::reason(work, day.hand, day.at).map(|(why, _)| why)),
        };
        let (once, silent) = said_once(&ended.iter().map(reason).collect::<Vec<_>>());
        for words in once {
            pen.words(&words, x, y, room, Type::voice(size, inks.mid));
            y += size * 1.9;
        }
        let heights = silent.iter().map(|silent| match silent {
            true => size * 1.9,
            false => size * 3.4,
        });
        let heights: Vec<f32> = heights.collect();
        let place = ended.iter().position(|w| day.chosen == Some(w.id));
        let (above, fit) = in_sight(&heights, place, day.bottom - 40. * k - y);
        for i in above..above + fit {
            one_ended(pen, ended[i], day, x, y, heights[i], inks);
            y += heights[i];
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
            n => format!("{n} merged today."),
        };
        let words = format!("{words} Spent today, all works: ${:.0}.", sum.of_all);
        pen.words(&words, x, y, room, kind);
    }
}

/// The reasons that stand below more than one work, each as one sentence for all of them, and which
/// works then have none of their own. The first None is a work that he starts again, the second one a
/// work of which ork does not say why it ended.
fn said_once(reasons: &[Option<Option<String>>]) -> (Vec<String>, Vec<bool>) {
    let count = |why: &Option<String>| reasons.iter().flatten().filter(|w| *w == why).count();
    let mut shared: Vec<&Option<String>> = Vec::new();
    for why in reasons.iter().flatten() {
        if count(why) > 1 && !shared.contains(&why) {
            shared.push(why);
        }
    }
    let sentence = |why: &&Option<String>| {
        let some = (count(why) < reasons.len()).then(|| say::number(count(why)));
        match (why, some) {
            (None, None) => "ork does not say why they ended.".into(),
            (None, Some(n)) => format!("ork does not say why {} of them ended.", n.to_lowercase()),
            (Some(why), None) => format!("All of them: {why}"),
            (Some(why), Some(n)) => format!("{n} of them: {why}"),
        }
    };
    let once = shared.iter().map(sentence).collect();
    let silent = reasons
        .iter()
        .map(|r| r.as_ref().is_some_and(|w| shared.contains(&w)));
    (once, silent.collect())
}

/// Which rows have room, so that the chosen one is among them: how many are above, and how many fit.
fn in_sight(heights: &[f32], chosen: Option<usize>, room: f32) -> (usize, usize) {
    // The last one may lose the space below it.
    let fits = |rows: &[f32]| rows.iter().rev().skip(1).sum::<f32>() < room;
    let last = chosen.unwrap_or(0);
    let above = (0..last).find(|above| fits(&heights[*above..=last]));
    let above = above.unwrap_or(last);
    let fit = (above + 1..=heights.len())
        .rev()
        .find(|end| fits(&heights[above..*end]));
    (above, fit.map_or(0, |end| end - above))
}

fn one_ended(pen: &mut Pen, work: &Work, day: &Day, x: f32, y: f32, row: f32, inks: Inks) {
    let k = pen.scale;
    let size = text(16., k);
    let room = day.right - x;
    if day.chosen == Some(work.id) {
        pen.fill(
            day.line + 1.2 * k,
            y - size,
            5. * k,
            row - size * 0.8,
            inks.ink,
        );
    }
    let click = Click::Pick(Pick::Work(work.id));
    let place = (
        day.line,
        y - size * 1.3,
        day.right - day.line,
        row - size * 0.3,
    );
    pen.places.add(place.0, place.1, place.2, place.3, click);
    let ink = if day.hand.has_seen(work.id) {
        inks.dim
    } else {
        inks.ink
    };
    let kind = Type::voice(text(17., k), ink).strong();
    pen.words(&work.facts.title, x, y, room, kind);
    let below = y + size * 1.5;
    if below > y + row - size * 0.8 {
        return;
    }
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
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_reason_of_several_works_is_said_once() {
        let money = Some(Some("It used its 20 USD.".to_owned()));
        let closed = Some(Some("Its pull request was closed.".to_owned()));
        let said = |reasons: &[_]| said_once(reasons);
        assert_eq!(
            said(&[Some(None), money.clone(), None]),
            (vec![], vec![false; 3])
        );
        assert_eq!(
            said(&[money.clone(), money.clone()]).0,
            ["All of them: It used its 20 USD."]
        );
        let (once, silent) = said(&[money.clone(), Some(None), closed, money, Some(None)]);
        assert_eq!(
            once,
            [
                "Two of them: It used its 20 USD.",
                "ork does not say why two of them ended."
            ]
        );
        assert_eq!(silent, [true, true, false, true, true]);
    }

    #[test]
    fn the_chosen_row_is_always_in_sight() {
        let rows = [30., 50., 30., 50., 30.];
        assert_eq!(in_sight(&rows, None, 400.), (0, 5));
        assert_eq!(in_sight(&rows, None, 100.), (0, 3));
        for chosen in 0..rows.len() {
            for room in [1., 60., 100., 400.] {
                let (above, fit) = in_sight(&rows, Some(chosen), room);
                assert!((above..above + fit).contains(&chosen), "{chosen} {room}");
            }
        }
        assert_eq!(in_sight(&[], None, 100.), (0, 0));
    }
}
