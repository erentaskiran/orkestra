//! The works of ork as they are now. It reads them only through `ork`: the days from its snapshot,
//! and what the agents do from its live events.
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, SyncSender, sync_channel};
use std::thread;
use std::time::{Duration, Instant};

use super::brake::{Held, Notch};
use super::feed::{Feed, News, facts};
use super::hand::Can;
use super::look::DAY;
use super::more::More;
use super::outbox::{Outbox, Reply};
use super::past::Past;
use super::records;
use super::trouble::Sort;
use super::watch::{Missing, Watch};
use crate::model::{Day, Kind, Record, State, Work};
use crate::ork::{self, READ_LIMIT, Trouble};
use crate::wire;

/// The snapshot is read so often, and the many days that say how long things usually take.
const LOOK: Duration = Duration::from_secs(2);
const LOOK_BACK: Duration = Duration::from_secs(60);
const DAYS: u32 = 2;
const DAYS_BACK: u32 = 14;

pub type Find = Arc<dyn Fn() -> Result<PathBuf, Trouble> + Send + Sync>;

enum Told {
    Can(Can),
    /// Whether these are the many days.
    Day(Arc<Day>, bool),
    Trouble(Trouble),
}

pub struct Client {
    find: Find,
    told: Receiver<Told>,
    replies: Receiver<Reply>,
    retries: Receiver<()>,
    records: Receiver<(u32, Record)>,
    /// None until the first snapshot has said which works there are.
    watch: Option<Watch>,
    day: Option<Arc<Day>>,
    missing: Option<Missing>,
}

/// The other end of the client, for the window.
pub struct Wire {
    pub outbox: Outbox,
    retry: SyncSender<()>,
    open: Sender<u32>,
}

impl Wire {
    pub fn retry(&self) {
        self.retry.try_send(()).ok();
    }

    /// Asks for what ork has kept of this work.
    pub fn open(&self, work: u32) {
        self.open.send(work).ok();
    }
}

impl Client {
    pub fn open(
        find: impl Fn() -> Result<PathBuf, Trouble> + Send + Sync + 'static,
    ) -> (Self, Wire) {
        let find: Find = Arc::new(find);
        let (tell, told) = sync_channel(1);
        let asks = find.clone();
        thread::spawn(move || ask_again_and_again(&asks, &tell));
        let sends = find.clone();
        let (outbox, replies) = Outbox::open(move || sends());
        let (retry, retries) = sync_channel(1);
        let (open, records) = records::read(find.clone());
        let client = Self {
            find,
            told,
            replies,
            retries,
            records,
            watch: None,
            day: None,
            missing: None,
        };
        let wire = Wire {
            outbox,
            retry,
            open,
        };
        (client, wire)
    }

    fn watch(&mut self, news: &mut News) {
        let Some(day) = &self.day else {
            return;
        };
        let watch = self.watch.get_or_insert_with(|| watch_of(day));
        if self.retries.try_recv().is_ok() {
            watch.retry();
        }
        let Ok(program) = (self.find)() else {
            // The snapshot says so.
            return;
        };
        let seen = watch.look(&program, Instant::now());
        news.events = seen.events;
        if seen.again {
            news.again = true;
            news.facts = facts(day, &More::default(), |w| is_shown(w, day.now));
            self.watch = Some(watch_of(day));
        } else if watch.missing != self.missing {
            self.missing = watch.missing.clone();
            news.missing = Some(self.missing.clone());
        }
    }
}

impl Feed for Client {
    fn news(&mut self) -> News {
        let mut news = News::default();
        for told in self.told.try_iter() {
            match told {
                Told::Can(can) => news.can = Some(can),
                // ork answers, so the window can show that there is nothing.
                Told::Trouble(Trouble::NoWorkYet) => {
                    news.trouble = Some(Vec::new());
                    news.no_work_yet = true;
                }
                Told::Trouble(trouble) => {
                    news.trouble = Some(vec![trouble.title().into(), trouble.what_to_do()]);
                }
                Told::Day(day, many) => {
                    news.trouble = Some(Vec::new());
                    news.facts = facts(&day, &More::default(), |w| is_shown(w, day.now));
                    news.past = many.then(|| Past::new(&day));
                    news.day = Some(day.clone());
                    self.day = Some(day);
                }
            }
        }
        self.watch(&mut news);
        news.replies = self.replies.try_iter().collect();
        news.records = self.records.try_iter().collect();
        news
    }
}

/// A work that is over stays for the day that the window shows. One that never began left nothing.
fn is_shown(work: &Work, now: f64) -> bool {
    let began = work.spans.iter().any(|s| s.kind != Kind::Queue);
    (began || work.ended.is_none()) && work.ended.is_none_or(|end| end > now - DAY)
}

/// The stop for all works that ork obeys.
pub fn held(day: &Day) -> Option<Held> {
    let notch = |now| if now { Notch::Now } else { Notch::AfterStep };
    let paused = day.health.paused.as_ref();
    let paused = paused.map(|p| Held {
        notch: notch(p.now),
        at: p.since,
    });
    paused.or(day.health.drain.then_some(Held {
        notch: Notch::NoNew,
        at: day.now,
    }))
}

fn watch_of(day: &Day) -> Watch {
    let shown = day.works.iter().filter(|w| is_shown(w, day.now));
    let shown = shown.filter(|w| w.state != State::Queued);
    let (mut over, running): (Vec<&Work>, Vec<&Work>) = shown.partition(|w| w.ended.is_some());
    over.sort_by(|a, b| b.ended.partial_cmp(&a.ended).expect("no time is NaN"));
    let ids = |works: Vec<&Work>| works.iter().map(|w| w.id).collect();
    Watch::new(ids(running), ids(over))
}

/// Ends when nobody listens any more.
fn ask_again_and_again(find: &Find, tell: &SyncSender<Told>) {
    let mut many_at: Option<Instant> = None;
    let mut can = None;
    loop {
        let many = many_at.is_none_or(|at| at.elapsed() >= LOOK_BACK);
        let told = match find().and_then(|program| {
            if can.is_none() {
                can = Some(());
                let _ = tell.send(Told::Can(what_it_can(&program)));
            }
            let days = if many { DAYS_BACK } else { DAYS };
            wire::day(&ork::read_with(
                &program,
                &wire::day_call(days),
                READ_LIMIT,
            )?)
        }) {
            Ok(day) => {
                if many {
                    many_at = Some(Instant::now());
                }
                Told::Day(Arc::new(day), many)
            }
            Err(trouble) => Told::Trouble(trouble),
        };
        if tell.send(told).is_err() {
            return;
        }
        thread::sleep(LOOK);
    }
}

/// Newer commands of ork, from what it says about itself. A key without its command is not drawn.
fn what_it_can(program: &std::path::Path) -> Can {
    let help = |verb: &[&str]| {
        let help = ork::read_with(program, &wire::help_call(verb), READ_LIMIT);
        help.unwrap_or_default()
    };
    let pause = help(&["loop", "pause"]);
    Can {
        stop_now: pause.contains("--now"),
        pause_all: pause.contains("--all"),
        end_command: help(&["loop", "end-command"]).contains("--started"),
        again: true,
        sentence: help(&["issue"]).contains("--new"),
        // ork has no command that goes on with the branch of a work that has ended, does not say what
        // that branch is called, and cannot make room.
        go_on: false,
        branch: false,
        repairs: &[Sort::Login, Sort::Net, Sort::Ork],
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ork::tests::Fake;
    use crate::strings::model::Model;

    fn client(name: &str, script: &str) -> (Fake, Client, Wire) {
        let fake = Fake::new(name, script);
        let program = fake.program();
        let (client, wire) = Client::open(move || Ok(program.clone()));
        (fake, client, wire)
    }

    fn news_until(client: &mut Client, so: impl Fn(&News) -> bool) -> News {
        let begin = Instant::now();
        while begin.elapsed() < Duration::from_secs(10) {
            let news = client.news();
            if so(&news) {
                return news;
            }
            thread::sleep(Duration::from_millis(5));
        }
        panic!("no such news");
    }

    fn day_file() -> &'static str {
        concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/day.json")
    }

    #[test]
    fn without_the_live_view_the_works_have_their_stages() {
        let script = format!(
            r#"case "$1" in
            snapshot) cat {};;
            *) echo "ork: error: argument cmd: invalid choice: '$1'" >&2; exit 2;;
            esac"#,
            day_file()
        );
        let (_fake, mut client, _wire) = client("client-old", &script);
        let mut model = Model::default();
        let can = news_until(&mut client, |n| n.can.is_some());
        assert!(!can.can.unwrap().stop_now);
        let mut first = news_until(&mut client, |n| !n.facts.is_empty());
        first.tell(&mut model);
        news_until(&mut client, |n| n.missing == Some(Some(Missing::OldOrk)));
        assert_eq!(client.missing, Some(Missing::OldOrk));
        let runs = |id| model.find(id).is_some_and(|w| w.runs(1798143000.));
        assert!(runs(388), "it runs");
        let queued = model.find(389).unwrap();
        assert_eq!((queued.facts.queued, queued.start()), (Some(1), None));
        assert!(!model.find(388).unwrap().legs.is_empty());
        assert_eq!(model.find(377).unwrap().facts.since, Some(1798132329));
    }

    #[test]
    fn a_stop_from_elsewhere_is_taken_over() {
        let mut day = wire::day(&std::fs::read_to_string(day_file()).unwrap()).unwrap();
        let notch = |day: &Day| held(day).map(|h| (h.notch, h.at));
        assert_eq!(notch(&day), None);
        day.health.drain = true;
        assert_eq!(notch(&day), Some((Notch::NoNew, day.now)));
        let (since, now) = (7., true);
        day.health.paused = Some(crate::model::Pause { since, now });
        assert_eq!(notch(&day), Some((Notch::Now, 7.)));
    }

    #[test]
    fn a_trouble_of_ork_is_said_and_goes() {
        let script = format!(
            r#"d="$(dirname "$0")"
            [ "$1" = snapshot ] || exit 2
            if [ -e "$d/well" ]; then cat {}; else touch "$d/well"; echo 'ork: ork.db is damaged' >&2; exit 1; fi"#,
            day_file()
        );
        let (_fake, mut client, _wire) = client("client-trouble", &script);
        let said = |n: &News| n.trouble.as_ref().is_some_and(|t| !t.is_empty());
        let news = news_until(&mut client, said);
        assert_eq!(news.trouble.unwrap()[0], "ork cannot show its work");
        news_until(&mut client, |n| n.trouble == Some(Vec::new()));
    }
}
