//! Two weeks: each day is made of its works as stripes, as thick as what they cost on this day, and
//! beside them stand the sums of the chosen day.
use super::caps::Click;
use super::keys::Key;
use super::look::*;
use super::motion::Spring;
use super::past::{DayOf, Fate};
use super::pen::{Pen, Type};
use super::words::Inks;
use crate::format;

const TOP_OF_DAYS: f32 = TOP + 104.;

/// Paragraphs one below the other.
struct Column {
    x: f32,
    y: f32,
    room: f32,
}

impl Column {
    fn say(&mut self, pen: &mut Pen, words: &str, kind: Type, after: f32) {
        self.y = pen.paragraph(words, self.x, self.y, self.room, 3, kind) + after;
    }
}

/// Between two days of which those between them are missing.
const GAP: f32 = 24.;

/// Today is always there. Of others ork may know nothing.
fn is_known(days: &[DayOf], back: usize) -> bool {
    back == 0 || days[back].usd >= 0.5
}

/// The next day that is known, later or earlier.
pub fn day_beside(days: &[DayOf], back: usize, by: i32) -> Option<usize> {
    let known = |back: &usize| is_known(days, *back);
    match by > 0 {
        true => (0..back).rev().find(known),
        false => (back + 1..days.len()).find(known),
    }
}

/// The money of its works on this day. A step counts for the days on which it ran.
fn of_works(day: &DayOf) -> f64 {
    day.stripes.iter().fold(0., |sum, stripe| sum + stripe.1)
}

/// How much of the bar each dollar of a stripe has. The bar is as high as the money of the day, also
/// when its works come to more.
fn share(day: &DayOf) -> f64 {
    (day.usd / of_works(day)).min(1.)
}

/// The day whose sums stand at the right, counted back from today, and whether they stand lower.
#[derive(Clone, Copy)]
pub struct Chosen {
    pub back: usize,
    pub low: bool,
}

pub fn draw(
    pen: &mut Pen,
    days: &[DayOf],
    Chosen { back: chosen, low }: Chosen,
    (line, bottom, right): (f32, f32, f32),
    comes: &Spring,
) {
    let k = pen.scale;
    let part = comes.at;
    let inks = Inks::of(&pen.look, comes.words());
    let left = MARGIN * k;
    let there: Vec<usize> = (0..days.len())
        .filter(|back| is_known(days, *back))
        .collect();
    // The days before it that ork knows, and how often some are missing between them.
    let place = |back: usize| {
        let older = there.iter().filter(|there| **there > back).count();
        let gaps = there.windows(2).filter(|w| w[0] >= back && w[1] - w[0] > 1);
        (older as f32, gaps.count() as f32 * GAP * k)
    };
    let gaps = place(0).1;
    let step = (line - 44. * k + 14. * k - left - gaps) / there.len().max(1) as f32;
    let wide = step - 14. * k;
    let ground = bottom - 46. * k;
    let most = days.iter().map(|day| day.usd).fold(1., f64::max);
    let high = ground - TOP_OF_DAYS * k;
    let high = |usd: f64| (usd / most) as f32 * high;
    let small = text(14., k);
    for back in there.iter().copied() {
        let day = &days[back];
        let (older, gaps) = place(back);
        let x = left + older * step + gaps;
        let on = back == chosen;
        let kind = Type::code(small, if on { inks.ink } else { inks.dim });
        let kind = if on { kind.strong() } else { kind };
        let words = format::day_of_month(day.start);
        pen.words(&words, x, ground + small * 1.9, f32::INFINITY, kind);
        if on {
            pen.fill(x, ground + 4. * k, wide, 3. * k, inks.ink);
        }
        if day.usd < 0.5 {
            continue;
        }
        let top = ground - high(day.usd);
        stripes(pen, day, x, wide, (top, ground), high, inks, part);
        let kind = Type::voice(text(16., k), inks.ink).strong();
        let money = format!("${:.0}", day.usd);
        pen.words(&money, x, top - 10. * k, f32::INFINITY, kind);
        let (y, all) = (
            TOP_OF_DAYS * k - 30. * k,
            ground - TOP_OF_DAYS * k + 70. * k,
        );
        pen.places
            .add(x - 6. * k, y, wide + 12. * k, all, Click::DayBack(back));
    }
    if let Some(day) = days.get(chosen) {
        let before = days.get(chosen + 1).and_then(|d| d.half);
        let mut keys = Vec::new();
        if let Some(back) = day_beside(days, chosen, -1) {
            let near = back == chosen + 1;
            keys.push((
                Key::Up,
                if near {
                    "the day before"
                } else {
                    "an earlier day"
                },
            ));
        }
        if let Some(back) = day_beside(days, chosen, 1) {
            let near = back + 1 == chosen;
            keys.push((Key::Down, if near { "the next day" } else { "a later day" }));
        }
        let top = TOP + if low { 44. } else { 14. };
        let place = (line, top * k, right);
        beside(pen, day, before, &keys, chosen, place, inks);
    }
}

#[expect(clippy::too_many_arguments, reason = "the place of one day")]
fn stripes(
    pen: &mut Pen,
    day: &DayOf,
    x: f32,
    wide: f32,
    (top, ground): (f32, f32),
    high: impl Fn(f64) -> f32,
    inks: Inks,
    part: f32,
) {
    let k = pen.scale;
    let share = share(day);
    let mut y = ground;
    for (fate, usd) in &day.stripes {
        let color = match fate {
            Fate::Merged => pen.look.string[3],
            Fate::Ended => pen.look.string[0],
            Fate::GoesOn => continue,
        };
        let height = high(*usd * share);
        y -= height;
        let gap = if height > 2.4 { 1.2 } else { 0. };
        pen.fill(x, y, wide, (height - gap).max(0.6), color.opacity(part));
    }
    let on = high(day.sum(Fate::GoesOn).1 * share);
    if on > 3. {
        y -= on;
        dashed(pen, x, y, wide, on - 2., k, inks);
    }
    // What ork knows only as a sum.
    if y - top > 2. {
        pen.fill(x, top, wide, y - top - 1.2, pen.look.rule.opacity(part));
    }
}

fn dashed(pen: &mut Pen, x: f32, y: f32, wide: f32, high: f32, k: f32, inks: Inks) {
    let dash = 4. * k;
    let count = |length: f32| (length / (2. * dash)).ceil() as usize;
    for i in 0..count(wide) {
        let from = i as f32 * 2. * dash;
        let length = dash.min(wide - from);
        pen.fill(x + from, y, length, 1.2, inks.dim);
        pen.fill(x + from, y + high - 1.2, length, 1.2, inks.dim);
    }
    for i in 0..count(high) {
        let from = i as f32 * 2. * dash;
        let length = dash.min(high - from);
        pen.fill(x, y + from, 1.2, length, inks.dim);
        pen.fill(x + wide - 1.2, y + from, 1.2, length, inks.dim);
    }
}

fn beside(
    pen: &mut Pen,
    day: &DayOf,
    before: Option<f64>,
    keys: &[(Key, &str)],
    chosen: usize,
    (line, top, right): (f32, f32, f32),
    inks: Inks,
) {
    let k = pen.scale;
    let x = line + GUTTER * k;
    let room = right - x;
    let (large, size, small) = (text(28., k), text(18., k), text(15., k));
    let mut y = top;
    pen.caps(keys, x, y - small * 0.4, right, inks.caps());
    y += large * 2.05;
    let name = match chosen {
        0 => "Today, so far".to_owned(),
        _ => format::long_day(day.start),
    };
    let title = Type::voice(large, inks.ink).strong();
    y = pen.paragraph(&name, x, y, room, 2, title) + size;
    let mut column = Column { x, y, room };
    let mid = Type::voice(size, inks.mid);
    if day.usd < 0.5 {
        return column.say(pen, "Nothing spent.", mid, 0.);
    }
    let strong = Type::voice(size, inks.ink).strong();
    column.say(pen, &format!("${:.0} spent", day.usd), strong, size * 0.35);
    let sums = [
        (Fate::Merged, "that was merged", "that were merged"),
        (
            Fate::Ended,
            "that ended without a merge",
            "that ended without a merge",
        ),
        (
            Fate::GoesOn,
            if chosen == 0 {
                "that still runs"
            } else {
                "that went on"
            },
            if chosen == 0 {
                "that still run"
            } else {
                "that went on"
            },
        ),
    ];
    let known = of_works(day);
    let more = known - day.usd >= 1.;
    let of_it = if more { "" } else { " of it" };
    for (fate, one, many) in sums {
        let (count, usd) = day.sum(fate);
        let words = match count {
            0 => continue,
            1 => format!("${usd:.0}{of_it} for one work {one}"),
            n => format!("${usd:.0}{of_it} for {n} works {many}"),
        };
        column.say(pen, &words, mid, size * 0.35);
    }
    if day.stripes.is_empty() {
        column.say(pen, "ork kept only the sum of this day.", mid, size * 0.35);
    } else if day.usd - known >= 1. {
        let words = format!("Of ${:.0} ork kept only the sum.", day.usd - known);
        column.say(pen, &words, mid, size * 0.35);
    } else if more {
        let words = format!(
            "The works come to ${known:.0}: they count a step while it runs, ork counts it on the day \
             on which it ends."
        );
        column.say(pen, &words, mid, size * 0.35);
    }
    column.y += size * 0.6;
    if let Some(half) = day.half {
        let half = format::money(half);
        let before = before.map(|b| format!(" The day before: {}.", format::money(b)));
        let words = format!(
            "Half of the merged works cost less than {half}.{}",
            before.unwrap_or_default()
        );
        column.say(pen, &words, Type::voice(size, inks.ink), size);
    }
    let dim = Type::voice(small, inks.dim);
    let dashed = if chosen == 0 {
        "still runs"
    } else {
        "went on after it"
    };
    let words = format!(
        "Each stripe is a work, as thick as what it cost on this day. Grey: ended without a merge. \
         Dashed: {dashed}."
    );
    column.say(pen, &words, dim, 0.);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_stripes_of_a_day_fill_no_more_than_its_money() {
        let day = |usd, stripes: &[f64]| DayOf {
            start: 0.,
            usd,
            stripes: stripes.iter().map(|usd| (Fate::Merged, *usd)).collect(),
            half: None,
        };
        let high = |day: &DayOf| of_works(day) * share(day);
        assert_eq!(
            high(&day(282., &[200., 120.])),
            282.,
            "the works come to more"
        );
        assert_eq!(
            high(&day(309., &[200., 100.])),
            300.,
            "a part is only a sum"
        );
        assert_eq!(share(&day(20., &[])), 1.);
    }
}
