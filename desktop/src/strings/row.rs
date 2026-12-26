//! The words of a work in its row, right of the line: its title, what it does, and the lines of code
//! under the hand of its agent.
use gpui_kit::Hsla;

use super::band::{Band, Thread};
use super::brake::Notch;
use super::caps::Click;
use super::ended::ending;
use super::hand::Pick;
use super::keys::Key;
use super::line::Turn;
use super::look::*;
use super::model::{Proof, Time, Work};
use super::paint::{Answered, Moment, blend, cut, first, hot_letters};
use super::past::spent;
use super::pen::{Pen, Type};
use super::say::{self, Doing};
use super::source::LineId;
use super::space::Pose;
use super::words::{Inks, words_at};
use crate::format;
use crate::model::Kind;

/// Everything that a row says beside its title, from the most important on.
pub struct Status {
    pub words: String,
    pub more: String,
    /// Why it takes longer than usual.
    pub why: String,
    pub strong: bool,
    pub red: bool,
    pub bad: bool,
    /// How long it is at it. When all its times at this together are much longer than usual, they, and
    /// how long that usually is.
    pub time: Option<Time>,
    pub usual: Option<Time>,
    /// It goes on only until its step ends.
    pub stops: bool,
    /// Its command has given no sign for long.
    pub silent: bool,
    /// The brake is in the hand, and the row says only what it would do.
    pub warns: bool,
}

impl Status {
    pub fn of(work: &Work, moment: Moment) -> Self {
        let at = moment.reached;
        let mut status = Self {
            words: String::new(),
            more: String::new(),
            why: String::new(),
            strong: false,
            red: false,
            bad: false,
            time: None,
            usual: None,
            stops: false,
            silent: false,
            warns: false,
        };
        let holds = &moment.hand.holds;
        if let Some(brake) = moment.hand.brake.filter(|b| b.takes(work.id)) {
            let held = holds.over(work);
            let warning = say::warning(brake.notch, held, work, moment.past, at);
            status.words = warning.words;
            (status.strong, status.red, status.warns) = (true, warning.red, true);
            if held.is_none() {
                status.takes_time(work, &say::doing(work, at), moment);
            }
            return status;
        }
        if let Some(answer) = moment.answered {
            status.words = match answer {
                Answered::No => "Has your no".into(),
                Answered::In(seconds) => format!("Goes on in {:.0} s", seconds.ceil()),
                Answered::Sent => "Goes on with your answer".into(),
            };
            return status;
        }
        if moment.hand.goes_out(work.id) {
            status.words = "Leaves the queue".into();
            return status;
        }
        if let Some(new) = moment.hand.status_of_new(work.id, moment.now) {
            (status.words, status.red) = new;
            return status;
        }
        if let Some(trouble) = moment.hand.all_stand() {
            status.words = trouble.sort.row().into();
            return status;
        }
        if let Some(place) = work.facts.queued {
            status.words = match (&work.facts.held, holds.all) {
                (_, Some(_)) => "Waits until you let all go on (p)".into(),
                (Some(held), None) => held.clone(),
                (None, None) => "Waits for a free place".into(),
            };
            status.more = format!("number {place} in the queue");
            return status;
        }
        if holds.stands_at(work, moment.at).is_some() {
            status.words = match holds.over(work).map(|h| h.notch) {
                Some(Notch::AfterStep) => "Paused after its step".into(),
                _ => "Stopped by you".into(),
            };
            status.more = match holds.of(Some(work.id)) {
                Some(_) => "Shift p, or p in its page, lets it go on".into(),
                None => "p lets all go on".into(),
            };
            status.strong = true;
            return status;
        }
        let silent = say::silent(work, at);
        if let Some((_, act)) = silent
            && moment.hand.goes_without(work.id, act)
        {
            status.words = say::doing(work, at).stage.into();
            status.more = "goes on without that command".into();
            return status;
        }
        if let Some((length, _)) = silent {
            status.words = format!("Silent for {}", say::length(length));
            status.more = say::how_rare(moment.model, length, at);
            (status.strong, status.silent) = (true, true);
            return status;
        }
        let doing = say::doing(work, at);
        status.words = doing.stage.into();
        status.more = doing.deed.clone();
        if status.more.is_empty() {
            status.more = say::waits_for(work, at).unwrap_or_default();
        }
        let pushes = matches!(doing.kind, Some(Kind::Ci | Kind::Merge));
        if let Some(trouble) = moment.hand.trouble.as_ref().filter(|_| pushes) {
            status.words = trouble.sort.row().into();
            return status;
        }
        if holds.stops_soon(work, moment.at) {
            let held = holds.over(work);
            status.why = say::warning(Notch::AfterStep, held, work, moment.past, at).words;
            status.more = String::new();
            status.stops = true;
            status.takes_time(work, &doing, moment);
            return status;
        }
        status.bad = doing.bad;
        status.takes_time(work, &doing, moment);
        if let Some(kind) = doing.kind.filter(|_| status.usual.is_some()) {
            status.why = say::cause(work, kind, &status.more, at);
        }
        status
    }

    fn takes_time(&mut self, work: &Work, doing: &Doing, moment: Moment) {
        let at = moment.reached;
        self.time = Some(at - doing.since).filter(|t| *t >= 1.);
        if let Some(kind) = doing.kind {
            let spent = spent(&work.facts.spans, kind, at);
            self.usual = moment.past.slow(kind, spent);
            if self.usual.is_some() {
                self.time = Some(spent);
            }
        }
    }

    /// So many times longer than usual.
    fn slow(&self) -> f64 {
        let usual = self.usual.map_or(f64::INFINITY, |u| u.max(60.));
        self.time.map_or(0., |time| time / usual)
    }
}

/// Marks the work that the user has chosen.
fn mark(pen: &mut Pen, band: &Band, moment: Moment, color: Hsla) {
    let k = pen.scale;
    if moment.chosen && !moment.one {
        let height = (band.height.at - 6. * k).max(8.);
        let x = moment.axis.line + 1.2 * k;
        pen.fill(x, band.top.at + 2. * k, 5. * k, height, color);
    }
}

/// The foot of a line under both lines of words, from the top of its row on.
pub fn first_line(scale: f32) -> f32 {
    second_line(scale) + text(15., scale) * 1.55
}

pub fn line_of_row(scale: f32) -> f32 {
    (22. * scale).max(16.)
}

fn second_line(scale: f32) -> f32 {
    (24. * scale).max(text(TITLE, scale)) + text(16., scale) * 1.5
}

pub fn has_two_lines(height: f32, scale: f32) -> bool {
    height >= text(TITLE, scale) + text(16., scale) + 15. * scale
}

/// The size of the words in a row of one line.
pub fn size_of_low(height: f32, scale: f32) -> f32 {
    (height * 0.6).clamp(12., (15. * scale).max(13.))
}

pub fn row(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, part: f32, title: f32) {
    let k = pen.scale;
    let inks = Inks {
        title: pen.look.ink.opacity(title),
        ..Inks::of(&pen.look, part)
    };
    let (top, height) = (band.top.at, band.height.at);
    let click = match moment.one {
        true => Click::Open(work.id),
        false => Click::Pick(Pick::Work(work.id)),
    };
    let line = moment.axis.line;
    pen.places
        .add(line, top, moment.width - line, height, click);
    mark(pen, band, moment, inks.ink);
    let two = has_two_lines(height, k);
    let clip = (line - 1., top - 1., moment.width - line, height + 1.);
    pen.clip(clip.0, clip.1, clip.2, clip.3, |pen| {
        if band.pose == Pose::Over {
            return over(pen, band, work, moment, inks);
        }
        let status = Status::of(work, moment);
        match two {
            false => one_line(pen, band, work, moment, &status, inks),
            true => two_lines(pen, band, work, moment, &status, inks),
        }
    });
}

/// The column of the titles in rows of one line. Names give way last.
fn column(pen: &Pen, moment: Moment, size: f32, room: f32) -> f32 {
    let longest = moment.titles * size + 10. * pen.scale;
    let most = (room * TITLES[1]).min(room - STATE_AND_TIME * size);
    longest.min(most).max(room * TITLES[0])
}

/// Its place still belongs to a work that is over.
fn over(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, inks: Inks) {
    let k = pen.scale;
    let (x, room) = words_at(pen, moment);
    let end = work.facts.ended;
    let end = moment.hand.holds.ended_at(work.id).or(end);
    let end = end.unwrap_or(moment.at);
    let merged = band.merged.is_some();
    let clock = format::clock(end);
    let why = || ending(work, moment.hand, moment.at).0;
    let is_decided = moment.hand.is_decided(work);
    if !has_two_lines(band.height.at, k) {
        let size = size_of_low(band.height.at, k);
        let base = band.top.at + band.height.at / 2. + size * MIDDLE;
        let title = column(pen, moment, size, room);
        let kind = Type::voice(size, inks.dim);
        pen.words(&work.facts.title, x, base, title, kind.strong());
        let (words, next) = match merged {
            true => (format!("Merged {clock}"), x + title + 10. * k),
            false if is_decided => (format!("Ended {clock}. {}", why()), x + title + 10. * k),
            false => {
                pen.cross(
                    x + title + 16. * k,
                    base - size * 0.32,
                    size * 0.26,
                    inks.red,
                );
                (format!("Ended {clock}. {}", why()), x + title + 26. * k)
            }
        };
        pen.words(&words, next, base, x + room - next, kind);
        return;
    }
    let base = band.top.at + (24. * k).max(text(TITLE, k));
    let kind = Type::voice(text(TITLE, k), inks.dim).strong();
    pen.words(&work.facts.title, x, base, room, kind);
    let base = band.top.at + second_line(k);
    let kind = Type::voice(text(16., k), inks.dim);
    if merged {
        let next = x + pen.words(&format!("Merged {clock}"), x, base, room, kind) + 14. * k;
        let money = Type::code(text(14., k), inks.dim).strong();
        pen.words(&format::money(work.usd(end)), next, base, room, money);
        return;
    }
    if is_decided {
        pen.words(&format!("Ended {clock}. {}", why()), x, base, room, kind);
        return;
    }
    pen.cross(x + 6. * k, base - kind.size * 0.32, 4.5 * k, inks.red);
    let next = x + 18. * k;
    let red = Type::voice(kind.size, inks.red).strong();
    let next = next + pen.words(&format!("Ended {clock}."), next, base, room, red) + 10. * k;
    let kind = Type::voice(kind.size, inks.mid);
    pen.words(&why(), next, base, x + room - next, kind);
}

fn one_line(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, status: &Status, inks: Inks) {
    let k = pen.scale;
    let (x, room) = words_at(pen, moment);
    let height = band.height.at;
    let size = size_of_low(height, k);
    let base = band.top.at + height / 2. + size * MIDDLE;
    let slow = status.usual.is_some();
    let time = match (status.time, status.usual) {
        (Some(time), Some(usual)) => {
            // Both words would leave no room for what it does.
            let (time, usual) = (say::length(time), say::length(usual));
            let same = usual
                .strip_suffix(" min")
                .filter(|_| time.ends_with(" min"));
            format!("{time} / {}", same.unwrap_or(&usual))
        }
        (Some(time), None) => say::length(time),
        _ => String::new(),
    };
    let kind = Type::voice(size, if slow { inks.ink } else { inks.dim });
    let kind = if slow { kind.strong() } else { kind };
    let end = pen.words_to(&time, x + room, base, kind);
    let title = column(pen, moment, size, room);
    let kind = Type::voice(size, inks.title).strong();
    pen.words(&work.facts.title, x, base, title, kind);
    let mut next = x + title + 10. * k;
    let mut left = end - next - 14. * k;
    let words = match status.strong {
        true => status.words.clone(),
        false if status.stops => {
            let quiet = Type::voice(size, inks.dim);
            let start = format!("{}, ", status.words);
            let wide = pen.width(&start, quiet);
            let stops = stops_in(pen, &status.why, left - wide, size);
            let start = if stops.is_empty() {
                &*status.words
            } else {
                &*start
            };
            pen.words(start, next, base, left, quiet);
            (next, left) = (next + wide, left - wide);
            stops
        }
        false => {
            let mut all = vec![&*status.words, &status.why, &status.more];
            all.retain(|words| !words.is_empty());
            // What has no room as a whole is left out, the last first.
            while all.len() > 1 && pen.width(&all.join(", "), Type::voice(size, inks.dim)) > left {
                all.pop();
            }
            let words = all.join(", ");
            match pen.width(&words, Type::voice(size, inks.dim)) > left {
                true => say::short(&words).to_owned(),
                false => words,
            }
        }
    };
    let color = match status {
        s if s.red || s.bad => inks.red,
        s if s.strong || s.stops => inks.ink,
        _ => inks.dim,
    };
    let kind = Type::voice(size, color);
    let kind = match status.strong || status.stops {
        true => kind.strong(),
        false => kind,
    };
    pen.words(&words, next, base, left, kind);
}

/// As much of when it stops as has room, or nothing.
fn stops_in(pen: &Pen, words: &str, room: f32, size: f32) -> String {
    let kind = Type::voice(size, pen.look.ink).strong();
    let when = words
        .rsplit_once(" in about ")
        .map(|(_, t)| format!("stops in about {t}"));
    let short = Some("stops after this step".to_owned());
    let mut ways = [Some(words.to_owned()), when, short].into_iter().flatten();
    ways.find(|way| pen.width(way, kind) <= room)
        .unwrap_or_default()
}

fn two_lines(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, status: &Status, inks: Inks) {
    let k = pen.scale;
    let (x, room) = words_at(pen, moment);
    let right = x + room;
    let base = band.top.at + (24. * k).max(text(TITLE, k));
    let mut wide: f32 = 0.;
    if let Some(time) = status.time {
        // What is far too slow is seen from across the room.
        let (size, strong) = match status.slow() {
            VERY_SLOW.. => (text(30., k), true),
            s if s > 0. => (text(20., k), true),
            _ => (text(15., k), false),
        };
        let kind = Type::voice(size, if strong { inks.ink } else { inks.dim });
        let kind = if strong { kind.strong() } else { kind };
        let down = if size > text(20., k) { 4. * k } else { 0. };
        wide = right - pen.words_to(&say::length(time), right, base + down, kind);
        if let Some(usual) = status.usual {
            let words = format!("in all, usual {}", say::length(usual));
            let kind = Type::voice(text(15., k), inks.mid);
            let apart = if down > 0. {
                text(16., k) * 1.55
            } else {
                text(15., k) * 1.5
            };
            let below = base + apart;
            wide = wide.max(right - pen.words_to(&words, right, below, kind));
        }
        wide += 28. * k;
    }
    let room = room - wide;
    let kind = Type::voice(text(TITLE, k), inks.title).strong();
    pen.words(&work.facts.title, x, base, room, kind);
    let size = text(16., k);
    let base = band.top.at + second_line(k);
    let color = match status {
        s if s.red => inks.red,
        s if s.strong => inks.ink,
        _ => inks.mid,
    };
    let kind = Type::voice(size, color);
    let kind = if status.strong { kind.strong() } else { kind };
    let mut next = x + pen.words(&status.words, x, base, room, kind) + 12. * k;
    if status.stops {
        let left = x + room - next;
        let words = stops_in(pen, &status.why, left, size);
        pen.words(
            &words,
            next,
            base,
            left,
            Type::voice(size, inks.ink).strong(),
        );
    }
    let color = if status.bad { inks.red } else { inks.dim };
    for (words, color) in [(&status.more, color), (&status.why, inks.ink)] {
        if !words.is_empty() && !status.stops {
            let left = x + room - next;
            next += pen.words(words, next, base, left, Type::voice(size, color)) + 12. * k;
        }
    }
    let new = say::just_written(work, moment.reached)
        .filter(|_| !status.strong && !status.bad && !status.stops);
    if let Some((new, part)) = new {
        let ink = if pen.look.hot_behind {
            inks.ink
        } else {
            pen.look.hot.opacity(inks.ink.a)
        };
        let kind = Type::code(text(15., k), ink.opacity(part)).strong();
        pen.words(&new, next, base, x + room - next, kind);
    }
    if band.pose == Pose::Queued && moment.chosen {
        let ready = moment.hand.goes_out(work.id);
        let keys: &[(Key, &str)] = match ready {
            true => &[(Key::Enter, "do it"), (Key::Left, "take it back")],
            false if moment.hand.is_at_ork(work.id) => &[],
            false => &[(Key::X, "take it out of the queue")],
        };
        goes_round(pen, band, moment, base, size, next);
        pen.caps(keys, next + 14. * k, base, x + room, inks.caps());
        return;
    }
    if status.silent {
        return waits_for(pen, band, work, moment, inks);
    }
    if !matches!(band.pose, Pose::Tail(_)) || status.warns {
        return;
    }
    if !band.live.lines.is_empty() {
        return code(pen, band, work, moment, inks);
    }
    let (words, long) = say::nothing_written(work, moment.reached);
    let color = if long { inks.ink } else { inks.dim };
    let kind = Type::voice(text(15., k), color);
    pen.words(&words, x, band.base_of(0, k), room, kind);
}

/// The command of a silent work.
fn waits_for(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, inks: Inks) {
    let k = pen.scale;
    let Some((_, act)) = say::silent(work, moment.reached) else {
        return;
    };
    if band.height.at < first_line(k) + 8. * k {
        return;
    }
    let (x, room) = words_at(pen, moment);
    let base = band.top.at + first_line(k) + 2. * k;
    let kind = Type::voice(text(15., k), inks.dim);
    let next = x + pen.words("waits for", x, base, room, kind) + 12. * k;
    let ends = moment.hand.silent(work, moment.can).is_some();
    let ready = moment.hand.ends(work.id, act);
    let keys = if moment.chosen && ends {
        keys_of_end(ready)
    } else {
        &[]
    };
    // The command gives way to its keys.
    let spare = match (keys.is_empty(), ready) {
        (true, _) => 0.,
        (_, true) => kind.size * 17.,
        (_, false) => kind.size * 11.5,
    };
    let kind = Type::code(kind.size, inks.ink).strong();
    let most = x + room - next - spare - 30. * k;
    let end = next + pen.words(moment.hand.line_of(work.id, act), next, base, most, kind) + 12. * k;
    goes_round(pen, band, moment, base, kind.size, end);
    pen.caps(keys, end + 20. * k, base, f32::INFINITY, inks.caps());
}

pub fn keys_of_end(ready: bool) -> &'static [(Key, &'static str)] {
    match ready {
        true => &[(Key::Enter, "do it"), (Key::Left, "take it back")],
        false => &[(Key::Right, "end this command")],
    }
}

/// The line goes round one line of words that is prepared.
pub fn goes_round(pen: &mut Pen, band: &Band, moment: Moment, base: f32, size: f32, end: f32) {
    if band.let_in.at > 0.01 {
        pen.turns.push(Turn {
            top: base - size * 1.15,
            height: size * 1.7,
            width: (end - moment.axis.line) * band.let_in.at,
        });
    }
}

/// The lines under the hand of the agent. New ones are typed while the old ones leave through the line.
fn code(pen: &mut Pen, band: &Band, work: &Work, moment: Moment, inks: Inks) {
    let k = pen.scale;
    let size = (CODE_OF_ROW * k).max(LETTER_LEAST);
    let (x, room) = words_at(pen, moment);
    let room = room - 164. * k;
    let columns = (room / (size * ADVANCE)).max(1.) as usize;
    let text_of = |id: LineId| &*work.lines[id as usize].text;
    let indent = |lines: &[LineId]| {
        let spaces = |id: &LineId| {
            let line = text_of(*id);
            line.len() - line.trim_start().len()
        };
        lines.iter().map(spaces).min().unwrap_or(0)
    };
    let part = inks.ink.a;
    let left = indent(&band.live.old);
    for (place, id) in band.live.old.iter().enumerate() {
        let Some(gone) = band.live.gone(place, moment.now) else {
            continue;
        };
        let line = cut(&text_of(*id)[left..], columns);
        let wide = line.chars().count() as f32 * size * ADVANCE + 40. * k;
        let kind = Type::code(size, pen.look.dim.opacity(0.8 * part));
        let base = band.base_of(place, k);
        pen.words(&line, x - gone * gone * wide, base, f32::INFINITY, kind);
    }
    let left = indent(&band.live.lines);
    for (place, id) in band.live.lines.iter().enumerate() {
        let Some(thread) = band.threads.iter().find(|t| t.id == *id) else {
            continue;
        };
        let line = cut(&text_of(*id)[left..], columns);
        let letters = line.chars().count() as f32;
        let typed = (letters * band.live.typed(place, moment.now)).ceil();
        let line = first(&line, typed as usize);
        let base = band.base_of(place, k);
        let hot = hot_letters(thread, moment.at);
        if hot > 0. && pen.look.hot_behind && !thread.broken {
            let blank = (line.len() - line.trim_start().len()) as f32 * size * ADVANCE;
            let wide = typed * size * ADVANCE - blank + 6. * k;
            let color = pen.look.hot.opacity(hot * 0.75 * part);
            let from = x + blank - 3. * k;
            pen.fill(from, base - size * 0.95, wide, size * 1.32, color);
        }
        let kind = letters_of(&pen.look, thread, size, hot);
        let kind = Type {
            weight: band.weight(thread, moment.now),
            color: kind.color.opacity(part),
            ..kind
        };
        pen.code(line, x, base, kind, false);
    }
    let source = band.threads.iter().find(|t| t.id == band.live.lines[0]);
    if let Some(source) = source {
        let path = &work.sources[source.source].path;
        let name = path.rsplit('/').next().unwrap_or(path);
        let kind = Type::code(text(13., k), inks.dim);
        let right = moment.width - MARGIN * k;
        let wide = pen.width(name, kind).min(145. * k);
        pen.words(name, right - wide, band.base_of(0, k), wide + 1., kind);
    }
}

fn letters_of(look: &Look, thread: &Thread, size: f32, hot: f32) -> Type {
    let color = match thread.proof {
        _ if thread.broken => look.red,
        Proof::Written if look.hot_behind && hot > 0. => look.code[Proof::Checked as usize],
        proof => blend(look.code[proof as usize], look.hot, hot),
    };
    Type {
        leans: thread.proof == Proof::Tried,
        ..Type::code(size, color)
    }
}
