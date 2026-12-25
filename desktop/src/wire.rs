//! The only place that knows how ork writes its answers and how it wants to be called.

pub mod setup;

use serde::{Deserialize, Deserializer};

use crate::lack::{Cause, Held, Lack, Room};
use crate::model::{Day, Detail, Health, Kind, Least, Span, State, Step, Stop, Unit, Work};
use crate::ork::{Call, Trouble};
use crate::secret::Secret;

/// The format this window reads. ork raises its number when a key goes away or changes its meaning.
const FORMAT: u64 = 1;

pub fn day_call(days: u32) -> Call {
    let mut args = vec!["snapshot".to_string()];
    if days > 1 {
        args.extend(["--days".into(), days.to_string()]);
    }
    Call { args, stdin: None }
}

pub fn detail_call(id: u32) -> Call {
    Call {
        args: vec!["snapshot".into(), format!("L{id}")],
        stdin: None,
    }
}

fn loop_call(verb: &str, id: u32, since: Option<i64>, stdin: Option<Secret>) -> Call {
    let mut args = vec!["loop".to_string(), verb.into(), format!("L{id}")];
    if let Some(since) = since {
        args.extend(["--since".into(), since.to_string()]);
    }
    Call { args, stdin }
}

pub fn answer_call(id: u32, since: i64, text: String) -> Call {
    loop_call("answer", id, Some(since), Some(Secret::new(text)))
}

pub fn resume_call(id: u32, since: i64) -> Call {
    loop_call("resume", id, Some(since), None)
}

pub fn pause_call(id: u32) -> Call {
    loop_call("pause", id, None, None)
}

pub fn cancel_call(id: u32) -> Call {
    loop_call("cancel", id, None, None)
}

/// What the end of an action means.
#[derive(Clone, Debug, PartialEq)]
pub enum End {
    Done,
    /// A rule of ork said no, and nothing was changed.
    Refused,
    /// This ork does not know the command, so nothing was changed.
    TooOld,
    NotStarted,
    /// It failed or was killed, perhaps after it had written.
    Unsure,
}

pub fn end_of_action(code: Option<i32>, stderr: &str) -> End {
    match code {
        Some(0) => End::Done,
        Some(3) => End::Refused,
        Some(2) if is_unknown_command(stderr) => End::TooOld,
        Some(2) => End::Refused,
        _ => End::Unsure,
    }
}

fn is_unknown_command(stderr: &str) -> bool {
    stderr.contains("invalid choice") || stderr.contains("unrecognized arguments")
}

/// Why a read that ended with `code` gave nothing.
pub fn trouble(code: i32, stderr: &str) -> Trouble {
    if code == 2 && is_unknown_command(stderr) {
        return Trouble::OldOrk;
    }
    let said = last_line(stderr);
    if said.contains("there is no ork.db") {
        return Trouble::NoWorkYet;
    }
    Trouble::Said(said)
}

fn last_line(text: &str) -> String {
    let line = text.lines().rev().find(|l| !l.trim().is_empty());
    let line = line.unwrap_or("").trim();
    let line = line.strip_prefix("ork: ").unwrap_or(line);
    line.chars().take(400).collect()
}

#[derive(Deserialize)]
struct Head {
    format: u64,
}

#[derive(Deserialize)]
struct WireDay {
    now: i64,
    version: Option<String>,
    health: WireHealth,
    limits: WireLimits,
    spend: Vec<WireSpend>,
    today_usd: f64,
    loops: Vec<WireLoop>,
    recent: Vec<WireLoop>,
    /// Only a later ork than 0.9.0 says it.
    #[serde(default)]
    held: Option<WireHeld>,
}

/// While the last look of the runner refused a start.
#[derive(Deserialize)]
struct WireHeld {
    since: Option<f64>,
    why: Option<String>,
}

#[derive(Deserialize)]
struct WireHealth {
    runner: bool,
    check_failed: Vec<String>,
    drain: bool,
    notify: String,
}

#[derive(Deserialize)]
struct WireLimits {
    parallel: Option<f64>,
    daily_usd: Option<f64>,
    /// None inside is no number, outside an ork that does not say it.
    #[serde(default, deserialize_with = "said")]
    min_mem_gb: Option<Option<f64>>,
    #[serde(default, deserialize_with = "said")]
    min_disk_gb: Option<Option<f64>>,
}

#[derive(Deserialize)]
struct WireSpend {
    usd: f64,
}

#[derive(Deserialize)]
struct WireLoop {
    #[serde(default, deserialize_with = "small")]
    id: Option<u32>,
    repo: String,
    title: String,
    #[serde(default, deserialize_with = "small")]
    issue: Option<u32>,
    issue_url: Option<String>,
    state: String,
    step: Option<WireStep>,
    created: i64,
    ended: Option<i64>,
    since: Option<i64>,
    usd: f64,
    wait: Option<String>,
    #[serde(default, deserialize_with = "small")]
    pr: Option<u32>,
    pr_url: Option<String>,
    stop: Option<WireStop>,
    /// The first ork with a snapshot had none.
    spans: Option<Vec<WireSpan>>,
}

#[derive(Deserialize)]
struct WireStep {
    role: String,
    model: Option<String>,
    since: i64,
}

#[derive(Deserialize)]
struct WireStop {
    reason: String,
    detail: String,
    questions: Vec<String>,
}

#[derive(Deserialize)]
struct WireSpan {
    kind: String,
    #[serde(default, deserialize_with = "small")]
    round: Option<u32>,
    start: i64,
    end: Option<i64>,
    usd: f64,
    failed: bool,
    why: Option<String>,
}

#[derive(Deserialize)]
struct WireDetail {
    id: u32,
    units: Vec<WireUnit>,
    notes: Vec<WireNote>,
    request: String,
}

#[derive(Deserialize)]
struct WireUnit {
    started: i64,
    ended: Option<i64>,
    error: Option<String>,
}

#[derive(Deserialize)]
struct WireNote {
    author: String,
    text: String,
}

/// A number that is no u32 counts as missing, so that it cannot spoil the whole answer.
fn small<'de, D: Deserializer<'de>>(from: D) -> Result<Option<u32>, D::Error> {
    let number = Option::<serde_json::Number>::deserialize(from)?;
    let number = number.and_then(|n| n.as_u64());
    Ok(number.and_then(|n| n.try_into().ok()))
}

fn said<'de, D: Deserializer<'de>>(from: D) -> Result<Option<Option<f64>>, D::Error> {
    Option::<f64>::deserialize(from).map(Some)
}

fn parse<'a, T: Deserialize<'a>>(text: &'a str) -> Result<T, Trouble> {
    let broken = |e: serde_json::Error| Trouble::Broken(e.to_string());
    let head: Head = serde_json::from_str(text).map_err(broken)?;
    match head.format {
        FORMAT => serde_json::from_str(text).map_err(broken),
        n if n > FORMAT => Err(Trouble::NewFormat),
        _ => Err(Trouble::OldOrk),
    }
}

pub fn day(text: &str) -> Result<Day, Trouble> {
    let d: WireDay = parse(text)?;
    let loops = d.loops.into_iter().chain(d.recent);
    let works: Result<Vec<_>, _> = loops.filter_map(work).collect();
    let mut works = works?;
    let look = d.held.map(|h| Held {
        cause: cause(h.why.as_deref().unwrap_or_default()),
        is_last_look: true,
        since: h.since,
    });
    // What the runner found is old when it is off, and while ork drains no work would start anyway.
    let starts = d.health.runner && !d.health.drain;
    for work in &mut works {
        let held = match work.state {
            State::Queued => starts,
            State::Waiting => work.held.is_some(),
            _ => false,
        };
        if let Some(look) = look.as_ref().filter(|_| held) {
            // One in the queue may wait for another work or a check of its brief too.
            if work.state == State::Waiting {
                work.wait = Some(look.brief());
            }
            work.held = Some(look.clone());
        }
    }
    let least = d.limits.min_mem_gb.zip(d.limits.min_disk_gb);
    let real = |size: Option<f64>| size.filter(|&gb| gb > 0.);
    Ok(Day {
        now: d.now as f64,
        version: d.version,
        health: Health {
            runner: d.health.runner,
            failed_checks: d.health.check_failed,
            drain: d.health.drain,
            notify_fails: d.health.notify == "failing",
        },
        parallel: d.limits.parallel.map(|n| n as u32),
        daily_usd: d.limits.daily_usd,
        least: least.map(|(memory, disk)| Least {
            memory: real(memory),
            disk: real(disk),
        }),
        today_usd: d.today_usd,
        spend: d.spend.into_iter().map(|s| s.usd).collect(),
        works,
    })
}

pub fn detail(text: &str) -> Result<Detail, Trouble> {
    let d: WireDetail = parse(text)?;
    let unit = |u: WireUnit| Unit {
        started: u.started as f64,
        ended: u.ended.map(|t| t as f64),
        error: u.error,
    };
    let told = d.notes.into_iter().filter(|n| n.author == "user");
    Ok(Detail {
        id: d.id,
        units: d.units.into_iter().map(unit).collect(),
        told: told.map(|n| n.text).collect(),
        request: d.request,
    })
}

/// None for a work without a usable number: no command could name it.
fn work(l: WireLoop) -> Option<Result<Work, Trouble>> {
    let id = l.id?;
    let Some(spans) = l.spans else {
        return Some(Err(Trouble::OldOrk));
    };
    let waits = l.wait.as_deref();
    let open = spans
        .last()
        .filter(|s| s.end.is_none() && s.kind == "place");
    let why = open.and_then(|s| s.why.as_deref()).unwrap_or_default();
    // For another work, not for the machine.
    let waits_for_other = why.contains("waits for L");
    let held = (waits == Some("admission") && !waits_for_other).then(|| Held {
        cause: cause(why),
        is_last_look: false,
        since: None,
    });
    let wait = match &held {
        Some(held) => Some(held.brief()),
        None => waits.map(wait_words),
    };
    Some(Ok(Work {
        id,
        repo: l.repo,
        title: title(&l.title, l.issue),
        issue: l.issue,
        issue_url: l.issue_url,
        pull: l.pr,
        pull_url: l.pr_url,
        state: state(&l.state, l.ended.is_some()),
        step: l.step.map(|s| Step {
            role: s.role,
            model: s.model,
            since: s.since as f64,
        }),
        created: l.created as f64,
        ended: l.ended.map(|t| t as f64),
        since: l.since,
        usd: l.usd,
        wait,
        held,
        stop: l.stop.map(stop),
        spans: spans.into_iter().map(span).collect(),
    }))
}

/// A state of a later ork counts as running, or as done when the work has ended.
fn state(name: &str, ended: bool) -> State {
    match name {
        "queued" => State::Queued,
        "parked" => State::Parked,
        "paused" => State::Paused,
        "cancelled" => State::Cancelled,
        "done" => State::Done,
        _ if ended => State::Done,
        _ if name.starts_with("waiting") => State::Waiting,
        _ => State::Running,
    }
}

/// ork writes "memory: 3.20 GB available - 0.00 GB reserved = 3.20 GB < min 6 GB" and
/// "disk: 12.00 GB free < min 20 GB; ...".
fn lack(why: &str) -> Option<Lack> {
    let (room, rest) = why.split_once(": ")?;
    let room = match room {
        "memory" => Room::Memory,
        "disk" => Room::Disk,
        _ => return None,
    };
    let (free, needs) = rest.split_once(" < min ")?;
    let free = free.rsplit("= ").next()?;
    let number = |s: &str| s.split_whitespace().next()?.parse::<f64>().ok();
    Some(Lack {
        room,
        needs: number(needs)?,
        free: number(free)?,
    })
}

/// Why the runner does not begin a step, from the words of ork.
fn cause(why: &str) -> Cause {
    match lack(why) {
        Some(lack) => Cause::Room(lack),
        None if why.starts_with("psi:") => Cause::Busy,
        None if why.starts_with("starts:") => Cause::Turn,
        None => Cause::Other(why.into()),
    }
}

fn wait_words(name: &str) -> String {
    match name {
        "admission" => "Waits for its turn".into(),
        "budget" => "Waits for the daily budget".into(),
        "provider" => "Waits for the AI provider".into(),
        "merge" => "Waits for its pull request".into(),
        other => format!("Waits: {other}"),
    }
}

fn span(s: WireSpan) -> Span {
    let kind = match s.kind.as_str() {
        "plan" => Kind::Plan,
        "build" => Kind::Build,
        "check" => Kind::Check,
        "review" => Kind::Review,
        "merge" => Kind::Merge,
        "person" => Kind::You,
        "paused" => Kind::Paused,
        "ci" => Kind::Ci,
        "place" => Kind::Place,
        "provider" => Kind::Provider,
        "queue" => Kind::Queue,
        _ => Kind::Other,
    };
    let why = s.why.map(|w| match kind {
        Kind::You => reason(&w).0,
        Kind::Provider => until_words(w),
        Kind::Place => lack(&w).map_or(w, |l| l.noted()),
        _ => w,
    });
    Span {
        kind,
        round: s.round.unwrap_or(0),
        start: s.start as f64,
        end: s.end.map(|t| t as f64),
        usd: s.usd,
        failed: s.failed,
        why: why.filter(|w| !w.is_empty() && !is_unit(w)),
    }
}

/// ork notes the end of a provider's limit in UTC; a person wants the local time.
fn until_words(why: String) -> String {
    let at = why.strip_prefix("until ").and_then(|t| t.parse().ok());
    at.map_or(why, |t: jiff::Timestamp| {
        format!("until {}", crate::format::clock(t.as_second() as f64))
    })
}

/// "u12", the number of a step inside ork, tells a reader nothing.
fn is_unit(why: &str) -> bool {
    let digits = why.strip_prefix('u').unwrap_or("");
    !digits.is_empty() && digits.chars().all(|c| c.is_ascii_digit())
}

fn stop(s: WireStop) -> Stop {
    let (brief, words) = reason(&s.reason);
    Stop {
        asks: s.reason == "question",
        brief,
        words,
        detail: s.detail,
        questions: s.questions,
    }
}

/// The reasons of a stop, short for a list and as a sentence. One that is new here is shown as ork
/// names it.
fn reason(code: &str) -> (String, String) {
    let (brief, words) = match code {
        "question" => ("Asks you something", "ork asks you something."),
        "max-rounds" => (
            "Too many rounds",
            "It used its allowed rounds and is still not accepted.",
        ),
        "max-total-rounds" => ("Too many rounds", "It has used all the rounds it may take."),
        "max-challenges" => (
            "Plan not accepted",
            "The plan was sent back as often as is allowed.",
        ),
        "loop-usd" => ("Spent its budget", "It has spent all the money it may use."),
        "budget-hit-twice" => ("Step over budget", "One step ran out of its budget twice."),
        "failed-ci" => ("Red CI", "The checks of the pull request are red."),
        "ci-missing" => (
            "CI is missing",
            "The pull request has no checks to wait for.",
        ),
        "red-suite" => (
            "Red tests",
            "The tests are red together with the newest base branch.",
        ),
        "conflict" => (
            "Merge conflict",
            "The change conflicts with the base branch.",
        ),
        "refused-5-times" => ("Merge refused", "The merge was refused five times."),
        "merge-wait-max" => (
            "Merge waits too long",
            "The pull request was not merged in the time ork waits.",
        ),
        "provider-wait-max" => (
            "AI provider limit",
            "The limit of the AI provider lasted longer than ork waits.",
        ),
        "lost-twice" => ("Step got lost", "One step ended twice without a result."),
        "failed-twice" => ("Step failed", "One step failed twice."),
        "timeout-twice" => ("Step too slow", "One step ran out of time twice."),
        "invalid-twice" => (
            "Unusable result",
            "One step gave a result twice that ork cannot use.",
        ),
        "start-refused" => ("Could not start", "ork could not start this work."),
        "request-gap" => (
            "Request not met",
            "Every criterion is met, but the request as a whole is not.",
        ),
        "not-for-a-loop" => (
            "Not for ork",
            "ork thinks that this is no work it can do alone.",
        ),
        "cannot-tell" => (
            "Check cannot judge",
            "The last check cannot judge whether the work does what was asked.",
        ),
        "git-tamper" => (
            "Git was changed",
            "A step changed something in git that it must not touch.",
        ),
        "secret-in-diff" => ("Secret in the change", "The change seems to hold a secret."),
        "readonly-violation" => (
            "Changed a locked file",
            "A step changed files that it may only read.",
        ),
        "worktree-missing" => ("Folder is gone", "The folder of this work is gone."),
        "no-sandbox" => (
            "No sandbox",
            "The sandbox for the agents does not work on this machine.",
        ),
        "policy" => ("Provider said no", "The AI provider refused this work."),
        "loop-error" => ("Error in ork", "ork itself had an error with this work."),
        "" => ("Stopped", "ork stopped and gave no reason."),
        other => return (other.to_string(), format!("ork stopped: {other}.")),
    };
    (brief.into(), words.into())
}

/// A title without line breaks, without the marks that GitHub shows as code, and without the number of
/// its issue in front, which stands beside it anyway.
fn title(text: &str, issue: Option<u32>) -> String {
    let words = text.replace('`', "");
    let words = words.split_whitespace().collect::<Vec<_>>().join(" ");
    let rest = issue.and_then(|n| words.strip_prefix(&format!("#{n}")));
    let rest = rest.filter(|r| r.starts_with([':', ' ']));
    let rest = rest.map(|r| r.trim_start_matches([':', ' ']));
    rest.filter(|r| !r.is_empty()).unwrap_or(&words).to_string()
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::model::Group;

    pub const DAY: &str = include_str!("../tests/fixtures/day.json");
    pub const EMPTY: &str = include_str!("../tests/fixtures/empty.json");
    pub const LOOP: &str = include_str!("../tests/fixtures/loop.json");

    fn find(day: &Day, id: u32) -> &Work {
        day.works
            .iter()
            .find(|w| w.id == id)
            .expect("in the fixture")
    }

    #[test]
    fn a_wait_for_memory_or_disk_says_how_much() {
        let read = |why: &str| {
            let mut day: serde_json::Value = serde_json::from_str(DAY).unwrap();
            let work = &mut day["loops"][0];
            work["state"] = "waiting:admission".into();
            work["wait"] = "admission".into();
            work["step"] = serde_json::Value::Null;
            work["stop"] = serde_json::Value::Null;
            work["spans"] = serde_json::json!([{"kind": "place", "round": null, "start": 1000,
                "end": null, "usd": 0, "failed": false, "bad": null, "red": false, "why": why}]);
            super::day(&day.to_string()).unwrap().works.remove(0)
        };
        let work = read("memory: 5.20 GB available - 1.50 GB reserved = 3.70 GB < min 6 GB");
        let lack = work.held.as_ref().unwrap().lack().unwrap();
        assert_eq!((lack.room, lack.needs, lack.free), (Room::Memory, 6., 3.7));
        assert_eq!(work.wait.as_deref(), Some("Waits for free memory"));
        assert!(
            work.spans[0]
                .why
                .as_ref()
                .unwrap()
                .contains("only with 6 GB")
        );
        assert!(
            !work.is_starved(9e9),
            "the piece may have begun for another reason"
        );
        let work = read(
            "disk: 12.00 GB free < min 20 GB; ork clean removes the worktrees of merged tasks",
        );
        assert_eq!(work.held.unwrap().lack().unwrap().free, 12.);
        assert_eq!(work.wait.as_deref(), Some("Waits for free disk space"));
        for (why, words) in [
            (
                "psi: memory some avg10 22 > max 10",
                "Waits until memory is less busy",
            ),
            ("verify: waits for L364 u7 verify", "Waits for its turn"),
            (
                "starts: 1 already started this tick (max 1)",
                "Waits for its turn",
            ),
            ("memory: something new", "Waits for room to run"),
        ] {
            let work = read(why);
            assert_eq!(work.wait.as_deref(), Some(words));
            assert!(work.held.is_none_or(|h| h.lack().is_none()));
        }
    }

    /// A day as ork gives it when the runner did not start anything at its last look.
    pub fn held(held: serde_json::Value, change: impl Fn(&mut serde_json::Value)) -> Day {
        let mut day: serde_json::Value = serde_json::from_str(DAY).unwrap();
        day["held"] = held;
        change(&mut day);
        super::day(&day.to_string()).unwrap()
    }

    const MEMORY: &str = "memory: 4.00 GB available - 0.00 GB reserved = 4.00 GB < min 6 GB";

    fn queued(day: &Day) -> &Work {
        let mut queued = day.works.iter().filter(|w| w.state == State::Queued);
        queued.next().expect("in the fixture")
    }

    #[test]
    fn a_queued_work_says_why_it_does_not_start() {
        let look = |since: serde_json::Value| serde_json::json!({"since": since, "why": MEMORY});
        let day = held(look(1000.into()), |_| ());
        let work = queued(&day);
        assert_eq!(work.wait, None, "it may wait for something else too");
        let why = work.held.as_ref().unwrap();
        assert_eq!((why.lack().unwrap().free, why.since), (4., Some(1000.)));
        assert!(!work.is_starved(1299.) && work.is_starved(1300.));
        let others = day.works.iter().filter(|w| w.state != State::Queued);
        assert!(others.filter(|w| w.held.is_some()).count() == 0);

        let day = held(look(serde_json::Value::Null), |_| ());
        let work = queued(&day);
        assert!(work.held.is_some() && !work.is_starved(9e9));
        for day in [
            held(serde_json::Value::Null, |_| ()),
            held(look(1.into()), |d| d["health"]["runner"] = false.into()),
            held(look(1.into()), |d| d["health"]["drain"] = true.into()),
            super::day(DAY).unwrap(),
        ] {
            let work = queued(&day);
            assert_eq!((&work.wait, &work.held), (&None, &None));
        }
    }

    #[test]
    fn the_last_look_of_the_runner_counts_more_than_an_old_note() {
        let look = serde_json::json!({"since": 5000, "why": MEMORY});
        let read = |look: &serde_json::Value, note: &str| {
            let day = held(look.clone(), |day| {
                let work = &mut day["loops"][0];
                work["state"] = "waiting:admission".into();
                work["wait"] = "admission".into();
                work["spans"] = serde_json::json!([{"kind": "place", "round": null, "start": 1000,
                    "end": null, "usd": 0, "failed": false, "why": note}]);
            });
            day.works[0].clone()
        };
        let work = read(&look, "psi: memory some avg10 22 > max 10");
        assert_eq!(work.wait.as_deref(), Some("Waits for free memory"));
        assert_eq!(work.held.unwrap().since, Some(5000.), "not 1000");
        let work = read(&serde_json::Value::Null, MEMORY);
        assert_eq!(work.held.unwrap().since, None);
        let work = read(&look, "verify: waits for L364 u7 verify");
        assert_eq!(work.wait.as_deref(), Some("Waits for its turn"));
    }

    #[test]
    fn the_limits_of_the_machine_may_be_missing_or_none() {
        let read = |memory: serde_json::Value| {
            held(serde_json::Value::Null, |day| {
                day["limits"]["min_mem_gb"] = memory.clone();
                day["limits"]["min_disk_gb"] = 20.into();
            })
        };
        let least = |memory| Least {
            memory,
            disk: Some(20.),
        };
        assert_eq!(read(3.5.into()).least, Some(least(Some(3.5))));
        let none = read(serde_json::Value::Null);
        assert_eq!(none.least, Some(least(None)));
        assert_eq!(read(0.into()).least, Some(least(None)), "0 is no limit");
        assert_eq!(super::day(DAY).unwrap().least, None);
    }

    #[test]
    fn reads_a_day() {
        let day = day(DAY).unwrap();
        let count = |g| day.works.iter().filter(|w| w.group() == g).count();
        assert_eq!(Group::ALL.map(count), [2, 2, 1, 1, 4]);
        assert_eq!((day.parallel, day.daily_usd), (Some(3), None));
        assert_eq!(day.spend.len(), 14);
        assert!(day.health.runner);
    }

    #[test]
    fn reads_a_question_as_plain_text() {
        let day = day(DAY).unwrap();
        let work = find(&day, 377);
        let stop = work.stop.as_ref().unwrap();
        assert!(stop.asks);
        assert_eq!(stop.questions.len(), 3);
        assert_eq!(work.since, Some(1798132329));
        assert_eq!(work.last().unwrap().kind, Kind::You);
        assert_eq!(work.last().unwrap().end, None);
    }

    #[test]
    fn a_red_stop_is_told_from_a_question() {
        let day = day(DAY).unwrap();
        let red = find(&day, 380);
        assert!(red.stopped_red());
        assert_eq!(red.stop.as_ref().unwrap().brief, "Red CI");
        assert!(!find(&day, 377).stopped_red());
    }

    #[test]
    fn spans_touch_and_keep_their_rounds() {
        let day = day(DAY).unwrap();
        for w in &day.works {
            for pair in w.spans.windows(2) {
                assert_eq!(pair[0].end, Some(pair[1].start), "L{}", w.id);
            }
        }
        assert!(find(&day, 369).rounds(Kind::Merge) >= 1);
    }

    #[test]
    fn reads_a_day_without_any_work() {
        let day = day(EMPTY).unwrap();
        assert!(day.works.is_empty());
        assert!(!day.health.runner);
    }

    #[test]
    fn reads_one_work_in_detail() {
        let detail = detail(LOOP).unwrap();
        assert_eq!(detail.id, 380);
        assert_eq!(detail.told.len(), 1);
        assert!(!detail.request.is_empty());
        let day = day(DAY).unwrap();
        let red = find(&day, 380).spans.iter().find(|s| s.failed).unwrap();
        assert!(detail.error_in(red).is_some());
    }

    #[test]
    fn other_formats_and_broken_answers_are_told_apart() {
        let other = |n: &str| DAY.replacen("\"format\":1", &format!("\"format\":{n}"), 1);
        assert_eq!(day(&other("2")), Err(Trouble::NewFormat));
        assert_eq!(day(&other("0")), Err(Trouble::OldOrk));
        assert!(matches!(day(&DAY[..200]), Err(Trouble::Broken(_))));
        assert!(matches!(day(""), Err(Trouble::Broken(_))));
        assert!(matches!(day("{\"format\":1}"), Err(Trouble::Broken(_))));
        assert_eq!(day("{\"format\":2}"), Err(Trouble::NewFormat));
    }

    #[test]
    fn names_that_a_later_ork_adds_do_no_harm() {
        let text = DAY
            .replace("\"failed-ci\"", "\"brand-new\"")
            .replace("\"kind\":\"ci\"", "\"kind\":\"moon\"")
            .replacen("\"format\":1", "\"format\":1,\"more\":[1]", 1);
        let day = day(&text).unwrap();
        assert_eq!(find(&day, 380).stop.as_ref().unwrap().brief, "brand-new");
        assert!(
            day.works
                .iter()
                .flat_map(|w| &w.spans)
                .any(|s| s.kind == Kind::Other)
        );
        assert_eq!(state("waiting:moon", false), State::Waiting);
        assert_eq!(state("archived", true), State::Done);
    }

    #[test]
    fn a_failed_read_says_why() {
        let usage = "usage: ork [-h] ...\nork: error: argument cmd: invalid choice: 'snapshot'";
        assert_eq!(trouble(2, usage), Trouble::OldOrk);
        assert_eq!(
            trouble(1, "there is no ork.db in /x; run ork issue <n>"),
            Trouble::NoWorkYet
        );
        assert_eq!(
            trouble(1, "ork.db is damaged; do this\n\n"),
            Trouble::Said("ork.db is damaged; do this".into())
        );
    }

    #[test]
    fn the_end_of_a_limit_is_told_in_local_time() {
        let told = until_words("until 2026-12-23T21:30:00Z".into());
        let clock = crate::format::clock(1798061400.);
        assert_eq!(told, format!("until {clock}"));
        assert_eq!(until_words("until later".into()), "until later");
    }

    #[test]
    fn an_ork_without_spans_or_answer_is_too_old() {
        let first = DAY.replace("\"spans\":", "\"later\":");
        assert_eq!(day(&first), Err(Trouble::OldOrk));
        let usage = "ork loop: error: argument loop_cmd: invalid choice: 'answer'";
        assert_eq!(end_of_action(Some(2), usage), End::TooOld);
        let usage = "ork: error: unrecognized arguments: --since 5";
        assert_eq!(end_of_action(Some(2), usage), End::TooOld);
    }

    #[test]
    fn one_odd_value_spoils_only_itself() {
        let text = DAY
            .replacen("\"version\":\"0.8.1\"", "\"version\":null", 1)
            .replacen("\"issue\":1277", "\"issue\":99999999999", 1)
            .replacen("\"round\":1", "\"round\":-4", 1)
            .replacen("\"id\":388", "\"id\":4294967296", 1);
        assert_ne!(text, DAY);
        let (odd, usual) = (day(&text).unwrap(), day(DAY).unwrap());
        assert_eq!(odd.version, None);
        assert_eq!(usual.works[0].issue, Some(1277));
        assert_eq!(odd.works[0].issue, None);
        assert_eq!(odd.works.len(), usual.works.len() - 1);
    }

    #[test]
    fn a_title_does_not_repeat_the_number_of_its_issue() {
        assert_eq!(
            title("#604: A `setting`\n here", Some(604)),
            "A setting here"
        );
        assert_eq!(title("#604 A setting", Some(604)), "A setting");
        assert_eq!(title("#6041: Another", Some(604)), "#6041: Another");
        assert_eq!(title("#604: Another", Some(12)), "#604: Another");
        assert_eq!(title("#604: No issue", None), "#604: No issue");
        assert_eq!(title("#604:", Some(604)), "#604:");
    }

    #[test]
    fn calls_are_what_ork_expects() {
        let call = answer_call(377, 5, "--by \"me\"\nyes".into());
        assert_eq!(call.args, ["loop", "answer", "L377", "--since", "5"]);
        assert_eq!(call.stdin.as_deref(), Some("--by \"me\"\nyes"));
        assert_eq!(
            resume_call(1, 7).args,
            ["loop", "resume", "L1", "--since", "7"]
        );
        assert_eq!(day_call(1).args, ["snapshot"]);
        assert_eq!(day_call(7).args, ["snapshot", "--days", "7"]);
    }
}
