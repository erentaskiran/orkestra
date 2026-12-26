//! What the feed says, as works made of units, stages, deeds and lines of code. It answers for any
//! time, also a past one, and takes new events at its end. No word about drawing.
use std::collections::HashMap;
use std::sync::Arc;

use super::ask::Ask;
use super::change::Row;
use super::event::Event;
use super::past::{Past, cost};
use super::source::{Line, LineId, NEVER, Origin, Source};
use crate::model::{Finding, Kind, Record, Span};

pub type Time = f64;

/// What a line has survived. Each step says all that the ones before it say.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Proof {
    Written,
    /// The agent says that its tests passed.
    Tried,
    /// ork ran the tests itself.
    Checked,
    Reviewed,
    Merged,
}

impl Hit {
    /// The second agent found a bug.
    pub fn is_found(&self) -> bool {
        matches!(self.blow, Blow::SentBack(Stage::Review))
    }
}

impl Proof {
    pub const ALL: [Self; 5] = [
        Self::Written,
        Self::Tried,
        Self::Checked,
        Self::Reviewed,
        Self::Merged,
    ];
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Stage {
    Plan,
    Attack,
    Build,
    Check,
    Review,
    Merge,
}

impl Stage {
    /// None for the small steps between, which belong to the stage around them.
    fn of(role: &str) -> Option<Self> {
        Some(match role {
            "start" | "brief" | "red" => Self::Plan,
            "challenge" | "contract" => Self::Attack,
            "green" => Self::Build,
            "verify" => Self::Check,
            "review" | "proofs" | "acceptance" | "claim_verify" => Self::Review,
            "land" | "trial" | "sync" | "distill" => Self::Merge,
            _ => return None,
        })
    }
}

/// One stay in a stage. A work that is sent back enters an earlier stage again.
#[derive(Clone, Debug)]
pub struct Leg {
    pub stage: Stage,
    pub start: Time,
    pub end: Time,
}

impl Leg {
    /// Without the live events the stays of the snapshot are all that is known.
    fn of(span: &Span) -> Option<Self> {
        let stage = match span.kind {
            Kind::Plan => Stage::Plan,
            Kind::Build => Stage::Build,
            Kind::Check => Stage::Check,
            Kind::Review => Stage::Review,
            Kind::Merge | Kind::Ci => Stage::Merge,
            _ => return None,
        };
        Some(Self {
            stage,
            start: span.start,
            end: span.end.unwrap_or(NEVER),
        })
    }
}

#[derive(Clone, Debug)]
pub struct Unit {
    name: String,
    pub role: String,
    pub start: Time,
    pub end: Time,
    /// ork saw a test fail in it.
    red: bool,
    /// ork saw tests run in it.
    ran: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Deed {
    Read,
    Edit,
    Run,
    Other,
}

/// Something the agent does, from its call to its answer.
#[derive(Clone, Debug)]
pub struct Act {
    pub deed: Deed,
    pub what: Arc<str>,
    pub start: Time,
    pub end: Time,
    /// How many tests ran in it, and how many of them failed.
    pub tests: Option<(u32, u32)>,
    id: String,
}

impl Act {
    /// Its words are what was typed into a shell.
    pub fn is_command(&self) -> bool {
        self.deed == Deed::Run
    }

    pub fn runs_tests(&self) -> bool {
        self.deed == Deed::Run && (self.tests.is_some() || self.what.contains("test"))
    }
}

/// From `covers` back, every line has this proof since `at`.
#[derive(Clone, Copy, Debug)]
struct Passed {
    covers: Time,
    at: Time,
}

/// Something was found to be wrong.
#[derive(Clone, Debug)]
pub struct Hit {
    pub at: Time,
    pub blow: Blow,
    /// The lines that it names. Empty when the feed does not say which.
    pub lines: Vec<LineId>,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Blow {
    Tests { bad: u32, ran: u32 },
    SentBack(Stage),
}

#[derive(Clone, Copy, Debug)]
struct Break {
    line: LineId,
    from: Time,
    to: Time,
}

/// What the feed does not have and `ork snapshot` does.
#[derive(Clone, Default, Debug, PartialEq)]
pub struct Facts {
    pub title: String,
    pub job: Option<String>,
    pub issue: Option<u32>,
    /// When ork moved it last. An answer names it, so that it reaches no later question.
    pub since: Option<i64>,
    pub ended: Option<Time>,
    pub merged: bool,
    /// Somebody ended it on purpose.
    pub cancelled: bool,
    pub pull: Option<u32>,
    /// What its present step is for, as ork names it.
    pub role: Option<String>,
    /// Whether ork would end that step for a stop now.
    pub can_end: Option<bool>,
    /// ork begins no other step of it.
    pub paused: bool,
    /// Its place in the queue while it has not begun, and why ork holds it back.
    pub queued: Option<usize>,
    pub held: Option<String>,
    /// Its stays in the stages and what it waited for, with what they cost.
    pub spans: Vec<Span>,
    /// What it asked the user, the oldest first.
    pub asks: Vec<Ask>,
    /// Why it ended without a merge.
    pub ending: Option<Ending>,
    /// A later work has begun on the same issue.
    pub again: bool,
    /// Where reviews found something: when, in which file and line.
    pub findings: Vec<Finding>,
}

/// Why a work ended without a merge.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Ending {
    pub why: String,
    /// The tests that failed at its end.
    pub red: Vec<String>,
    /// How many more of them have no name here.
    pub red_more: u32,
}

/// Where the line stands in which a review found a bug: the place of that in the findings, and the line.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Bug {
    pub finding: usize,
    pub line: LineId,
}

/// Lines that ork has taken out as one, to see which tests fail without them.
#[derive(Clone, Debug, PartialEq)]
pub struct Piece {
    pub lines: Vec<LineId>,
    pub fails: Vec<String>,
}

pub struct Work {
    pub id: u32,
    pub facts: Facts,
    pub units: Vec<Unit>,
    pub legs: Vec<Leg>,
    pub acts: Vec<Act>,
    pub hits: Vec<Hit>,
    /// What the agents said.
    pub said: Vec<(Time, Arc<str>)>,
    pub sources: Vec<Source>,
    /// The order in which the files are read, from top to bottom.
    reading: Vec<usize>,
    pub lines: Vec<Line>,
    let_in: Vec<LineId>,
    /// Grows with every change, so that a picture of the work knows when it is old.
    pub edition: u64,
    passed: [Vec<Passed>; 5],
    /// What ork has kept of it, and its whole change with the lines that are known.
    pub record: Option<Arc<Record>>,
    pub(super) whole: Option<Vec<Row>>,
    /// The edition for which that was done.
    fitted: Option<u64>,
    /// Those of which ork has tried whether a test holds them.
    pub pieces: Vec<Piece>,
    pub bugs: Vec<Bug>,
    breaks: Vec<Break>,
    tests: HashMap<String, Vec<LineId>>,
    /// The start of the last review that nothing has answered yet.
    in_review: Option<Time>,
    /// The start and the end of the last check, while nobody knows how it went.
    in_check: Option<(Time, Time)>,
}

/// The lines of a work that stand at one time, from top to bottom.
pub struct Code {
    pub lines: Vec<LineId>,
    /// Up to which birth a line has each proof.
    covers: [Time; 5],
}

#[derive(Default)]
pub struct Model {
    pub works: Vec<Work>,
    pub past: Past,
}

impl Model {
    pub fn work(&mut self, id: u32) -> &mut Work {
        let place = match self.works.binary_search_by_key(&id, |w| w.id) {
            Ok(place) => place,
            Err(place) => {
                self.works.insert(place, Work::new(id));
                place
            }
        };
        &mut self.works[place]
    }

    pub fn forget(&mut self, id: u32) {
        self.works.retain(|w| w.id != id);
    }

    /// Lets go of the works that are over since long. The opened one stays, and one that was not merged
    /// keeps its facts while it `waits` for what the user chooses.
    pub fn forget_old(&mut self, now: Time, opened: Option<u32>, waits: impl Fn(&Work) -> bool) {
        let old = |w: &Work| w.facts.ended.is_some_and(|end| end < now - KEPT);
        self.works.retain_mut(|work| {
            if !old(work) || opened == Some(work.id) {
                return true;
            }
            let stays = !work.facts.merged && waits(work);
            if stays && !work.units.is_empty() {
                let facts = std::mem::take(&mut work.facts);
                *work = Work::new(work.id);
                work.tell(facts);
            }
            stays
        });
    }

    /// A work that was forgotten comes back as ork still knows it.
    pub fn bring_back(&mut self, id: u32) {
        if self.find(id).is_none()
            && let Some(facts) = self.past.over.get(&id).cloned()
        {
            self.work(id).tell(facts);
        }
    }

    /// Puts a whole past into a work of which only the facts are known.
    pub fn fill(&mut self, past: Work) {
        let Ok(place) = self.works.binary_search_by_key(&past.id, |w| w.id) else {
            return;
        };
        let work = &mut self.works[place];
        if !work.units.is_empty() || past.units.is_empty() {
            return;
        }
        let before = std::mem::replace(work, past);
        work.edition += before.edition + 1;
        work.record = before.record;
        work.tell(before.facts);
    }

    pub fn find(&self, id: u32) -> Option<&Work> {
        let place = self.works.binary_search_by_key(&id, |w| w.id).ok()?;
        Some(&self.works[place])
    }

    /// Adds one event. Those of one unit have to come in their order.
    pub fn take(&mut self, event: Event) {
        let Some(id) = work_of(&event.unit) else {
            return;
        };
        self.work(id).take(event);
    }

    pub fn span(&self) -> Option<(Time, Time)> {
        let start = self.works.iter().filter_map(Work::start);
        let start = start.min_by(f64::total_cmp)?;
        let end = self.works.iter().map(Work::last).max_by(f64::total_cmp)?;
        Some((start, end))
    }
}

/// So long the window keeps every line of a work that is over, for a look back.
const KEPT: Time = 24. * 3600.;

/// `L391/u20` is work 391.
fn work_of(unit: &str) -> Option<u32> {
    let (work, _) = unit.strip_prefix('L')?.split_once('/')?;
    work.parse().ok()
}

impl Work {
    /// Without lines: when the code was begun and came through each stage since the last repair, from the
    /// stays of the snapshot. None while there is no code or the events may still tell more.
    pub fn climb_by_stage(&self, at: Time) -> Option<[Time; 5]> {
        let spans = &self.facts.spans;
        let builds = |s: &Span| s.kind == Kind::Build && s.start <= at;
        let over = self.facts.ended.is_some();
        let has_lines = !self.lines.is_empty() || !over && !self.units.is_empty();
        let first = spans.iter().find(|s| builds(s)).filter(|_| !has_lines)?;
        let last = spans.iter().rposition(builds)?;
        let mut climb = [first.start, NEVER, NEVER, NEVER, NEVER];
        for span in &spans[last + 1..] {
            let proof = match span.kind {
                Kind::Check => Proof::Checked,
                Kind::Review => Proof::Reviewed,
                _ => continue,
            };
            if let Some(end) = span.end.filter(|end| !span.failed && *end <= at) {
                climb[proof as usize] = end;
            }
        }
        if let Some(end) = self.facts.ended.filter(|_| self.merged(at)) {
            climb[Proof::Merged as usize] = end;
        }
        Some(climb)
    }

    /// Its whole past from the events, without the facts.
    pub fn of_events(id: u32, events: Vec<Event>) -> Self {
        let mut work = Self::new(id);
        events.into_iter().for_each(|event| work.take(event));
        work
    }

    fn new(id: u32) -> Self {
        Self {
            id,
            facts: Facts::default(),
            units: Vec::new(),
            legs: Vec::new(),
            acts: Vec::new(),
            hits: Vec::new(),
            said: Vec::new(),
            sources: Vec::new(),
            reading: Vec::new(),
            lines: Vec::new(),
            let_in: Vec::new(),
            edition: 0,
            passed: Default::default(),
            record: None,
            whole: None,
            fitted: None,
            pieces: Vec::new(),
            bugs: Vec::new(),
            breaks: Vec::new(),
            tests: HashMap::new(),
            in_review: None,
            in_check: None,
        }
    }

    pub fn start(&self) -> Option<Time> {
        let waits = |s: &&Span| s.kind == Kind::Queue;
        let span = || self.facts.spans.iter().find(|s| !waits(s));
        let unit = self.units.first().map(|u| u.start);
        unit.or_else(|| span().map(|s| s.start))
    }

    /// The last time that the feed knows of.
    pub fn last(&self) -> Time {
        let unit = self.units.last();
        let unit = unit.map_or(0., |u| if u.end < NEVER { u.end } else { u.start });
        let act = self.acts.last().map_or(0., |a| a.start);
        let span = self.facts.spans.last().map_or(0., |s| s.start);
        unit.max(act).max(span).max(self.facts.ended.unwrap_or(0.))
    }

    pub fn runs(&self, at: Time) -> bool {
        self.start().is_some_and(|start| start <= at) && self.facts.ended.is_none_or(|end| at < end)
    }

    pub fn merged(&self, at: Time) -> bool {
        self.facts.merged && self.facts.ended.is_some_and(|end| end <= at)
    }

    /// It is over, and nothing of it was merged.
    pub fn failed(&self, at: Time) -> bool {
        !self.facts.merged && self.facts.ended.is_some_and(|end| end <= at)
    }

    /// Its pieces as they are read: first those that no test needs, each group from top to bottom.
    pub fn in_order(&self) -> Vec<&Piece> {
        let lines = self.files().flat_map(|s| &s.order);
        let places: HashMap<LineId, usize> = lines.enumerate().map(|(i, id)| (*id, i)).collect();
        let mut pieces: Vec<&Piece> = self.pieces.iter().collect();
        pieces.sort_by_key(|p| (!p.fails.is_empty(), places.get(&p.lines[0])));
        pieces
    }

    /// The files in their order, from top to bottom.
    pub fn files(&self) -> impl Iterator<Item = &Source> {
        self.reading.iter().map(|i| &self.sources[*i])
    }

    pub fn span(&self, at: Time) -> Option<&Span> {
        last_before(&self.facts.spans, at, |s| s.start)
    }

    pub fn usd(&self, at: Time) -> f64 {
        cost(&self.facts.spans, Time::NEG_INFINITY, at)
    }

    pub fn unit(&self, at: Time) -> Option<&Unit> {
        last_before(&self.units, at, |u| u.start)
    }

    pub fn act(&self, at: Time) -> Option<&Act> {
        last_before(&self.acts, at, |a| a.start)
    }

    /// When ork or the reviewer judged it, and when it was merged.
    pub fn decisions(&self) -> impl Iterator<Item = Time> + '_ {
        let checked = self.passed[Proof::Checked as usize].iter().map(|p| p.at);
        let hits = self.hits.iter().map(|h| h.at);
        checked.chain(hits).chain(self.facts.ended)
    }

    /// Whether a test runs right now, of the agent or of ork.
    pub fn is_tested(&self, at: Time) -> bool {
        let checks = |s: &Span| s.kind == Kind::Check && s.end.is_none_or(|end| at < end);
        self.act(at).is_some_and(|a| a.runs_tests() && at < a.end)
            || self.span(at).is_some_and(checks)
    }

    pub fn tell(&mut self, facts: Facts) {
        if facts == self.facts {
            return self.point_out();
        }
        if let (true, Some(at)) = (facts.merged, facts.ended) {
            self.prove(Proof::Merged, at, at);
        }
        self.facts = facts;
        if self.units.is_empty() {
            self.legs = self.facts.spans.iter().filter_map(Leg::of).collect();
        }
        self.point_out();
        self.edition += 1;
    }

    /// The code as it stood at a time.
    pub fn code(&self, at: Time) -> Code {
        let standing = |id: &LineId| self.lines[*id as usize].stands(at);
        let order = self.reading.iter().flat_map(|i| &self.sources[*i].order);
        let mut covers = [Time::NEG_INFINITY; 5];
        covers[0] = Time::INFINITY;
        for (cover, step) in covers.iter_mut().zip(&self.passed).skip(1) {
            if let Some(last) = last_before(step, at, |p| p.at) {
                *cover = last.covers;
            }
        }
        Code {
            lines: order.copied().filter(standing).collect(),
            covers,
        }
    }

    /// The next time after `at` at which a line, its proof or its trouble changes.
    pub fn next_change(&self, at: Time) -> Time {
        let lines = self.lines.iter().flat_map(|l| [l.born, l.died]);
        let passed = self.passed.iter().flatten().map(|p| p.at);
        let breaks = self.breaks.iter().flat_map(|b| [b.from, b.to]);
        let times = lines.chain(passed).chain(breaks);
        times.filter(|t| *t > at).fold(NEVER, Time::min)
    }

    /// All lines that were ever there until `at`, also the dead ones, from top to bottom.
    /// With the place of their file.
    pub fn grown(&self, at: Time) -> impl Iterator<Item = (usize, LineId)> + '_ {
        let lines = |n: &usize| {
            let n = *n;
            self.sources[n].order.iter().map(move |id| (n, *id))
        };
        let all = self.reading.iter().flat_map(lines);
        all.filter(move |(_, id)| self.lines[*id as usize].born <= at)
    }

    pub fn proof(&self, code: &Code, id: LineId) -> Proof {
        let line = &self.lines[id as usize];
        let mut proof = Proof::Written;
        for step in &Proof::ALL[1..] {
            if line.born <= code.covers[*step as usize] {
                proof = *step;
            }
        }
        if line.held { proof } else { Proof::Written }
    }

    /// When a line got each proof. NEVER for those that it does not have.
    pub fn climb(&self, id: LineId) -> [Time; 5] {
        let line = &self.lines[id as usize];
        let mut times = [NEVER; 5];
        times[0] = line.born;
        for proof in Proof::ALL[1..].iter().filter(|_| line.held) {
            let step = &self.passed[*proof as usize];
            let first = step.partition_point(|p| p.covers < line.born);
            if let Some(passed) = step.get(first).filter(|p| p.at < line.died) {
                times[*proof as usize] = passed.at;
            }
        }
        times
    }

    /// Code of the work itself, not what stood there before or came from somewhere unknown.
    pub fn own(&self, id: LineId) -> bool {
        self.lines[id as usize].origin == Origin::Written
    }

    /// The lines of some tests, each from its name to the next one.
    pub fn lines_of_tests(&self, names: &[String], at: Time) -> Vec<LineId> {
        let mut lines = Vec::new();
        let mut inside = None;
        for (source, id) in self.grown(at) {
            let line = &self.lines[id as usize];
            let begins = line.text.trim_start();
            if let Some(name) = test_name(&line.text) {
                inside = names.iter().any(|n| n == name).then_some(source);
            } else if ["def ", "class ", "@"]
                .iter()
                .any(|w| begins.starts_with(w))
            {
                inside = None;
            }
            if inside == Some(source) && line.stands(at) {
                lines.push(id);
            }
        }
        lines
    }

    pub fn broken(&self, at: Time) -> impl Iterator<Item = LineId> + '_ {
        let open = self
            .breaks
            .iter()
            .filter(move |b| b.from <= at && at < b.to);
        open.map(|b| b.line)
    }
}

/// The last item that began before or at a time. The items are in the order of their times.
fn last_before<T>(items: &[T], at: Time, start: impl Fn(&T) -> Time) -> Option<&T> {
    let end = items.partition_point(|item| start(item) <= at);
    end.checked_sub(1).map(|i| &items[i])
}

mod fit;
mod take;
pub use take::test_name;
#[cfg(test)]
mod tests;
