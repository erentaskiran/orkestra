//! The only place that knows how ork writes its answers and how it wants to be called.

pub mod record;
pub mod setup;

use serde::{Deserialize, Deserializer};

use crate::lack::{Cause, Held, Lack, Room};
use crate::model::{
    Answer, Change, Choice, Day, Detail, Health, Kind, Least, May, Pause, Span, State, Step, Stop,
    Thing, Unit, Want, Work,
};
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

/// Ends it only when it has not started yet.
pub fn cancel_queued_call(id: u32, since: Option<i64>) -> Call {
    let mut call = loop_call("cancel", id, since, None);
    call.args.insert(3, "--queued".into());
    call
}

fn call(args: &[&str]) -> Call {
    Call::new(args.iter().copied())
}

/// All events of one work, from its beginning until now. The lines right behind the places in `past`
/// are left out: the reader has died on them.
pub fn replay_call(id: u32, past: &[&str]) -> Call {
    let mut args = vec!["replay".to_owned(), format!("L{id}")];
    add_places(&mut args, "--past", past);
    Call::new(args)
}

/// The events of all works from now on, or from behind these places on.
pub fn watch_call(from: &[&str], past: &[&str]) -> Call {
    let mut args = vec!["watch".to_owned()];
    add_places(&mut args, "--from", from);
    add_places(&mut args, "--past", past);
    Call::new(args)
}

fn add_places(args: &mut Vec<String>, option: &str, places: &[&str]) {
    if !places.is_empty() {
        args.extend([option.to_owned(), places.join(",")]);
    }
}

/// Makes a work of an issue that is open.
pub fn issue_call(number: u32, job: &str) -> Call {
    call(&["issue", &number.to_string(), &format!("--job={job}")])
}

/// Opens an issue with this text and makes a work of it. A dry one only says where it would stand.
pub fn new_issue_call(text: &str, job: &str, dry: bool) -> Call {
    let args = ["issue".to_owned(), "--new".into(), format!("--job={job}")];
    let dry = dry.then(|| "--dry-run".to_owned());
    Call {
        stdin: Some(Secret::new(text)),
        ..Call::new(args.into_iter().chain(dry))
    }
}

/// The repository in which a new issue would stand, and whether everybody can read it there.
pub fn stands(said: &str) -> Option<(String, Option<bool>)> {
    #[derive(Deserialize)]
    struct WireStands {
        repo: String,
        public: Option<bool>,
    }
    let line = said.lines().rfind(|l| l.starts_with('{'))?;
    let stands: WireStands = serde_json::from_str(line).ok()?;
    Some((stands.repo, stands.public))
}

/// The number of the work that ork has made, from its words.
pub fn new_work(said: &str) -> Option<u32> {
    let mut words = said.split_whitespace();
    words.find_map(|word| {
        let word = word.trim_end_matches(|c: char| c.is_ascii_punctuation());
        word.strip_prefix('L')?.parse().ok()
    })
}

pub fn drain_call(on: bool) -> Call {
    match on {
        true => call(&["loop", "drain"]),
        false => call(&["loop", "drain", "--off"]),
    }
}

pub fn pause_all_call(now: bool) -> Call {
    match now {
        true => call(&["loop", "pause", "--all", "--now"]),
        false => call(&["loop", "pause", "--all"]),
    }
}

pub fn resume_all_call() -> Call {
    call(&["loop", "resume", "--all"])
}

pub fn pause_now_call(id: u32) -> Call {
    call(&["loop", "pause", &format!("L{id}"), "--now"])
}

/// The command that the agent of a work waits for, as ork finds it among the processes.
#[derive(Clone, PartialEq, Debug)]
pub struct Waiting {
    /// In the words of ork, which it wants back as they are.
    pub started: String,
    pub line: String,
}

/// Asks which command the agent waits for. Nothing is ended.
pub fn waiting_call(id: u32) -> Call {
    call(&["loop", "end-command", &format!("L{id}")])
}

/// What ork said to `waiting_call`.
pub fn waiting(said: &str) -> Option<Waiting> {
    let (head, rest) = said.split_once('\n')?;
    let (_, started) = head.rsplit_once("started ")?;
    let (line, _) = rest.rsplit_once("\nNothing is changed.")?;
    Some(Waiting {
        started: started.trim().into(),
        line: line.into(),
    })
}

/// The line of a pause about a step that went on although it was to end.
pub fn could_not_stop(said: &str) -> Option<&str> {
    said.lines()
        .find(|line| line.contains("could not be stopped"))
}

/// Ends that command, and no other one that runs by then.
pub fn end_command_call(id: u32, started: &str) -> Call {
    let id = format!("L{id}");
    call(&["loop", "end-command", &id, "--started", started, "--yes"])
}

/// The command that ork gave for letting something in, for this very stop. `usd` puts another sum in
/// the place of the one that it names. None when it is no such command.
pub fn allow_call(id: u32, since: i64, command: &[String], usd: Option<f64>) -> Option<Call> {
    let begin = ["ork", "loop", "resume", &format!("L{id}")];
    if command.len() < begin.len() || command.iter().zip(begin).any(|(word, b)| word != b) {
        return None;
    }
    let word = |word: &String| match (word.strip_prefix(LOOP_USD), usd) {
        (Some(_), Some(usd)) => format!("{LOOP_USD}{usd}"),
        _ => word.clone(),
    };
    let mut args: Vec<String> = command[1..].iter().map(word).collect();
    args.extend(["--since".into(), since.to_string()]);
    Some(Call { args, stdin: None })
}

const LOOP_USD: &str = "budget.loop_usd=";

/// How to ask ork which options one of its commands has.
pub fn help_call(verb: &[&str]) -> Call {
    call(&[verb, &["--help"]].concat())
}

/// The words of a line for a shell, where only quotes are special. None when a quote is open.
fn shell_words(line: &str) -> Option<Vec<String>> {
    let mut words = Vec::new();
    let mut word: Option<String> = None;
    let mut quote = None;
    for letter in line.chars() {
        match (quote, letter) {
            (Some(open), _) if letter == open => quote = None,
            (None, '\'' | '"') => {
                quote = Some(letter);
                word.get_or_insert_default();
            }
            (None, ' ') => words.extend(word.take()),
            _ => word.get_or_insert_default().push(letter),
        }
    }
    words.extend(word);
    quote.is_none().then_some(words)
}

/// What the end of an action means.
#[derive(Clone, Debug, PartialEq)]
pub enum End {
    Done,
    /// A rule of ork said no, and nothing was changed.
    Refused,
    /// This ork does not know the command, so nothing was changed.
    TooOld,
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
    // ork can show something below its reason, such as the command that runs now.
    let mut lines = text.lines().rev().filter(|l| !l.trim().is_empty());
    let line = lines.clone().find(|l| l.starts_with("ork: "));
    let line = line.or_else(|| lines.next());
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
    #[serde(default)]
    paused: Option<WirePaused>,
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
    #[serde(default)]
    job: Option<String>,
    repo: String,
    title: String,
    #[serde(default)]
    short: Option<String>,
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
    #[serde(default)]
    ended_why: Option<String>,
    #[serde(default)]
    failing: Option<Vec<String>>,
    #[serde(default)]
    failing_more: Option<u32>,
    #[serde(default)]
    findings: Option<Vec<record::WireFinding>>,
}

#[derive(Deserialize)]
struct WireStep {
    role: String,
    model: Option<String>,
    since: i64,
    #[serde(default)]
    can_end: Option<bool>,
}

/// `ork loop pause --all` is in force.
#[derive(Deserialize)]
struct WirePaused {
    since: Option<f64>,
    #[serde(default)]
    now: bool,
}

#[derive(Deserialize)]
struct WireStop {
    reason: String,
    detail: String,
    questions: Vec<String>,
    /// Only a newer ork has them. The question stands also without them.
    #[serde(default)]
    choices: serde_json::Value,
    #[serde(default)]
    wants: Vec<WireWant>,
    command: Option<String>,
}

/// Answers to one question.
#[derive(Deserialize)]
struct WireChoice {
    answers: Vec<WireAnswer>,
    advised: Option<usize>,
    why: Option<String>,
}

#[derive(Deserialize)]
struct WireAnswer {
    text: String,
    cost: Option<String>,
}

#[derive(Deserialize)]
struct WireWant {
    limit: String,
    /// A path for a file, else a number.
    wants: serde_json::Value,
    #[serde(default)]
    claimed: bool,
    answer: String,
    change: Option<WireChange>,
    change_command: Option<String>,
}

#[derive(Deserialize)]
struct WireChange {
    before: Vec<String>,
    after: Vec<String>,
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
            paused: d.paused.map(|p| Pause {
                since: p.since.unwrap_or(d.now as f64),
                now: p.now,
            }),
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
        job: l.job,
        repo: l.repo,
        title: title(&l.title, l.issue),
        short: l.short,
        issue: l.issue,
        issue_url: l.issue_url,
        pull: l.pr,
        pull_url: l.pr_url,
        state: state(&l.state, l.ended.is_some()),
        step: l.step.map(|s| Step {
            role: s.role,
            model: s.model,
            since: s.since as f64,
            can_end: s.can_end,
        }),
        created: l.created as f64,
        ended: l.ended.map(|t| t as f64),
        since: l.since,
        usd: l.usd,
        wait,
        held,
        stop: l.stop.map(stop),
        spans: spans.into_iter().map(span).collect(),
        ended_why: l.ended_why,
        failing: l.failing.unwrap_or_default(),
        failing_more: l.failing_more.unwrap_or(0),
        findings: l
            .findings
            .into_iter()
            .flatten()
            .map(record::finding)
            .collect(),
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
        choices: choices(s.choices),
        wants: s.wants.into_iter().filter_map(want).collect(),
        command: s.command.as_deref().and_then(shell_words),
    }
}

fn choices(value: serde_json::Value) -> Vec<Option<Choice>> {
    let all: Vec<Option<WireChoice>> = serde_json::from_value(value).unwrap_or_default();
    let choice = |c: WireChoice| Choice {
        answers: c
            .answers
            .into_iter()
            .map(|WireAnswer { text, cost }| Answer { text, cost })
            .collect(),
        advised: c.advised,
        why: c.why,
    };
    all.into_iter().map(|c| c.map(choice)).collect()
}

/// None for a file without its name.
fn want(w: WireWant) -> Option<Want> {
    let thing = match (w.limit.as_str(), w.wants.as_f64()) {
        ("files", _) => Thing::File(w.wants.as_str()?.into()),
        ("budget.loop_usd", Some(usd)) => Thing::Usd(usd),
        (_, value) => Thing::Limit(w.limit, value),
    };
    let command = w.change_command.as_deref().and_then(shell_words);
    Some(Want {
        thing,
        may: match w.answer.as_str() {
            "allow" => May::Allow,
            "never" => May::Never,
            "already" => May::Already,
            _ => May::Unknown,
        },
        claimed: w.claimed,
        change: w.change.zip(command).map(|(change, command)| Change {
            before: change.before,
            after: change.after,
            command,
        }),
    })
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
    fn a_work_says_why_it_ended_and_what_a_review_found() {
        let mut day: serde_json::Value = serde_json::from_str(DAY).unwrap();
        let work = &mut day["loops"][0];
        work["ended_why"] = "It used its 28 USD; 4 tests still fail.".into();
        work["failing"] = serde_json::json!(["t.py::test_a"]);
        work["failing_more"] = 3.into();
        work["findings"] = serde_json::json!([
            {"round": 5, "at": 90, "text": "It counts twice.", "file": "a.py", "line": 7, "repaired": 120},
            {"round": 5, "at": 80, "text": "No place.", "file": null, "line": null, "repaired": null}]);
        let day = super::day(&day.to_string()).unwrap();
        let work = &day.works[0];
        assert!(work.ended_why.as_ref().unwrap().starts_with("It used"));
        assert_eq!((work.failing.len(), work.failing_more), (1, 3));
        let found = &work.findings[0];
        assert_eq!(found.place, Some(("a.py".into(), 7)));
        assert_eq!(
            (&*found.text, found.repaired),
            ("It counts twice.", Some(120.))
        );
        assert_eq!(work.findings[1].place, None);
        assert!(day.works[1].findings.is_empty(), "an older ork");
    }

    #[test]
    fn a_pause_of_all_works_says_since_when() {
        let mut day: serde_json::Value = serde_json::from_str(DAY).unwrap();
        let read = |day: &serde_json::Value| super::day(&day.to_string()).unwrap();
        assert_eq!(read(&day).health.paused, None, "an older ork");
        day["paused"] = serde_json::json!({"since": 5000, "now": true});
        let work = day["loops"].as_array().unwrap();
        let place = work.iter().position(|w| w["step"].is_object()).unwrap();
        day["loops"][place]["step"]["can_end"] = false.into();
        let day = read(&day);
        let (since, now) = (5000., true);
        assert_eq!(day.health.paused, Some(Pause { since, now }));
        let step = day.works[place].step.as_ref().unwrap();
        assert_eq!(step.can_end, Some(false));
        let said =
            "L1 paused; no unit runs\nL2 paused; u3 (green) could not be stopped and still runs";
        assert!(could_not_stop(said).unwrap().starts_with("L2"));
        assert_eq!(could_not_stop("L1 paused; u2 (verify) finishes"), None);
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
        let count = |g| day.works.iter().filter(|w| w.state == g).count();
        let states = [State::Parked, State::Queued, State::Paused, State::Done];
        assert_eq!(states.map(count), [2, 1, 1, 3]);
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
        let last = work.spans.last().unwrap();
        assert_eq!(last.kind, Kind::You);
        assert_eq!(last.end, None);
    }

    #[test]
    fn reads_the_answers_beside_their_questions() {
        let with = |choices: &str| {
            let there = "allow only 200 from now on?\"]";
            assert!(DAY.contains(there));
            let text = DAY.replacen(there, &format!("{there},\"choices\":{choices}"), 1);
            let day = day(&text).unwrap();
            find(&day, 377).stop.as_ref().unwrap().choices.clone()
        };
        let one = r#"{"answers":[{"text":"The order.","cost":null},{"text":"Each gift.",
            "cost":"A day."}],"advised":0,"why":"It is simple."}"#;
        let choices = with(&format!("[{one},null,null]"));
        assert_eq!(choices.len(), 3);
        let first = choices[0].as_ref().unwrap();
        assert_eq!(first.answers[1].cost.as_deref(), Some("A day."));
        assert_eq!(
            (first.advised, first.why.as_deref()),
            (Some(0), Some("It is simple."))
        );
        assert!(
            with("\"new\"").is_empty(),
            "the question stands without them"
        );
        assert!(
            find(&day(DAY).unwrap(), 377)
                .stop
                .as_ref()
                .unwrap()
                .choices
                .is_empty()
        );
    }

    #[test]
    fn a_red_stop_is_told_from_a_question() {
        let day = day(DAY).unwrap();
        let red = find(&day, 380);
        assert_eq!(red.stop.as_ref().unwrap().brief, "Red CI");
    }

    #[test]
    fn spans_touch_and_keep_their_rounds() {
        let day = day(DAY).unwrap();
        for w in &day.works {
            for pair in w.spans.windows(2) {
                assert_eq!(pair[0].end, Some(pair[1].start), "L{}", w.id);
            }
        }
        let merges = find(&day, 369)
            .spans
            .iter()
            .filter(|s| s.kind == Kind::Merge);
        assert!(merges.map(|s| s.round).max() >= Some(1));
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
    fn a_line_for_a_shell_comes_apart_as_ork_put_it_together() {
        let words = shell_words(r#"ork loop resume L1 --allow-file 'a b'"'"'s.txt' ''"#).unwrap();
        assert_eq!(words[4..], ["--allow-file", "a b's.txt", ""]);
        assert_eq!(shell_words("ork 'open"), None);
    }

    #[test]
    fn a_stop_says_what_it_wants() {
        let stop: WireStop = serde_json::from_str(
            r#"{"reason":"question","detail":"","questions":[],"about":"limit",
            "command":"ork loop resume L1 --allow-file a.py --set budget.loop_usd=24.5",
            "wants":[
                {"limit":"files","unit":"file","wants":"a.py","claimed":true,"answer":"allow",
                 "change":{"line":3,"before":[],"after":["x"]},
                 "change_command":"ork loop resume L1 --allow-change a.py"},
                {"limit":"files","unit":"file","wants":null,"claimed":true,"answer":"unknown"},
                {"limit":"budget.loop_usd","unit":"usd","wants":24.5,"claimed":false,"answer":"allow"},
                {"limit":"loop.max_rounds","unit":"rounds","wants":4,"claimed":false,"answer":"later"}]}"#,
        )
        .unwrap();
        let stop = super::stop(stop);
        let things: Vec<&Thing> = stop.wants.iter().map(|w| &w.thing).collect();
        assert_eq!(things.len(), 3, "a file without a name is nothing to show");
        assert_eq!(*things[0], Thing::File("a.py".into()));
        assert_eq!(*things[1], Thing::Usd(24.5));
        assert_eq!(stop.wants[2].may, May::Unknown);
        let change = stop.wants[0].change.as_ref().unwrap();
        assert_eq!(change.command[3..], ["L1", "--allow-change", "a.py"]);
        let command = stop.command.unwrap();
        assert_eq!(command.last().unwrap(), "budget.loop_usd=24.5");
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
        assert_eq!(watch_call(&[], &[]).args, ["watch"]);
        assert_eq!(
            watch_call(&["L1/u2:9:7", "L3/u1:0:-"], &[]).args,
            ["watch", "--from", "L1/u2:9:7,L3/u1:0:-"]
        );
        assert_eq!(day_call(1).args, ["snapshot"]);
        assert_eq!(day_call(7).args, ["snapshot", "--days", "7"]);
    }
}
