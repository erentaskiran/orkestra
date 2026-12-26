//! The words at the head of the page of a work, right of the line.
use gpui_kit::Hsla;

use super::band::Band;
use super::caps::CapInks;
use super::ended;
use super::find::{Hit, Sort};
use super::keys::Key;
use super::look::*;
use super::model::Work;
use super::paint::Moment;
use super::pen::{Pen, Type, wrap};
use super::row::Status;
use super::say;
use super::silence;
use super::source::NEVER;
use super::space::Pose;
use crate::format;

#[derive(Clone, Copy)]
pub struct Inks {
    pub title: Hsla,
    pub ink: Hsla,
    pub mid: Hsla,
    pub dim: Hsla,
    pub red: Hsla,
}

impl Inks {
    pub fn of(look: &Look, part: f32) -> Self {
        Self {
            title: look.ink.opacity(part),
            ink: look.ink.opacity(part),
            mid: look.mid.opacity(part),
            dim: look.dim.opacity(part),
            red: look.red.opacity(part),
        }
    }

    pub fn caps(self) -> CapInks {
        CapInks {
            key: self.ink,
            words: self.mid,
        }
    }
}

/// Where the words of a band begin, and their widest line.
pub fn words_at(pen: &Pen, moment: Moment) -> (f32, f32) {
    let x = moment.axis.line + GUTTER * pen.scale;
    (x, moment.width - x - MARGIN * pen.scale)
}

/// The head of an opened work. Returns the height of its words, from the top of its band.
pub fn head(
    pen: &mut Pen,
    band: &Band,
    work: &Work,
    moment: Moment,
    part: f32,
    title_part: f32,
) -> f32 {
    let k = pen.scale;
    let inks = Inks::of(&pen.look, part);
    let (x, room) = words_at(pen, moment);
    let title = text(TITLE_OF_ONE, k);
    let mut y = band.top.at + title * 1.05;
    let kind = Type::voice(title, pen.look.ink.opacity(title_part)).strong();
    for line in wrap(pen.window, &work.facts.title, kind, room.min(900. * k), 2) {
        pen.words(&line, x, y, room, kind);
        y += title * 1.2;
    }
    y += title * -0.2;
    let end = match band.pose {
        Pose::Finished => finished(pen, work, moment, x, y, room, inks),
        Pose::Ended => ended::page(pen, work, moment, band.let_in.at, x, y, room, inks),
        _ => at_work(pen, band, work, moment, x, y, room, inks),
    };
    end - band.top.at
}

#[expect(clippy::too_many_arguments, reason = "the place of the words")]
fn at_work(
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
    let right = x + room;
    let at = moment.reached;
    let status = Status::of(work, moment);
    let size = text(18., k);
    let color = match &status {
        s if s.red => inks.red,
        s if s.strong => inks.ink,
        _ => inks.mid,
    };
    let kind = Type::voice(size, color);
    let kind = if status.strong { kind.strong() } else { kind };
    let mut next = x + pen.words(&status.words, x, y, room, kind) + 14. * k;
    let color = if status.bad { inks.red } else { inks.dim };
    let spare = if status.usual.is_some() { 300. } else { 90. } * k;
    let left = right - next - spare;
    if !status.silent {
        if !status.more.is_empty() {
            next += pen.words(&status.more, next, y, left, Type::voice(size, color)) + 16. * k;
        }
        if !status.why.is_empty() {
            let kind = Type::voice(size, inks.ink);
            let kind = if status.stops { kind.strong() } else { kind };
            next += pen.words(&status.why, next, y, right - next - spare, kind) + 16. * k;
        }
    }
    if let Some(time) = status.time {
        let slow = status.usual.is_some();
        let kind = Type::voice(size, if slow { inks.ink } else { inks.dim });
        let kind = if slow { kind.strong() } else { kind };
        next += pen.words(&say::length(time), next, y, right - next, kind) + 12. * k;
        if let Some(usual) = status.usual {
            let words = format!("in all, usual {}", say::length(usual));
            pen.words(&words, next, y, right - next, Type::voice(size, inks.mid));
        }
    }
    let small = text(15., k);
    let mut y = y + small * 1.8;
    let mut facts = vec![format!("L{}", work.id)];
    facts.extend(work.facts.issue.map(|issue| format!("#{issue}")));
    facts.push(format!("{} so far", format::money(work.usd(at))));
    let doing = say::doing(work, at);
    let stands = moment.hand.holds.stands_at(work, moment.at).is_some();
    if !stands && !status.stops && moment.answered.is_none() && moment.hand.trouble.is_none() {
        let guess = doing.kind;
        let guess = guess.and_then(|kind| moment.past.guess(kind, at - doing.since, at));
        facts.push(match guess {
            Some((from, to)) => format!(
                "will be merged at about {} to {}",
                format::clock(from),
                format::clock(to)
            ),
            None => "nobody can say when it is done".into(),
        });
    }
    pen.words(
        &facts.join("    "),
        x,
        y,
        room,
        Type::voice(small, inks.dim),
    );
    y += small * 1.9;
    let hit = moment.hand.hit(work.id);
    if let Some(hit) = hit {
        y = found(pen, work, hit, x, y, room.min(860. * k), inks);
    }
    let said = work.said.partition_point(|s| s.0 <= at);
    let said = said.checked_sub(1).map(|i| &work.said[i].1);
    if let Some(said) = said
        .filter(|_| band.height.at > 420. * k && !status.silent)
        .filter(|_| hit.is_none_or(|hit| hit.sort != Sort::Said))
    {
        let kind = Type::voice(text(16., k), inks.mid);
        let words = quoted(said, 220);
        y = pen.paragraph(&words, x, y, room.min(760. * k), 2, kind) + 4. * k;
    }
    if band.pose != Pose::Alone || moment.asked {
        return match status.silent {
            true => silence::page(pen, band, work, moment, x, y, room, inks),
            false => y,
        };
    }
    let held = moment.hand.holds.of(Some(work.id)).is_some();
    let past = [
        (Key::Enter, "the whole change"),
        (Key::Escape, "back to now"),
    ];
    let keys = [
        (Key::Enter, "the whole change"),
        (
            Key::P,
            if held {
                "let it go on"
            } else {
                "stop this work"
            },
        ),
        (Key::Escape, "back"),
    ];
    let asks = work.facts.asks.iter().any(|a| a.until == NEVER);
    let keys = match moment.hand.follows {
        true if asks => &[keys[0], keys[2]],
        true => &keys[..],
        false => &past,
    };
    let y = pen.caps(keys, x, y + 6. * k, right, inks.caps()).1 + small * 1.3;
    match status.silent {
        true => silence::page(pen, band, work, moment, x, y, room, inks),
        false => y,
    }
}

/// What the user has found. Code has its sign at its own line instead.
fn found(pen: &mut Pen, work: &Work, hit: &Hit, x: f32, y: f32, room: f32, inks: Inks) -> f32 {
    let k = pen.scale;
    let size = text(16., k);
    match hit.sort {
        Sort::Title | Sort::Code => y,
        // Else it stands under its line.
        Sort::Bug if hit.line.is_some() => y,
        Sort::Bug => {
            pen.cross(x + 5. * k, y - size * 0.32, 4.5 * k, inks.red);
            let next = x + 18. * k;
            let words = say::found_at(hit.at);
            let kind = Type::voice(size, inks.red).strong();
            pen.words(&words, next, y, room, kind);
            let kind = Type::voice(size, inks.mid);
            pen.paragraph(&hit.text, next, y + size * 1.4, room, 3, kind) + 4. * k
        }
        Sort::Said => {
            let said = work.said.iter().find(|s| s.0 == hit.at);
            let words = quoted(said.map_or(&*hit.text, |s| &*s.1), 600);
            let kind = Type::voice(size, inks.ink).strong();
            pen.paragraph(&words, x, y, room, 4, kind) + 4. * k
        }
        Sort::Command => {
            let ran = format!("{} it ran", format::clock(hit.at));
            let kind = Type::voice(size, inks.mid);
            let next = x + pen.words(&ran, x, y, room, kind) + 12. * k;
            let kind = Type::code(size, inks.ink).strong();
            pen.words(&hit.text, next, y, x + room - next, kind);
            y + size * 1.42 + 4. * k
        }
    }
}

fn quoted(said: &str, letters: usize) -> String {
    let words = said.split_whitespace().collect::<Vec<_>>().join(" ");
    format!("“{}”", format::cut(&words, letters).0.replace('`', ""))
}

/// The facts of a merged work, and what can be done with its pieces.
fn finished(
    pen: &mut Pen,
    work: &Work,
    moment: Moment,
    x: f32,
    y: f32,
    room: f32,
    inks: Inks,
) -> f32 {
    let k = pen.scale;
    let size = text(16., k);
    let end = work.facts.ended.unwrap_or(moment.at);
    let length = say::length(end - work.start().unwrap_or(end));
    let (files, added, deleted) = moment.sums;
    let mut facts = vec![
        format!("Merged {}", format::clock(end)),
        format!("took {length}"),
        format::money(work.usd(end)),
    ];
    if files > 0 {
        facts.push(format!("+{added} −{deleted}"));
    }
    facts.extend(work.facts.pull.map(|pull| format!("pull request #{pull}")));
    pen.words(&facts.join("    "), x, y, room, Type::voice(size, inks.dim));
    let mut y = y + size * 1.9;
    let proved = work.record.as_ref().map(|r| say::proved(r));
    if let Some(words) = proved.filter(|words| !words.is_empty()) {
        let kind = Type::voice(size, inks.mid);
        y = pen.paragraph(&words, x, y, room.min(760. * k), 4, kind) + 4. * k;
    }
    let mut keys = vec![(Key::Enter, "the whole change")];
    if !work.pieces.is_empty() {
        keys.push(match moment.hand.lifted {
            true => (Key::Right, "put it back"),
            false => (Key::X, "try without this piece"),
        });
        keys.push((Key::Down, "next piece"));
    }
    keys.push((Key::Escape, "back"));
    pen.caps(&keys, x, y + 4. * k, x + room, inks.caps()).1 + text(15., k) * 1.7
}

/// The start of a work that lies further back than the window looks stands at its left edge.
pub fn since(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, part: f32) {
    let k = pen.scale;
    let left = MARGIN * k;
    let oldest = moment.fold.time(moment.axis.drawn(left));
    let Some(start) = work
        .start()
        .filter(|start| *start < oldest - 60. && *start < NEVER)
    else {
        return;
    };
    let kind = Type::code(text(13., k), pen.look.dim.opacity(part)).strong();
    let words = format!("since {}", format::moment(start, moment.at));
    // On the ground above its strings, never on them.
    let strings = match band.pose.is_open() {
        true => band.rows.first().map_or(band.top.at, |row| row.top),
        false => band.body(k).0,
    };
    let base = strings - 6. * k;
    let wide = pen.width(&words, kind);
    let size = kind.size;
    pen.fill(
        left - 3. * k,
        base - size,
        wide + 6. * k,
        size * 1.3,
        pen.look.ground,
    );
    pen.words(&words, left, base, f32::INFINITY, kind);
}
