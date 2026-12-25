//! The commands that make a folder ready for ork, one after the other. Any of them can have run
//! before, in an earlier try that was cut off: then it is taken up again and nothing is made twice.

use std::path::{Path, PathBuf};

use crate::machine::Machine;
use crate::ork::{Call, Output};
use crate::wire::setup as wire;

/// More repositories with one name than anyone has.
const MOST_NAMES: u32 = 20;

#[derive(Clone, Debug, PartialEq)]
enum Stage {
    New,
    /// The name is taken. Is it by a job of ours that was cut off before it had a repository?
    Drafts,
    Set,
    Ready,
    Goal,
    Test,
}

/// What the user wrote.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Wish {
    pub folder: String,
    pub suite: String,
    pub setup: String,
}

impl Wish {
    /// The whole path of the folder, or what is wrong with the wish.
    pub fn check(&self, home: &Path) -> Result<Wish, &'static str> {
        let folder = self.folder.trim();
        let path = match folder.strip_prefix('~') {
            _ if folder.is_empty() => return Err("Choose the folder of a git repository."),
            Some(rest) if rest.is_empty() || rest.starts_with('/') => {
                home.join(rest.trim_start_matches('/'))
            }
            _ => PathBuf::from(folder),
        };
        if !path.is_absolute() {
            return Err("Write the whole path of the folder. It begins with / or ~.");
        }
        if !path.is_dir() {
            return Err("There is no such folder.");
        }
        if self.suite.trim().is_empty() {
            return Err("Write the command that runs your tests.");
        }
        let path: PathBuf = path.components().collect();
        Ok(Wish {
            folder: path.to_string_lossy().into_owned(),
            suite: self.suite.trim().into(),
            setup: self.setup.trim().into(),
        })
    }
}

pub struct Making {
    wish: Wish,
    pub job: String,
    /// Whether this window made the job, so that it may also change where finished work goes.
    pub ours: bool,
    stage: Stage,
    number: u32,
    wrote_goal: bool,
}

pub enum Next {
    Run(Call),
    Ready,
    /// The command that ran last did not do it.
    Failed,
}

/// Whether both paths lead to one folder, whatever links are in them.
pub fn same_folder(a: &str, b: &str) -> bool {
    let real = |p: &str| Path::new(p).canonicalize().unwrap_or(p.into());
    a == b || real(a) == real(b)
}

fn name_of(folder: &str) -> String {
    let name = Path::new(folder).file_name().unwrap_or_default();
    name.to_string_lossy().into_owned()
}

/// A name for the job as ork makes them from a title.
fn slug(name: &str) -> String {
    let mut slug = String::new();
    for c in name.to_lowercase().chars() {
        match c {
            'a'..='z' | '0'..='9' => slug.push(c),
            _ if !slug.is_empty() && !slug.ends_with('-') => slug.push('-'),
            _ => {}
        }
    }
    slug.truncate(40);
    match slug.trim_end_matches('-') {
        "" => "repository".into(),
        slug => slug.into(),
    }
}

impl Making {
    /// `made` is the job that this window made before.
    pub fn begin(wish: Wish, machine: &Machine, made: Option<&str>) -> (Self, Call) {
        let there = |r: &&crate::machine::Repo| same_folder(&r.folder, &wish.folder);
        let mut making = Making {
            job: String::new(),
            ours: false,
            stage: Stage::New,
            number: 1,
            wrote_goal: false,
            wish: wish.clone(),
        };
        if let Some(repo) = machine.repos.iter().find(there) {
            making.job = repo.job.clone();
            making.ours = made == Some(repo.job.as_str());
            making.stage = Stage::Set;
        } else {
            making.job = slug(&name_of(&wish.folder));
            while machine.repos.iter().any(|r| r.job == making.job) {
                making.other_name();
            }
        }
        let call = making.call();
        (making, call)
    }

    fn title(&self) -> String {
        format!("Work in {}", name_of(&self.wish.folder))
    }

    fn other_name(&mut self) {
        self.number += 1;
        self.job = format!("{}-{}", slug(&name_of(&self.wish.folder)), self.number);
    }

    fn call(&self) -> Call {
        let (job, wish) = (self.job.as_str(), &self.wish);
        match self.stage {
            Stage::New => wire::new_job_call(job, &self.title()),
            Stage::Drafts => wire::drafts_call(),
            Stage::Set => {
                let folder = self.ours.then_some(wish.folder.as_str());
                wire::set_job_call(job, folder, &wish.suite, &wish.setup)
            }
            Stage::Ready => wire::ready_call(job),
            Stage::Goal => wire::goal_call(job),
            Stage::Test => wire::preflight_call(job),
        }
    }

    /// Whether the code of the repository runs now.
    pub fn is_testing(&self) -> bool {
        self.stage == Stage::Test
    }

    /// Takes the end of the last command and gives the next one.
    pub fn next(&mut self, out: &Output) -> Next {
        let good = out.code == Some(0);
        self.stage = match self.stage {
            Stage::New if good => {
                self.ours = true;
                Stage::Set
            }
            Stage::New if wire::says_exists(&out.stderr, &self.job) => Stage::Drafts,
            Stage::Drafts if good && wire::lists(&out.stdout, &self.job, &self.title()) => {
                self.ours = true;
                Stage::Set
            }
            Stage::Drafts if good && self.number < MOST_NAMES => {
                self.other_name();
                Stage::New
            }
            Stage::Set if good => Stage::Ready,
            Stage::Ready if good || wire::says_begun(&out.stderr) => Stage::Test,
            Stage::Ready if !self.wrote_goal && wire::says_no_goal(&out.stderr) => Stage::Goal,
            Stage::Goal if good => {
                self.wrote_goal = true;
                Stage::Ready
            }
            Stage::Test if good => return Next::Ready,
            _ => return Next::Failed,
        };
        Next::Run(self.call())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::{done, new};

    fn wish(folder: &str) -> Wish {
        Wish {
            folder: folder.into(),
            suite: "true".into(),
            setup: String::new(),
        }
    }

    fn out(code: i32, stdout: &str, stderr: &str) -> Output {
        Output {
            code: Some(code),
            stdout: stdout.into(),
            stderr: stderr.into(),
        }
    }

    fn ran(making: &mut Making, out: Output) -> String {
        match making.next(&out) {
            Next::Run(call) => call.args.join(" "),
            Next::Ready => "ready".into(),
            Next::Failed => "failed".into(),
        }
    }

    const NO_GOAL: &str = "REFUSED: my-app cannot go to next: missing done_cond (ork plan-set)";

    #[test]
    fn a_new_repository_takes_every_step_once() {
        let (mut m, first) = Making::begin(wish("/src/My App"), &new(), None);
        assert_eq!(
            first.args,
            ["plan-new", "--id=my-app", "--", "Work in My App"]
        );
        let set = "plan-set my-app --repo=/src/My App --suite=true --setup=";
        assert_eq!(ran(&mut m, out(0, "my-app", "")), set);
        assert_eq!(ran(&mut m, out(0, "{}", "")), "plan-move my-app next");
        let goal = ran(&mut m, out(3, "", NO_GOAL));
        assert!(goal.starts_with("plan-set my-app --done-cond=Every task"));
        assert_eq!(ran(&mut m, out(0, "{}", "")), "plan-move my-app next");
        assert!(!m.is_testing());
        assert_eq!(ran(&mut m, out(0, "", "")), "preflight my-app");
        assert!(m.is_testing());
        assert_eq!(ran(&mut m, out(0, "PREFLIGHT OK", "")), "ready");
    }

    #[test]
    fn a_goal_that_does_not_help_is_not_written_for_ever() {
        let (mut m, _) = Making::begin(wish("/src/My App"), &new(), None);
        for (code, stderr) in [(0, ""), (0, ""), (3, NO_GOAL), (0, "")] {
            ran(&mut m, out(code, "", stderr));
        }
        assert_eq!(ran(&mut m, out(3, "", NO_GOAL)), "failed");
    }

    #[test]
    fn a_job_that_was_cut_off_before_it_had_a_repository_is_taken_up() {
        let (mut m, _) = Making::begin(wish("/src/app"), &new(), None);
        let exists = out(2, "", "ork: job app exists");
        assert_eq!(ran(&mut m, exists), "plans --state draft");
        let list = "draft  app | Work in app | 0/0 merged";
        assert!(ran(&mut m, out(0, list, "")).starts_with("plan-set app --repo=/src/app"));
        assert!(m.ours);
    }

    #[test]
    fn a_name_that_belongs_to_something_else_is_left_alone() {
        let (mut m, _) = Making::begin(wish("/src/app"), &new(), None);
        ran(&mut m, out(2, "", "ork: job app exists"));
        let list = "draft  app | The new app | 0/0 merged";
        assert_eq!(
            ran(&mut m, out(0, list, "")),
            "plan-new --id=app-2 -- Work in app"
        );
        let (m, _) = Making::begin(wish("/elsewhere/myapp"), &done(), None);
        assert_eq!(m.job, "myapp-2");
    }

    #[test]
    fn a_job_of_that_folder_is_used_again() {
        let mut machine = done();
        machine.repos[0].ready = false;
        let folder = machine.repos[0].folder.clone();
        let (_, call) = Making::begin(wish(&folder), &machine, None);
        assert_eq!(call.args, ["plan-set", "myapp", "--suite=true", "--setup="]);
        let (mut m, call) = Making::begin(wish(&folder), &machine, Some("myapp"));
        assert_eq!(call.args[2], format!("--repo={folder}"));
        ran(&mut m, out(0, "", ""));
        let begun = "REFUSED: open -> next: open comes with the first attempt";
        assert_eq!(ran(&mut m, out(3, "", begun)), "preflight myapp");
        assert_eq!(ran(&mut m, out(1, "", "PREFLIGHT FAILED\n- x")), "failed");
    }

    #[test]
    fn a_wish_says_what_is_wrong_with_it() {
        let home = std::env::temp_dir();
        let check = |folder: &str, suite: &str| {
            let suite = suite.to_string();
            let wish = wish(folder);
            Wish { suite, ..wish }.check(&home).map(|w| w.folder)
        };
        assert!(check("", "true").unwrap_err().starts_with("Choose"));
        assert!(check("app", "true").unwrap_err().contains("whole path"));
        assert!(check("~x", "true").unwrap_err().contains("whole path"));
        assert!(check("/nowhere/x", "true").unwrap_err().contains("no such"));
        assert!(check("/", " ").unwrap_err().contains("tests"));
        assert_eq!(check("/usr/", "true"), Ok("/usr".into()));
        assert_eq!(
            check("~/", "true").map(PathBuf::from),
            Ok(home.components().collect())
        );
    }

    #[test]
    fn names_are_as_ork_makes_them() {
        assert_eq!(slug("My.App_2"), "my-app-2");
        assert_eq!(slug("--x--"), "x");
        assert_eq!(slug("çöğ"), "repository");
        assert_eq!(slug(&"a".repeat(80)).len(), 40);
    }
}
