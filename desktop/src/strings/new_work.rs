//! New work: a sentence or the number of an issue, the project in which it begins, and what the window
//! says before and after it goes to ork.
use serde::{Deserialize, Serialize};

use super::brake::Notch;
use super::caps::CapInks;
use super::hand::{Can, Done, Hand, Step, World};
use super::keys::Key;
use super::look::*;
use super::model::{Facts, Model};
use super::pen::{Pen, Type};
use super::question::FieldPlace;
use super::say;
use crate::format::sentence;
use crate::machine::Machine;
use crate::model::Day;

/// From here on the numbers belong to new works that ork has not numbered yet.
pub const FIRST_NEW: u32 = u32::MAX - 100_000;
/// ork takes no longer title. With more lines below it the first one can have any length.
const LONGEST: usize = 200;
/// From here on he sees how many letters he has.
const COUNTED: usize = 160;
/// Nobody can work with fewer letters than this.
const LEAST: usize = 12;
/// So long a work that ork has made can be missing in its snapshot.
const UNTIL_SHOWN: f64 = 60.;

/// Where new work can begin.
#[derive(Clone, PartialEq, Debug)]
pub struct Project {
    pub job: String,
    pub name: String,
    /// None until ork has said it.
    pub stands: Option<Stands>,
}

/// Where the text of new work will stand.
#[derive(Clone, PartialEq, Debug)]
pub struct Stands {
    pub repo: String,
    /// None when ork cannot tell who may read it.
    pub public: Option<bool>,
}

#[derive(Clone, PartialEq, Debug)]
pub struct New {
    pub id: u32,
    pub text: String,
    pub job: String,
    /// When ork had it, on the clock of the window, and the work that it made of it.
    pub made: Option<(f64, Option<u32>)>,
    /// Why ork did not take it.
    pub wrong: Option<String>,
}

/// New work that ork does not have for sure when the window closes.
#[derive(Serialize, Deserialize, Clone, PartialEq, Debug)]
pub struct Unsent {
    pub text: String,
    pub job: String,
    pub stage: Stage,
}

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Debug)]
#[serde(rename_all = "lowercase")]
pub enum Stage {
    Typed,
    Given,
    Sent,
}

impl Stage {
    /// Why the next window shows it in red. None for what he has only typed.
    pub fn left(self) -> Option<&'static str> {
        match self {
            Self::Typed => None,
            Self::Given => Some("This did not go to ork before the window closed."),
            Self::Sent => {
                Some("The window closed before ork said yes. Look first if there is such a work.")
            }
        }
    }
}

impl New {
    pub fn issue(&self) -> Option<u32> {
        issue_of(&self.text)
    }

    pub fn is_shown(&self, model: &Model, clock: f64) -> bool {
        self.made.is_some_and(|(at, work)| {
            let shown = work.is_some_and(|work| model.find(work).is_some());
            shown || clock - at > UNTIL_SHOWN
        })
    }

    /// What its row shows before ork has numbered it.
    pub fn facts(&self) -> Facts {
        Facts {
            title: self.text.lines().next().unwrap_or_default().to_owned(),
            job: Some(self.job.clone()),
            issue: self.issue(),
            queued: Some(usize::MAX),
            ..Facts::default()
        }
    }

    /// How far it is, and whether that is bad.
    pub fn status(&self, done: Option<&Done>, clock: f64) -> (String, bool) {
        match (&self.wrong, done) {
            (Some(why), _) => (format!("{} n lets you change it.", sentence(why)), true),
            (_, Some(done)) if done.step == Step::Held => {
                let left = HOLD - (clock - done.at);
                let left = left.max(0.).ceil();
                (format!("Goes to ork in {left:.0} s"), false)
            }
            _ if self.made.is_some() => ("ork has it".into(), false),
            _ if self.issue().is_some() => ("ork looks at the issue".into(), false),
            _ => ("ork opens the issue".into(), false),
        }
    }
}

/// The projects whose issues ork can take: as `ork setup` says it, and until that has answered those
/// that have had such works. The one that was used last comes first.
pub fn projects(day: &Day, machine: Option<&Machine>, before: Vec<Project>) -> Vec<Project> {
    let mut found: Vec<(String, String)> = Vec::new();
    let mut works: Vec<_> = day.works.iter().filter(|w| w.issue.is_some()).collect();
    works.sort_by(|a, b| b.created.total_cmp(&a.created));
    let ready = |job: &str| {
        let of = |m: &Machine| {
            m.repos
                .iter()
                .any(|r| r.job == job && r.ready && r.uses_github())
        };
        machine.is_none_or(of)
    };
    for work in works {
        found.extend(
            work.job
                .clone()
                .filter(|j| ready(j))
                .map(|job| (job, work.repo.clone())),
        );
    }
    let repos = machine.into_iter().flat_map(|m| &m.repos);
    for repo in repos.filter(|r| r.ready && r.uses_github()) {
        let name = std::path::Path::new(&repo.folder).file_name();
        let name = name.map_or(repo.job.clone(), |n| n.to_string_lossy().into_owned());
        found.push((repo.job.clone(), name));
    }
    let mut projects: Vec<Project> = Vec::new();
    for (job, name) in &found {
        if projects.iter().any(|p| p.job == *job) {
            continue;
        }
        // Two jobs of one repository differ only by their own name.
        let twice = found.iter().any(|(j, n)| n == name && j != job);
        let known = before.iter().find(|p| p.job == *job);
        projects.push(Project {
            job: job.clone(),
            name: if twice {
                format!("{name}, {job}")
            } else {
                name.clone()
            },
            stands: known.and_then(|p| p.stands.clone()),
        });
    }
    projects
}

/// "#738" or "738".
pub fn issue_of(text: &str) -> Option<u32> {
    let text = text.trim();
    let digits = text.strip_prefix('#').unwrap_or(text);
    let number = digits.chars().all(|c| c.is_ascii_digit());
    digits.parse().ok().filter(|n| number && *n > 0)
}

/// The text as it goes out, or what is wrong with it as far as the window knows.
pub fn check<'a>(
    text: &str,
    project: Option<&'a Project>,
    world: &World,
    given: &[New],
) -> Result<(String, &'a Project), String> {
    let project = project.ok_or("ork knows no project with issues yet. Ctrl+K adds one.")?;
    let text = tidy(text);
    if text.is_empty() {
        return Err("Write something first, or close with Esc.".into());
    }
    if let Some(issue) = issue_of(&text) {
        let mine = |job: Option<&String>| job == Some(&project.job);
        let same = |n: &&New| n.issue() == Some(issue) && n.job == project.job;
        if given.iter().any(|n| same(&n)) {
            return Err("It is in the queue already.".into());
        }
        let works = world.model.works.iter().rev();
        let mut works =
            works.filter(|w| w.facts.issue == Some(issue) && mine(w.facts.job.as_ref()));
        return match works.find(|w| w.facts.merged || w.facts.ended.is_none()) {
            Some(work) if work.facts.merged => {
                Err(format!("#{issue} is merged already, as L{}.", work.id))
            }
            Some(work) if work.facts.queued.is_some() => Err("It is in the queue already.".into()),
            Some(work) => Err(format!("L{} works on #{issue} already.", work.id)),
            None => Ok((format!("#{issue}"), project)),
        };
    }
    if !world.can.sentence {
        return Err(ONLY_NUMBERS.into());
    }
    let letters = text.chars().count();
    if letters < LEAST {
        return Err("Too short: say in one sentence what it should do.".into());
    }
    if letters_of_one_line(&text).is_some_and(|n| n > LONGEST) {
        return Err(format!(
            "One line can have {LONGEST} letters. Make a short first line, and put the rest below it with Shift Enter."
        ));
    }
    Ok((text, project))
}

/// Without blanks at the ends of its lines and empty lines around them.
fn tidy(text: &str) -> String {
    let lines: Vec<&str> = text.trim().lines().map(str::trim_end).collect();
    lines.join("\n")
}

/// None when more lines stand below the first one.
fn letters_of_one_line(text: &str) -> Option<usize> {
    let text = text.trim();
    (!text.contains('\n')).then(|| text.chars().count())
}

const ONLY_NUMBERS: &str =
    "This ork takes only the number of an issue. A newer one takes a sentence too.";

/// What stands in the empty field.
pub fn hint(can: Can) -> &'static str {
    match can.sentence {
        true => "Say in one sentence what it should do, or #738",
        false => "The number of an issue, as #738",
    }
}

/// When it will start.
fn starts(world: &World, hand: &Hand) -> String {
    if let Some(trouble) = hand.all_stand() {
        return format!("{}.", trouble.sort.row());
    }
    if hand.holds.all.is_some_and(|held| held.notch > Notch::GoOn) {
        return "Waits until you let all go on (p).".into();
    }
    let works = &world.model.works;
    let runs = works.iter().filter(|w| w.runs(world.end)).count();
    let queue = works
        .iter()
        .filter(|w| hand.is_queued(w.id, world.model))
        .count();
    let places = world.model.past.places;
    match (places > runs, queue) {
        (true, 0) => "It starts at once.".into(),
        (true, _) => format!("It is number {} in the queue.", queue + 1),
        (false, queue) => {
            let all = say::number(places).to_lowercase();
            let next = match queue {
                0 => "It is the next to start.".into(),
                n => format!("It is number {} in the queue.", n + 1),
            };
            format!("All {all} places are taken. {next}")
        }
    }
}

/// Whether others will read what he types, as far as ork has said it.
fn who_reads(text: &str, project: &Project, can: Can) -> String {
    if !can.sentence {
        return ONLY_NUMBERS.into();
    }
    if issue_of(text).is_some() {
        return "Starts a work on this issue.".into();
    }
    match &project.stands {
        None => "Opens an issue in this project.".into(),
        Some(Stands { repo, public }) => {
            let who = match public {
                Some(true) => " Everybody can read it.",
                Some(false) => " Only people with access to it can read it.",
                None => "",
            };
            format!("Opens an issue at {repo}.{who}")
        }
    }
}

/// The size of the letters in the field, and the height of so many lines of it.
pub fn size_and_height(scale: f32, lines: usize) -> (f32, f32) {
    let large = text(26., scale);
    (large, large * (1.5 + 1.4 * lines.saturating_sub(1) as f32))
}

/// The words under the field, and where the field itself goes.
#[expect(clippy::too_many_arguments, reason = "the place of the words")]
pub fn draw(
    pen: &mut Pen,
    hand: &Hand,
    world: &World,
    (text_typed, project, wrong): (&str, usize, Option<&str>),
    x: f32,
    top: f32,
    right: f32,
    lines: usize,
) -> FieldPlace {
    let k = pen.scale;
    let look = pen.look;
    let small = text(15., k);
    let (large, height) = size_and_height(k, lines);
    let place = FieldPlace {
        left: x,
        top,
        width: right - x,
        size: large,
    };
    let mut y = top + height + small * 1.2;
    let mut right_of_words = right;
    if let Some(letters) = letters_of_one_line(text_typed).filter(|n| *n >= COUNTED) {
        let color = if letters > LONGEST {
            look.red
        } else {
            look.mid
        };
        let kind = Type::voice(small, color).strong();
        let words = format!("{letters} of {LONGEST}");
        right_of_words = pen.words_to(&words, right, y, kind) - 20. * k;
    }
    if let Some(project) = world.projects.get(project) {
        let kind = Type::voice(small, look.ink).strong();
        let next = x + pen.words(&format!("in {}", project.name), x, y, right - x, kind) + 20. * k;
        let kind = Type::voice(small, look.dim);
        pen.words(&starts(world, hand), next, y, right_of_words - next, kind);
    }
    y += small * 1.6;
    let (words, kind) = match (wrong, world.projects.get(project)) {
        (Some(wrong), _) => (wrong.to_owned(), Type::voice(small, look.red).strong()),
        (None, Some(project)) => (
            who_reads(text_typed, project, world.can),
            Type::voice(small, look.mid),
        ),
        (None, None) => (
            "ork knows no project with issues yet. Ctrl+K adds one.".into(),
            Type::voice(small, look.mid),
        ),
    };
    y = pen.paragraph(&words, x, y, right - x, 2, kind) + small * 0.5;
    let mut keys = vec![(Key::Enter, "put it in the queue"), (Key::Escape, "close")];
    if world.projects.len() > 1 {
        keys.insert(1, (Key::Down, "another project"));
    }
    let inks = CapInks {
        key: look.ink,
        words: look.mid,
    };
    pen.caps(&keys, x, y, right, inks);
    place
}

#[cfg(test)]
mod tests {
    use super::*;

    fn project(stands: Option<Stands>) -> Project {
        Project {
            job: "web".into(),
            name: "web".into(),
            stands,
        }
    }

    fn try_it(text: &str, model: &Model, can: Can, given: &[New]) -> Result<String, String> {
        let projects = [project(None)];
        let world = World {
            model,
            end: 100.,
            clock: 0.,
            rows: &[],
            projects: &projects,
            page: 1,
            can,
        };
        check(text, projects.first(), &world, given).map(|(text, _)| text)
    }

    #[test]
    fn a_number_or_a_sentence_goes_out_and_nothing_else() {
        let mut model = Model::default();
        let facts = |merged, ended| Facts {
            job: Some("web".into()),
            issue: Some(if merged { 728 } else { 627 }),
            merged,
            ended,
            ..Facts::default()
        };
        model.work(400).facts = facts(false, None);
        model.work(402).facts = facts(true, Some(9.));
        let all = Can::all_or_nothing(true);
        let old = Can {
            sentence: false,
            ..all
        };
        let ok = |text: &str| try_it(text, &model, all, &[]);
        assert_eq!(ok(" 738 "), Ok("#738".into()));
        assert_eq!(
            ok(" Make the tests fast\n"),
            Ok("Make the tests fast".into())
        );
        assert!(ok("").unwrap_err().starts_with("Write something"));
        assert!(ok("faster").unwrap_err().starts_with("Too short"));
        let long = "long ".repeat(50);
        assert!(ok(&long).unwrap_err().starts_with("One line can have 200"));
        let with_more = format!("{long}\n\nAnd why.");
        assert!(ok(&with_more).unwrap().ends_with("long\n\nAnd why."));
        assert_eq!(ok("#627"), Err("L400 works on #627 already.".into()));
        assert_eq!(ok("728"), Err("#728 is merged already, as L402.".into()));
        assert_eq!(try_it("#9", &model, old, &[]), Ok("#9".into()));
        let refused = try_it("Make the tests fast", &model, old, &[]);
        assert!(refused.unwrap_err().contains("only the number"));
        let given = New {
            id: FIRST_NEW,
            text: "#9".into(),
            job: "web".into(),
            made: None,
            wrong: None,
        };
        let again = try_it("9", &model, all, &[given]);
        assert_eq!(again, Err("It is in the queue already.".into()));
    }

    #[test]
    fn he_reads_who_can_read_it_before_it_goes_out() {
        let can = Can::all_or_nothing(true);
        let words = |public| {
            let repo = "ada/web".into();
            who_reads("Make it fast", &project(Some(Stands { repo, public })), can)
        };
        assert_eq!(
            words(Some(true)),
            "Opens an issue at ada/web. Everybody can read it."
        );
        assert!(words(Some(false)).contains("Only people with access"));
        assert_eq!(words(None), "Opens an issue at ada/web.");
        assert_eq!(
            who_reads("#7", &project(None), can),
            "Starts a work on this issue."
        );
    }

    #[test]
    fn it_goes_when_the_snapshot_shows_it() {
        let mut model = Model::default();
        let mut new = New {
            id: FIRST_NEW,
            text: "x".into(),
            job: "web".into(),
            made: None,
            wrong: None,
        };
        assert!(!new.is_shown(&model, 900.), "ork has not answered");
        new.made = Some((10., Some(7)));
        assert!(!new.is_shown(&model, 20.) && new.is_shown(&model, 80.));
        model.work(7);
        assert!(new.is_shown(&model, 20.));
    }
}
