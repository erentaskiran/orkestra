/// Minutes since midnight. Every time in the study uses it.
pub type Minute = f64;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Plan,
    Build,
    Check,
    Review,
    Merge,
    You,
    Ci,
    Slot,
}

impl Kind {
    pub const STAGES: [Kind; 5] = [
        Kind::Plan,
        Kind::Build,
        Kind::Check,
        Kind::Review,
        Kind::Merge,
    ];

    pub fn is_stage(self) -> bool {
        Self::STAGES.contains(&self)
    }

    pub fn name(self) -> &'static str {
        match self {
            Kind::Plan => "Plan",
            Kind::Build => "Build",
            Kind::Check => "Check",
            Kind::Review => "Review",
            Kind::Merge => "Merge",
            Kind::You => "Waiting for you",
            Kind::Ci => "Waiting for CI",
            Kind::Slot => "Waiting for its turn",
        }
    }

    fn rate(self) -> f64 {
        match self {
            Kind::Plan => 0.062,
            Kind::Build => 0.094,
            Kind::Review => 0.081,
            _ => 0.,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Note {
    pub after: Minute,
    pub text: &'static str,
}

#[derive(Clone)]
pub struct Span {
    pub kind: Kind,
    pub start: Minute,
    pub end: Option<Minute>,
    pub round: usize,
    pub failed: bool,
    pub notes: Vec<Note>,
}

impl Span {
    pub fn until(&self, now: Minute) -> Minute {
        self.end.unwrap_or(now)
    }

    pub fn length(&self, now: Minute) -> Minute {
        (self.until(now) - self.start).max(0.)
    }

    pub fn cost(&self, now: Minute) -> f64 {
        self.length(now) * self.kind.rate()
    }
}

#[derive(Clone)]
pub struct Choice {
    pub label: &'static str,
    pub effect: &'static str,
}

#[derive(Clone)]
pub struct Question {
    pub ask: &'static str,
    pub why: &'static str,
    pub choices: Vec<Choice>,
    pub hint: &'static str,
}

#[derive(Clone)]
pub struct FileChange {
    pub path: &'static str,
    pub added: u32,
    pub removed: u32,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    You,
    Running,
    Queued,
    Finished,
}

impl Group {
    pub const ALL: [Group; 4] = [Group::You, Group::Running, Group::Queued, Group::Finished];

    pub fn name(self) -> &'static str {
        match self {
            Group::You => "Waiting for you",
            Group::Running => "Running",
            Group::Queued => "Queued",
            Group::Finished => "Finished today",
        }
    }
}

#[derive(Clone)]
pub struct Work {
    pub id: u32,
    pub title: &'static str,
    pub spans: Vec<Span>,
    /// What ork does now, or why it stopped or waits, in a full sentence.
    pub now: &'static str,
    /// The part of `now` that fits into a list row.
    pub brief: &'static str,
    pub questions: Vec<Question>,
    pub output: Vec<&'static str>,
    pub result: &'static str,
    pub files: Vec<FileChange>,
    pub pull: Option<u32>,
}

impl Work {
    pub fn new(id: u32, title: &'static str, start: Minute) -> Self {
        let first = Span {
            kind: Kind::Slot,
            start,
            end: Some(start),
            round: 1,
            failed: false,
            notes: vec![],
        };
        Self {
            id,
            title,
            spans: vec![first],
            now: "",
            brief: "",
            questions: vec![],
            output: vec![],
            result: "",
            files: vec![],
            pull: None,
        }
    }

    fn push(&mut self, kind: Kind, length: Option<Minute>, notes: &[(Minute, &'static str)]) {
        let start = self.spans.last().map_or(0., |s| s.until(s.start));
        let round = 1 + self.spans.iter().filter(|s| s.kind == kind).count();
        self.spans.retain(|s| s.end != Some(s.start));
        self.spans.push(Span {
            kind,
            start,
            end: length.map(|l| start + l),
            round,
            failed: false,
            notes: notes
                .iter()
                .map(|&(after, text)| Note { after, text })
                .collect(),
        });
    }

    pub fn did(mut self, kind: Kind, length: Minute, notes: &[(Minute, &'static str)]) -> Self {
        self.push(kind, Some(length), notes);
        self
    }

    pub fn does(mut self, kind: Kind, notes: &[(Minute, &'static str)]) -> Self {
        self.push(kind, None, notes);
        self
    }

    pub fn failed(mut self) -> Self {
        if let Some(span) = self.spans.last_mut() {
            span.failed = true;
        }
        self
    }

    pub fn says(mut self, brief: &'static str, now: &'static str) -> Self {
        self.brief = brief;
        self.now = now;
        self
    }

    pub fn asks(mut self, questions: Vec<Question>) -> Self {
        self.questions = questions;
        self
    }

    pub fn gave(
        mut self,
        pull: u32,
        result: &'static str,
        files: &[(&'static str, u32, u32)],
    ) -> Self {
        self.pull = Some(pull);
        self.result = result;
        self.files = files
            .iter()
            .map(|&(path, added, removed)| FileChange {
                path,
                added,
                removed,
            })
            .collect();
        self
    }

    pub fn shows(mut self, output: &[&'static str]) -> Self {
        self.output = output.to_vec();
        self
    }

    pub fn with_pull(mut self, pull: u32) -> Self {
        self.pull = Some(pull);
        self
    }

    /// Ends the open wait and starts the next step at `now`.
    pub fn go_on(&mut self, now: Minute, kind: Kind, note: &'static str) {
        if let Some(open) = self.spans.last_mut() {
            open.end = Some(now);
        }
        self.push(kind, None, &[(0., note)]);
        self.questions.clear();
        self.output.clear();
        self.brief = "Working with your answer";
        self.now = "Reading your answer and going on from where it stopped.";
    }

    pub fn last(&self) -> &Span {
        self.spans.last().expect("a work has at least one span")
    }

    pub fn group(&self) -> Group {
        let last = self.last();
        match (last.end, last.kind) {
            (Some(_), _) => Group::Finished,
            (None, Kind::You) => Group::You,
            (None, Kind::Slot) => Group::Queued,
            _ => Group::Running,
        }
    }

    pub fn start(&self) -> Minute {
        self.spans[0].start
    }

    pub fn end(&self, now: Minute) -> Minute {
        self.last().until(now)
    }

    pub fn length(&self, now: Minute) -> Minute {
        self.end(now) - self.start()
    }

    pub fn cost(&self, now: Minute) -> f64 {
        self.spans.iter().map(|s| s.cost(now)).sum()
    }

    pub fn time_in(&self, kind: Kind, now: Minute) -> Minute {
        let same = self.spans.iter().filter(|s| s.kind == kind);
        same.map(|s| s.length(now)).sum()
    }

    pub fn cost_in(&self, kind: Kind, now: Minute) -> f64 {
        let same = self.spans.iter().filter(|s| s.kind == kind);
        same.map(|s| s.cost(now)).sum()
    }

    pub fn rounds(&self, kind: Kind) -> usize {
        self.spans.iter().filter(|s| s.kind == kind).count()
    }

    pub fn stopped_by_failure(&self) -> bool {
        self.group() == Group::You && self.spans.iter().rev().nth(1).is_some_and(|s| s.failed)
    }
}
