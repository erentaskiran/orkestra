//! What the window shows, without a word about how ork writes it down. `wire` fills it.

use crate::lack::Held;

/// Seconds since 1970. A fraction only matters for drawing.
pub type Time = f64;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Plan,
    Build,
    Check,
    Review,
    Merge,
    You,
    Paused,
    Ci,
    Place,
    Provider,
    Queue,
    Other,
}

impl Kind {
    pub const STAGES: [Kind; 5] = [
        Kind::Plan,
        Kind::Build,
        Kind::Check,
        Kind::Review,
        Kind::Merge,
    ];

    pub const WAITS: [Kind; 7] = [
        Kind::You,
        Kind::Paused,
        Kind::Ci,
        Kind::Place,
        Kind::Provider,
        Kind::Queue,
        Kind::Other,
    ];

    pub fn is_stage(self) -> bool {
        Self::STAGES.contains(&self)
    }

    /// Names a wait by what ork noted for it. That is no proof that nothing else held it up.
    pub fn name(self) -> &'static str {
        match self {
            Kind::Plan => "Plan",
            Kind::Build => "Build",
            Kind::Check => "Check",
            Kind::Review => "Review",
            Kind::Merge => "Merge",
            Kind::You => "You",
            Kind::Paused => "Paused",
            Kind::Ci => "CI",
            Kind::Place => "Room to run",
            Kind::Provider => "AI provider",
            Kind::Queue => "Queue",
            Kind::Other => "Not known",
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Span {
    pub kind: Kind,
    pub round: u32,
    pub start: Time,
    pub end: Option<Time>,
    pub usd: f64,
    pub failed: bool,
    pub why: Option<String>,
}

impl Span {
    pub fn until(&self, now: Time) -> Time {
        self.end.unwrap_or(now).max(self.start)
    }

    pub fn length(&self, now: Time) -> Time {
        self.until(now) - self.start
    }

    pub fn title(&self) -> String {
        match self.round {
            0 | 1 => self.kind.name().to_string(),
            n => format!("{} {n}", self.kind.name()),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum State {
    Queued,
    Running,
    Waiting,
    Parked,
    Paused,
    Done,
    Cancelled,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    You,
    Running,
    Queued,
    Paused,
    Finished,
}

impl Group {
    pub const ALL: [Group; 5] = [
        Group::You,
        Group::Running,
        Group::Queued,
        Group::Paused,
        Group::Finished,
    ];
}

/// Why a work stands still until a person says something.
#[derive(Clone, Debug, PartialEq)]
pub struct Stop {
    pub asks: bool,
    /// The reason in plain words, for a line in the list.
    pub brief: String,
    /// The same as a sentence.
    pub words: String,
    pub detail: String,
    pub questions: Vec<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    pub role: String,
    pub model: Option<String>,
    pub since: Time,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Work {
    pub id: u32,
    pub repo: String,
    pub title: String,
    pub issue: Option<u32>,
    pub issue_url: Option<String>,
    pub pull: Option<u32>,
    pub pull_url: Option<String>,
    pub state: State,
    pub step: Option<Step>,
    pub created: Time,
    pub ended: Option<Time>,
    /// The moment ork last moved this work. An answer carries it, so that it cannot reach a later
    /// question.
    pub since: Option<i64>,
    pub usd: f64,
    pub wait: Option<String>,
    /// Why ork does not begin its next step, or its first.
    pub held: Option<Held>,
    pub stop: Option<Stop>,
    pub spans: Vec<Span>,
}

/// Times of ork have whole minutes, so a shorter time between two steps is only their rounding.
const TOO_SHORT: Time = 60.;

impl Work {
    /// The spans that mean something to a reader: no moment between two steps.
    pub fn told_spans(&self, now: Time) -> impl DoubleEndedIterator<Item = &Span> {
        let end = self.end(now);
        let told = move |s: &&Span| s.kind != Kind::Other || s.length(end) >= TOO_SHORT;
        self.spans.iter().filter(told)
    }

    pub fn group(&self) -> Group {
        match self.state {
            State::Parked => Group::You,
            State::Running | State::Waiting => Group::Running,
            State::Queued => Group::Queued,
            State::Paused => Group::Paused,
            State::Done | State::Cancelled => Group::Finished,
        }
    }

    pub fn end(&self, now: Time) -> Time {
        self.ended.unwrap_or(now).max(self.created)
    }

    pub fn length(&self, now: Time) -> Time {
        self.end(now) - self.created
    }

    pub fn last(&self) -> Option<&Span> {
        self.spans.last()
    }

    /// How long it has stood or run in what it does now.
    pub fn at_it(&self, now: Time) -> Time {
        self.last()
            .map_or(self.length(now), |s| s.length(self.end(now)))
    }

    /// Whether ork has held it back for so long that somebody should know.
    pub fn is_starved(&self, now: Time) -> bool {
        self.held.as_ref().is_some_and(|h| h.is_long(now))
    }

    /// Since when it stands still for the user. None while a step that began before still runs.
    pub fn rests_since(&self) -> Option<Time> {
        let last = self.last().filter(|s| s.end.is_none())?;
        matches!(last.kind, Kind::You | Kind::Paused).then_some(last.start)
    }

    pub fn time_in(&self, kind: Kind, now: Time) -> Time {
        let same = self.spans.iter().filter(|s| s.kind == kind);
        same.map(|s| s.length(self.end(now))).sum()
    }

    pub fn cost_in(&self, kind: Kind) -> f64 {
        let same = self.spans.iter().filter(|s| s.kind == kind);
        same.map(|s| s.usd).sum()
    }

    pub fn rounds(&self, kind: Kind) -> u32 {
        let same = self.spans.iter().filter(|s| s.kind == kind);
        same.map(|s| s.round.max(1)).max().unwrap_or(0)
    }

    /// Whether the last stage before the stop ended red.
    pub fn stopped_red(&self) -> bool {
        let stage = self.spans.iter().rev().find(|s| s.kind.is_stage());
        self.state == State::Parked && stage.is_some_and(|s| s.failed)
    }
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Health {
    pub runner: bool,
    pub failed_checks: Vec<String>,
    pub drain: bool,
    pub notify_fails: bool,
}

/// What the machine has to have free before ork begins a step, in GB. None where
/// there is no limit, or ork gives no number: then there is nothing to say.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Least {
    pub memory: Option<f64>,
    pub disk: Option<f64>,
}

/// Everything ork said in one answer.
#[derive(Clone, Debug, PartialEq)]
pub struct Day {
    pub now: Time,
    pub version: Option<String>,
    pub health: Health,
    pub parallel: Option<u32>,
    pub daily_usd: Option<f64>,
    /// None for an ork that does not say it.
    pub least: Option<Least>,
    pub today_usd: f64,
    /// Spent on each of the last days, the oldest first, today last.
    pub spend: Vec<f64>,
    pub works: Vec<Work>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Unit {
    pub started: Time,
    pub ended: Option<Time>,
    pub error: Option<String>,
}

/// What is only read for the chosen work.
#[derive(Clone, Debug, PartialEq)]
pub struct Detail {
    pub id: u32,
    pub units: Vec<Unit>,
    /// What the user told ork about this work, the oldest first.
    pub told: Vec<String>,
    pub request: String,
}

impl Detail {
    /// What the last step of `span` said when it ended red.
    pub fn error_in(&self, span: &Span) -> Option<&str> {
        let inside = |u: &&Unit| {
            u.started >= span.start && u.ended.is_some_and(|e| span.end.is_none_or(|s| e <= s))
        };
        let last = self.units.iter().rev().find(inside)?;
        last.error.as_deref()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::{self, tests::DAY};

    #[test]
    fn a_moment_between_two_steps_is_not_told() {
        let day = wire::day(DAY).unwrap();
        let mut work = day.works.into_iter().find(|w| w.id == 388).unwrap();
        let last = work.spans.last_mut().unwrap();
        last.end = Some(last.start + 600.);
        let (from, mut short) = (last.start + 600., last.clone());
        (short.kind, short.start, short.end) = (Kind::Other, from, None);
        work.spans.push(short);
        let all = work.spans.len();
        assert_eq!(work.told_spans(from + 30.).count(), all - 1);
        assert_eq!(work.told_spans(from + 90.).count(), all);
    }
}
