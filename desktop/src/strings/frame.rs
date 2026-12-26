//! Draws what stands around the works: the one sentence, the line of now with its clock, the times
//! or stages above the strings, the ground on which merged works lie, and their words in the day.
use super::axis::{Axis, Fold};
use super::caps::{CapInks, Click};
use super::keys::{Key, SHEET};
use super::look::*;
use super::model::{Time, Work};
use super::past::Sum;
use super::pen::{Pen, Type};
use super::say;
use super::source::NEVER;
use super::watch::Missing;
use crate::format;
use crate::model::Kind;

/// The one sentence, a quieter one, and with a red cross the works that ended and wait. Returns where
/// it ends.
pub fn headline(pen: &mut Pen, width: f32, [first, second, ended]: &[String; 3]) -> f32 {
    let k = pen.scale;
    let (x, base) = ((MARGIN - 2.) * k, 58. * k);
    let big = Type::voice(46. * k, pen.look.ink).strong();
    let room = width - 2. * MARGIN * k;
    let mut end = x + pen.words(first, x, base, room, big) + 16. * k;
    let quiet = Type::voice(46. * k, pen.look.dim);
    let cross = 37. * k;
    let wide = |pen: &Pen, words: &str, kind| match words {
        "" => 0.,
        words => pen.width(words, kind) + 16. * k,
    };
    // Half a sentence says nothing, and the ended ones say more than the others.
    let last = match ended.is_empty() {
        true => 0.,
        false => cross + pen.width(ended, quiet),
    };
    if end + wide(pen, second, quiet) + last < x + room {
        pen.words(second, end, base, f32::INFINITY, quiet);
        end += wide(pen, second, quiet);
    }
    if ended.is_empty() || end + last > x + room {
        return end;
    }
    pen.cross(end + 22. * k, base - 13. * k, 8. * k, pen.look.red);
    pen.words(ended, end + cross, base, f32::INFINITY, quiet);
    pen.places
        .add(end, 8. * k, last, 66. * k, Click::Key(Key::D));
    end + last
}

/// What the keys can do here, as quiet words at the right. Each is a place for the mouse.
pub fn menu(pen: &mut Pen, left: f32, width: f32, keys: &[(Key, &str)], strong: Option<Key>) {
    let k = pen.scale;
    let (size, base) = (text(15., k), 58. * k);
    let mut right = width - MARGIN * k;
    let mut keys = keys.to_vec();
    let wide = |keys: &[(Key, &str)]| -> f32 {
        let letters = |(key, words): &(Key, &str)| {
            let sign = pen.width(key.sign(), Type::code(size, pen.look.ink).strong());
            sign + 31. * k + pen.width(words, Type::voice(size, pen.look.ink))
        };
        keys.iter().map(letters).sum()
    };
    for least in [Key::T, Key::D, Key::P, Key::N, Key::F, Key::Escape] {
        if right - wide(&keys) >= left {
            break;
        }
        keys.retain(|(key, _)| *key != least);
    }
    for (key, words) in keys.iter().rev() {
        let on = strong == Some(*key);
        let ink = if on { pen.look.ink } else { pen.look.mid };
        let sign = Type {
            weight: 900.,
            ..Type::code(size, ink)
        };
        let kind = Type::voice(size, if on { pen.look.ink } else { pen.look.dim });
        let kind = if on { kind.strong() } else { kind };
        let letters = pen.width(key.sign(), sign);
        let wide = letters + 7. * k + pen.width(words, kind);
        if right - wide < left {
            return;
        }
        pen.words(key.sign(), right - wide, base, f32::INFINITY, sign);
        pen.words_to(words, right, base, kind);
        let place = (right - wide - 9. * k, base - size * 1.7);
        let area = (wide + 18. * k, size * 2.6);
        pen.places
            .add(place.0, place.1, area.0, area.1, Click::Key(*key));
        right -= wide + 24. * k;
    }
}

/// What stands beside the clock: what can be done with the time, or taken back.
pub enum Beside<'a> {
    Nothing,
    /// The day of the time that he types, and what is wrong with it.
    Types(String, Option<&'a str>),
    /// The steps of the brake, and which of them is chosen.
    Brake(Vec<&'static str>, Option<usize>),
    Ago(String),
    Says(&'a str),
    Undo(&'a str, f64),
}

/// The clock over the line, and right of it what can be done now.
pub fn clock(pen: &mut Pen, x: f32, right: f32, clock: &str, beside: Beside) {
    let k = pen.scale;
    let kind = Type {
        weight: 900.,
        ..Type::code(20. * k, pen.look.ink)
    };
    let base = (TOP - 14.) * k;
    let half = pen.width(clock, kind) / 2.;
    pen.words(clock, x - half, base, f32::INFINITY, kind);
    let x = x + half + 16. * k;
    let look = pen.look;
    let caps = CapInks {
        key: look.ink,
        words: look.mid,
    };
    let size = text(15., k);
    let strong = Type::voice(size, look.ink).strong();
    let room = right - x;
    match beside {
        Beside::Nothing => {}
        Beside::Types(day, wrong) => {
            let next = x + pen.words(&day, x, base, room, strong) + 14. * k;
            match wrong {
                Some(wrong) => {
                    let kind = Type::voice(size, look.red).strong();
                    pen.words(wrong, next, base, right - next, kind);
                }
                None => {
                    let keys = [(Key::Up, "the day before"), (Key::Escape, "close")];
                    pen.caps(&keys, next, base, f32::INFINITY, caps);
                }
            }
        }
        Beside::Brake(steps, chosen) => {
            let ends = [(Key::Enter, "do it"), (Key::Escape, "leave it")];
            let digits = steps.iter().enumerate();
            let digits = digits.map(|(i, words)| (Key::Digit(i + 1), *words));
            let mut all: Vec<(Key, &str)> = digits.chain(ends).collect();
            let wide = |pen: &Pen, all: &[(Key, &str)]| {
                let width = |(key, words): &(Key, &str)| {
                    pen.width_of_cap(*key, words) + if words.is_empty() { 14. } else { 30. } * k
                };
                all.iter().map(width).sum::<f32>() - 14. * k
            };
            // In a narrow window the two that are always the same lose their words, then the gaps shrink.
            if wide(pen, &all) > room {
                all[steps.len()].1 = "";
                all[steps.len() + 1].1 = "";
            }
            if wide(pen, &all) > room
                && let Some(go_on) = all.get_mut(3).filter(|_| steps.len() > 3)
            {
                go_on.1 = "go on";
            }
            // The last two have small gaps already.
            let less = (wide(pen, &all) - room).max(0.) / steps.len() as f32;
            let mut next = x;
            for (i, (key, words)) in all.into_iter().enumerate() {
                let inks = match chosen == Some(i) {
                    true => CapInks {
                        words: look.ink,
                        ..caps
                    },
                    false if i >= steps.len() => caps,
                    false => CapInks {
                        key: look.dim,
                        words: look.dim,
                    },
                };
                next = pen.cap(key, words, next, base, inks);
                if i < steps.len() {
                    next -= less;
                }
            }
        }
        Beside::Ago(words) => {
            let kind = Type::voice(size, look.mid);
            let next = x + pen.words(&words, x, base, room, kind) + 16. * k;
            pen.cap(Key::Escape, "back to now", next, base, caps);
        }
        Beside::Says(words) => {
            pen.words(words, x, base, room, strong);
        }
        Beside::Undo(what, left) => {
            let inks = CapInks {
                words: look.ink,
                ..caps
            };
            let next = pen.cap(Key::Left, &format!("takes back {what}"), x, base, inks);
            let kind = Type::code(size, look.dim).strong();
            let seconds = format!("{:.0}", left.ceil());
            pen.words(&seconds, next - 18. * k, base, f32::INFINITY, kind);
        }
    }
}

/// Times at even steps, the closer the nearer to the line, as many as have room.
pub fn times(pen: &mut Pen, axis: Axis, fold: &Fold, at: Time, part: f32) {
    let k = pen.scale;
    let kind = Type::code(text(13., k), pen.look.dim.opacity(part)).strong();
    let zone = format::offset(at) as Time;
    let mut right = axis.line - 46. * k;
    let mut time = at;
    for _ in 0..60 {
        let step = step(at - time);
        time = ((time - 1. + zone) / step).floor() * step - zone;
        let x = axis.x(fold.drawn(time));
        if x < MARGIN * k - 2. {
            return;
        }
        // A day begins with its name, so that yesterday is not taken for today.
        let words = match time == format::midnight(time, 0) {
            true => format::tick(time),
            false => format::clock(time),
        };
        if x + pen.width(&words, kind) < right - 26. * k {
            pen.words(&words, x, (TOP - 14.) * k, f32::INFINITY, kind);
            right = x;
        }
    }
}

fn step(ago: Time) -> Time {
    match ago {
        ..900. => 300.,
        ..2400. => 900.,
        ..7000. => 1800.,
        ..20000. => 3600.,
        _ => 10800.,
    }
}

/// The stages of the one work, with their time and money where there is room.
pub fn stages(pen: &mut Pen, axis: Axis, fold: &Fold, work: &Work, at: Time, part: f32) {
    let k = pen.scale;
    let base = (TOP - 14.) * k;
    let strong = Type::voice(text(14., k), pen.look.mid.opacity(part)).strong();
    let quiet = Type::voice(text(14., k), pen.look.dim.opacity(part));
    let before_clock = axis.line - 50. * k;
    let mut right = 0.;
    let mut last = "";
    let past = work.facts.spans.partition_point(|s| s.start <= at);
    for (i, span) in work.facts.spans[..past].iter().enumerate() {
        let name = match span.kind {
            Kind::Queue | Kind::Place | Kind::Other | Kind::Paused | Kind::Check => continue,
            // A try to merge between two other steps is over in no time.
            Kind::Merge if i + 1 < past => continue,
            Kind::Ci => "GitHub",
            Kind::Provider => "Claude down",
            kind => kind.name(),
        };
        if name == last {
            continue;
        }
        let end = span.end.unwrap_or(NEVER).min(at);
        let from = axis.x(fold.drawn(span.start)).max(MARGIN * k);
        let to = axis.x(fold.drawn(end));
        let wide = pen.width(name, strong);
        if from < right + 10. * k || from + wide > before_clock {
            continue;
        }
        pen.words(name, from, base, f32::INFINITY, strong);
        right = from + wide;
        last = name;
        if to - from > wide + 100. * k {
            right += 10. * k;
            let room = to.min(before_clock) - right;
            let words = time_and_money(end - span.start, span.usd, |words| {
                pen.width(words, quiet) <= room
            });
            right += pen.words(&words, right, base, f32::INFINITY, quiet);
        }
    }
}

/// As much of it as has room; the money goes first.
fn time_and_money(time: Time, usd: f64, has_room: impl Fn(&str) -> bool) -> String {
    let time = say::length(time);
    let both = format!("{time}  {}", format::money(usd));
    let all = [(usd > 0.).then_some(both), Some(time)];
    let mut fits = all.into_iter().flatten().filter(|words| has_room(words));
    fits.next().unwrap_or_default()
}

/// How thick the ground is after so many works: each adds something, and the first ones most.
fn ground_after(works: usize) -> f32 {
    let room = GROUND_MOST - GROUND;
    let works = works as f32;
    GROUND + room * works / (works + room / GROUND_FOR_FIRST)
}

/// The ground: it gets thicker with each work that was merged today.
pub fn ground(pen: &mut Pen, x: f32, top: f32, ends: &[f32], part: f32) {
    let k = pen.scale;
    let color = pen.look.string[4].opacity(part);
    let mut from = MARGIN * k;
    for (works, end) in ends.iter().copied().chain([x]).enumerate() {
        let to = end.clamp(from, x);
        pen.fill(from, top, to - from, ground_after(works) * k, color);
        from = to;
    }
}

/// Right of the ground: what this day has brought, or the work under the pointer.
#[expect(clippy::too_many_arguments, reason = "the place of the words")]
pub fn main_words(
    pen: &mut Pen,
    x: f32,
    base: f32,
    right: f32,
    sum: Sum,
    ended: usize,
    missing: Option<&Missing>,
    part: f32,
) {
    let k = pen.scale;
    let kind = Type::voice(text(18., k), pen.look.ink.opacity(part)).strong();
    let next = x + pen.words("main", x, base, f32::INFINITY, kind) + 14. * k;
    let kind = Type::voice(text(16., k), pen.look.mid.opacity(part));
    let words = match sum.merged {
        0 => "Nothing merged today.".into(),
        n => format!("{n} merged today."),
    };
    let mut next = next + pen.words(&words, next, base, right - next, kind) + 10. * k;
    let left = x - GUTTER * k;
    let height = 62. * k;
    let place = (left, base - 26. * k, right - left, height);
    pen.places
        .add(place.0, place.1, place.2, place.3, Click::Key(Key::D));
    if ended > 0 {
        let words = format!("{} ended without a merge", say::number(ended));
        let red = Type::voice(text(16., k), pen.look.red.opacity(part));
        pen.cross(next + 6. * k, base - 5. * k, 4.5 * k, red.color);
        next += 18. * k + pen.words(&words, next + 18. * k, base, right - next, red) + 14. * k;
        let inks = CapInks {
            key: pen.look.ink.opacity(part),
            words: pen.look.mid.opacity(part),
        };
        next = pen.cap(Key::D, "", next, base, inks) + 4. * k;
    }
    let kind = Type::voice(text(16., k), pen.look.dim.opacity(part));
    if let Some(missing) = missing {
        return no_live_view(pen, missing, (x, next), base, right, kind);
    }
    let words = format!("Spent today, all works: ${:.0}.", sum.of_all);
    if next + pen.width(&words, kind) < right {
        pen.words(&words, next, base, f32::INFINITY, kind);
    }
}

/// ork has not told its works, so all that this can say is why, and where help is.
pub fn nothing_known(pen: &mut Pen, x: f32, right: f32, why: &str, part: f32) {
    let k = pen.scale;
    let kind = Type::voice(text(18., k), pen.look.mid.opacity(part));
    let room = (right - x).min(620. * k);
    let base = pen.paragraph(why, x, (TOP + 44.) * k, room, 8, kind);
    let inks = CapInks {
        key: pen.look.ink.opacity(part),
        words: pen.look.mid.opacity(part),
    };
    let key = ("Ctrl+K", Click::Ork);
    pen.cap_of(key, "what to do about it", x, base + 12. * k, inks);
}

/// The works go on, so this is no trouble that stands in the way.
fn no_live_view(
    pen: &mut Pen,
    missing: &Missing,
    (first, next): (f32, f32),
    base: f32,
    right: f32,
    kind: Type,
) {
    let k = pen.scale;
    let title = format!("{}.", missing.title());
    let wide = pen.width(&title, kind);
    // What has no room beside the rest takes the line below.
    let below = base + 20. * k;
    let (mut x, mut base) = match next + wide < right {
        true => (next, base),
        false => (first, below),
    };
    x += pen.words(&title, x, base, right - x, kind) + 8. * k;
    let what = missing.what_to_do();
    let wide = pen.width(what, kind);
    if x + wide >= right && base < below {
        (x, base) = (first, below);
    }
    if x + wide < right {
        x += pen.words(what, x, base, f32::INFINITY, kind) + 10. * k;
    }
    let Missing::Stopped(last) = missing else {
        return;
    };
    let again = Type {
        color: pen.look.ink,
        ..kind.strong()
    };
    let wide = pen.words("Try again", x, base, right - x, again);
    pen.fill(x, base + 3. * k, wide, 1., pen.look.ink);
    let size = 26. * k;
    pen.places
        .add(x, base - size * 0.8, wide, size, Click::Retry);
    x += wide + 14. * k;
    pen.words(last, x, base, right - x, kind);
}

pub fn pointed(pen: &mut Pen, x: f32, base: f32, right: f32, work: &Work, part: f32) {
    let k = pen.scale;
    let Some(end) = work.facts.ended else {
        return;
    };
    let kind = Type {
        weight: 900.,
        ..Type::code(text(16., k), pen.look.ink.opacity(part))
    };
    let next = x + pen.words(&format::clock(end), x, base, f32::INFINITY, kind) + 14. * k;
    let kind = Type::voice(text(17., k), pen.look.ink.opacity(part)).strong();
    let room = right - next - 90. * k;
    let next = next + pen.words(&work.facts.title, next, base, room, kind) + 14. * k;
    let kind = Type::code(text(14., k), pen.look.dim.opacity(part)).strong();
    pen.words(
        &format::money(work.usd(end)),
        next,
        base,
        f32::INFINITY,
        kind,
    );
}

/// How many stand above and below those in sight.
pub fn beyond(above: usize, below: usize) -> String {
    match (above, below) {
        (0, below) => format!("{below} more below."),
        (above, 0) => format!("{above} above."),
        (above, below) => format!("{above} above, {below} more below."),
    }
}

/// Where the list is longer than the window.
pub fn out_of_sight(pen: &mut Pen, x: f32, base: f32, right: f32, above: usize, below: usize) {
    let words = format!("{} ↑ ↓ or the wheel.", beyond(above, below));
    let kind = Type::voice(text(14., pen.scale), pen.look.mid).strong();
    pen.words(&words, x, base, right - x, kind);
}

/// The keys and what they do, over everything else.
pub fn sheet(pen: &mut Pen, size: (f32, f32)) {
    let k = pen.scale;
    let wide = (600. * k).max(470.).min(size.0 - 40.);
    let x = size.0 - wide;
    pen.fill(x, 0., wide, size.1, pen.look.ground);
    pen.fill(x, 0., 2.4 * k, size.1, pen.look.ink);
    let (left, top) = (x + 34. * k, TOP * k);
    let kind = Type::voice(text(28., k), pen.look.ink).strong();
    pen.words("Keys", left, top - 20. * k, f32::INFINITY, kind);
    let row = (size.1 - top - 70. * k) / SHEET.len() as f32;
    let letters = text(16., k).min(row / 1.55);
    let row = row.min(letters * 2.);
    let next = left + letters * 7.;
    for (i, (key, words)) in SHEET.iter().enumerate() {
        let base = top + (i as f32 + 0.8) * row;
        let kind = Type {
            weight: 900.,
            ..Type::code(letters, pen.look.ink)
        };
        pen.words(key, left, base, f32::INFINITY, kind);
        let kind = Type::voice(letters, pen.look.mid);
        pen.words(words, next, base, size.0 - next - 20. * k, kind);
    }
    let kind = Type::voice(letters, pen.look.dim);
    let words = "Every drawn key can also be clicked.";
    pen.words(words, left, size.1 - 24. * k, wide - 60. * k, kind);
    pen.places
        .add(0., 0., size.0, size.1, Click::Key(Key::Escape));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_nearer_the_time_the_smaller_the_step() {
        assert_eq!(
            [0., 1000., 3000., 9000., 9e4].map(step),
            [300., 900., 1800., 3600., 10800.]
        );
    }

    #[test]
    fn what_has_no_room_before_the_clock_is_left_out_and_the_money_first() {
        let words = |usd, room| time_and_money(120., usd, |words| words.len() <= room);
        assert_eq!(words(0.4, 12), "2 min  $0.40");
        assert_eq!(words(0.4, 11), "2 min");
        assert_eq!(words(0.4, 4), "");
        assert_eq!(words(0., 12), "2 min");
    }
}
