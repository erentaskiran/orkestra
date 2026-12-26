//! What the window says about the works, in words.
use super::brake::{Held, Notch, step_start};
use super::look::{HOT, HOT_ENDS, heat};
use super::model::{Act, Deed, Model, Stage, Time, Work};
use super::past::Past;
use super::source::NEVER;
use crate::format;
use crate::model::{Before, Kind, Record, Runs, Span};

/// What a work does at a time: the big thing, and what its agent has in hand.
#[derive(PartialEq, Debug)]
pub struct Doing {
    pub stage: &'static str,
    pub deed: String,
    pub since: Time,
    /// The deed is bad news.
    pub bad: bool,
    pub kind: Option<Kind>,
}

/// A command that is no test and runs for so long is worth a word.
const SILENT: Time = 280.;
/// A work that has written nothing for so long says so.
const LONG_WITHOUT_A_LINE: Time = 1800.;
/// Lines of the last moments, and from how many on their files are counted too.
const VERY_MANY: usize = 200;

/// So long after it something that an agent did is still what it does.
const STILL: Time = 25.;

pub fn doing(work: &Work, at: Time) -> Doing {
    let span = work.span(at).filter(|s| at < s.end.unwrap_or(NEVER));
    let kind = span.map(|s| s.kind);
    let unit = work.unit(at);
    let since = span
        .map(|s| s.start)
        .or(unit.map(|u| u.start))
        .unwrap_or(at);
    // Without the live events the snapshot still says what the present step is for.
    let open = span.is_some_and(|s| s.end.is_none());
    let told = work.facts.role.as_deref().filter(|_| open).unwrap_or("");
    let role = unit.map_or(told, |u| &u.role);
    let builds = work
        .legs
        .iter()
        .filter(|l| l.stage == Stage::Build && l.start <= at);
    let stage = match (kind, role) {
        (Some(Kind::Check), _) => "ork runs all tests",
        (Some(Kind::Ci), _) => "Waits for the tests at GitHub",
        (Some(Kind::Place | Kind::Queue), _) => "Waits for a free place",
        (Some(Kind::Provider), _) => "Waits for Claude",
        (Some(Kind::You), _) => "Waits for you",
        (Some(Kind::Paused), _) => "Paused after its step",
        (_, "brief") => "Writes the plan and its test",
        (_, "challenge") => "Checks the plan for mistakes",
        (_, "contract") => "Finishes the plan",
        (_, "red") => "Writes the test",
        (_, "green") if builds.count() > 1 => "Repairs what was found",
        (_, "green") => "Writes the code",
        (_, "review") => "Looks for bugs",
        (_, "acceptance") => "Compares the code with the plan",
        (_, "distill") => "Writes its notes",
        (_, "verify" | "proofs") => "ork runs all tests",
        (Some(Kind::Merge | Kind::Other), _) | (_, "land" | "trial" | "sync") => "Merges",
        (Some(Kind::Plan), _) if unit.is_none() => "Writes the plan and its test",
        (Some(Kind::Build), _) if unit.is_none() => "Writes the code",
        (Some(Kind::Review), _) if unit.is_none() => "Looks for bugs",
        _ if unit.is_some() => "Between two steps",
        _ => "Starts",
    };
    let works = unit.is_some_and(|u| u.end > at)
        && kind.is_none_or(|k| matches!(k, Kind::Plan | Kind::Build | Kind::Review));
    let (deed, bad) = if works {
        deed(work, since, at)
    } else {
        Default::default()
    };
    Doing {
        stage,
        deed,
        since,
        bad,
        kind,
    }
}

/// The same in so few words that they always have room in a row of one line.
pub fn short(stage: &str) -> &str {
    match stage {
        "ork runs all tests" => "Runs all tests",
        "Waits for the tests at GitHub" => "Tests at GitHub",
        "Waits for a free place" => "Waits for place",
        "Paused after its step" => "Paused",
        "Writes the plan and its test" => "Writes the plan",
        "Checks the plan for mistakes" => "Checks the plan",
        "Repairs what was found" => "Repairs",
        "Compares the code with the plan" => "Compares",
        "Between two steps" => "Between steps",
        "Waits until you let all go on (p)" => "Waits for your p",
        "Goes on with your answer" => "Goes on",
        _ => stage,
    }
}

fn deed(work: &Work, since: Time, at: Time) -> (String, bool) {
    let Some(act) = work.act(at).filter(|a| a.start >= since) else {
        return Default::default();
    };
    let role = work.unit(at).map_or("", |u| &u.role);
    let ended = act.end <= at;
    if let (true, "green", Some((ran, bad))) = (ended, role, act.tests) {
        return match bad {
            0 => (
                format!("{} pass", format::count(ran as usize, "test", "tests")),
                false,
            ),
            1 => (format!("1 of {ran} tests fails"), true),
            _ => (format!("{bad} of {ran} tests fail"), true),
        };
    }
    if ended && at - act.end > STILL {
        return Default::default();
    }
    let name = act.what.rsplit('/').next().unwrap_or(&act.what);
    let is_file = name.contains('.') && !name.contains([' ', '*']);
    let name = if is_file { name } else { "" };
    // The seconds are counted for what can take long.
    let clock = match at - act.start {
        long if !ended && long >= 2. => format!(" {}", format::ticking(long)),
        _ => String::new(),
    };
    let words = match act.deed {
        Deed::Read => format!("reads {name}"),
        Deed::Edit => format!("writes {name}"),
        Deed::Run if act.runs_tests() => format!("runs tests{clock}"),
        Deed::Run if !ended => format!("runs a command{clock}"),
        Deed::Run | Deed::Other => String::new(),
    };
    (words.trim_end().to_owned(), false)
}

/// What a work waits for, from the words that ork notes, such as "trial: waits for the merge of L401".
pub fn waits_for(work: &Work, at: Time) -> Option<String> {
    let span = work.span(at).filter(|s| at < s.end.unwrap_or(NEVER))?;
    let why = span.why.as_deref()?;
    let what = why
        .split_once("waits for ")
        .or(why.split_once("waiting for "))?;
    let what = what.1.trim();
    let checks = what.strip_prefix("checks: ").map(|all| all.split(", "));
    if let Some(many @ 2..) = checks.map(Iterator::count) {
        return Some(format!("for {many} checks"));
    }
    (!what.is_empty()).then(|| format!("for {what}"))
}

/// Why something takes longer than usual, as far as ork can tell. Empty when the deed already says it.
pub fn cause(work: &Work, kind: Kind, deed: &str, at: Time) -> String {
    let same = |s: &&Span| s.kind == kind && kind != Kind::Merge && s.start <= at;
    let tries = work.facts.spans.iter().filter(same).count();
    let again = match tries {
        0 | 1 => String::new(),
        n => format!("{} try", ORDER.get(n - 2).unwrap_or(&"one more")),
    };
    if kind == Kind::Check {
        let since = work.span(at).map_or(at, |s| s.start);
        let runs = format!("runs tests {}", format::ticking(at - since));
        return match again.is_empty() {
            true => runs,
            false => format!("{again}, {runs}"),
        };
    }
    if !again.is_empty() || deed.starts_with("runs ") {
        return again;
    }
    let agent = matches!(kind, Kind::Plan | Kind::Build | Kind::Review);
    let sign = work.act(at).filter(|act| agent && at - act.end > QUIET);
    match sign {
        Some(act) => format!("last sign {} ago", length(at - act.end)),
        None if deed.is_empty() => "no reason known".into(),
        None => String::new(),
    }
}

/// So long after its last act an agent has given no sign.
const QUIET: Time = 5.;
const ORDER: [&str; 7] = [
    "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
];

/// A command without a sign for long: since when, and what was typed.
pub fn silent(work: &Work, at: Time) -> Option<(Time, &Act)> {
    let act = work.act(at)?;
    let runs = act.is_command() && !act.runs_tests() && at < act.end;
    let unit = work.unit(at).is_some_and(|u| at < u.end);
    (runs && unit && at - act.start > SILENT).then_some((at - act.start, act))
}

/// How long each command ran that has ended.
pub fn commands(model: &Model, at: Time) -> impl Iterator<Item = Time> {
    let acts = model.works.iter().flat_map(|w| &w.acts);
    let ended = acts.filter(move |a| a.is_command() && !a.runs_tests() && a.end <= at);
    ended.map(|act| act.end - act.start)
}

pub fn how_rare(model: &Model, length: Time, at: Time) -> String {
    let (all, longer) = commands(model, at).fold((0, 0), |(all, longer), ran| {
        (all + 1, longer + usize::from(ran > length))
    });
    match longer {
        0 => format!("None of {all} commands here ever took longer."),
        _ => format!("Only {longer} of {all} commands here ever took longer."),
    }
}

/// "+12", and for very many lines at once also in how many files. The number fades with the last one.
pub fn just_written(work: &Work, at: Time) -> Option<(String, f32)> {
    let mut last = Time::NEG_INFINITY;
    let mut lines = 0;
    let mut files = 0;
    for source in work.files() {
        let new = source.order.iter().filter(|id| {
            let line = &work.lines[**id as usize];
            work.own(**id) && line.stands(at) && at - line.born < HOT_ENDS
        });
        let new = new.map(|id| work.lines[*id as usize].born);
        let new = new.fold(0, |count, born| {
            last = last.max(born);
            count + 1
        });
        lines += new;
        files += usize::from(new > 0);
    }
    let words = match lines {
        0 => return None,
        VERY_MANY.. => format!("+{lines} in {}", format::count(files, "file", "files")),
        _ => format!("+{lines}"),
    };
    Some((words, heat(at - last, HOT, HOT_ENDS)))
}

/// Said in the place of the code while there is none. Whether it has taken long, too.
pub fn nothing_written(work: &Work, at: Time) -> (String, bool) {
    // Without the live events nobody knows.
    if work.units.is_empty() {
        return Default::default();
    }
    let past = &work.acts[..work.acts.partition_point(|a| a.start <= at)];
    let mut read: Vec<&str> = past
        .iter()
        .filter(|a| a.deed == Deed::Read)
        .map(|a| &*a.what)
        .collect();
    read.sort_unstable();
    read.dedup();
    let age = at - work.start().unwrap_or(at);
    let long = age > LONG_WITHOUT_A_LINE;
    let begins = match long {
        true => format!("Nothing written yet after {}.", length(age)),
        false => "Nothing written yet.".into(),
    };
    let then = match (read.len(), past.last()) {
        (0, None) => String::new(),
        (0, Some(last)) => format!(" Its last sign was {} ago.", length(at - last.start)),
        (n, Some(last)) if long => format!(
            " It has read {}, the last sign was {} ago.",
            format::count(n, "file", "files"),
            length(at - last.start)
        ),
        (n, _) => format!(" It has read {}.", format::count(n, "file", "files")),
    };
    (begins + &then, long)
}

/// What the brake in the hand would do to a work, and how its line shows it.
#[derive(PartialEq, Debug)]
pub struct Warning {
    pub words: String,
    /// Something is lost.
    pub red: bool,
    pub tooth: Tooth,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Tooth {
    None,
    /// Out to the right, by the seconds that its step may still take.
    Out(Time),
    /// Back to the left, to where its step began.
    Back(Time),
}

/// Seconds that stand for a step of which nobody can say how long it takes.
const NOBODY_KNOWS: Time = 360.;

pub fn warning(notch: Notch, held: Option<Held>, work: &Work, past: &Past, at: Time) -> Warning {
    let kind = work.span(at).map(|s| s.kind);
    let start = step_start(work, at);
    let (words, tooth) = match notch {
        Notch::GoOn => ("goes on".into(), Tooth::None),
        _ if held.is_some_and(|h| h.notch == Notch::Now) && notch != Notch::End => {
            ("is stopped already".into(), Tooth::None)
        }
        Notch::NoNew => ("goes on until it is done".into(), Tooth::None),
        Notch::Now if work.facts.can_end == Some(false) => {
            return warning(Notch::AfterStep, held, work, past, at);
        }
        Notch::AfterStep => match kind.and_then(|k| past.rest(k, at - start)) {
            Some(rest) => (
                format!("stops after this step, in about {}", length(rest)),
                Tooth::Out(rest),
            ),
            None => (
                "stops after this step, nobody can say when".into(),
                Tooth::Out(NOBODY_KNOWS),
            ),
        },
        Notch::Now => (
            format!("stops now, {} of work are lost", length(at - start)),
            Tooth::Back(start),
        ),
        Notch::End => (
            format!("ends for good, {} of work are lost", length(at - start)),
            Tooth::Back(start),
        ),
    };
    Warning {
        words,
        red: matches!(tooth, Tooth::Back(_)),
        tooth,
    }
}

/// The headline while the brake is in the hand. `lost` are the seconds of work that a stop costs.
pub fn brake(notch: Notch, one: Option<u32>, lost: Time) -> (String, String) {
    let lost = || format!("{} of work are lost.", length(lost));
    let (first, second) = match (one, notch) {
        (None, Notch::GoOn) => ("Let all go on?".into(), String::new()),
        (None, Notch::NoNew) => ("Start nothing new?".into(), "What runs goes on.".into()),
        (None, Notch::AfterStep) => (
            "Stop each work after its step?".into(),
            "Nothing is lost.".into(),
        ),
        (None, _) => ("Stop all now?".into(), lost()),
        (Some(id), Notch::GoOn) => (format!("Let L{id} go on?"), String::new()),
        (Some(id), Notch::NoNew | Notch::AfterStep) => (
            format!("Stop L{id} after this step?"),
            "Nothing is lost.".into(),
        ),
        (Some(id), Notch::Now) => (format!("Stop L{id} now?"), lost()),
        (Some(id), Notch::End) => (format!("End L{id} for good?"), "Its branch stays.".into()),
    };
    (first, second)
}

/// The brake for all works that is in force stands in the headline until he lets go.
pub fn braked(notch: Notch) -> &'static str {
    match notch {
        Notch::NoNew => "Nothing new starts.",
        Notch::AfterStep => "Each stops after its step.",
        _ => "All stopped.",
    }
}

/// Behind the sentence of a stop after the step: who still runs.
pub fn still_run(count: Count) -> String {
    let run = count.work + count.stop_soon;
    let stand = count.stand + count.wait;
    let runs = if run == 1 { "runs" } else { "run" };
    match (run, stand) {
        (0, 0) => "Nothing at work.".into(),
        (0, s) => format!("{} stopped.", number(s)),
        (n, 0) => format!("{} still {runs}.", number(n)),
        (n, s) => format!(
            "{} still {runs}, {} stopped.",
            number(n),
            number(s).to_lowercase()
        ),
    }
}

/// The headline of a work without one of its pieces.
pub fn without_piece(fails: usize) -> (String, String) {
    let second = match fails {
        0 => "all tests still pass.".into(),
        1 => "one test fails.".into(),
        n => format!("{} tests fail.", number(n).to_lowercase()),
    };
    ("Without this piece".into(), second)
}

/// Stands under the first test that fails.
pub fn how_many_fail(work: &Work, at: Time) -> String {
    let past = work.acts.partition_point(|a| a.start <= at);
    let run = work.acts[..past]
        .iter()
        .rfind(|a| a.end <= at && a.tests.is_some());
    match run.and_then(|a| a.tests) {
        Some((_, bad)) if bad > 1 => format!("This test fails, and {} more.", bad - 1),
        _ => "This test fails.".into(),
    }
}

/// The headline of a merged work: whether something is left to read.
pub fn to_read(loose: usize) -> (String, String) {
    match loose {
        0 => ("Nothing to read.".into(), "Tests check every line.".into()),
        1 => ("One line to read.".into(), "No test checks it.".into()),
        n => (
            format!("{} lines to read.", number(n)),
            "No test checks them.".into(),
        ),
    }
}

pub fn found_at(at: Time) -> String {
    format!("The reviewer found a bug here at {}.", format::clock(at))
}

/// What ork itself has seen of a merged work, in sentences.
pub fn proved(record: &Record) -> String {
    let mut words: Vec<String> = Vec::new();
    let tests = record.failed_before.iter().filter(|b| **b == Before::Test);
    match tests.count() {
        0 => {}
        1 => words.push("One test failed before this change and passes now.".into()),
        n => words.push(format!(
            "{} tests failed before this change and pass now.",
            number(n)
        )),
    }
    for before in &record.failed_before {
        if let Before::Command(line) = before {
            words.push(format!(
                "Before this change this failed, and now it passes: {line}."
            ));
        }
    }
    match record.tests {
        Some(Runs { passed: 0, .. }) | None => {}
        Some(Runs { passed, failed: 0 }) => {
            words.push(format!("At the end all {passed} tests passed."));
        }
        Some(Runs { passed, failed }) => {
            let all = passed + failed;
            words.push(format!("At the end {failed} of {all} tests failed."));
        }
    }
    if record.found > 0 && record.passed_later {
        let bugs = if record.found == 1 { "bug" } else { "bugs" };
        words.push(format!(
            "The reviewer had found {} {bugs}, and found none at the end.",
            number(record.found).to_lowercase()
        ));
    }
    words.join(" ")
}

const NUMBERS: [&str; 13] = [
    "Nothing", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
    "Eleven", "Twelve",
];

pub fn number(count: usize) -> String {
    let word = NUMBERS.get(count);
    word.map_or_else(|| count.to_string(), |w| (*w).into())
}

/// The works that have not ended and do not wait for the user, each in one of these.
#[derive(Clone, Copy, Default, PartialEq, Debug)]
pub struct Count {
    pub work: usize,
    /// Only until their step ends.
    pub stop_soon: usize,
    pub stand: usize,
    /// For a free place.
    pub wait: usize,
    /// For their start.
    pub queue: usize,
}

impl Count {
    pub fn all(self) -> usize {
        self.work + self.stop_soon + self.stand + self.wait + self.queue
    }

    fn words(self) -> String {
        let one = |n, one: &str, many: &str| {
            (n > 0).then(|| (n, [many, one][usize::from(n == 1)].to_owned()))
        };
        let parts = [
            one(self.work, "at work", "at work"),
            one(self.stop_soon, "stops soon", "stop soon"),
            one(self.stand, "stopped", "stopped"),
            one(self.wait, "waits for a place", "wait for a place"),
            one(self.queue, "in the queue", "in the queue"),
        ];
        let parts = parts.into_iter().flatten().enumerate();
        let parts = parts.map(|(i, (n, words))| match i {
            0 => format!("{} {words}", number(n)),
            _ => format!("{} {words}", number(n).to_lowercase()),
        });
        parts.collect::<Vec<_>>().join(", ") + "."
    }
}

/// The one sentence at the top, and a quieter one after it.
pub fn headline(asks: usize, count: Count) -> (String, String) {
    let first = match asks {
        0 => "Nothing needs you.".into(),
        1 => "One needs you.".into(),
        n => format!("{} need you.", number(n)),
    };
    let second = match count.all() {
        0 if asks > 0 => String::new(),
        0 => "Nothing at work.".into(),
        _ => count.words(),
    };
    (first, second)
}

/// The ended works that wait for the user stand behind both sentences.
pub fn with_ended((first, second): (String, String), ended: usize) -> [String; 3] {
    if ended == 0 {
        return [first, second, String::new()];
    }
    let third = match second.is_empty() {
        true => format!("{} not merged.", number(ended)),
        false => format!("{} not merged.", number(ended).to_lowercase()),
    };
    let second = match second.strip_suffix('.') {
        Some(second) => format!("{second},"),
        None => second,
    };
    [first, second, third]
}

/// The headline of the day.
pub fn merged_since(count: usize, since: Time) -> String {
    let many = if count == 0 {
        "Nothing".into()
    } else {
        number(count)
    };
    format!("{many} merged since {}.", format::clock(since))
}

/// "12 min" or "40 s".
pub fn length(seconds: Time) -> String {
    match seconds {
        ..60. => format!("{:.0} s", seconds.max(0.)),
        _ => format::span(seconds),
    }
}

#[cfg(test)]
mod tests {
    use super::super::model::Model;
    use super::*;

    #[test]
    fn many_checks_are_counted_and_not_named() {
        let mut model = Model::default();
        let mut wait = |why: &str| {
            model.work(1).facts.spans = vec![Span {
                kind: Kind::Ci,
                round: 1,
                start: 1.,
                end: None,
                usd: 0.,
                failed: false,
                why: Some(why.into()),
            }];
            waits_for(&model.works[0], 5.).unwrap()
        };
        assert_eq!(
            wait("ci: waiting for checks: cli (3.10) 1/6, lint, docs"),
            "for 3 checks"
        );
        assert_eq!(wait("ci: waiting for checks: lint"), "for checks: lint");
        assert_eq!(
            wait("trial: waits for the merge of L401"),
            "for the merge of L401"
        );
    }

    #[test]
    fn it_says_what_is_in_hand() {
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#,
            r#"{"k":"call","t":10,"u":"L1/u1","id":"a","do":"read","path":"src/a.py"}"#,
            r#"{"k":"done","t":11,"u":"L1/u1","id":"a","do":"read","ok":true}"#,
            r#"{"k":"call","t":30,"u":"L1/u1","id":"b","do":"run","cmd":"python3 test_a.py"}"#,
            r#"{"k":"done","t":40,"u":"L1/u1","id":"b","do":"run","ok":false}"#,
            r#"{"k":"test","t":40,"u":"L1/u1","id":"b","by":"agent","ran":9,"bad":2,"names":["x","y"]}"#,
        ] {
            model.take(serde_json::from_str(event).unwrap());
        }
        let work = &model.works[0];
        let deed = |at| doing(work, at).deed;
        assert_eq!(doing(work, 0.).stage, "Starts");
        assert_eq!(
            (doing(work, 5.).stage, deed(5.)),
            ("Writes the code", String::new())
        );
        assert_eq!(deed(10.5), "reads a.py");
        assert_eq!(deed(29.), "reads a.py");
        assert_eq!(deed(35.), "runs tests 0:05");
        assert_eq!(deed(41.), "2 of 9 tests fail");
        assert_eq!(how_many_fail(work, 41.), "This test fails, and 1 more.");
    }

    #[test]
    fn behind_a_gap_nobody_knows_whether_a_command_still_runs() {
        let mut model = Model::default();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#,
            r#"{"k":"call","t":30,"u":"L1/u1","id":"b","do":"run","cmd":"python3 test_a.py"}"#,
            r#"{"k":"gap","u":"L1/u1"}"#,
        ] {
            model.take(serde_json::from_str(event).unwrap());
        }
        let doing = doing(&model.works[0], 90.);
        assert_eq!((doing.stage, &*doing.deed), ("Writes the code", ""));
    }

    #[test]
    fn a_merged_work_says_what_is_left_to_read() {
        assert_eq!(to_read(3).0, "Three lines to read.");
        assert_eq!(to_read(1).1, "No test checks it.");
        assert_eq!(to_read(0).0, "Nothing to read.");
    }

    #[test]
    fn the_headline_counts() {
        let says = |asks, works| {
            let work = Count {
                work: works,
                ..Count::default()
            };
            let (first, second) = headline(asks, work);
            format!("{first} {second}")
        };
        let ended = |sentences: (&str, &str), ended| {
            with_ended((sentences.0.into(), sentences.1.into()), ended)
        };
        assert_eq!(
            ended(("", "Seven at work."), 3)[1..],
            ["Seven at work,", "three not merged."]
        );
        assert_eq!(
            ended(("One needs you.", ""), 1)[1..],
            ["", "One not merged."]
        );
        assert_eq!(says(0, 6), "Nothing needs you. Six at work.");
        assert_eq!(says(1, 0), "One needs you. ");
        assert_eq!(says(3, 40), "Three need you. 40 at work.");
        let count = |work, stop_soon, stand, wait| Count {
            work,
            stop_soon,
            stand,
            wait,
            queue: 0,
        };
        let second = |count| headline(0, count).1;
        assert_eq!(second(count(5, 0, 1, 0)), "Five at work, one stopped.");
        assert_eq!(second(count(6, 1, 0, 0)), "Six at work, one stops soon.");
        assert_eq!(
            second(count(38, 0, 0, 2)),
            "38 at work, two wait for a place."
        );
        assert_eq!(second(count(0, 0, 0, 1)), "One waits for a place.");
        assert_eq!(still_run(count(0, 5, 2, 0)), "Five still run, two stopped.");
        assert_eq!(still_run(count(0, 0, 7, 0)), "Seven stopped.");
    }
}
