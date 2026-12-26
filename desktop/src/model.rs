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
    /// For each question the answers that the agent sees. None for an open one.
    pub choices: Vec<Option<Choice>>,
    /// What it needs to go on, as far as ork can say it as data.
    pub wants: Vec<Want>,
    /// The words of the command that lets in all of it.
    pub command: Option<Vec<String>>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Choice {
    pub answers: Vec<Answer>,
    /// The place of the answer that the agent would take, and why.
    pub advised: Option<usize>,
    pub why: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Answer {
    pub text: String,
    /// What this way costs or loses.
    pub cost: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Thing {
    File(String),
    /// So many dollars in all.
    Usd(f64),
    /// Another limit, and the value that it would need.
    Limit(String, Option<f64>),
}

impl Thing {
    pub fn file(&self) -> Option<&str> {
        match self {
            Self::File(path) => Some(path),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum May {
    Allow,
    Never,
    Already,
    Unknown,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Want {
    pub thing: Thing,
    pub may: May,
    /// Only the agent says that it needs this.
    pub claimed: bool,
    pub change: Option<Change>,
}

/// The very lines that a work wants to change in a file, and the command that lets in only these.
#[derive(Clone, Debug, PartialEq)]
pub struct Change {
    pub before: Vec<String>,
    pub after: Vec<String>,
    pub command: Vec<String>,
}

/// What a review found, with its line where the reviewer named one.
#[derive(Clone, Debug, PartialEq)]
pub struct Finding {
    pub at: Time,
    pub text: String,
    pub place: Option<(String, u32)>,
    /// When a review no longer found it. None while it is open, or when ork cannot tell.
    pub repaired: Option<Time>,
}

/// What a work changed and what proves it, as far as ork has kept it.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Record {
    /// The changed files with their new and lost lines. None for one without lines, as a picture.
    pub files: Vec<(String, Option<(u32, u32)>)>,
    /// What ork saw failing before the change and passing after it.
    pub failed_before: Vec<Before>,
    pub tests: Option<Runs>,
    /// The checks of the forge at the merge, by name, and whether they passed.
    pub checks: Vec<(String, bool)>,
    /// How many bugs the reviews found, and whether a later one passed.
    pub found: usize,
    pub passed_later: bool,
    /// The change as git writes it, and how many bytes ork has left out at its end.
    pub patch: Option<String>,
    pub missing: u64,
    pub pieces: Vec<Tried>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Before {
    Test,
    Command(String),
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Runs {
    pub passed: u32,
    pub failed: u32,
}

/// A piece of the change that ork has taken out alone, to see which tests fail without it.
#[derive(Clone, Debug, PartialEq)]
pub struct Tried {
    pub file: String,
    /// Its first and last line in the merged file.
    pub lines: (u32, u32),
    pub held: bool,
    pub tests: Vec<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    pub role: String,
    pub model: Option<String>,
    pub since: Time,
    /// Whether ork ends it when its work is to stop now. An older ork does not say.
    pub can_end: Option<bool>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Work {
    pub id: u32,
    pub job: Option<String>,
    pub repo: String,
    pub title: String,
    /// The same in a few words, for a list.
    pub short: Option<String>,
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
    /// Why it stopped or ended without a merge, in one sentence.
    pub ended_why: Option<String>,
    /// The tests that failed when ork ran them last.
    pub failing: Vec<String>,
    /// How many more of them ork does not name.
    pub failing_more: u32,
    pub findings: Vec<Finding>,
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

    pub fn end(&self, now: Time) -> Time {
        self.ended.unwrap_or(now).max(self.created)
    }

    /// Whether ork has held it back for so long that somebody should know.
    pub fn is_starved(&self, now: Time) -> bool {
        self.held.as_ref().is_some_and(|h| h.is_long(now))
    }
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Health {
    pub runner: bool,
    pub failed_checks: Vec<String>,
    pub drain: bool,
    pub paused: Option<Pause>,
    pub notify_fails: bool,
}

/// All works stop after their step, or `now`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Pause {
    pub since: Time,
    pub now: bool,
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
