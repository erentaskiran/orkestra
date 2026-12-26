//! Where the works come from: ork itself, or a folder with recorded works. In the folder `L391.jsonl`
//! has the events of a work, one in each line, and `day.json` is an answer of `ork snapshot`. Beside them
//! can lie what ork said to `result`, `diff` and `loose`, as `L391.result.json` and so on. Files may grow
//! while they are read.
use std::collections::HashMap;
use std::fs::File;
use std::io::{ErrorKind, Read, Result, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::SystemTime;

use super::ask;
use super::event::{Event, FORMAT, Kind};
use super::hand::Can;
use super::model::{Ending, Facts, Model};
use super::outbox::Reply;
use super::past::Past;
use super::watch::Missing;
use crate::model::{Day, Record, State, Work};
use crate::wire;

/// The window asks it for news again and again, away from its own thread.
pub trait Feed: Send + 'static {
    fn news(&mut self) -> News;
}

pub struct Folder {
    path: PathBuf,
    /// How far each file is read, up to the end of a whole line.
    read: HashMap<PathBuf, u64>,
    day: Option<SystemTime>,
}

/// What is new. None is what it was.
#[derive(Default)]
pub struct News {
    /// All that was told before is wrong.
    pub again: bool,
    pub events: Vec<Event>,
    /// Works that are over, each with all that its events tell.
    pub pasts: Vec<super::model::Work>,
    pub facts: Vec<(u32, Facts)>,
    pub past: Option<Past>,
    /// What ork has kept of a work that somebody has opened.
    pub records: Vec<(u32, Record)>,
    /// Why nothing or not all can be read, and what to do.
    pub trouble: Option<Vec<String>>,
    /// That trouble is only that ork has no work yet.
    pub no_work_yet: bool,
    /// That trouble is that ork is too old to tell its work.
    pub old_ork: bool,
    /// Why nobody can see what the agents do.
    pub missing: Option<Option<Missing>>,
    pub can: Option<Can>,
    pub replies: Vec<Reply>,
    /// What ork says now, for all that is about ork itself.
    pub day: Option<Arc<Day>>,
}

impl News {
    pub fn is_empty(&self) -> bool {
        !self.again
            && self.events.is_empty()
            && self.pasts.is_empty()
            && self.facts.is_empty()
            && self.past.is_none()
            && self.records.is_empty()
            && self.trouble.is_none()
            && self.missing.is_none()
            && self.can.is_none()
            && self.day.is_none()
            && self.replies.is_empty()
    }

    /// The works of which the model learns the first events now: all of that is long ago.
    pub fn first_seen(&self, model: &Model) -> Vec<u32> {
        let events = self.events.iter().filter_map(|e| Event::work(&e.unit));
        let mut works: Vec<u32> = events.chain(self.pasts.iter().map(|w| w.id)).collect();
        works.dedup();
        works.retain(|id| model.find(*id).is_none_or(|w| w.units.is_empty()));
        works
    }

    /// Puts what it says about the works into the model.
    pub fn tell(&mut self, model: &mut Model) {
        if self.again {
            model.works.clear();
        }
        for event in self.events.drain(..) {
            model.take(event);
        }
        for (id, facts) in self.facts.drain(..) {
            model.work(id).tell(facts);
        }
        for past in self.pasts.drain(..) {
            model.fill(past);
        }
        if let Some(past) = self.past.take() {
            model.past = past;
        }
        for (id, record) in self.records.drain(..) {
            model.work(id).keep(record);
        }
        model.works.iter_mut().for_each(super::model::Work::fit);
    }
}

impl Folder {
    pub fn new(path: &Path) -> Self {
        Self {
            path: path.to_owned(),
            read: HashMap::new(),
            day: None,
        }
    }

    fn look(&mut self) -> News {
        let mut news = News::default();
        let mut trouble = Vec::new();
        let mut files: Vec<PathBuf> = match self.path.read_dir() {
            Ok(entries) => entries.flatten().map(|e| e.path()).collect(),
            Err(why) => {
                let words = format!("{} cannot be read: {why}", self.path.display());
                news.trouble = Some(vec![words]);
                return news;
            }
        };
        files.sort();
        files.retain(|f| f.extension().is_some_and(|e| e == "jsonl"));
        for file in files {
            if let Err(why) = self.follow(&file, &mut news.events, &mut trouble) {
                trouble.push(format!("{} cannot be read: {why}", file.display()));
            }
        }
        match self.day() {
            Ok(Some(day)) => {
                let has_events = |w: &Work| {
                    let file = self.path.join(format!("L{}.jsonl", w.id));
                    self.read.contains_key(&file)
                };
                news.facts = facts(&day, has_events);
                let ids = news.facts.iter().map(|f| f.0);
                news.records = ids.filter_map(|id| Some((id, self.record(id)?))).collect();
                news.past = Some(Past::new(&day));
            }
            Ok(None) => {}
            Err(why) if why.kind() == ErrorKind::NotFound => {}
            Err(why) => trouble.push(format!("day.json cannot be read: {why}")),
        }
        news.trouble = Some(trouble).filter(|t| !t.is_empty());
        news
    }

    fn follow(
        &mut self,
        path: &Path,
        events: &mut Vec<Event>,
        trouble: &mut Vec<String>,
    ) -> Result<()> {
        let mut file = File::open(path)?;
        let read = self.read.entry(path.to_owned()).or_default();
        if file.metadata()?.len() <= *read {
            return Ok(());
        }
        file.seek(SeekFrom::Start(*read))?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        let whole = bytes.iter().rposition(|b| *b == b'\n').map_or(0, |i| i + 1);
        *read += whole as u64;
        for line in bytes[..whole].split(|b| *b == b'\n') {
            if line.is_empty() {
                continue;
            }
            // A line that nobody can read is a hole in the picture, not the end of it.
            let Ok(event) = serde_json::from_slice::<Event>(line) else {
                continue;
            };
            if event.kind == Kind::Hello && event.format != Some(FORMAT) {
                trouble.push(format!(
                    "{} has a newer format than this window.",
                    path.display()
                ));
                return Ok(());
            }
            events.push(event);
        }
        Ok(())
    }

    /// The answers of `ork result`, `ork diff` and `ork loose`, where they were recorded too.
    fn record(&self, id: u32) -> Option<Record> {
        let read = |name: &str| {
            let path = self.path.join(format!("L{id}.{name}.json"));
            std::fs::read_to_string(path).ok()
        };
        let (diff, loose) = (read("diff"), read("loose"));
        wire::record::record(&read("result")?, diff.as_deref(), loose.as_deref()).ok()
    }

    fn day(&mut self) -> Result<Option<Day>> {
        let path = self.path.join("day.json");
        let changed = path.metadata()?.modified()?;
        if self.day == Some(changed) {
            return Ok(None);
        }
        self.day = Some(changed);
        let text = std::fs::read_to_string(path)?;
        let day = wire::day(&text);
        day.map(Some)
            .map_err(|_| std::io::Error::other("it is no answer of ork"))
    }
}

impl Feed for Folder {
    fn news(&mut self) -> News {
        self.look()
    }
}

/// What the snapshot says about the works that are shown.
pub fn facts(day: &Day, is_shown: impl Fn(&Work) -> bool) -> Vec<(u32, Facts)> {
    let mut queue: Vec<&Work> = day.works.iter().collect();
    queue.retain(|w| w.state == State::Queued);
    queue.sort_by(|a, b| a.created.total_cmp(&b.created));
    let of = |work: &Work| Facts {
        title: name(work).to_owned(),
        job: work.job.clone(),
        issue: work.issue,
        since: work.since,
        ended: work.ended,
        merged: work.state == State::Done,
        cancelled: work.state == State::Cancelled,
        pull: work.pull,
        role: work.step.as_ref().map(|s| s.role.clone()),
        can_end: work.step.as_ref().and_then(|s| s.can_end),
        paused: work.state == State::Paused,
        queued: queue.iter().position(|w| w.id == work.id).map(|i| i + 1),
        held: work.held.as_ref().map(crate::lack::Held::brief),
        spans: work.spans.clone(),
        asks: ask::asks(work.id, &work.spans, work.stop.as_ref()),
        ending: ending(work),
        again: begins_again(day, work),
        findings: work.findings.clone(),
    };
    let shown = day.works.iter().filter(|w| is_shown(w));
    shown.map(|w| (w.id, of(w))).collect()
}

/// What ork says about its end. It may name the tests that failed without a sentence of its own.
fn ending(work: &Work) -> Option<Ending> {
    if work.state == State::Cancelled {
        return Some(Ending {
            why: "It was cancelled.".into(),
            ..Ending::default()
        });
    }
    let failed = || match work.failing.len() as u32 + work.failing_more {
        0 => None,
        1 => Some("One test failed at its end.".into()),
        n => Some(format!("{n} tests failed at its end.")),
    };
    Some(Ending {
        why: work.ended_why.clone().or_else(failed)?,
        red: work.failing.clone(),
        red_more: work.failing_more,
    })
}

/// Whether a later work took up the issue of this one, wherever he told ork so.
pub fn begins_again(day: &Day, work: &Work) -> bool {
    let same = |w: &Work| w.id > work.id && w.issue == work.issue && w.job == work.job;
    work.issue.is_some() && day.works.iter().any(same)
}

/// ork puts the number of the issue before a title that has no short form.
fn name(work: &Work) -> &str {
    let whole = work.title.split_once(": ");
    let whole = whole.filter(|(number, _)| number.starts_with('#'));
    let whole = whole.map_or(&*work.title, |(_, title)| title);
    work.short.as_deref().unwrap_or(whole)
}

#[cfg(test)]
mod tests {
    use std::io::Write;

    use super::*;

    fn folder(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("ork-strings-{}-{name}", std::process::id()));
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn the_small_day_of_the_tests_is_read_whole() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/strings");
        let mut model = Model::default();
        let mut news = Folder::new(&path).news();
        news.tell(&mut model);
        assert_eq!(news.trouble, None);
        assert_eq!(model.works.len(), 6);
        assert!(model.works.iter().all(|w| !w.facts.title.is_empty()));
        assert!(model.works[0].facts.merged);
        let asks: usize = model.works.iter().map(|w| w.facts.asks.len()).sum();
        assert_eq!(asks, 2);
    }

    #[test]
    fn tests_that_failed_are_a_reason_also_without_a_sentence() {
        let text = include_str!("../../tests/fixtures/strings/day.json");
        let mut work = wire::day(text).unwrap().works.remove(0);
        (work.ended_why, work.failing, work.failing_more) = (None, Vec::new(), 0);
        assert_eq!(ending(&work), None);
        (work.failing, work.failing_more) = (vec!["a.py::test_a".into()], 2);
        let why = |work: &Work| ending(work).unwrap().why;
        assert_eq!(why(&work), "3 tests failed at its end.");
        work.ended_why = Some("It used its 28 USD.".into());
        assert_eq!(why(&work), "It used its 28 USD.");
    }

    #[test]
    fn a_file_that_grows_gives_only_what_is_new_and_whole() {
        let path = folder("grows");
        let mut file = File::create(path.join("L1.jsonl")).unwrap();
        writeln!(file, r#"{{"k":"hello","v":1}}"#).unwrap();
        write!(file, r#"{{"k":"say","t":1,"u":"L1/u1","te"#).unwrap();
        let mut folder = Folder::new(&path);
        assert_eq!(folder.news().events.len(), 1);
        assert!(folder.news().is_empty());
        writeln!(file, r#"xt":"done"}}"#).unwrap();
        let events = folder.news().events;
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].text, "done");
        std::fs::remove_dir_all(path).unwrap();
    }

    #[test]
    fn another_format_is_not_read() {
        let path = folder("format");
        let lines = "{\"k\":\"hello\",\"v\":2}\n{\"k\":\"say\",\"t\":1,\"u\":\"L1/u1\"}\n";
        std::fs::write(path.join("L1.jsonl"), lines).unwrap();
        let news = Folder::new(&path).news();
        assert!(news.events.is_empty());
        assert!(news.trouble.unwrap()[0].contains("newer format"));
        std::fs::remove_dir_all(path).unwrap();
    }
}
