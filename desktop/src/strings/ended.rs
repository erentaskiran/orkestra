//! The page of a work that has ended without a merge: that it ended, why, what is red, what it cost,
//! and what can be done with it now.
use super::caps::Click;
use super::hand::{Hand, Way, ways};
use super::keys::Key;
use super::line::Turn;
use super::look::*;
use super::model::{Blow, Time, Work};
use super::motion::ease;
use super::paint::{Moment, blend};
use super::pen::{Pen, Type};
use super::say;
use super::words::Inks;
use crate::format;

/// So many failing tests have their name in the page.
const NAMED: usize = 4;

/// Why it ended and the tests that were red.
pub fn ending(work: &Work, hand: &Hand, at: Time) -> (String, Vec<String>) {
    let unknown = || ("ork does not say why.".into(), Vec::new());
    reason(work, hand, at).unwrap_or_else(unknown)
}

/// The same, or None when nobody has said it.
pub fn reason(work: &Work, hand: &Hand, at: Time) -> Option<(String, Vec<String>)> {
    if hand.holds.ended(work.id, at) {
        return Some(("You ended it.".into(), Vec::new()));
    }
    if let Some(ending) = &work.facts.ending {
        let mut red = ending.red.clone();
        red.truncate(NAMED);
        let more = ending.red.len() - red.len() + ending.red_more as usize;
        if more > 0 {
            red.push(format!("and {more} more"));
        }
        return Some((ending.why.clone(), red));
    }
    let last = work.hits.iter().rfind(|h| h.at <= at);
    let why = work.facts.spans.last().and_then(|s| s.why.as_deref());
    let why = match (last.map(|h| h.blow), why) {
        (_, Some("question")) => "It asked a question, and nobody answered.".into(),
        (_, Some("loop-usd")) => "It had spent all the money that it may spend.".into(),
        (_, Some("max-rounds")) => "It had used all its tries.".into(),
        (Some(Blow::Tests { bad, ran }), _) => {
            format!("When tests ran last, {bad} of {ran} failed. ork does not say more.")
        }
        _ => return None,
    };
    let names = |id: &u32| super::model::test_name(&work.lines[*id as usize].text);
    let red = last
        .into_iter()
        .flat_map(|h| h.lines.iter().filter_map(names));
    Some((why, red.map(Into::into).take(NAMED).collect()))
}

fn words_of(way: Way) -> (&'static str, &'static str) {
    match way {
        Way::Again => (
            "Start again from the beginning",
            "The branch stays, but is not used.",
        ),
        Way::Close => (
            "Put it away",
            "It moves out of this list. The branch stays.",
        ),
    }
}

pub fn chosen(way: Way) -> &'static str {
    match way {
        Way::Again => "Starts again.",
        Way::Close => "Put away.",
    }
}

/// What has become of it, when nobody has to decide that any more.
pub fn outcome(work: &Work, hand: &Hand) -> Option<&'static str> {
    let again = || {
        work.facts
            .again
            .then_some("A later work took up its issue.")
    };
    hand.way(work.id).map(chosen).or_else(again)
}

#[expect(clippy::too_many_arguments, reason = "the place of the words")]
pub fn page(
    pen: &mut Pen,
    work: &Work,
    moment: Moment,
    let_in: f32,
    x: f32,
    y: f32,
    room: f32,
    inks: Inks,
) -> f32 {
    let k = pen.scale;
    let right = x + room;
    let (small, size) = (text(15., k), text(16., k));
    let end: Time = moment
        .hand
        .holds
        .ended_at(work.id)
        .or(work.facts.ended)
        .unwrap_or(moment.at);
    let pull = match work.facts.pull {
        Some(pull) => format!("pull request #{pull}"),
        None => "no pull request".into(),
    };
    let facts = [
        format!("Ended {}, not merged", format::moment(end, moment.at)),
        format!("took {}", say::length(end - work.start().unwrap_or(end))),
        format::money(work.usd(end)),
        pull,
    ];
    pen.words(&facts.join("    "), x, y, room, Type::voice(size, inks.dim));

    let large = text(22., k);
    let mut y = y + large * 1.75;
    let (why, red) = ending(work, moment.hand, moment.at);
    pen.cross(x + 7. * k, y - large * 0.33, 6. * k, inks.red);
    let next = x + 24. * k;
    let kind = Type::voice(large, inks.ink).strong();
    let why = match why.strip_suffix('.') {
        Some(why) if !red.is_empty() => format!("{why}:"),
        _ => why,
    };
    y = pen.paragraph(&why, next, y, (right - next).min(860. * k), 3, kind);
    for name in &red {
        let kind = Type::code(small, inks.red).strong();
        pen.words(name, next, y, right - next, kind);
        y += small * 1.5;
    }
    y += 22. * k;

    let line = moment.axis.line;
    let all = ways(work, moment.can);
    let ready = moment.hand.ready_way(work.id);
    let done = moment.hand.way(work.id);
    let (head, title) = (text(20., k), text(18., k));
    let row = (58. * k).max(title + small + 16. * k);
    let height = head * 2.2 + all.len() as f32 * row + small * 3.2;
    let look = pen.look;
    pen.fill(line, y, moment.width - line, height, look.paper);
    let (x, room) = (x + 7. * k, room - 7. * k);
    let base = y + head * 1.6;
    let kind = Type::voice(head, look.on_paper).strong();
    let words = done.map_or("What should happen with it?", chosen);
    pen.words(words, x, base, room, kind);
    let mut top = base + head * 0.6;
    let width = (moment.width - line - 44. * k).min(860. * k);
    for (i, way) in all.iter().enumerate() {
        let (mut ink, mut mid) = (look.on_paper, look.on_paper_mid);
        if ready == Some(*way) {
            pen.fill(line, top, width * let_in, row - 4. * k, look.ground);
            pen.turns.push(Turn {
                top,
                height: row - 4. * k,
                width: width * let_in,
            });
            let part = ease(let_in * 1.5 - 0.3);
            (ink, mid) = (blend(ink, look.ink, part), blend(mid, look.mid, part));
        }
        let key = Key::Digit(i + 1);
        let base = top + title * 1.15;
        let kind = Type {
            weight: 900.,
            ..Type::code(text(17., k), ink)
        };
        pen.words(key.sign(), x, base, f32::INFINITY, kind);
        let (what, effect) = words_of(*way);
        let next = x + 28. * k;
        let kind = Type::voice(title, ink).strong();
        pen.words(what, next, base, width - 90. * k, kind);
        let kind = Type::voice(small, mid);
        pen.words(effect, next, base + small * 1.35, width - 90. * k, kind);
        if done.is_none() {
            pen.places
                .add(line, top, moment.width - line, row, Click::Key(key));
        }
        top += row;
    }
    let caps = super::caps::CapInks {
        key: look.on_paper,
        words: look.on_paper_mid,
    };
    let base = top + small * 1.7;
    match (done, ready) {
        (Some(_), _) => {}
        (None, Some(_)) => {
            let keys = [(Key::Enter, "do it"), (Key::Left, "take it back")];
            pen.caps(&keys, x, base, right, caps);
        }
        (None, None) => {
            let words = "A number chooses. Nothing happens before Enter.";
            let kind = Type::voice(small, look.on_paper_dim);
            pen.words(words, x, base, room, kind);
        }
    }
    let y = y + height + small * 2.4;
    if ready.is_none() {
        let mut keys = vec![(Key::Escape, "back")];
        if !work.lines.is_empty() {
            keys.insert(0, (Key::Enter, "the whole change"));
        }
        pen.caps(&keys, x - 7. * k, y, right, inks.caps());
    }
    y
}
