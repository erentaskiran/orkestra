//! What needs the user lies on paper behind the line. The line goes round what he lets in, and when he
//! makes it true the paper closes onto it.
use gpui_kit::Hsla;

use super::caps::{CapInks, Click};
use super::hand::{Give, Pick, Ready};
use super::keys::Key;
use super::line::Turn;
use super::look::*;
use super::model::Time;
use super::more::{Ask, Extract, Money, Told, Try};
use super::motion::{Spring, ease, mix};
use super::paint::blend;
use super::pen::{Pen, Type};
use super::say;
use crate::format;

/// The place of exactly that what is let in. The line goes round it.
#[derive(Clone, Copy, Debug)]
struct Slot {
    top: f32,
    height: f32,
    width: f32,
}

pub struct Question {
    pub ask: Ask,
    pub title: String,
    top: Spring,
    height: Spring,
    /// 0 is a strip with one sentence, 1 is all of it.
    open: Spring,
    shown: Spring,
    /// How far the line has gone round the thing.
    let_in: Spring,
    steps: Spring,
    others: Spring,
    /// The most height that it can get, and what its words need.
    pub most: f32,
    pub need: Option<f32>,
    slot: Option<Slot>,
    /// It is answered and closes, with what was let in, and onto this height of the window.
    closes: Option<Close>,
}

#[derive(Clone, Copy)]
struct Close {
    ready: Ready,
    /// The line of code that comes out of it, when there is one: its middle.
    onto: Option<f32>,
}

/// What the machine says about the question in this frame.
#[derive(Clone, Copy)]
pub struct Now<'a> {
    pub at: Time,
    pub width: f32,
    pub line: f32,
    /// The keys answer this one.
    pub on: bool,
    pub past: bool,
    pub ready: Option<Ready>,
    pub others: bool,
    pub many: bool,
    /// The user writes his own words, and so many lines of them.
    pub writes: Option<usize>,
    /// What he has written before.
    pub words: &'a str,
    /// Another answer for the same work waits for this one.
    pub waited_for: bool,
    pub error: Option<&'a str>,
}

/// Where the text field has to stand.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct FieldPlace {
    pub left: f32,
    pub top: f32,
    pub width: f32,
    pub size: f32,
}

const GONE: f32 = 0.004;

impl Question {
    pub fn new(ask: Ask, title: String) -> Self {
        let still = Spring::new(0.);
        Self {
            ask,
            title,
            top: still,
            height: still,
            open: still,
            shown: still,
            let_in: still,
            steps: still,
            others: still,
            most: 0.,
            need: None,
            slot: None,
            closes: None,
        }
    }

    pub fn go(&mut self, top: f32, height: f32, open: bool, most: f32) {
        let open = f32::from(u8::from(open));
        if self.shown.at < GONE {
            self.top.jump(top);
            self.height.jump(height);
            self.open.jump(open);
        }
        self.closes = None;
        self.most = most;
        self.top.goal = top;
        self.height.goal = height;
        self.open.goal = open;
        self.shown.goal = 1.;
    }

    /// It has no place any more: answered with this, or gone.
    pub fn leave(&mut self, given: Option<&Give>, onto: Option<f32>) {
        if self.shown.goal > 0. {
            self.closes = match given {
                Some(Give::Ready(ready)) if *ready != Ready::No => Some(Close {
                    ready: *ready,
                    onto,
                }),
                _ => None,
            };
        } else if let Some(close) = &mut self.closes {
            close.onto = onto.or(close.onto);
        }
        self.shown.goal = 0.;
    }

    /// Its words need another height than it has, so there has to be one more frame.
    pub fn wants_room(&self) -> bool {
        let need = self.need.map(|need| need.min(self.most));
        let open = self.open.goal > 0. && self.shown.goal > 0.;
        open && need.is_some_and(|need| (need - self.height.goal).abs() > 0.5)
    }

    pub fn is_gone(&self) -> bool {
        self.shown.goal == 0. && self.shown.at < GONE
    }

    pub fn step(&mut self, seconds: Option<f32>, ready: Option<Ready>, others: bool) {
        let yes = ready.is_some_and(|r| r != Ready::No) || self.closes.is_some();
        self.let_in.goal = f32::from(u8::from(yes));
        if let Some(Ready::Steps(steps)) = ready.or(self.closes.map(|c| c.ready)) {
            self.steps.goal = steps as f32;
        } else {
            self.steps.goal = 0.;
        }
        self.others.goal = f32::from(u8::from(others));
        let goes = match self.closes {
            None if self.shown.goal == 0. => SPRING_PAPER_GOES,
            _ => SPRING_LINE,
        };
        for (spring, rate) in [
            (&mut self.top, SPRING),
            (&mut self.height, SPRING),
            (&mut self.open, SPRING),
            (&mut self.shown, goes),
            (&mut self.let_in, SPRING_LET_IN),
            (&mut self.steps, SPRING_MONEY),
            (&mut self.others, SPRING),
        ] {
            spring.step(seconds, rate);
        }
    }

    pub fn moves(&self) -> bool {
        let springs = [
            &self.top,
            &self.height,
            &self.open,
            &self.shown,
            &self.let_in,
            &self.steps,
            &self.others,
        ];
        springs.iter().any(|s| s.moves())
    }

    /// How much of it is left while it closes, and how far it has gone to the place of its line.
    fn closing(&self) -> (f32, f32) {
        let left = ease((self.shown.at - 0.12) / 0.88);
        let onto = self.closes.and_then(|c| c.onto).zip(self.slot);
        let shift = onto.map_or(0., |(onto, slot)| {
            (onto - slot.top - slot.height / 2.) * (1. - left)
        });
        (left, shift)
    }

    /// The way of the line round what is let in.
    pub fn turn(&self) -> Option<Turn> {
        let slot = self.slot?;
        if self.open.at < 0.5 || self.let_in.at < 0.01 || self.shown.at < 0.02 {
            return None;
        }
        // At the very end the frame goes back to the line.
        let rest = match self.closes {
            Some(_) => ease(self.shown.at * 4.),
            None => 1.,
        };
        Some(Turn {
            top: slot.top + self.closing().1,
            height: slot.height,
            width: slot.width * self.let_in.at * rest,
        })
    }

    pub fn draw(&mut self, pen: &mut Pen, now: Now) -> Option<FieldPlace> {
        if self.shown.at < GONE {
            return None;
        }
        let (left, shift) = self.closing();
        let whole = now.width - now.line;
        let (mut top, mut height) = (self.top.at, self.height.at);
        let mut width = whole * ease(self.shown.at * 1.2);
        if let (Some(close), Some(slot)) = (self.closes, self.slot) {
            let end = if close.onto.is_some() { whole } else { 0. };
            let bottom = mix(slot.top + slot.height, top + height, left);
            top = mix(slot.top, top, left);
            height = bottom - top;
            width = mix(end, whole, (left * 3.).min(1.));
        }
        let mut field = None;
        // Its words are cut with it and do not fade: they are the same words until the end.
        pen.clip(now.line, top + shift, width, height, |pen| {
            pen.fill(now.line, top + shift, width, height, pen.look.paper);
            let open = self.open.at;
            if open < 0.98 {
                self.strip(pen, now, 1. - open * 2.);
            }
            if open > 0.02 {
                field = self.whole(pen, now, shift, open * 2. - 1.);
            }
        });
        let folded = self.open.at < 0.5 || !now.on;
        if self.shown.at > 0.9 && self.closes.is_none() && folded {
            let click = Click::Pick(Pick::Ask(self.ask.id));
            pen.places.add(now.line, top, whole, height, click);
        }
        field
    }

    fn name(&self) -> String {
        format!("L{} wants {}", self.ask.id.work, self.ask.told.wants)
    }

    fn strip(&self, pen: &mut Pen, now: Now, part: f32) {
        let k = pen.scale;
        let inks = Inks::of(&pen.look, ease(part));
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        let middle = self.top.at + self.height.at / 2.;
        let size = text(15., k);
        let quiet = Type::voice(size, inks.dim);
        let waits = self.waits(now.at);
        let end = pen.words_to(&waits, right, middle + 5. * k, quiet);
        let room = end - x - 24. * k;
        let kind = Type::voice(text(18., k), inks.ink).strong();
        pen.words(&self.name(), x, middle - k, room, kind);
        let kind = Type::voice(size, inks.mid);
        pen.words(&self.title, x, middle + size * 1.25, room, kind);
    }

    fn waits(&self, at: Time) -> String {
        format!("waits {}", say::length(at - self.ask.from))
    }

    fn whole(&mut self, pen: &mut Pen, now: Now, shift: f32, part: f32) -> Option<FieldPlace> {
        let k = pen.scale;
        let part = ease(part);
        let inks = Inks::of(&pen.look, part);
        let told = self.ask.told.clone();
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        let room = right - x;
        let (large, small) = (text(34., k), text(15., k));
        let top = self.top.at + shift;

        let mut y = top + large * 1.35;
        let end = pen.words_to(&self.waits(now.at), right, y, Type::voice(small, inks.dim));
        let kind = Type::voice(large, inks.ink).strong();
        pen.words(&self.name(), x, y, end - x - 24. * k, kind);
        y += text(16., k) * 1.7;
        let kind = Type::voice(text(16., k), inks.mid).strong();
        pen.words(&self.title, x, y, room, kind);
        y += small * 1.6;
        let first = match now.waited_for {
            true => Some("Your other answer to this work goes out together with this one."),
            false => told.first.as_deref().filter(|_| now.many),
        };
        match first {
            Some(first) => {
                pen.words(first, x, y, room, Type::voice(small, inks.dim));
                y += small * 1.7;
            }
            None => y += 4. * k,
        }
        let kind = Type::voice(text(18., k), inks.mid);
        y = pen.paragraph(&told.why, x, y + 4. * k, room.min(820. * k), 4, kind) + 2. * k;

        // The keys are always in sight: what stands above them gets the room that is left.
        let lines = now.writes.map_or(0, |n| n - 1) as f32;
        let mut foot = small
            * if now.width < 1300. || now.others {
                6.4
            } else {
                4.6
            };
        foot += lines * text(18., k) * 1.4;
        foot += self.others.at * (text(18., k) * 0.6 + (told.met.len() + 1) as f32 * small * 1.7);
        let left = top + self.most - y - foot;
        if !told.tries.is_empty() && left > small * 7. {
            y = tries(pen, &told.tries, x, y, room, inks);
        }
        let left = top + self.most - y - foot;
        self.slot = None;
        if let Some(file) = &told.file {
            y = self.file(pen, file, now, y, left, inks);
        } else if let Some(money) = told.money {
            y = self.money(pen, money, now, y, inks);
        } else if !told.choice.is_empty() {
            y = self.choice(pen, &told, now, y, inks);
        }
        // Where the paper closes when nothing exact is let in.
        if let Some(slot) = &mut self.slot {
            slot.top -= shift;
        }
        y += small * 1.2;
        if self.others.at > 0.02 && now.on {
            y = self.others(pen, &told, now, y, part);
        }
        y += small * 0.5;
        let (end, field) = self.foot(pen, &told, now, x, y, inks);
        self.need = Some(end - top + 4. * k);
        field
    }

    /// The wanted line between its neighbours.
    fn file(
        &mut self,
        pen: &mut Pen,
        file: &Extract,
        now: Now,
        top: f32,
        left: f32,
        inks: Inks,
    ) -> f32 {
        let k = pen.scale;
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        if file.rows.is_empty() {
            let size = text(17., k);
            let row = size * 1.9;
            let measure = Type::code(size, inks.ink).strong();
            let wide = pen.width(&file.path, measure).min(right - x);
            let color = self.lets(
                pen,
                now,
                top + size * 0.4,
                row,
                x - now.line + wide + size,
                inks,
            );
            let kind = Type::code(size, color).strong();
            pen.words(&file.path, x, top + size * 1.65, right - x, kind);
            return top + size * 0.6 + row;
        }
        let size = text(14., k);
        let kind = Type::code(size, inks.dim).strong();
        pen.words(&file.path, x, top + size * 0.7, right - x, kind);
        let top = top + size * 1.5;
        let row = (25. * k).max(19.);
        let most = if self.ask.told.tries.is_empty() { 7 } else { 3 };
        let count = (((left - size * 1.5) / row).floor().max(1.) as usize).min(most);
        let wanted = file.rows.iter().position(|r| r.0 == '+').unwrap_or(0);
        let first = wanted.saturating_sub(count / 2);
        let first = first.min(file.rows.len().saturating_sub(count));
        let rows = file.rows.iter().enumerate().skip(first).take(count);
        let mut y = top;
        for (i, (sign, line)) in rows {
            let base = y + row * 0.7;
            if *sign != '+' {
                let kind = Type::code(text(16., k), inks.mid);
                if *sign == '-' {
                    pen.words("-", x, base, f32::INFINITY, kind.strong());
                }
                pen.words(line, x + 26. * k, base, right - x - 30. * k, kind);
            } else {
                let width = (right - now.line).min(GUTTER * k + 660. * k);
                let color = self.lets(pen, now, y, row, width, inks);
                let size = text(17., k);
                let kind = Type {
                    weight: 900.,
                    ..Type::code(size, color)
                };
                pen.words("+", x, base, f32::INFINITY, kind);
                let end = pen.words(line, x + 26. * k, base, width - 90. * k, kind);
                let missing = Type::voice(text(14., k), inks.dim.opacity(1. - self.let_in.at));
                if i == wanted && now.ready.is_none() && self.closes.is_none() {
                    let next = x + 50. * k + end;
                    pen.words("this line is missing", next, base, right - next, missing);
                }
            }
            y += row;
        }
        y
    }

    /// The ground of what is let in turns dark with the line that goes round it. Returns the colour of
    /// its letters, which are the most readable ones of the window then.
    fn lets(
        &mut self,
        pen: &mut Pen,
        now: Now,
        top: f32,
        height: f32,
        width: f32,
        inks: Inks,
    ) -> Hsla {
        let part = self.let_in.at;
        pen.fill(now.line, top, width * part, height, pen.look.ground);
        self.slot = Some(Slot { top, height, width });
        let then = match self.closes {
            Some(_) if !pen.look.hot_behind => pen.look.hot,
            _ => pen.look.ink,
        };
        blend(inks.ink, then, ease(part * 1.6 - 0.2))
    }

    /// Every bar is a dollar: those that are spent, and those that he adds.
    fn money(&mut self, pen: &mut Pen, money: Money, now: Now, top: f32, inks: Inks) -> f32 {
        let k = pen.scale;
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        let part = self.let_in.at;
        let most = STEPS_OF_MONEY * money.step;
        let wide = (16. * k).min((right - x - 40. * k) / (money.spent + most + 2) as f32);
        let bar = |i: u32| i as f32 * wide;
        let quiet = Type::voice(text(14., k), inks.dim);
        let base = top + text(14., k);
        let more = x + bar(money.spent) + 18. * k;
        pen.words("spent", x, base, f32::INFINITY, quiet);
        pen.words("more", more + 8. * k, base, f32::INFINITY, quiet);
        let (top, height) = (base + 12. * k, 44. * k);
        let given = money.step as f32 * self.steps.at;
        let width = more - now.line + given * wide + 6. * k;
        let (slot, high) = (top - 6. * k, height + 12. * k);
        self.lets(pen, now, slot, high, width, inks);
        let spent = blend(inks.mid, pen.look.string[3], part);
        for i in 0..money.spent {
            pen.fill(x + bar(i), top, wide * 0.75, height, spent);
        }
        for i in 0..most {
            let left = more + 8. * k + bar(i);
            match part * given > i as f32 {
                true => pen.fill(left, top, wide * 0.75, height, pen.look.ink),
                false => pen.outline(left, top, wide * 0.75, height, inks.rule),
            }
        }
        let end = more + 20. * k + bar(most);
        pen.words("$1 each", end, top + 30. * k, right - end, quiet);
        top + height + 22. * k
    }

    fn choice(&mut self, pen: &mut Pen, told: &Told, now: Now, top: f32, inks: Inks) -> f32 {
        let k = pen.scale;
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        let (size, small) = (text(18., k), text(15., k));
        let row = (58. * k).max(size + small + 14. * k);
        let width = (right - now.line).min(GUTTER * k + 820. * k);
        let chosen = match now.ready.or(self.closes.map(|c| c.ready)) {
            Some(Ready::Choice(place)) => Some(place),
            _ => None,
        };
        let mut y = top;
        for (i, (answer, effect)) in told.choice.iter().enumerate() {
            let base = y + size * 1.25;
            let (ink, mid) = match chosen == Some(i) {
                true => {
                    let ink = self.lets(pen, now, y, row, width, inks);
                    (
                        ink,
                        blend(inks.mid, pen.look.mid, ease(self.let_in.at * 1.6 - 0.2)),
                    )
                }
                false => (inks.ink, inks.mid),
            };
            let key = Key::Digit(i + 1);
            let kind = Type {
                weight: 900.,
                ..Type::code(text(17., k), ink)
            };
            pen.words(key.sign(), x, base, f32::INFINITY, kind);
            let room = width - 100. * k;
            let kind = Type::voice(size, ink).strong();
            pen.words(answer, x + 28. * k, base, room, kind);
            let kind = Type::voice(small, mid);
            pen.words(effect, x + 28. * k, base + small * 1.4, room, kind);
            if now.on && self.closes.is_none() {
                pen.places
                    .add(now.line, y, right - now.line, row, Click::Key(key));
            }
            y += row + 4. * k;
        }
        y
    }

    fn others(&self, pen: &mut Pen, told: &Told, now: Now, y: f32, part: f32) -> f32 {
        let k = pen.scale;
        let inks = Inks::of(&pen.look, part * self.others.at);
        let (x, right) = (now.line + GUTTER * k, now.width - MARGIN * k);
        let (size, row) = (text(15., k), text(15., k) * 1.6);
        let head = y + text(18., k) * 0.6;
        let words = match told.met.len() {
            1 => "One more work met this list.".to_owned(),
            n => format!("{} more works met this list.", say::number(n)),
        };
        let kind = Type::voice(text(18., k), inks.ink).strong();
        pen.words(&words, x, head, right - x, kind);
        let (when, cost) = ((70. * k).max(46.), (230. * k).max(160.));
        for (i, (work, at, what)) in told.met.iter().enumerate() {
            let base = head + (i + 1) as f32 * row;
            let kind = Type {
                weight: 900.,
                ..Type::code(size, inks.ink)
            };
            pen.words(work, x, base, f32::INFINITY, kind);
            let kind = Type::voice(size, inks.mid);
            pen.words(at, x + when, base, cost - when, kind);
            pen.words(what, x + cost, base, right - x - cost, kind);
        }
        let high = text(18., k) * 0.6 + (told.met.len() + 1) as f32 * size * 1.7;
        y + high * self.others.at
    }

    /// The last lines: what happens then, and the keys. Returns the end of the paper.
    fn foot(
        &self,
        pen: &mut Pen,
        told: &Told,
        now: Now,
        x: f32,
        y: f32,
        inks: Inks,
    ) -> (f32, Option<FieldPlace>) {
        let k = pen.scale;
        let right = now.width - MARGIN * k;
        let small = text(15., k);
        let after = small * 1.4;
        let caps = CapInks {
            key: inks.ink,
            words: inks.mid,
        };
        if self.closes.is_some() {
            return (y + small * 2., None);
        }
        if now.past {
            let words = "This was the question then.";
            let kind = Type::voice(small, inks.dim);
            let next = x + pen.words(words, x, y, right - x, kind) + 24. * k;
            pen.cap(Key::Escape, "back to now", next, y, caps);
            return (y + after, None);
        }
        if let Some(lines) = now.writes {
            let size = text(18., k);
            let (left, top) = (x - 10. * k, y - size * 1.1);
            let high = size * (1.7 + (lines - 1) as f32 * 1.4);
            pen.fill(left, top, right - left, high, pen.look.ground);
            let place = FieldPlace {
                left: x,
                top,
                width: right - x - 10. * k,
                size,
            };
            let base = top + high + small * 1.6;
            let keys = [
                (Key::Enter, "send it to the agent"),
                (Key::Escape, "close; the words stay here"),
            ];
            let (next, base) = pen.caps(&keys, x, base, right, caps);
            if let Some(error) = now.error {
                let kind = Type::voice(small, inks.red).strong();
                pen.words(error, next, base, right - next, kind);
            }
            return (base + after, Some(place));
        }
        if let Some(ready) = now.ready {
            let no = ready == Ready::No;
            let effect = match (ready, told.money) {
                (Ready::No, _) => told.no.clone(),
                (Ready::YesForAll, _) => told.all.clone().unwrap_or_default(),
                (Ready::Steps(n), Some(money)) => {
                    let sum = money.spent + n * money.step;
                    format!("It may then spend ${sum} in all. {}", told.yes)
                }
                _ => told.yes.clone(),
            };
            let color = if no { inks.red } else { inks.ink };
            let kind = Type::voice(text(16., k), color).strong();
            let base = pen.paragraph(&effect, x, y, right - x, 2, kind);
            let more = told.money.map(|m| format!("${} more", m.step));
            let mut keys = vec![
                (Key::Enter, if no { "say no" } else { "do it" }),
                (Key::Left, "take it back"),
            ];
            match ready {
                Ready::Steps(n) if n < STEPS_OF_MONEY => {
                    keys.push((Key::Right, more.as_deref().unwrap_or_default()));
                }
                Ready::No if told.money.is_some() => keys.push((Key::Right, "give it more")),
                Ready::No if told.file.is_some() => keys.push((Key::Right, "allow it")),
                _ => {}
            }
            let keys = if now.on { &keys[..] } else { &[] };
            let base = pen.caps(keys, x, base + small * 0.6, right, caps).1;
            return (base + after, None);
        }
        if !now.on {
            pen.words(
                "Click, or ↑ ↓, to answer.",
                x,
                y,
                right - x,
                Type::voice(small, inks.dim),
            );
            return (y + after, None);
        }
        let give = told.money.map(|m| format!("give ${} more", m.step));
        let mine = match now.words.split_whitespace().next() {
            Some(_) => format!("your words: {}", format::cut(now.words, 18).0),
            None => "your own words".into(),
        };
        let mut keys: Vec<(Key, &str)> = Vec::new();
        match told.choice.len() {
            0 => {}
            many => {
                keys.extend((1..many).map(|i| (Key::Digit(i), "")));
                keys.push((Key::Digit(many), "choose"));
            }
        }
        if let Some(file) = &told.file {
            let new = file.rows.iter().filter(|r| r.0 == '+').count();
            let words = match (file.rows.len(), new) {
                (0, _) => "allow this file",
                (_, 1) => "allow this line",
                _ => "allow these lines",
            };
            keys.push((Key::Right, words));
        } else if told.can_go_on() && told.money.is_none() {
            keys.push((Key::Right, "let it go on"));
        }
        if let Some(give) = &give {
            keys.push((Key::Right, give));
        }
        keys.push((Key::X, if told.ends { "no, end it" } else { "no" }));
        keys.push((Key::W, &mine));
        if !told.met.is_empty() {
            keys.push((Key::Dot, if now.others { "close" } else { "who else?" }));
        }
        if now.others && told.all.is_some() {
            keys.push((Key::ShiftRight, "allow it for all works"));
        }
        let base = pen.caps(&keys, x, y, right, caps).1;
        (base + after, None)
    }
}

/// Earlier tries of the same, side by side: what it did, and what stopped it.
fn tries(pen: &mut Pen, tries: &[Try], x: f32, y: f32, room: f32, inks: Inks) -> f32 {
    let k = pen.scale;
    let column = (300. * k).min(room / 3.);
    let wide = column - 18. * k;
    let (small, size) = (text(14., k), text(16., k));
    for (i, one) in tries.iter().rev().take(3).rev().enumerate() {
        let x = x + i as f32 * column;
        pen.fill(x, y, wide, 1., inks.rule);
        let base = y + small * 1.6;
        let kind = Type::code(small, inks.dim).strong();
        pen.words(&one.at, x, base, wide, kind);
        pen.words_to(&format::money(one.usd), x + wide, base, kind);
        let base = base + size * 1.4;
        let kind = Type::voice(size, inks.ink).strong();
        pen.words(&one.what, x, base, wide, kind);
        pen.cross(x + 6. * k, base + small * 1.2, 4. * k, inks.red);
        let kind = Type::voice(small, inks.red);
        let next = x + 17. * k;
        pen.words(
            &one.stopped,
            next,
            base + small * 1.55,
            wide - 18. * k,
            kind,
        );
    }
    y + small * 3.2 + size * 1.4 + 14. * k
}

#[derive(Clone, Copy)]
struct Inks {
    ink: Hsla,
    mid: Hsla,
    dim: Hsla,
    red: Hsla,
    rule: Hsla,
}

impl Inks {
    fn of(look: &Look, part: f32) -> Self {
        Self {
            ink: look.on_paper.opacity(part),
            mid: look.on_paper_mid.opacity(part),
            dim: look.on_paper_dim.opacity(part),
            red: look.on_paper_red.opacity(part),
            rule: look.on_paper_rule.opacity(part),
        }
    }
}
