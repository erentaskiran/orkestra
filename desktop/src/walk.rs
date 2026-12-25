//! The setup from its first step to its last, and the states between done and not done, against an
//! ork that keeps what it was told (`tests/fake-setup.sh`). The program and the pipes are real.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::guide::{After, Guide, Task};
use crate::machine::{Standing, Step};
use crate::making::Wish;
use crate::ork::tests::{Fake, all};
use crate::ork::{self, Call, Live};
use crate::secret::Secret;
use crate::wire::setup as wire;

const WORKS: [&str; 14] = [
    "git", "socat", "claude", "identity", "token", "gh", "login", "job", "goal", "folder", "suite",
    "ready", "check", "on",
];

/// Long enough after a question for a yes that was meant.
fn later() -> Instant {
    Instant::now() + Duration::from_secs(1)
}

struct Trial {
    fake: Fake,
    guide: Guide,
}

impl Trial {
    fn new(name: &str, there: &[&str]) -> Self {
        let script = concat!(". ", env!("CARGO_MANIFEST_DIR"), "/tests/fake-setup.sh");
        let trial = Trial {
            fake: Fake::new(name, script),
            guide: Guide::default(),
        };
        there.iter().for_each(|f| trial.put(f));
        trial
    }

    fn file(&self, name: &str) -> PathBuf {
        self.fake.0.join(name)
    }

    fn put(&self, name: &str) {
        fs::write(self.file(name), "./test.sh").unwrap();
    }

    fn take(&self, name: &str) {
        fs::remove_file(self.file(name)).unwrap();
    }

    fn look(&mut self) -> Option<Step> {
        let limit = Duration::from_secs(20);
        let text = ork::read_with(&self.fake.program(), &wire::setup_call(), limit);
        let machine = text.and_then(|t| wire::machine(&t));
        self.guide.got(machine, Instant::now());
        self.guide.settle(true, false);
        self.guide.wide(false)
    }

    /// Runs a command and all that follow from it, as the window does. True as in `After::Over`.
    fn run(&mut self, call: Option<Call>) -> bool {
        let mut call = call.expect("the guide has a command");
        loop {
            let program = self.fake.program();
            let (lines, end) = all(&Live::start(move || Ok(program), call));
            lines.into_iter().for_each(|l| self.guide.heard(l));
            if self.guide.is_doing(Task::Login).is_some() {
                let code = self.guide.doing.as_ref().and_then(|d| d.code.clone());
                assert_eq!(code.as_deref(), Some("WDJB-MJHT"));
            }
            match self.guide.end(end) {
                After::Run(next) => call = next,
                After::Over(used) => return used,
            }
        }
    }

    fn token(&mut self, token: &str) -> bool {
        let call = self.guide.try_token(Secret::new(token.to_string()));
        self.run(call)
    }

    fn make(&mut self, folder: &Path, suite: &str) {
        let wish = Wish {
            folder: folder.to_string_lossy().into(),
            suite: suite.into(),
            setup: String::new(),
        };
        let call = self.guide.make(&wish, Path::new("/"));
        self.run(call);
    }
}

#[test]
fn from_nothing_to_a_runner_that_is_on() {
    let mut t = Trial::new("walk", &[]);
    assert_eq!(t.look(), Some(Step::System));
    ["git", "socat"].iter().for_each(|f| t.put(f));
    assert_eq!(t.look(), Some(Step::Claude));
    t.put("claude");
    assert_eq!(t.look(), Some(Step::Token));

    assert!(t.token("bad-made-up-token"), "a refused token has no use");
    let said = t.guide.outcome(Task::Token).unwrap();
    assert!(said.refused && !said.ork.contains("made-up"), "{said:?}");
    assert!(!t.token("offline-made-up-token"), "this one can be right");
    assert_eq!(t.look(), Some(Step::Token));
    assert!(t.token("good-made-up-token"));

    assert_eq!(t.look(), Some(Step::Git));
    t.put("identity");
    t.put("gh");
    assert_eq!(t.look(), Some(Step::Git), "the login is still open");
    let call = t.guide.log_in();
    t.run(call);
    assert_eq!(t.look(), Some(Step::Repo));

    let folder = t.file("myapp");
    fs::create_dir_all(folder.join(".git")).unwrap();
    t.make(&folder, "./tst.sh");
    let said = t.guide.outcome(Task::Repo).unwrap();
    assert_eq!((said.good, said.ork.as_str()), (false, "PREFLIGHT FAILED"));
    assert_eq!(t.look(), Some(Step::Repo));
    t.make(&folder, "./test.sh");
    assert!(t.guide.outcome(Task::Repo).unwrap().good);

    assert_eq!(t.look(), Some(Step::Runner));
    let call = t.guide.turn(true);
    t.run(call);
    assert_eq!(t.look(), Some(Step::Work));
    assert!(t.guide.open);
    t.guide.settle(true, true);
    assert!(!t.guide.open, "the first work closes the setup");
}

/// Closed between `plan-new` and `plan-set`: the job is there and no list of `ork setup` has it.
#[test]
fn a_half_made_job_is_taken_up_and_not_doubled() {
    let mut t = Trial::new(
        "half",
        &["git", "socat", "claude", "identity", "token", "login"],
    );
    t.put("job");
    let folder = t.file("myapp");
    fs::create_dir_all(folder.join(".git")).unwrap();
    assert_eq!(t.look(), Some(Step::Repo));
    t.make(&folder, "./test.sh");
    assert_eq!(t.look(), Some(Step::Runner));
    assert_eq!(t.guide.memory.job.as_deref(), Some("myapp"));
}

#[test]
fn a_machine_that_works_is_left_alone_in_every_mixed_state() {
    use Standing::{Done, Note, Open};
    // Its name, the files that are gone, the files that are there too, and how a step stands then.
    let states = [
        ("all", "", "", Step::Runner, Done),
        ("name", "identity", "", Step::Git, Done),
        ("socat", "socat", "", Step::System, Note),
        ("claude", "claude", "", Step::Claude, Note),
        ("gone", "token", "", Step::Token, Note),
        ("nogh", "gh login", "", Step::Git, Done),
        ("ghpr", "login", "pr", Step::Git, Note),
        ("check", "check", "", Step::Runner, Done),
        ("refused", "", "refused", Step::Token, Open),
    ];
    for (name, gone, put, step, standing) in states {
        let mut t = Trial::new(&format!("mixed-{name}"), &WORKS);
        gone.split_whitespace().for_each(|f| t.take(f));
        put.split_whitespace().for_each(|f| t.put(f));
        t.look();
        assert!(!t.guide.open, "{name}: the setup opened by itself");
        assert_eq!(t.guide.standing(step, true), standing, "{name}");
    }
}

#[test]
fn off_on_purpose_stays_closed_and_another_orks_runner_stays_untouched() {
    let mut t = Trial::new("off", &WORKS);
    t.look();
    let call = t.guide.turn(false);
    t.run(call);
    t.look();
    assert!(!t.guide.open && !t.guide.machine.as_ref().unwrap().runner.on);
    t.put("other");
    let call = t.guide.turn(true);
    t.run(call);
    assert!(t.guide.outcome(Task::TurnOn).unwrap().refused);
    assert!(!t.file("on").exists());
}

/// The runner on this machine is that of another ork, beside which this one was installed before.
#[test]
fn an_update_beside_another_ork_needs_a_second_yes_and_then_works() {
    let mut t = Trial::new("beside", &WORKS);
    t.put("other");
    t.look();
    for _ in 0..2 {
        let call = t.guide.start_update();
        t.run(call);
        assert!(t.guide.outcome(Task::Update).unwrap().is_other_ork());
        assert!(t.guide.go_beside(later()).is_none(), "nobody was asked");
    }
    t.guide.ask_beside(Task::Update, Instant::now());
    t.guide.no_beside();
    assert!(t.guide.go_beside(later()).is_none(), "the answer was no");
    t.guide.ask_beside(Task::Update, Instant::now());
    assert!(
        t.guide.go_beside(Instant::now()).is_none(),
        "a double click"
    );
    let call = t.guide.go_beside(later());
    assert_eq!(call.as_ref().unwrap().args, ["install", "--anyway"]);
    t.run(call);
    assert!(t.guide.outcome(Task::Update).unwrap().good);
    t.look();
    let version = t.guide.machine.as_ref().unwrap().version.clone();
    assert_eq!(version.as_deref(), Some("0.9.0"));
    let next = t.guide.start_update();
    assert_eq!(next.unwrap().args, ["install"], "the yes was for one time");
}

#[test]
fn a_refused_update_that_was_left_is_not_offered_again() {
    let mut t = Trial::new("left", &WORKS);
    t.put("other");
    fs::write(t.file("version"), "0.0.1").unwrap();
    t.look();
    t.guide.package = Some("/p".into());
    let home = PathBuf::from("/home/ada");
    let offered = |t: &mut Trial| {
        t.look();
        let machine = t.guide.machine.as_mut().unwrap();
        machine.path = "/home/ada/.local/share/orkestra-cli/0.0.1/cli/ork.py".into();
        t.guide.update(&home).is_some()
    };
    assert!(offered(&mut t));
    let call = t.guide.start_update();
    t.run(call);
    t.guide.close_notice(Task::Update);
    assert!(!offered(&mut t));
    t.take("other");
    assert!(offered(&mut t), "that ork is out of the way now");
}

#[test]
fn anyway_is_offered_only_where_it_helps() {
    for (there, asks) in [
        ("db", true),
        ("other", true),
        ("moved", false),
        ("broken", false),
    ] {
        let mut t = Trial::new(&format!("refusal-{there}"), &[there]);
        let call = t.guide.install();
        t.run(call);
        let outcome = t.guide.outcome(Task::Install).unwrap();
        assert!(
            !outcome.good && outcome.is_other_ork() == asks,
            "{outcome:?}"
        );
        assert_eq!(outcome.text.contains("another ork"), asks);
        t.guide.ask_beside(Task::Install, Instant::now());
        assert_eq!(t.guide.go_beside(later()).is_some(), asks);
    }
}

#[test]
fn a_token_that_is_written_but_not_set_is_not_said_to_be_lost() {
    let mut t = Trial::new("half-token", &[]);
    assert!(!t.token("half-made-up-token"), "it is needed once more");
    let outcome = t.guide.outcome(Task::Token).unwrap();
    assert!(outcome.text.contains("is written down") && !outcome.good);
    t.token("offline-made-up-token");
    let outcome = t.guide.outcome(Task::Token).unwrap();
    assert!(outcome.text.contains("not kept yet"));
}

/// The window knows some refusals by their words, and the fake ork has to say the same ones.
#[test]
fn the_ork_of_this_repository_says_what_the_fake_one_says() {
    let ork = Path::new(env!("CARGO_MANIFEST_DIR")).join("../cli/orkloop");
    let fake = include_str!("../tests/fake-setup.sh");
    for (file, words) in [
        ("loop/versions.py", "starts another ork, "),
        ("loop/versions.py", "another ork made "),
        (
            "loop/versions.py",
            "; two orks must not work on one database. ",
        ),
        (
            "loop/versions.py",
            "let a wrapper in ~/.local/bin/ork start it; --anyway installs this one beside",
        ),
        (
            "loop/versions.py",
            "The unit files of the version before are back; ",
        ),
        ("loop/versions.py", "the old version runs again"),
        ("loop/versions.py", "the runner runs it"),
        ("loop/service_switch.py", "; ork changes nothing."),
        ("loop/service_switch.py", "the runner is off: "),
        ("round/agent_token.py", "the token is in "),
        ("round/agent_token.py", "Claude refuses this token"),
        ("round/agent_token.py", "again to complete it"),
        ("plan/jobs.py", " exists"),
    ] {
        let text = fs::read_to_string(ork.join(file)).unwrap();
        assert!(text.contains(words), "{file} has no longer: {words}");
        assert!(fake.contains(words), "the fake ork does not say: {words}");
    }
}
