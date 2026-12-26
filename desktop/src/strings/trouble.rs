//! What stops the works although none of them did anything wrong: no login, no disk, no network, or
//! ork itself. In the main view it lies on paper on top of all; elsewhere it is one line.
use serde::Deserialize;

use super::keys::Key;
use super::look::*;
use super::model::Time;
use super::pen::{Pen, Type};
use super::say;
use crate::lack::{Cause, Held, Room, gb};
use crate::machine::Machine;
use crate::model::{Day, Kind, Span, State, Work};

#[derive(Deserialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum Sort {
    Login,
    Disk,
    Memory,
    /// Claude itself does not answer.
    Claude,
    Net,
    Ork,
}

#[derive(Deserialize, Clone, PartialEq, Debug)]
pub struct Trouble {
    pub sort: Sort,
    pub from: Time,
    /// What is known about it, in one or two sentences.
    pub why: String,
}

impl Sort {
    pub const ALL: [Self; 6] = [
        Self::Login,
        Self::Disk,
        Self::Memory,
        Self::Claude,
        Self::Net,
        Self::Ork,
    ];

    pub fn title(self) -> &'static str {
        match self {
            Self::Login => "Claude is logged out",
            Self::Disk => "The disk is full",
            Self::Memory => "The memory is full",
            Self::Claude => "Claude does not answer",
            Self::Net => "GitHub cannot be reached",
            Self::Ork => "ork itself has stopped",
        }
    }

    /// The works go on, and only what needs the network waits.
    pub fn lets_work(self) -> bool {
        self == Self::Net
    }

    /// What its repair takes away does not come back.
    pub fn is_guarded(self) -> bool {
        self.loses().is_some()
    }

    pub fn row(self) -> &'static str {
        match self {
            Self::Login => "Waits for the login",
            Self::Disk => "Waits for free disk space",
            Self::Memory => "Waits for free memory",
            Self::Claude => "Waits for Claude",
            Self::Net => "Waits for GitHub",
            Self::Ork => "Waits for ork",
        }
    }

    /// What is lost by its repair. It stands there before it is done.
    fn loses(self) -> Option<&'static str> {
        match self {
            Self::Disk => {
                Some("The old test folders of ork are deleted. This cannot be taken back.")
            }
            _ => None,
        }
    }

    /// What Enter does.
    fn repair(self) -> &'static str {
        match self {
            Self::Login => "log in again",
            Self::Disk => "delete the old test folders of ork",
            Self::Memory | Self::Claude => "try now",
            Self::Net => "look at the login",
            Self::Ork => "start ork again",
        }
    }

    pub fn repairing(self) -> &'static str {
        match self {
            Self::Login => "After the login all go on.",
            Self::Disk => "ork deletes them. Then all go on.",
            Self::Memory | Self::Claude | Self::Net => "ork tries it again now.",
            Self::Ork => "ork starts again.",
        }
    }
}

/// What keeps the works from going on, as far as ork tells it: the worst first. One that was there
/// `before` has stood since then.
pub fn all(day: &Day, machine: Option<&Machine>, before: &[Trouble]) -> Vec<Trouble> {
    let open = |w: &&Work| matches!(w.state, State::Running | State::Waiting | State::Queued);
    let open: Vec<&Work> = day.works.iter().filter(open).collect();
    let runs = open.iter().any(|w| w.state == State::Running);
    let mut all: Vec<(Sort, Time, String)> = Vec::new();
    if machine.is_some_and(|m| m.token.refused) {
        let why = "It does not take the token of ork any more.";
        all.push((Sort::Login, day.now, why.into()));
    }
    if !open.is_empty() && !day.health.runner {
        let why = "Its runner is off, so no work begins a new step.";
        all.push((Sort::Ork, day.now, why.into()));
    }
    let held = open.iter().filter_map(|w| w.held.as_ref());
    let held = held.filter(|h| !runs && h.is_long(day.now));
    if let Some((held, room)) = held
        .into_iter()
        .find_map(|h| Some((h, short_of(&h.cause)?)))
    {
        let since = held.since.unwrap_or(day.now);
        all.push(match room {
            Room::Disk => (
                Sort::Disk,
                since,
                lacks(
                    held,
                    "The command ork clean removes the folders of works that are merged.",
                ),
            ),
            Room::Memory => (
                Sort::Memory,
                since,
                lacks(held, "Close programs that you do not need."),
            ),
        });
    }
    all.extend(claude_is_away(&open).map(|(from, why)| (Sort::Claude, from, why)));
    let uses_github = |m: &&Machine| m.repos.iter().any(|r| r.ready && r.uses_github());
    if let Some(machine) = machine.filter(uses_github)
        && !machine.github.login
        && !open.is_empty()
    {
        let why = machine.github.text.clone();
        let why = why.map(|w| format!("{}.", w.trim_end_matches('.')));
        let why = why.unwrap_or("It does not answer, or this machine is logged out there.".into());
        all.push((Sort::Net, day.now, why));
    }
    let known = |sort: Sort| before.iter().find(|b| b.sort == sort).map(|b| b.from);
    let trouble = |(sort, from, why)| Trouble {
        sort,
        from: known(sort).unwrap_or(from),
        why,
    };
    all.into_iter().map(trouble).collect()
}

/// Whether the snapshot looks as if something was wrong that only `ork setup` can name.
pub fn points_at_one(day: &Day) -> bool {
    let waits = |w: &&Work| matches!(w.state, State::Waiting | State::Queued);
    let runs = day.works.iter().any(|w| w.state == State::Running);
    !day.health.runner || !runs && day.works.iter().any(|w| waits(&w))
}

fn short_of(cause: &Cause) -> Option<Room> {
    match cause {
        Cause::Room(lack) => Some(lack.room),
        Cause::Busy => Some(Room::Memory),
        _ => None,
    }
}

fn lacks(held: &Held, then: &str) -> String {
    match held.lack() {
        Some(lack) => format!(
            "Only {} are free, and ork needs {} for a step. {then}",
            gb(lack.free),
            gb(lack.needs)
        ),
        None => format!("It is too busy for another step. {then}"),
    }
}

/// Every work that could go on waits for Claude.
fn claude_is_away(open: &[&Work]) -> Option<(Time, String)> {
    let mut began = open.iter().filter(|w| w.state != State::Queued).peekable();
    began.peek()?;
    let waits: Option<Vec<&Span>> = began
        .map(|w| w.spans.last())
        .map(|s| s.filter(|s| s.kind == Kind::Provider && s.end.is_none()))
        .collect();
    let first = waits?
        .into_iter()
        .min_by(|a, b| a.start.total_cmp(&b.start))?;
    let until = first.why.as_deref().and_then(|w| w.strip_prefix("until "));
    let why = match until {
        Some(until) => format!("It takes no more work until {until}."),
        None => "ork tries it again and again.".into(),
    };
    Some((first.start, why))
}

impl Trouble {
    fn words(&self, works: usize) -> String {
        let (many, none) = (say::number(works), works == 0);
        let works = if works == 1 { "work" } else { "works" };
        let then = match self.sort {
            _ if none => String::new(),
            Sort::Net => {
                let go = if works == "work" { "goes" } else { "go" };
                format!(
                    "{many} {works} {go} on, but none further than its next push. ork tries again each minute."
                )
            }
            sort => {
                let (they, go) = match works {
                    "work" => ("it was", "it goes on by itself"),
                    _ => ("they were", "they go on by themselves"),
                };
                let after = match sort {
                    Sort::Login => format!(" After the login {go}."),
                    Sort::Ork | Sort::Disk => String::new(),
                    Sort::Memory => format!(" When enough is free {go}."),
                    Sort::Claude | Sort::Net => format!(" After that {go}."),
                };
                format!("{many} {works} stopped where {they}. Nothing is lost.{after}")
            }
        };
        format!("{} {then}", self.why).trim_end().to_owned()
    }
}

/// What stands ready on the paper of a trouble.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Repair {
    /// ork has no command for it.
    None,
    /// It came just now, so its key does nothing yet and is not drawn.
    Unread,
    Can,
    Ready,
}

/// `chosen` says that the user has a work under the hand, so that Enter goes into it.
pub fn paper(
    pen: &mut Pen,
    trouble: &Trouble,
    works: usize,
    (left, top, height, right): (f32, f32, f32, f32),
    chosen: bool,
    can: Repair,
) {
    let k = pen.scale;
    let look = pen.look;
    pen.fill(left, top, right - left, height, look.paper);
    let (x, right) = (left + GUTTER * k, right - MARGIN * k);
    let (large, size, small) = (text(34., k), text(18., k), text(15., k));
    let ink = look.on_paper;
    let y = top + large * 1.6;
    let title = Type::voice(large, ink).strong();
    pen.words(trouble.sort.title(), x, y, right - x, title);
    let loses = trouble.sort.loses().filter(|_| can == Repair::Ready);
    let (words, kind) = match loses {
        Some(loses) => (loses.into(), Type::voice(size, ink).strong()),
        None => (trouble.words(works), Type::voice(size, look.on_paper_mid)),
    };
    let room = (right - x).min(760. * k);
    pen.paragraph(&words, x, y + size * 2., room, 4, kind);
    if matches!(can, Repair::None | Repair::Unread) {
        return;
    }
    let inks = super::caps::CapInks {
        key: ink,
        words: look.on_paper_mid,
    };
    let base = top + height - small * 1.5;
    let repair = trouble.sort.repair();
    let guarded = trouble.sort.is_guarded();
    let key = if guarded { Key::Right } else { Key::Enter };
    let then = format!("leave the chosen work, then {}: {repair}", key.sign());
    if can == Repair::Ready {
        let keys = [(Key::Enter, "do it"), (Key::Left, "take it back")];
        pen.caps(&keys, x, base, right, inks);
        return;
    }
    let keys = match chosen {
        true => [(Key::Escape, &*then)],
        false => [(key, repair)],
    };
    pen.caps(&keys, x, base, right, inks);
}

/// Those whose paper is not in sight: one line under the headline.
pub fn line(pen: &mut Pen, troubles: &[&Trouble], leads_there: bool) {
    let k = pen.scale;
    let size = text(15., k);
    let base = 58. * k + size * 1.62;
    let red = pen.look.red;
    let kind = Type::voice(size, red).strong();
    let mut x = MARGIN * k;
    for trouble in troubles {
        pen.cross(x + 5. * k, base - size * 0.32, 4. * k, red);
        let words = format!("{}.", trouble.sort.title());
        x += 16. * k;
        x += pen.words(&words, x, base, f32::INFINITY, kind) + 30. * k;
    }
    if leads_there {
        let inks = super::caps::CapInks {
            key: pen.look.ink,
            words: pen.look.mid,
        };
        pen.cap(Key::Escape, "to repair it", x, base, inks);
    }
}

/// "GitHub is away. Seven work on."
pub fn headline(trouble: &Trouble, works: usize, asking: Option<String>) -> [String; 3] {
    let last = String::new();
    if !trouble.sort.lets_work() {
        return ["ork needs you.".into(), "Everything waits.".into(), last];
    }
    let on = match works {
        0 => "Nothing at work.".into(),
        1 => "One works on.".into(),
        n => format!("{} work on.", say::number(n)),
    };
    let away = "GitHub is away.".to_owned();
    match asking {
        Some(need) => [need, format!("{away} {on}"), last],
        None => [away, on, last],
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_says_what_stops_and_what_goes_on() {
        let trouble = |sort| Trouble {
            sort,
            from: 0.,
            why: "Why.".into(),
        };
        let login = trouble(Sort::Login);
        assert!(
            login
                .words(1)
                .ends_with("where it was. Nothing is lost. After the login it goes on by itself.")
        );
        assert!(login.words(7).starts_with("Why. Seven works stopped"));
        assert_eq!(headline(&login, 7, None)[1], "Everything waits.");
        let net = trouble(Sort::Net);
        assert!(net.words(1).contains("One work goes on, but"));
        assert_eq!(
            headline(&net, 7, None)[..2],
            ["GitHub is away.", "Seven work on."]
        );
        let asked = headline(&net, 7, Some("One needs you.".into()));
        assert_eq!(asked[1], "GitHub is away. Seven work on.");
    }
    fn day() -> Day {
        crate::wire::day(crate::wire::tests::DAY).unwrap()
    }

    #[test]
    fn a_trouble_keeps_the_time_when_it_was_seen_first() {
        let mut day = day();
        assert_eq!(all(&day, None, &[]), []);
        day.health.runner = false;
        let first = all(&day, None, &[]);
        assert_eq!((first[0].sort, first[0].from), (Sort::Ork, day.now));
        day.now += 60.;
        assert_eq!(all(&day, None, &first), first);
    }

    #[test]
    fn what_only_setup_knows_comes_from_there_and_the_worst_is_first() {
        let mut machine = crate::machine::tests::done();
        assert_eq!(all(&day(), Some(&machine), &[]), []);
        machine.github.login = false;
        machine.token.refused = true;
        let sorts: Vec<Sort> = all(&day(), Some(&machine), &[])
            .iter()
            .map(|t| t.sort)
            .collect();
        assert_eq!(sorts, [Sort::Login, Sort::Net]);
    }

    #[test]
    fn short_of_room_is_a_trouble_only_when_nothing_runs_for_long() {
        let mut day = day();
        let lack = crate::lack::Lack {
            room: Room::Disk,
            needs: 20.,
            free: 9.,
        };
        let held = Held {
            cause: Cause::Room(lack),
            is_last_look: true,
            since: Some(day.now - 400.),
        };
        for work in &mut day.works {
            if work.state == State::Queued {
                work.held = Some(held.clone());
            }
        }
        assert_eq!(all(&day, None, &[]), [], "one still runs");
        assert!(!points_at_one(&day));
        day.works.retain(|w| w.state != State::Running);
        let found = all(&day, None, &[]);
        assert_eq!((found[0].sort, found[0].from), (Sort::Disk, day.now - 400.));
        assert!(
            found[0]
                .why
                .starts_with("Only 9 GB are free, and ork needs 20 GB")
        );
        assert!(points_at_one(&day));
    }

    #[test]
    fn claude_is_away_when_every_work_waits_for_it() {
        let mut day = day();
        day.works.retain(|w| w.state == State::Running);
        assert!(!day.works.is_empty());
        for work in &mut day.works {
            let last = work.spans.last_mut().unwrap();
            (last.kind, last.why) = (Kind::Provider, Some("until 14:20".into()));
        }
        let found = all(&day, None, &[]);
        assert_eq!(found[0].sort, Sort::Claude);
        assert!(
            found[0]
                .words(1)
                .starts_with("It takes no more work until 14:20. One work stopped")
        );
    }
}
