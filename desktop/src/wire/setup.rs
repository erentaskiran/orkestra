//! `ork setup`, and the commands with which a new user gets to the first work.

use serde::Deserialize;

use super::{last_line, parse, small};
use crate::machine::{Budget, GitHub, Machine, Need, Repo, Runner, Token};
use crate::ork::{Call, Trouble};
use crate::secret::Secret;

/// The only address that this window opens.
pub const DEVICE_PAGE: &str = "https://github.com/login/device";

/// What every repository has to have as a goal before ork takes work for it.
const DONE_COND: &str = "Every task is merged and the tests pass.";

#[derive(Deserialize)]
struct WireSetup {
    version: Option<String>,
    path: String,
    needs: Vec<WireNeed>,
    token: WireToken,
    github: WireGitHub,
    runner: WireRunner,
    budget: WireBudget,
    #[serde(default, deserialize_with = "small")]
    queued: Option<u32>,
    repos: Vec<WireRepo>,
}

#[derive(Deserialize)]
struct WireNeed {
    id: String,
    ok: bool,
    text: Option<String>,
    fix: Option<String>,
}

#[derive(Deserialize)]
struct WireToken {
    set: bool,
    since: Option<i64>,
    refused: bool,
    text: Option<String>,
}

#[derive(Deserialize)]
struct WireGitHub {
    gh: bool,
    login: bool,
    text: Option<String>,
    fix: Option<String>,
}

#[derive(Deserialize)]
struct WireRunner {
    on: bool,
    check: bool,
    failed: Vec<String>,
    other: Option<String>,
    #[serde(default, deserialize_with = "small")]
    check_rounds: Option<u32>,
    check_round_usd: f64,
}

#[derive(Deserialize)]
struct WireBudget {
    round_usd: Option<f64>,
    loop_usd: Option<f64>,
    daily_usd: Option<f64>,
}

#[derive(Deserialize)]
struct WireRepo {
    job: String,
    repo: String,
    landing: Option<String>,
    suite: Option<String>,
    setup: Option<String>,
    ready: bool,
}

#[derive(Deserialize)]
struct WireCode {
    code: String,
    url: String,
}

pub fn setup_call() -> Call {
    Call::new(["setup"])
}

pub fn machine(text: &str) -> Result<Machine, Trouble> {
    let s: WireSetup = parse(text)?;
    let need = |n: WireNeed| Need {
        id: n.id,
        ok: n.ok,
        text: n.text.unwrap_or_default(),
        fix: n.fix,
    };
    let repo = |r: WireRepo| Repo {
        job: r.job,
        folder: r.repo,
        landing: r.landing,
        suite: r.suite.unwrap_or_default(),
        setup: r.setup.unwrap_or_default(),
        ready: r.ready,
    };
    Ok(Machine {
        version: s.version,
        path: s.path,
        needs: s.needs.into_iter().map(need).collect(),
        token: Token {
            set: s.token.set,
            since: s.token.since.map(|t| t as f64),
            refused: s.token.refused,
            text: s.token.text,
        },
        github: GitHub {
            gh: s.github.gh,
            login: s.github.login,
            text: s.github.text,
            fix: s.github.fix,
        },
        runner: Runner {
            on: s.runner.on,
            check: s.runner.check,
            failed: s.runner.failed,
            other: s.runner.other,
            check_rounds: s.runner.check_rounds.unwrap_or(0),
            check_round_usd: s.runner.check_round_usd,
        },
        budget: Budget {
            session: s.budget.round_usd,
            task: s.budget.loop_usd,
            day: s.budget.daily_usd,
        },
        queued: s.queued.unwrap_or(0),
        repos: s.repos.into_iter().map(repo).collect(),
    })
}

/// The one-time code in a line of `ork gh-login`. None for any other line, and for a code that wants
/// to be entered elsewhere.
pub fn login_code(line: &str) -> Option<String> {
    let found: WireCode = serde_json::from_str(line).ok()?;
    (found.url == DEVICE_PAGE).then_some(found.code)
}

pub fn install_call(anyway: bool) -> Call {
    let anyway = anyway.then_some("--anyway");
    Call::new(["install"].into_iter().chain(anyway))
}

pub fn token_call(token: Secret) -> Call {
    Call {
        stdin: Some(token),
        ..Call::new(["token"])
    }
}

pub fn login_call() -> Call {
    Call::new(["gh-login"])
}

pub fn service_call(on: bool) -> Call {
    Call::new(["service", if on { "on" } else { "off" }])
}

/// `--name=value`, so that a value that begins with a dash is no option.
fn option(name: &str, value: &str) -> String {
    format!("--{name}={value}")
}

pub fn new_job_call(job: &str, title: &str) -> Call {
    Call::new([
        "plan-new".to_string(),
        option("id", job),
        "--".into(),
        title.into(),
    ])
}

/// `folder` also makes ork find out again where finished work goes.
pub fn set_job_call(job: &str, folder: Option<&str>, suite: &str, setup: &str) -> Call {
    let mut args = vec!["plan-set".to_string(), job.into()];
    args.extend(folder.map(|f| option("repo", f)));
    args.extend([option("suite", suite), option("setup", setup)]);
    Call::new(args)
}

pub fn goal_call(job: &str) -> Call {
    Call::new(["plan-set", job, &option("done-cond", DONE_COND)])
}

pub fn drafts_call() -> Call {
    Call::new(["plans", "--state", "draft"])
}

pub fn ready_call(job: &str) -> Call {
    Call::new(["plan-move", job, "next"])
}

pub fn preflight_call(job: &str) -> Call {
    Call::new(["preflight", job])
}

/// Whether an installation was refused because of another ork, so that `--anyway` would do it. The
/// other refusals stay with `--anyway`.
pub fn offers_anyway(said: &str) -> bool {
    said.contains("--anyway")
}

/// Whether `ork token` failed only after it had put the token into its file.
pub fn says_token_is_written(said: &str) -> bool {
    said.starts_with("the token is in ")
}

/// Whether ork needs another token first, which this window can give it.
pub fn asks_for_token(said: &str) -> bool {
    said.contains("with `ork token`")
}

/// Whether `plan-new` was refused because the name is taken.
pub fn says_exists(stderr: &str, job: &str) -> bool {
    last_line(stderr) == format!("job {job} exists")
}

/// Whether `plan-move` was refused only because the goal is not written down yet.
pub fn says_no_goal(stderr: &str) -> bool {
    stderr.contains("missing done_cond")
}

/// Whether `plan-move` was refused because work of this job has begun, so it is past that step.
pub fn says_begun(stderr: &str) -> bool {
    said("", stderr).starts_with("open -> ")
}

/// Whether `plans` lists this job with this title.
pub fn lists(stdout: &str, job: &str, title: &str) -> bool {
    let is_it = |line: &str| {
        let (name, rest) = line.split_once(" | ")?;
        let same = name.split_whitespace().nth(1)? == job;
        Some(same && rest.starts_with(&format!("{title} | ")))
    };
    stdout.lines().any(|l| is_it(l) == Some(true))
}

/// What a person reads of a command that failed: what ork said, without its name in front.
pub fn said(stdout: &str, stderr: &str) -> String {
    let text = match stderr.trim() {
        "" => stdout.trim(),
        text => text,
    };
    let bare = ["ork: ", "REFUSED: "]
        .iter()
        .find_map(|p| text.strip_prefix(p));
    bare.unwrap_or(text).to_string()
}

/// Which numbers the tasks of a job have.
pub fn tasks_call(job: &str) -> Call {
    Call::new(["plan-show", job, "-n", "0"])
}

/// A number that no task of this job has, from the answer to `tasks_call`. ork replaces a task that is
/// there without a word, so a line that only looks like a task counts as one. None for another answer.
pub fn free_number(plan: &str, job: &str) -> Option<u32> {
    let head = plan.lines().next()?;
    let names = head.starts_with("# ") && head.contains(&format!("({job} \u{b7} "));
    let number = |line: &str| {
        let digits = line.strip_prefix("- T")?.split(' ').next()?;
        digits.parse::<u32>().ok()
    };
    let last = plan.lines().filter_map(number).max().unwrap_or(0);
    last.checked_add(1).filter(|_| names)
}

/// Adds a work to a job under this number and starts it.
pub fn work_calls(job: &str, number: u32, change: &str, proof: &str) -> [Call; 2] {
    let number = number.to_string();
    let add = [
        "task-add".to_string(),
        job.into(),
        number.clone(),
        option("title", change),
        option("accept", proof),
    ];
    [Call::new(add), Call::new(["loop", "start", job, &number])]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::{done, new};

    #[test]
    fn reads_the_examples() {
        let m = new();
        assert_eq!((m.needs.len(), m.repos.len()), (8, 0));
        assert!(!m.token.set && !m.github.gh && !m.runner.on);
        assert_eq!((m.runner.check_rounds, m.runner.check_round_usd), (10, 0.5));
        assert_eq!((m.budget.session, m.budget.day), (Some(5.), None));
        let m = done();
        assert_eq!(m.token.since, Some(1798191104.));
        assert_eq!((m.repos[0].suite.as_str(), m.queued), ("npm test", 1));
        assert!(m.repos[0].ready && m.repos[0].uses_github());
    }

    #[test]
    fn new_work_takes_a_number_that_no_task_has() {
        let plan = "# My app  (my-app \u{b7} open)\n\n## Goal\n- T40 is only text\n\n## Tasks\n\
            - T1 First | sonnet | after: none | merged | a1\n- T12 Twelfth | sonnet | after: T1 | queued\n";
        assert_eq!(free_number(plan, "my-app"), Some(41));
        let empty = "# My app  (my-app \u{b7} next)\n\n## Proof\n- repo: /a\n";
        assert_eq!(free_number(empty, "my-app"), Some(1));
        assert_eq!(free_number(empty, "app"), None, "another job");
        assert_eq!(free_number("", "my-app"), None);
    }

    #[test]
    fn a_code_for_another_address_is_no_code() {
        let line = r#"{"code":"ABCD-1234","url":"https://github.com/login/device"}"#;
        assert_eq!(login_code(line), Some("ABCD-1234".into()));
        assert_eq!(
            login_code(&line.replace("github.com", "github.example")),
            None
        );
        assert_eq!(login_code("hello"), None);
    }

    #[test]
    fn a_token_is_no_argument_and_does_not_print() {
        let call = token_call(Secret::new("made-up-token"));
        assert_eq!(call.args, ["token"]);
        assert_eq!(call.stdin.as_deref(), Some("made-up-token"));
        assert!(!format!("{call:?}").contains("made-up"));
    }

    #[test]
    fn what_a_person_types_cannot_become_an_option() {
        let call = set_job_call("app", Some("/a b"), "--help", "");
        let args = [
            "plan-set",
            "app",
            "--repo=/a b",
            "--suite=--help",
            "--setup=",
        ];
        assert_eq!(call.args, args);
        let call = new_job_call("app", "--app");
        assert_eq!(call.args, ["plan-new", "--id=app", "--", "--app"]);
    }

    #[test]
    fn the_words_of_ork_are_understood() {
        assert!(says_exists("ork: job app exists\n", "app"));
        assert!(!says_exists("ork: job app exists\n", "ap"));
        let list =
            "draft  app | app | 0/0 merged\ndraft  b-2 | x | 0/0 merged | 1 open questions\n";
        assert!(lists(list, "app", "app") && lists(list, "b-2", "x"));
        assert!(!lists(list, "b", "x") && !lists(list, "app", "ap"));
        assert!(says_no_goal(
            "REFUSED: app cannot go to next: missing done_cond (ork plan-set)"
        ));
        assert!(says_begun(
            "REFUSED: open -> next: open comes with the first attempt, done with"
        ));
        assert_eq!(said("a\n", "ork: b\nc\n"), "b\nc");
        assert_eq!(said("a\n", ""), "a");
    }
}
