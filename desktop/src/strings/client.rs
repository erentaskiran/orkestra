//! The works of ork as they are now. It reads them only through `ork`: the days from its snapshot,
//! and what the agents do from its live events.
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::mpsc::{Receiver, Sender, SyncSender, channel, sync_channel};
use std::thread;
use std::time::{Duration, Instant};

use super::brake::{Held, Notch};
use super::feed::{Feed, News, begins_again, facts};
use super::hand::Can;
use super::look::DAY;
use super::outbox::{Outbox, Replies};
use super::past::Past;
use super::records;
use super::watch::{Missing, Watch};
use crate::model::{Day, Kind, Record, State, Work};
use crate::ork::{self, READ_LIMIT, Trouble};
use crate::wire;

/// The snapshot is read so often, more seldom while nobody sees the window, and the many days that say how
/// long things usually take.
const LOOK: Duration = Duration::from_secs(2);
const LOOK_UNSEEN: Duration = Duration::from_secs(30);
/// Whoever comes back to the window waits no longer than this for the next look.
const NAP: Duration = Duration::from_millis(250);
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
    replies: Replies,
    retries: Receiver<()>,
    records: Receiver<(u32, Record)>,
    opened: Receiver<u32>,
    /// None until the first snapshot has said which works there are.
    watch: Option<Watch>,
    day: Option<Arc<Day>>,
    /// The last one with many days: only it has the older works that wait for a choice.
    many: Option<Arc<Day>>,
    missing: Option<Missing>,
}

/// The other end of the client, for the window.
pub struct Wire {
    pub outbox: Outbox,
    retry: SyncSender<()>,
    open: Sender<u32>,
    replay: Sender<u32>,
    unseen: Arc<AtomicBool>,
}

impl Wire {
    /// While nobody sees the window it asks ork less often.
    pub fn is_unseen(&self, unseen: bool) {
        self.unseen.store(unseen, Relaxed);
    }

    pub fn retry(&self) {
        self.retry.try_send(()).ok();
    }

    /// Asks for what ork has kept of this work.
    pub fn open(&self, work: u32) {
        self.open.send(work).ok();
    }

    /// Asks for all events of this work, which is over.
    pub fn replay(&self, work: u32) {
        self.replay.send(work).ok();
    }
}

impl Client {
    pub fn open(
        find: impl Fn() -> Result<PathBuf, Trouble> + Send + Sync + 'static,
    ) -> (Self, Wire) {
        let find: Find = Arc::new(find);
        let (tell, told) = sync_channel(1);
        let (unseen, too_old) = (Arc::<AtomicBool>::default(), Arc::<AtomicBool>::default());
        let looks = Looks {
            find: find.clone(),
            tell,
            unseen: unseen.clone(),
            too_old: too_old.clone(),
        };
        thread::spawn(move || looks.again_and_again());
        let sends = find.clone();
        let (outbox, replies) = Outbox::open(move || sends());
        let (retry, retries) = sync_channel(1);
        let (open, records) = records::read(find.clone(), too_old);
        let (replay, opened) = channel();
        let client = Self {
            find,
            told,
            replies,
            retries,
            records,
            opened,
            watch: None,
            day: None,
            many: None,
            missing: None,
        };
        let wire = Wire {
            outbox,
            retry,
            open,
            replay,
            unseen,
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
        if let Some(work) = self.opened.try_iter().last() {
            watch.opens(work);
        }
        let Ok(program) = (self.find)() else {
            // The snapshot says so.
            return;
        };
        let seen = watch.look(&program, Instant::now());
        news.events = seen.events;
        news.pasts = seen.pasts;
        if seen.again {
            news.again = true;
            let days = self.many.iter().chain([day]);
            news.facts = days.flat_map(|d| facts(d, |w| is_shown(d, w))).collect();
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
                // Another ork than before, which may have a live view too.
                Told::Can(can) => {
                    news.can = Some(can);
                    if let Some(watch) = &mut self.watch {
                        watch.retry();
                    }
                }
                // ork answers, so the window can show that there is nothing.
                Told::Trouble(Trouble::NoWorkYet) => {
                    news.trouble = Some(Vec::new());
                    (news.no_work_yet, news.old_ork) = (true, false);
                }
                Told::Trouble(trouble) => {
                    (news.no_work_yet, news.old_ork) = (false, trouble == Trouble::OldOrk);
                    news.trouble = Some(vec![trouble.title().into(), trouble.what_to_do()]);
                }
                Told::Day(day, many) => {
                    news.trouble = Some(Vec::new());
                    (news.no_work_yet, news.old_ork) = (false, false);
                    news.facts = facts(&day, |w| is_shown(&day, w));
                    news.past = many.then(|| Past::new(&day));
                    news.day = Some(day.clone());
                    if many {
                        self.many = Some(day.clone());
                    }
                    self.day = Some(day);
                }
            }
        }
        self.watch(&mut news);
        news.replies = self.replies.all();
        news.records = self.records.try_iter().collect();
        news
    }
}

/// A work that is over stays for the day that the window shows, and one that was not merged until he
/// decides. Whoever cancelled one has decided. One that never began left nothing.
fn is_shown(day: &Day, work: &Work) -> bool {
    let began = work.spans.iter().any(|s| s.kind != Kind::Queue);
    let is_decided = matches!(work.state, State::Done | State::Cancelled);
    let undecided = || !is_decided && !begins_again(day, work);
    (began || work.ended.is_none()) && (is_recent(day, work) || undecided())
}

fn is_recent(day: &Day, work: &Work) -> bool {
    work.ended.is_none_or(|end| end > day.now - DAY)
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
    let shown = day.works.iter();
    let shown = shown.filter(|w| is_shown(day, w) && is_recent(day, w));
    let shown = shown.filter(|w| w.state != State::Queued);
    let (mut over, running): (Vec<&Work>, Vec<&Work>) = shown.partition(|w| w.ended.is_some());
    over.sort_by(|a, b| b.ended.partial_cmp(&a.ended).expect("no time is NaN"));
    let ids = |works: Vec<&Work>| works.iter().map(|w| w.id).collect();
    Watch::new(ids(running), ids(over))
}

/// Reads the snapshot for as long as somebody listens.
struct Looks {
    find: Find,
    tell: SyncSender<Told>,
    unseen: Arc<AtomicBool>,
    /// ork cannot tell what became of a work.
    too_old: Arc<AtomicBool>,
}

impl Looks {
    fn again_and_again(&self) {
        let mut many_at: Option<Instant> = None;
        // The ork that has said what it can.
        let mut asked: Option<(PathBuf, Option<String>)> = None;
        loop {
            let many = many_at.is_none_or(|at| at.elapsed() >= LOOK_BACK);
            let begin = Instant::now();
            let program = (self.find)();
            let day = program.clone().and_then(|program| {
                let days = if many { DAYS_BACK } else { DAYS };
                let call = wire::day_call(days);
                wire::day(&ork::read_with(&program, &call, READ_LIMIT)?)
            });
            if let Ok(program) = program {
                let before = asked.as_ref().and_then(|a| a.1.clone());
                let version = day.as_ref().map_or(before, |day| day.version.clone());
                let ork = Some((program, version));
                if asked != ork
                    && let Some((program, _)) = &ork
                    && let Some(can) = what_it_can(program)
                {
                    asked = ork;
                    self.too_old.store(false, Relaxed);
                    if self.tell.send(Told::Can(can)).is_err() {
                        return;
                    }
                }
            }
            let told = match day {
                Ok(day) => {
                    if many {
                        many_at = Some(begin);
                    }
                    Told::Day(Arc::new(day), many)
                }
                Err(trouble) => Told::Trouble(trouble),
            };
            if self.tell.send(told).is_err() {
                return;
            }
            let end = Instant::now();
            while end.elapsed() < LOOK || self.unseen.load(Relaxed) && end.elapsed() < LOOK_UNSEEN {
                thread::sleep(NAP);
            }
        }
    }
}

/// Newer commands of ork, from what it says about itself. A key without its command is not drawn. None
/// when it has not answered: that says nothing about what it can.
fn what_it_can(program: &std::path::Path) -> Option<Can> {
    let help = |verb: &[&str]| match ork::read_with(program, &wire::help_call(verb), READ_LIMIT) {
        Ok(help) => Some(help),
        Err(Trouble::OldOrk | Trouble::Said(_)) => Some(String::new()),
        Err(_) => None,
    };
    let pause = help(&["loop", "pause"])?;
    Some(Can {
        stop_now: pause.contains("--now"),
        pause_all: pause.contains("--all"),
        only_queued: help(&["loop", "cancel"])?.contains("--queued"),
        end_command: help(&["loop", "end-command"])?.contains("--started"),
        again: true,
        sentence: help(&["issue"])?.contains("--new"),
    })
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
        if client.missing.is_none() {
            news_until(&mut client, |n| n.missing.is_some());
        }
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

    fn day_now() -> Day {
        wire::day(&std::fs::read_to_string(day_file()).unwrap()).unwrap()
    }

    #[test]
    fn a_work_that_ended_in_the_night_is_there_in_the_morning() {
        let mut day = day_now();
        let place = |state| move |w: &Work| w.state == state;
        let failed = day.works.iter().position(place(State::Cancelled)).unwrap();
        day.works[failed].issue = Some(700);
        day.works[failed].ended = Some(day.now - 7. * 3600.);
        assert!(is_shown(&day, &day.works[failed]), "it ended today");
        day.works[failed].ended = Some(day.now - 9. * 3600.);
        assert!(!is_shown(&day, &day.works[failed]), "somebody ended it");
        day.works[failed].state = State::Parked;
        assert!(is_shown(&day, &day.works[failed]), "he has not decided");
        let mut again = day.works[failed].clone();
        again.id += 1000;
        day.works.push(again);
        assert!(!is_shown(&day, &day.works[failed]), "he has started again");
        let merged = day.works.iter().position(place(State::Done)).unwrap();
        day.works[merged].ended = Some(day.now - 9. * 3600.);
        assert!(!is_shown(&day, &day.works[merged]), "nothing is to be done");
    }

    #[test]
    fn an_updated_ork_gets_its_new_keys() {
        let script = format!(
            r#"d="$(dirname "$0")"; [ -e "$d/new" ] && v=9.9.9 || v=0.9.0
            case "$*" in
            snapshot*) sed "s/\"0.8.1\"/\"$v\"/" {};;
            "loop pause --help") [ $v = 9.9.9 ] && echo '--now --all' || echo old;;
            *) echo invalid choice >&2; exit 2;;
            esac"#,
            day_file()
        );
        let (fake, mut client, _wire) = client("client-update", &script);
        let can = news_until(&mut client, |n| n.can.is_some()).can;
        assert!(!can.unwrap().stop_now);
        std::fs::write(fake.0.join("new"), "").unwrap();
        let can = news_until(&mut client, |n| n.can.is_some()).can;
        assert!(can.unwrap().stop_now);
    }

    #[test]
    fn an_ork_that_does_not_answer_is_asked_again_what_it_can() {
        let fake = Fake::new("client-can", "kill -9 $$");
        assert_eq!(what_it_can(&fake.program()), None);
        let fake = Fake::new("client-cannot", "echo 'invalid choice' >&2; exit 2");
        assert!(!what_it_can(&fake.program()).unwrap().stop_now);
    }
}
