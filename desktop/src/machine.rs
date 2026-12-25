//! What this machine has and lacks for ork, and what a person still has to do. Without a word about
//! how ork writes it down; `wire::setup` fills it.

use crate::model::Time;

#[derive(Clone, Debug, PartialEq)]
pub struct Need {
    pub id: String,
    pub ok: bool,
    pub text: String,
    /// The commands that repair it, one per line.
    pub fix: Option<String>,
}

impl Need {
    /// Short of memory or disk. That changes from hour to hour, and no package helps, so it holds up
    /// no step of the setup.
    pub fn is_room(&self) -> bool {
        matches!(self.id.as_str(), "memory" | "disk")
    }
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Token {
    pub set: bool,
    pub since: Option<Time>,
    /// Claude did not take it in the last session.
    pub refused: bool,
    /// Why a file that is named gives no token.
    pub text: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct GitHub {
    pub gh: bool,
    pub login: bool,
    pub text: Option<String>,
    pub fix: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Runner {
    pub on: bool,
    /// Whether the sandbox check passed for the Claude Code that is installed now.
    pub check: bool,
    pub failed: Vec<String>,
    /// The ork of an installed runner that is not this one.
    pub other: Option<String>,
    pub check_rounds: u32,
    pub check_round_usd: f64,
}

/// Limits in dollars, None for no limit.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Budget {
    pub session: Option<f64>,
    pub task: Option<f64>,
    pub day: Option<f64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Repo {
    pub job: String,
    pub folder: String,
    pub landing: Option<String>,
    pub suite: String,
    pub setup: String,
    pub ready: bool,
}

impl Repo {
    pub fn uses_github(&self) -> bool {
        self.landing.as_deref() == Some("pr")
    }

    /// What becomes of finished work.
    pub fn end(&self) -> &'static str {
        match self.landing.as_deref() {
            Some("pr") => "finished work goes through a pull request on GitHub",
            Some("gitea") => "finished work goes through a pull request on Gitea",
            _ => "finished work is merged on this machine",
        }
    }
}

/// Everything `ork setup` said in one answer.
#[derive(Clone, Debug, PartialEq)]
pub struct Machine {
    pub version: Option<String>,
    pub path: String,
    pub needs: Vec<Need>,
    pub token: Token,
    pub github: GitHub,
    pub runner: Runner,
    pub budget: Budget,
    pub queued: u32,
    pub repos: Vec<Repo>,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, PartialOrd, Ord)]
pub enum Step {
    System,
    Claude,
    Token,
    Git,
    Repo,
    Runner,
    Work,
}

impl Step {
    pub const ALL: [Step; 7] = [
        Step::System,
        Step::Claude,
        Step::Token,
        Step::Git,
        Step::Repo,
        Step::Runner,
        Step::Work,
    ];

    pub fn name(self) -> &'static str {
        match self {
            Step::System => "System packages",
            Step::Claude => "Claude Code",
            Step::Token => "Claude token",
            Step::Git => "Git and GitHub",
            Step::Repo => "First repository",
            Step::Runner => "Runner",
            Step::Work => "First work",
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Standing {
    /// Nothing to do.
    Done,
    /// Something is not as it should be, but work goes on without it.
    Note,
    /// Somebody has to do this.
    Open,
}

/// What ork cannot know.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Known {
    /// The user wants to go on without GitHub.
    pub no_github: bool,
    /// The user wants to go on without what the system lacks now.
    pub skips: bool,
    /// ork has work, or had some in the last days.
    pub has_work: bool,
}

impl Machine {
    pub fn need(&self, id: &str) -> Option<&Need> {
        self.needs.iter().find(|n| n.id == id)
    }

    fn lacks(&self, id: &str) -> bool {
        self.need(id).is_some_and(|n| !n.ok)
    }

    /// The needs of the system that are not met, without one that only waits for another.
    pub fn missing(&self) -> Vec<&Need> {
        let own = |n: &&Need| !n.ok && !matches!(n.id.as_str(), "claude" | "identity");
        let first = |n: &&Need| !(n.id == "userns" && self.lacks("bwrap"));
        self.needs.iter().filter(own).filter(first).collect()
    }

    pub fn no_identity(&self) -> bool {
        self.lacks("identity")
    }

    pub fn first_ready(&self) -> Option<&Repo> {
        self.repos.iter().find(|r| r.ready)
    }

    /// Whether ork works here. Then only a refused token needs somebody: the other needs are about a
    /// new machine, and this one shows that it can do without.
    pub fn works(&self) -> bool {
        self.runner.on && self.first_ready().is_some()
    }

    /// Whether somebody has brought ork to work here before, so that the window does not open on the
    /// setup by itself. The runner may be off on purpose.
    pub fn was_set_up(&self, known: Known) -> bool {
        known.has_work || self.first_ready().is_some() && (self.runner.on || self.runner.check)
    }

    pub fn standing(&self, step: Step, known: Known) -> Standing {
        let wrong = match self.works() {
            true => Standing::Note,
            false => Standing::Open,
        };
        let when = |bad: bool, how: Standing| if bad { how } else { Standing::Done };
        match step {
            Step::System => match self.missing() {
                missing if missing.is_empty() => Standing::Done,
                missing if missing.iter().all(|n| n.is_room()) => Standing::Note,
                _ if known.skips => Standing::Note,
                _ => wrong,
            },
            Step::Claude => when(self.lacks("claude"), wrong),
            Step::Token if self.token.refused => Standing::Open,
            Step::Token => when(!self.token.set, wrong),
            Step::Git => self.git(known),
            Step::Repo => when(self.first_ready().is_none(), Standing::Open),
            Step::Runner => when(!self.runner.on, Standing::Open),
            Step::Work => when(!known.has_work, Standing::Open),
        }
    }

    /// The tests of a ready repository ran with a git name, so one is there, at least for it. GitHub
    /// is a choice, unless finished work of a repository goes there.
    fn git(&self, known: Known) -> Standing {
        let ready = self.first_ready().is_some();
        let needed = self.repos.iter().any(|r| r.ready && r.uses_github());
        match self.github.login {
            _ if self.no_identity() && !ready => Standing::Open,
            true => Standing::Done,
            false if needed => Standing::Note,
            false if ready || known.no_github => Standing::Done,
            false => Standing::Open,
        }
    }

    pub fn first_open(&self, known: Known) -> Option<Step> {
        let open = |s: &Step| self.standing(*s, known) == Standing::Open;
        Step::ALL.into_iter().find(open)
    }
}

/// Whether version `a` comes after `b`. False when one of them is no version.
pub fn is_newer(a: &str, b: &str) -> bool {
    let parts = |v: &str| {
        let all: Option<Vec<u32>> = v.split('.').map(|n| n.parse().ok()).collect();
        all.filter(|v| v.len() == 3)
    };
    matches!((parts(a), parts(b)), (Some(a), Some(b)) if a > b)
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::wire;
    use Standing::*;

    pub fn new() -> Machine {
        wire::setup::machine(include_str!("../tests/fixtures/setup-new.json")).unwrap()
    }

    pub fn done() -> Machine {
        wire::setup::machine(include_str!("../tests/fixtures/setup-done.json")).unwrap()
    }

    fn fail(m: &mut Machine, id: &str) {
        m.needs.iter_mut().find(|n| n.id == id).unwrap().ok = false;
    }

    const NOTHING: Known = Known {
        no_github: false,
        skips: false,
        has_work: false,
    };

    fn all(m: &Machine, known: Known) -> [Standing; 7] {
        Step::ALL.map(|s| m.standing(s, known))
    }

    #[test]
    fn a_new_need_holds_up_the_setup_and_little_room_only_says_so() {
        let mut m = done();
        m.runner.on = false;
        let short = |id: &str| Need {
            id: id.into(),
            ok: false,
            text: "3 GB free".into(),
            fix: None,
        };
        m.needs.push(short("memory"));
        assert_eq!(m.standing(Step::System, NOTHING), Note);
        assert_ne!(m.first_open(NOTHING), Some(Step::System));
        m.needs.push(short("curl"));
        assert_eq!(m.first_open(NOTHING), Some(Step::System));
        assert_eq!(m.missing().len(), 2);
    }

    #[test]
    fn a_new_machine_goes_from_step_to_step() {
        let (mut m, full) = (new(), done());
        assert_eq!(all(&m, NOTHING), [Open; 7]);
        assert!(!m.was_set_up(NOTHING));
        let at = |m: &Machine| m.first_open(NOTHING);
        assert_eq!(at(&m), Some(Step::System));
        let names: Vec<_> = m.missing().iter().map(|n| n.id.as_str()).collect();
        assert_eq!(names, ["userns", "socat"]);
        m.needs = full.needs.clone();
        fail(&mut m, "claude");
        assert_eq!(at(&m), Some(Step::Claude));
        m.needs = full.needs.clone();
        assert_eq!(at(&m), Some(Step::Token));
        m.token = full.token.clone();
        assert_eq!(at(&m), Some(Step::Git));
        m.github = full.github.clone();
        assert_eq!(at(&m), Some(Step::Repo));
        m.repos = full.repos.clone();
        assert_eq!(at(&m), Some(Step::Runner));
        m.runner = full.runner.clone();
        assert_eq!(at(&m), Some(Step::Work));
        let known = Known {
            has_work: true,
            ..NOTHING
        };
        assert_eq!(m.first_open(known), None);
    }

    #[test]
    fn a_machine_that_works_needs_nothing_for_a_new_one() {
        let mut m = done();
        for id in ["identity", "socat", "claude"] {
            fail(&mut m, id);
        }
        m.token.set = false;
        assert!(m.works() && m.was_set_up(NOTHING));
        assert_eq!(m.standing(Step::System, NOTHING), Note);
        assert_eq!(m.standing(Step::Claude, NOTHING), Note);
        assert_eq!(m.standing(Step::Token, NOTHING), Note);
        assert_eq!(m.standing(Step::Git, NOTHING), Done);
        assert_eq!(m.first_open(NOTHING), Some(Step::Work));
    }

    #[test]
    fn a_name_that_is_set_in_a_repository_is_enough() {
        let mut m = done();
        fail(&mut m, "identity");
        m.runner.on = false;
        assert_eq!(m.standing(Step::Git, NOTHING), Done);
        m.repos[0].ready = false;
        assert_eq!(m.standing(Step::Git, NOTHING), Open);
    }

    #[test]
    fn github_is_a_choice_until_a_repository_needs_it() {
        let mut m = done();
        m.github = new().github;
        assert_eq!(m.standing(Step::Git, NOTHING), Note);
        m.repos[0].landing = Some("local".into());
        assert_eq!(m.standing(Step::Git, NOTHING), Done);
        m.repos.clear();
        assert_eq!(m.standing(Step::Git, NOTHING), Open);
        let without = Known {
            no_github: true,
            ..NOTHING
        };
        assert_eq!(m.standing(Step::Git, without), Done);
        fail(&mut m, "identity");
        assert_eq!(m.standing(Step::Git, without), Open);
    }

    #[test]
    fn a_refused_token_needs_somebody_also_where_all_works() {
        let mut m = done();
        m.token.refused = true;
        assert!(m.was_set_up(NOTHING));
        assert_eq!(m.first_open(NOTHING), Some(Step::Token));
    }

    #[test]
    fn a_runner_that_is_off_on_purpose_does_not_bring_the_setup_back() {
        let mut m = done();
        m.runner.on = false;
        assert!(m.was_set_up(NOTHING));
        assert_eq!(m.first_open(NOTHING), Some(Step::Runner));
        // Claude Code was updated since: the check that passed was for another program.
        m.runner.check = false;
        assert!(!m.was_set_up(NOTHING));
        let known = Known {
            has_work: true,
            ..NOTHING
        };
        assert!(m.was_set_up(known));
    }

    #[test]
    fn a_running_runner_with_a_pending_check_is_on() {
        let mut m = done();
        m.runner.check = false;
        assert_eq!(m.standing(Step::Runner, NOTHING), Done);
        assert!(m.was_set_up(NOTHING));
    }

    #[test]
    fn a_sandbox_that_only_waits_for_bubblewrap_is_not_named_twice() {
        let mut m = new();
        fail(&mut m, "bwrap");
        let names: Vec<_> = m.missing().iter().map(|n| n.id.as_str()).collect();
        assert_eq!(names, ["bwrap", "socat"]);
    }

    #[test]
    fn versions_are_compared_as_numbers() {
        assert!(is_newer("0.10.0", "0.9.9"));
        assert!(!is_newer("0.9.0", "0.9.0"));
        assert!(!is_newer("0.9.0", "0.10.0"));
        assert!(!is_newer("next", "0.9.0"));
        assert!(!is_newer("1.0", "0.9.0"));
    }
}
