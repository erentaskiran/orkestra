//! Draws a page of the start, of ork itself, or of what is told about a work: words from top to bottom
//! right of the line, and left of it the seven steps as strings that come to the line one by one.
use super::caps::{CapInks, Click};
use super::keys::Key;
use super::look::*;
use super::pen::{Pen, Type, wrap};
use super::question::FieldPlace;
use super::start::{Does, Kind, Line, Page, Part};
use crate::machine::{Standing, Step};

/// More lines of ork's own words than anybody reads here.
const QUOTED: usize = 24;
const MOST_LINES: usize = 12;
/// Where the length, the money and the end of a step stand.
const STEP_COLUMNS: [f32; 3] = [240., 330., 410.];

/// What the last frame has learnt about the page.
#[derive(Default)]
pub struct Drawn {
    /// From its first line to its last, and where the chosen part begins and ends, all without scrolling.
    pub height: f32,
    pub chosen: (f32, f32),
    pub fields: Vec<(Line, FieldPlace)>,
    /// Where the next words would stand.
    pub end: f32,
}

#[derive(Clone, Copy)]
pub struct Area {
    pub line: f32,
    pub width: f32,
    pub bottom: f32,
    /// How far the page is scrolled up.
    pub scrolled: f32,
}

/// `chosen` is the place of a part of the page. `esc` is what Esc does here, if anything.
pub fn draw(
    pen: &mut Pen,
    page: &Page,
    chosen: Option<usize>,
    area: Area,
    esc: Option<&str>,
) -> Drawn {
    let k = pen.scale;
    let look = pen.look;
    let x = area.line + 44. * k;
    let right = area.width - MARGIN * k;
    let room = (right - x).min(860. * k);
    let begin = (TOP + 26.) * k - area.scrolled;
    let mut drawn = Drawn::default();
    let clip = (
        area.line - 3.,
        (TOP - 8.) * k,
        area.width - area.line + 3.,
        area.bottom - (TOP - 8.) * k + 30. * k,
    );
    pen.clip(clip.0, clip.1, clip.2, clip.3, |pen| {
        let title = Type::voice(text(38., k), look.ink).strong();
        let mut y = begin + title.size;
        y = pen.paragraph(&page.title, x, y, room, 2, title) - title.size * 0.42;
        y += 18. * k;
        for (place, part) in page.parts.iter().enumerate() {
            let on = chosen == Some(place);
            let top = y;
            y = draw_part(pen, part, on, (x, room), y, &mut drawn.fields);
            if part.does.is_some() {
                pen.places.add(
                    area.line,
                    top,
                    area.width - area.line,
                    y - top,
                    Click::Part(place),
                );
            }
            if on {
                drawn.chosen = (top - begin, y - begin);
                pen.fill(
                    area.line + 1.2 * k,
                    top + 2. * k,
                    5. * k,
                    y - top - 4. * k,
                    look.ink,
                );
            }
        }
        let inks = CapInks {
            key: look.ink,
            words: look.mid,
        };
        let mut keys: Vec<(Key, &str)> = Vec::new();
        if page.choices().len() > 1 {
            keys.push((Key::Down, "choose"));
        }
        if chosen.is_some() {
            keys.push((Key::Enter, page.enter));
        }
        keys.extend(esc.map(|words| (Key::Escape, words)));
        if !keys.is_empty() {
            y = pen.caps(&keys, x, y + 34. * k, right, inks).1 + 16. * k;
        }
        drawn.height = y - begin;
        drawn.end = y;
    });
    drawn
}

/// Returns where the next part begins.
fn draw_part(
    pen: &mut Pen,
    part: &Part,
    on: bool,
    (x, room): (f32, f32),
    top: f32,
    fields: &mut Vec<(Line, FieldPlace)>,
) -> f32 {
    let k = pen.scale;
    let look = pen.look;
    let (size, small) = (text(18., k), text(15., k));
    let below = |pen: &mut Pen, x: f32, room: f32, kind: Type| {
        let base = top + kind.size * 1.2;
        pen.paragraph(&part.words, x, base, room, MOST_LINES, kind) - kind.size * 0.5
    };
    match part.kind {
        Kind::Says => below(pen, x, room, Type::voice(size, look.mid)),
        Kind::Small => {
            let kind = Type::voice(small, look.dim);
            for (column, words) in STEP_COLUMNS.into_iter().zip(part.beside.split('\t')) {
                pen.words(
                    words,
                    x + column * k,
                    top + small * 1.2,
                    room - column * k,
                    kind,
                );
            }
            below(pen, x, room, kind)
        }
        Kind::Strong => below(pen, x, room, Type::voice(size, look.ink).strong()),
        Kind::Red => {
            pen.cross(x + 6. * k, top + size * 0.88, 5. * k, look.red);
            let next = 20. * k;
            below(
                pen,
                x + next,
                room - next,
                Type::voice(size, look.red).strong(),
            )
        }
        Kind::Large => {
            let kind = Type {
                weight: 900.,
                ..Type::code(text(56., k), look.ink)
            };
            pen.words(&part.words, x, top + kind.size * 1.2, room, kind);
            top + kind.size * 1.6
        }
        Kind::Quote | Kind::Code => {
            let code = part.kind == Kind::Code;
            let kind = match code {
                true => Type::code(text(16., k), look.ink),
                false => Type::voice(small, look.mid),
            };
            let next = 16. * k;
            let row = kind.size * PARAGRAPH_ROW;
            let mut y = top + kind.size * 1.2;
            for line in part.words.lines().take(QUOTED) {
                for line in lines_of(pen, line, kind, room - next, code) {
                    pen.words(&line, x + next, y, f32::INFINITY, kind);
                    y += row;
                }
            }
            let high = y - row - top;
            pen.fill(x, top + 4. * k, 2. * k, high, look.rule);
            if part.beside.is_empty() {
                return y - kind.size * 0.4;
            }
            let quiet = Type::voice(small, if on { look.mid } else { look.dim });
            pen.words(&part.beside, x + next, y, room, quiet);
            y + small * 0.7
        }
        Kind::Row | Kind::RowOfCode => {
            let ink = if on { look.ink } else { look.mid };
            let kind = match part.kind {
                Kind::RowOfCode => Type::code(size, ink),
                _ => Type::voice(size, ink),
            };
            let kind = if on { kind.strong() } else { kind };
            let base = top + size * 1.3;
            let after = Type::voice(small, look.dim);
            let beside = pen.width(&part.beside, after);
            let most = room - if beside > 0. { beside + 24. * k } else { 0. };
            let wide = pen.words(&part.words, x, base, most, kind);
            let column = (x + 380. * k)
                .min(x + room - beside)
                .max(x + wide + 20. * k);
            pen.words(&part.beside, column, base, x + room - column, after);
            let Some(Does::Write(line)) = part.does else {
                return top + size * 1.95;
            };
            let place = FieldPlace {
                left: x,
                top: base + size * 0.5,
                width: room,
                size,
            };
            let under = place.top + size * 1.7;
            let thick = if on { 2.4 } else { 1.2 } * k;
            pen.fill(x, under, room, thick, if on { look.ink } else { look.rule });
            fields.push((line, place));
            under + size * 0.6
        }
    }
}

/// A long command goes on in the next line, at any letter.
fn lines_of(pen: &Pen, line: &str, kind: Type, room: f32, code: bool) -> Vec<String> {
    if !code {
        return wrap(pen.window, line, kind, room, MOST_LINES);
    }
    let columns = (room / (kind.size * ADVANCE)).max(8.) as usize;
    let letters: Vec<char> = line.chars().collect();
    letters
        .chunks(columns)
        .map(|c| c.iter().collect())
        .collect()
}

/// The steps that lead to the first work. What is done has come to the line.
pub fn steps(
    pen: &mut Pen,
    line: f32,
    bottom: f32,
    standing: impl Fn(Step) -> Standing,
    now: Option<Step>,
) {
    let k = pen.scale;
    let look = pen.look;
    let top = (TOP + 60.) * k;
    let row = ((bottom - top) / Step::ALL.len() as f32).min(58. * k);
    let left = MARGIN * k;
    for (place, step) in Step::ALL.into_iter().enumerate() {
        let y = top + (place as f32 + 0.5) * row;
        let on = now == Some(step);
        let stands = standing(step);
        let ink = match stands {
            _ if on => look.ink,
            Standing::Open => look.dim,
            _ => look.mid,
        };
        let kind = Type::voice(text(16., k), ink);
        let kind = if on { kind.strong() } else { kind };
        let from = left
            + pen.words(step.name(), left, y + kind.size * MIDDLE, line - left, kind)
            + 14. * k;
        let from = from.max(left + 150. * k);
        match stands {
            Standing::Open if on => {
                pen.stroke(from, from + (line - from) * 0.62, y, 5. * k, look.string[4]);
            }
            Standing::Open => pen.stroke(from, line - 26. * k, y, HAIR, look.string[0]),
            _ => pen.stroke(from, line, y, 5. * k, look.string[3]),
        }
    }
}
