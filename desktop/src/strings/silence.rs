//! A command that has given no sign for long, on the page of its work: how rare that is, what it waits
//! for, and the way to end it.
use super::band::Band;
use super::look::*;
use super::model::{Time, Work};
use super::paint::Moment;
use super::pen::{Pen, Type};
use super::row::{goes_round, keys_of_end};
use super::say;
use super::words::Inks;

/// The scale of the lengths goes from the first to the second, each step as wide as its part of the
/// one before.
const FROM: Time = 10.;
const TO: Time = 900.;
/// One square for each command.
const COLUMN: f32 = 5.;
const ROW: f32 = 4.2;

fn place(length: Time) -> f32 {
    ((length / FROM).ln() / (TO / FROM).ln()).clamp(0., 1.) as f32
}

#[expect(clippy::too_many_arguments, reason = "the place of the words")]
pub fn page(
    pen: &mut Pen,
    band: &Band,
    work: &Work,
    moment: Moment,
    x: f32,
    y: f32,
    room: f32,
    inks: Inks,
) -> f32 {
    let k = pen.scale;
    let at = moment.reached;
    let Some((length, act)) = say::silent(work, at) else {
        return y;
    };
    let (small, size, large) = (text(13., k), text(16., k), text(18., k));
    let words = say::how_rare(moment.model, length, at);
    let kind = Type::voice(large, inks.ink).strong();
    pen.words(&words, x, y + large, room, kind);
    let width = (room - 40. * k).min(860. * k);
    let foot = y + (150. * k).min(band.height.at * 0.3);
    let color = pen.look.string[1].opacity(inks.ink.a);
    let mut columns = vec![0_u16; (width / (COLUMN * k)) as usize + 1];
    for ran in say::commands(moment.model, at).filter(|ran| *ran >= FROM) {
        let column = (place(ran) * width / (COLUMN * k)) as usize;
        columns[column] += 1;
        let top = foot - f32::from(columns[column]) * ROW * k;
        pen.fill(x + column as f32 * COLUMN * k, top, 3.4 * k, 3. * k, color);
    }
    let quiet = Type::voice(small, inks.dim);
    for (length, words) in [
        (10., "10 s"),
        (60., "1 min"),
        (300., "5 min"),
        (600., "10 min"),
    ] {
        let x = x + place(length) * width;
        pen.words(words, x, foot + small * 1.6, f32::INFINITY, quiet);
    }
    let here = x + place(length) * width;
    pen.fill(here - 1.5 * k, foot - 72. * k, 3. * k, 76. * k, inks.ink);
    let kind = Type::voice(text(15., k), inks.ink).strong();
    pen.words(
        "this one",
        here + 8. * k,
        foot - 60. * k,
        f32::INFINITY,
        kind,
    );

    let base = foot + size * 3.6;
    let kind = Type::voice(size, inks.mid);
    let next = x + pen.words("It waits for", x, base, room, kind) + 12. * k;
    let kind = Type::code(size, inks.ink).strong();
    let line = moment.hand.line_of(work.id, act);
    let end = next + pen.words(line, next, base, x + room - next, kind) + 12. * k;
    goes_round(pen, band, moment, base, size, end);
    if moment.hand.silent(work, moment.can).is_none() {
        return base + size;
    }
    let size = text(15., k);
    let base = base + size * 2.5;
    let keys = keys_of_end(moment.hand.ends(work.id, act));
    let next = pen.caps(keys, x, base, x + room, inks.caps()).0;
    let kind = Type::voice(size, inks.dim);
    let most = x + room - next;
    pen.words(
        "The agent goes on without it.",
        next + 4. * k,
        base,
        most,
        kind,
    );
    base + size
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_minute_stands_between_its_neighbours() {
        assert_eq!((place(1.), place(10.), place(5000.)), (0., 0., 1.));
        assert!(place(60.) > 0.35 && place(60.) < 0.45);
    }
}
