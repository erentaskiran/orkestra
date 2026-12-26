//! Follows the live events of ork: first all of what the works that run have done, then what they do
//! now. When the program falls, it starts again behind the last event of each unit. When it falls at the
//! same place again, one line of one file is to blame: it is left out, and all others stay in sight.
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::path::Path;
use std::time::{Duration, Instant};

use super::event::{Event, FORMAT, Kind};
use super::model::Work;
use crate::ork::{Call, Stream, Trouble};
use crate::wire;

/// So many falls within this time, and it is not started again by itself.
const FALLS: usize = 3;
const FALLS_IN: Duration = Duration::from_secs(60);
/// Why ork leaves out a line: because it was asked to.
const SKIPPED: &str = "skipped";
const REST: Duration = Duration::from_secs(1);
/// A work with more bad lines than this is not read any further.
const BAD_LINES: usize = 50;
/// The past of a work that is over is read at most so many times when it falls, wherever that is.
const TRIES: usize = 5;
/// A past that brings nothing for this long hangs. ork reads one from the disk in less than a second.
const SILENCE: Duration = Duration::from_secs(30);

/// Why nobody can see what the agents do. All the rest of the window goes on without it.
#[derive(Clone, PartialEq, Debug)]
pub enum Missing {
    NotInstalled,
    NotOnThisMachine,
    DoesNotFit,
    /// It fell again and again, with its last words.
    Stopped(String),
    OldOrk,
}

impl Missing {
    pub fn title(&self) -> &'static str {
        match self {
            Self::NotInstalled => "The live view is not installed",
            Self::NotOnThisMachine => "The live view does not run on this machine",
            Self::DoesNotFit => "The live view does not fit this ork",
            Self::Stopped(_) => "The live view stopped",
            Self::OldOrk => "Live code needs a newer ork",
        }
    }

    pub fn what_to_do(&self) -> &'static str {
        match self {
            Self::NotInstalled => {
                "Your agents work on. A release archive or package brings it; blood/build.sh builds it in a checkout."
            }
            Self::NotOnThisMachine => {
                "Your agents work on. You still see stages, cost and results."
            }
            Self::DoesNotFit => "Install orkestra-desktop again.",
            Self::Stopped(_) => "Your agents work on.",
            Self::OldOrk => "",
        }
    }

    /// The reason in the last event of ork. None when it says that it only has to start again.
    fn said(why: &str) -> Option<Self> {
        match why {
            "missing" => Some(Self::NotInstalled),
            "machine" => Some(Self::NotOnThisMachine),
            "version" => Some(Self::DoesNotFit),
            _ => None,
        }
    }
}

/// One program that runs, and what it has said about its end.
struct Run {
    stream: Stream,
    end: Option<String>,
}

/// The past of one work, as far as it is read.
struct Replay {
    work: u32,
    run: Run,
    events: Vec<Event>,
    /// When it started, or when the last event came.
    heard: Instant,
}

/// How the past of a work fell.
struct Fell {
    times: usize,
    /// The place of the last time.
    place: String,
    rests_until: Instant,
}

impl Replay {
    fn read(&mut self, now: Instant) -> Step {
        let before = self.events.len();
        let step = self.run.read(&mut self.events);
        if self.events.len() > before {
            self.heard = now;
        }
        match step {
            Step::Runs if now.saturating_duration_since(self.heard) > SILENCE => Step::Hangs,
            step => step,
        }
    }

    /// The place behind the last event that came.
    fn place(&self) -> Option<&str> {
        let mut places = self.events.iter().rev().map(|e| &*e.cursor);
        places.find(|place| !place.is_empty())
    }

    /// The last that came is a line that was left out. So the next one may be the bad one, because a
    /// line without an event has no place of its own.
    fn is_at_a_bad_line(&self) -> bool {
        self.events.last().is_some_and(|e| e.why == SKIPPED)
    }
}

enum Step {
    Runs,
    /// It is over as it should be.
    Over,
    Gone(Missing),
    Fell(String),
    Hangs,
}

impl Run {
    fn start(program: &Path, call: &Call) -> Result<Self, Trouble> {
        let stream = Stream::start(program, call)?;
        Ok(Self { stream, end: None })
    }

    fn read(&mut self, events: &mut Vec<Event>) -> Step {
        let lines = self.stream.lines();
        if let Some(gone) = self.take(lines, events) {
            return Step::Gone(gone);
        }
        let Some((code, errors)) = self.stream.end() else {
            return Step::Runs;
        };
        match (&self.end, code) {
            (Some(why), _) => Missing::said(why).map_or(Step::Over, Step::Gone),
            (None, Some(code)) => match wire::trouble(code, &errors) {
                Trouble::OldOrk => Step::Gone(Missing::OldOrk),
                Trouble::Said(words) => Step::Fell(words),
                other => Step::Fell(other.title().into()),
            },
            (None, None) => Step::Fell(String::new()),
        }
    }

    fn take(&mut self, lines: Vec<String>, events: &mut Vec<Event>) -> Option<Missing> {
        for line in lines {
            // A line that nobody can read is a hole in the picture, not the end of it.
            let Ok(event) = serde_json::from_str::<Event>(&line) else {
                continue;
            };
            match event.kind {
                Kind::Hello if event.format != Some(FORMAT) => return Some(Missing::DoesNotFit),
                Kind::End => self.end = Some(event.why),
                _ => events.push(event),
            }
        }
        None
    }
}

#[derive(Default)]
pub struct Watch {
    /// Works whose past is not read yet, before anything is followed.
    first: VecDeque<u32>,
    /// Works that are over. They are read beside the live events, before all others the opened one.
    opened: Option<u32>,
    later: VecDeque<u32>,
    past: Option<Replay>,
    live: Option<Run>,
    /// Works of which one may have the line on which the live events fell twice.
    suspects: VecDeque<u32>,
    trial: Option<Replay>,
    /// The places right before a line on which the program falls.
    bad: BTreeSet<String>,
    /// The pasts that fell and are not given up.
    fell: BTreeMap<u32, Fell>,
    /// How far all units were at the last fall of the live events.
    live_fell: BTreeMap<String, String>,
    /// How far each unit that runs has been read, and the newest one of each work also when it has
    /// ended: ork then sends all that began behind it.
    behind: BTreeMap<String, String>,
    ended: BTreeSet<String>,
    falls: Vec<Instant>,
    rests_until: Option<Instant>,
    pub missing: Option<Missing>,
}

/// What came since the last look.
#[derive(Default)]
pub struct Seen {
    pub events: Vec<Event>,
    /// Works that are over, each as a whole.
    pub pasts: Vec<Work>,
    /// A file has other content now: all that was read before is wrong.
    pub again: bool,
}

impl Watch {
    pub fn new(running: Vec<u32>, over: Vec<u32>) -> Self {
        Self {
            first: running.into(),
            later: over.into(),
            ..Self::default()
        }
    }

    /// The user has opened this work, which is over and of which no event is known.
    pub fn opens(&mut self, work: u32) {
        self.opened = Some(work);
        self.fell.remove(&work);
    }

    /// The user wants it to be tried again.
    pub fn retry(&mut self) {
        self.missing = None;
        self.falls.clear();
        self.rests_until = None;
    }

    pub fn look(&mut self, program: &Path, now: Instant) -> Seen {
        let mut seen = Seen::default();
        if self.missing.is_some() || self.rests_until.is_some_and(|until| now < until) {
            return seen;
        }
        self.read_past(program, now, &mut seen);
        if self.first.is_empty() && self.missing.is_none() {
            match self.trial.is_none() && self.suspects.is_empty() {
                true => self.follow(program, now, &mut seen),
                false => self.try_suspects(program, now),
            }
        }
        seen
    }

    fn replay(&self, program: &Path, work: u32, now: Instant) -> Result<Replay, Trouble> {
        let mine = |place: &&String| Event::work(place) == Some(work);
        let bad: Vec<&str> = self.bad.iter().filter(mine).map(|b| &**b).collect();
        Ok(Replay {
            work,
            run: Run::start(program, &wire::replay_call(work, &bad))?,
            events: Vec::new(),
            heard: now,
        })
    }

    /// The work whose past is read next: one that runs, the opened one, then the newest. While one
    /// that is over rests after a fall, the others go on.
    fn next_past(&self, now: Instant) -> Option<u32> {
        let rests = |work: &u32| self.fell.get(work).is_some_and(|f| now < f.rests_until);
        let mut over = self.opened.iter().chain(&self.later);
        let first = self.first.front();
        first.or_else(|| over.find(|work| !rests(work))).copied()
    }

    /// Reads the past of one work after the other. A work comes as a whole or not at all, so that a
    /// fall leaves no half of it.
    fn read_past(&mut self, program: &Path, now: Instant, seen: &mut Seen) {
        if self.past.is_none() {
            let Some(id) = self.next_past(now) else {
                return;
            };
            let runs = self.first.contains(&id);
            match self.replay(program, id, now) {
                Ok(replay) => {
                    if !runs && self.opened != Some(id) {
                        replay.run.stream.gives_way();
                    }
                    self.past = Some(replay);
                }
                Err(why) if runs => return self.fall(why.title().into(), now),
                Err(_) => return self.done_with(id),
            }
        }
        let Some(mut replay) = self.past.take() else {
            return;
        };
        match replay.read(now) {
            Step::Runs => self.past = Some(replay),
            Step::Over if self.first.contains(&replay.work) => {
                self.done_with(replay.work);
                replay.events.iter().for_each(|event| self.mark(event));
                seen.events.append(&mut replay.events);
            }
            Step::Over => {
                self.done_with(replay.work);
                let past = Work::of_events(replay.work, replay.events);
                seen.pasts.push(past);
            }
            Step::Gone(missing) => self.missing = Some(missing),
            Step::Hangs => self.done_with(replay.work),
            Step::Fell(words) => self.past_fell(&replay, words, now),
        }
    }

    fn past_fell(&mut self, replay: &Replay, words: String, now: Instant) {
        let work = replay.work;
        let runs = self.first.contains(&work);
        let place = replay.place().unwrap_or_default().to_owned();
        let last = self.fell.get(&work);
        let times = last.map_or(0, |fell| fell.times) + 1;
        let is_known = last.is_some_and(|fell| fell.place == place) || replay.is_at_a_bad_line();
        // Without a place nobody knows what to leave out, so all of it is.
        let gives_up = is_known && (place.is_empty() || !self.leave_out(place.clone()));
        if gives_up || !runs && times >= TRIES {
            self.done_with(work);
        } else {
            let rests_until = now + REST;
            let fell = Fell {
                times,
                place,
                rests_until,
            };
            self.fell.insert(work, fell);
        }
        // What works now goes on beside a past that cannot be read.
        if is_known {
            self.falls.clear();
        } else if runs {
            self.fall(words, now);
        }
    }

    fn done_with(&mut self, work: u32) {
        self.first.retain(|w| *w != work);
        self.opened.take_if(|w| *w == work);
        self.later.retain(|w| *w != work);
        self.fell.remove(&work);
    }

    /// False when this work has too many bad lines.
    fn leave_out(&mut self, place: String) -> bool {
        let work = Event::work(&place);
        let known = self.bad.iter().filter(|b| Event::work(b) == work);
        known.count() < BAD_LINES && self.bad.insert(place)
    }

    fn follow(&mut self, program: &Path, now: Instant, seen: &mut Seen) {
        if self.live.is_none() {
            let from: Vec<&str> = self.behind.values().map(String::as_str).collect();
            let ahead = |bad: &&String| {
                let from = self.behind.get(unit_of(bad));
                from.is_some_and(|from| bytes_of(from) <= bytes_of(bad))
            };
            let bad: Vec<&str> = self.bad.iter().filter(ahead).map(|b| &**b).collect();
            match Run::start(program, &wire::watch_call(&from, &bad)) {
                Ok(run) => self.live = Some(run),
                Err(why) => return self.fall(why.title().into(), now),
            }
        }
        let Some(run) = &mut self.live else {
            return;
        };
        let mut events = Vec::new();
        let step = run.read(&mut events);
        let changed = |e: &Event| e.kind == Kind::Gap && e.why == "file changed";
        if events.iter().any(changed) {
            *seen = Seen {
                again: true,
                ..Seen::default()
            };
            return;
        }
        events.iter().for_each(|event| self.mark(event));
        seen.events.append(&mut events);
        match step {
            Step::Runs | Step::Hangs => return,
            Step::Over => self.rests_until = Some(now + REST),
            Step::Gone(missing) => self.missing = Some(missing),
            Step::Fell(words) => self.suspect(words, now),
        }
        self.live = None;
    }

    /// The live events fell. Units that have not moved since the fall before may be to blame.
    fn suspect(&mut self, words: String, now: Instant) {
        let before = std::mem::replace(&mut self.live_fell, self.behind.clone());
        let again = self.falls.iter().any(|at| now - *at < FALLS_IN);
        let stuck = self
            .behind
            .iter()
            .filter(|(u, at)| before.get(*u) == Some(*at));
        let mut works: Vec<u32> = stuck.filter_map(|(u, _)| Event::work(u)).collect();
        works.dedup();
        self.fall(words, now);
        if again && !works.is_empty() && self.missing.is_none() {
            self.suspects = works.into();
        }
    }

    /// Reads the past of one after the other again. The one that falls has the bad line, and is read
    /// again without it until it does not fall any more.
    fn try_suspects(&mut self, program: &Path, now: Instant) {
        if self.trial.is_none() {
            let Some(work) = self.suspects.pop_front() else {
                return;
            };
            match self.replay(program, work, now) {
                Ok(replay) => self.trial = Some(replay),
                Err(why) => return self.fall(why.title().into(), now),
            }
        }
        let Some(mut trial) = self.trial.take() else {
            return;
        };
        match trial.read(now) {
            Step::Runs => self.trial = Some(trial),
            Step::Fell(_) => {
                let place = trial.place().unwrap_or_default().to_owned();
                if self.leave_out(place) {
                    self.suspects = [trial.work].into();
                    self.falls.clear();
                }
            }
            Step::Over | Step::Gone(_) | Step::Hangs => {}
        }
    }

    fn mark(&mut self, event: &Event) {
        if event.kind == Kind::Unit && event.is == "start" {
            // The units of a work follow each other: those that have ended are behind this one.
            let work = Event::work(&event.unit);
            let is_same = |unit: &String| Event::work(unit) == work;
            let over = |unit: &String| is_same(unit) && self.ended.contains(unit);
            self.behind.retain(|unit, _| !over(unit));
            self.ended.retain(|unit| !is_same(unit));
        }
        if event.kind == Kind::Unit && event.is == "end" {
            self.ended.insert(event.unit.clone());
        }
        if !event.cursor.is_empty() {
            self.behind.insert(event.unit.clone(), event.cursor.clone());
        } else if event.kind == Kind::Unit {
            let start = format!("{}:0:-", event.unit);
            self.behind.entry(event.unit.clone()).or_insert(start);
        }
    }

    fn fall(&mut self, words: String, now: Instant) {
        self.falls.retain(|at| now - *at < FALLS_IN);
        self.falls.push(now);
        self.rests_until = Some(now + REST);
        if self.falls.len() >= FALLS {
            self.missing = Some(Missing::Stopped(words));
        }
    }
}

/// A place is the name of a unit, a number of bytes and a mark.
fn unit_of(place: &str) -> &str {
    place.split(':').next().unwrap_or_default()
}

fn bytes_of(place: &str) -> u64 {
    let mut parts = place.rsplit(':');
    parts.nth(1).and_then(|b| b.parse().ok()).unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ork::tests::Fake;

    /// Looks until this is so, or for ten seconds. `later` is added to the real time.
    fn look_until(
        watch: &mut Watch,
        fake: &Fake,
        later: Duration,
        mut so: impl FnMut(&Watch, &Seen) -> bool,
    ) -> Vec<Event> {
        let (begin, mut all) = (Instant::now(), Seen::default());
        while begin.elapsed() < Duration::from_secs(10) {
            let seen = watch.look(&fake.program(), Instant::now() + later);
            all.events.extend(seen.events);
            all.pasts = seen.pasts;
            all.again |= seen.again;
            if so(watch, &all) {
                return all.events;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        panic!("it never came so far: {:?} {:?}", all.events, watch.missing);
    }

    fn texts(events: &[Event]) -> Vec<&str> {
        let said = events.iter().filter(|e| e.kind == Kind::Say);
        said.map(|e| &*e.text).collect()
    }

    fn missing(name: &str, script: &str) -> Missing {
        let fake = Fake::new(name, script);
        let mut watch = Watch::default();
        look_until(&mut watch, &fake, Duration::ZERO, |w, _| {
            w.missing.is_some()
        });
        watch.missing.unwrap()
    }

    const TWO_WORKS: &str = r#"
        echo '{"k":"hello","v":1}'
        case "$1 $2" in
        "replay L1")
            echo '{"k":"unit","u":"L1/u1","is":"start","t":1}'
            echo '{"k":"unit","u":"L1/u1","is":"end","t":2}'
            echo '{"k":"unit","u":"L1/u2","is":"start","t":3}'
            echo '{"k":"say","u":"L1/u2","at":"L1/u2:90:7","t":4,"text":"past"}'
            echo '{"k":"end"}';;
        "replay L2")
            echo '{"k":"say","u":"L2/u1","at":"L2/u1:50:9","t":1,"text":"over"}'
            echo '{"k":"unit","u":"L2/u1","is":"end","t":2}'
            echo '{"k":"end"}';;
        "watch --from")
            echo '{"k":"say","u":"L1/u2","at":"L1/u2:120:7","t":5,"text":"'"$3"'"}'
            exec sleep 60;;
        esac"#;

    #[test]
    fn it_goes_on_behind_what_was_read_of_the_past() {
        let fake = Fake::new("watch-two", TWO_WORKS);
        let mut watch = Watch::new(vec![1], vec![2]);
        let mut pasts = Vec::new();
        let events = look_until(&mut watch, &fake, Duration::ZERO, |_, seen| {
            pasts.extend(seen.pasts.iter().map(|w| (w.id, w.said.len())));
            texts(&seen.events).len() == 2 && !pasts.is_empty()
        });
        assert_eq!(texts(&events)[0], "past", "what runs comes first");
        assert!(texts(&events)[1].starts_with("L1/u2:90:7"));
        assert_eq!(pasts, [(2, 1)]);
        let behind: Vec<&String> = watch.behind.values().collect();
        assert_eq!(behind, ["L1/u2:120:7"], "nothing follows on what is over");
    }

    /// The replays of the works that are over, in the order in which they were asked for.
    const MANY_PASTS: &str = r#"
        d="$(dirname "$0")"
        case "$1 $2" in
        "replay L3") echo L3 >> "$d/asked"; echo 'orkread: bad file' >&2; exit 101;;
        replay*)
            echo "$2" >> "$d/asked"
            [ "$2" = L4 ] && until [ -e "$d/go" ]; do sleep 0.01; done
            echo '{"k":"unit","u":"'$2'/u1","is":"start","t":1}'
            echo '{"k":"end"}';;
        *) echo '{"k":"hello","v":1}'; exec sleep 60;;
        esac"#;

    #[test]
    fn the_opened_work_comes_first_and_a_bad_past_stops_nothing() {
        let fake = Fake::new("watch-pasts", MANY_PASTS);
        let asked = || std::fs::read_to_string(fake.0.join("asked")).unwrap_or_default();
        let mut watch = Watch::new(Vec::new(), vec![4, 3, 2, 1]);
        look_until(&mut watch, &fake, Duration::ZERO, |_, _| asked() == "L4\n");
        watch.opens(1);
        std::fs::write(fake.0.join("go"), "").unwrap();
        let mut pasts = Vec::new();
        look_until(&mut watch, &fake, Duration::ZERO, |_, seen| {
            pasts.extend(seen.pasts.iter().map(|w| w.id));
            pasts.len() == 3
        });
        assert_eq!(pasts, [4, 1, 2]);
        assert_eq!(asked(), "L4\nL1\nL3\nL2\n", "L3 rests");
        look_until(&mut watch, &fake, REST, |w, _| w.later.is_empty());
        assert_eq!(asked(), "L4\nL1\nL3\nL2\nL3\n");
        assert!(watch.falls.is_empty() && watch.live.is_some());
        watch.opens(4);
        look_until(&mut watch, &fake, Duration::ZERO, |_, seen| {
            seen.pasts.iter().any(|w| w.id == 4)
        });
    }

    #[test]
    fn a_past_that_falls_elsewhere_each_time_is_given_up() {
        let script = r#"
            d="$(dirname "$0")"
            case "$1 $2" in
            "replay L1") echo L1 >> "$d/asked"; n=$(wc -l < "$d/asked")
                echo '{"k":"say","u":"L1/u1","at":"L1/u1:'$n':1"}'; kill -9 $$;;
            replay*) echo '{"k":"end"}';;
            *) echo '{"k":"hello","v":1}'; exec sleep 60;;
            esac"#;
        let fake = Fake::new("watch-elsewhere", script);
        let asked = || std::fs::read_to_string(fake.0.join("asked")).unwrap_or_default();
        let mut watch = Watch::new(Vec::new(), vec![1, 2]);
        look_until(&mut watch, &fake, Duration::ZERO, |_, seen| {
            seen.pasts.iter().any(|w| w.id == 2)
        });
        assert_eq!(asked(), "L1\n", "it rests, and the others do not wait");
        for time in 1..TRIES {
            look_until(&mut watch, &fake, REST * 2 * time as u32, |w, _| {
                w.fell.get(&1).is_none_or(|fell| fell.times > time)
            });
        }
        assert!(watch.later.is_empty() && watch.fell.is_empty());
        assert_eq!(asked(), "L1\n".repeat(TRIES));
        assert_eq!((watch.missing, watch.falls.len()), (None, 0));
    }

    #[test]
    fn a_past_that_hangs_does_not_hold_up_the_others() {
        let script = r#"
            case "$1 $2" in
            "replay L1" | "replay L2") exec sleep 60;;
            replay*) echo '{"k":"end"}';;
            *) echo '{"k":"say","u":"L1/u1","text":"lives"}'; exec sleep 60;;
            esac"#;
        let fake = Fake::new("watch-hangs", script);
        let mut watch = Watch::new(vec![1], vec![2, 3]);
        watch.look(&fake.program(), Instant::now());
        watch.look(&fake.program(), Instant::now() + SILENCE / 2);
        assert!(watch.past.is_some(), "it may be slow");
        let (once, twice) = (SILENCE + REST, SILENCE * 2 + REST * 2);
        look_until(&mut watch, &fake, once, |_, seen| {
            texts(&seen.events) == ["lives"]
        });
        look_until(&mut watch, &fake, twice, |_, seen| {
            seen.pasts.iter().any(|w| w.id == 3)
        });
        assert!(watch.later.is_empty() && watch.live.is_some());
    }

    #[test]
    fn a_past_that_nobody_waits_for_gives_way() {
        let fake = Fake::new("watch-nice", r#"[ "$1" = replay ] && exec sleep 60"#);
        let mut watch = Watch::new(Vec::new(), vec![1]);
        look_until(&mut watch, &fake, Duration::ZERO, |w, _| w.past.is_some());
        let nice = |watch: &Watch| {
            let run = &watch.past.as_ref().unwrap().run;
            run.stream.niceness()
        };
        assert_eq!(nice(&watch), 19);
        let mut watch = Watch::default();
        watch.opens(1);
        look_until(&mut watch, &fake, Duration::ZERO, |w, _| w.past.is_some());
        assert!(nice(&watch) < 19, "he waits for this one");
    }

    #[test]
    fn after_a_fall_it_starts_behind_the_last_event() {
        let script = r#"
            echo '{"k":"hello","v":1}'
            if [ -n "$3" ]; then
                echo '{"k":"say","u":"L1/u1","at":"L1/u1:20:5","text":"from '"$3"'"}'
                exec sleep 60
            fi
            echo '{"k":"say","u":"L1/u1","at":"L1/u1:10:5","text":"first"}'
            echo 'ork: out of memory' >&2
            exit 1"#;
        let fake = Fake::new("watch-fall", script);
        let mut watch = Watch::default();
        look_until(&mut watch, &fake, Duration::ZERO, |_, seen| {
            texts(&seen.events) == ["first"]
        });
        while watch.live.is_some() {
            watch.look(&fake.program(), Instant::now());
        }
        assert!(
            watch
                .look(&fake.program(), Instant::now())
                .events
                .is_empty()
        );
        assert!(watch.live.is_none(), "it rests before it starts again");
        look_until(&mut watch, &fake, REST, |_, seen| {
            texts(&seen.events) == ["from L1/u1:10:5"]
        });
        assert_eq!(watch.missing, None);
    }

    #[test]
    fn three_falls_in_a_minute_are_the_end_until_the_user_tries_again() {
        let fake = Fake::new("watch-falls", "echo 'ork: no more files' >&2; exit 1");
        let mut watch = Watch::default();
        for fall in 1..=FALLS as u32 {
            look_until(&mut watch, &fake, REST * 2 * fall, |w, _| {
                w.falls.len() == fall as usize
            });
        }
        let stopped = Missing::Stopped("no more files".into());
        assert_eq!(watch.missing, Some(stopped));
        watch.retry();
        watch.look(&fake.program(), Instant::now());
        assert!(watch.live.is_some() || watch.falls.len() == 1);
    }

    /// Every call is written down. Behind `L1/u1:10:5` stands a line
    /// without an event, and the one after it kills the reader.
    const BAD_LINE: &str = r#"
        echo "$*" >> "$(dirname "$0")/calls"
        case "$*" in *"--past "*L1/u1:10:5*) first=1;; esac
        case "$*" in *"--past "*L1/u1:30:5*) past=1;; esac
        skipped() { echo '{"k":"gap","u":"L1/u1","at":"L1/u1:'$1':5","why":"skipped"}'; }
        die() { echo 'orkread: bad line' >&2; exit 101; }
        case "$1 $2" in
        "replay L1")
            echo '{"k":"unit","u":"L1/u1","is":"start","t":1}'
            echo '{"k":"call","u":"L1/u1","at":"L1/u1:10:5","t":2,"id":"a","do":"run","cmd":"make"}'
            if [ -e "$(dirname "$0")/spoilt" ]; then
                [ -n "$first" ] && skipped 30
                [ -n "$past" ] && skipped 40 || die
            fi
            echo '{"k":"end"}';;
        "replay L2")
            echo '{"k":"unit","u":"L2/u1","is":"start","t":1}'
            echo '{"k":"say","u":"L2/u1","at":"L2/u1:50:9","t":2,"text":"other"}'
            echo '{"k":"end"}';;
        "watch --from")
            touch "$(dirname "$0")/spoilt"
            case "$3" in *L1/u1:40:5*) past=1;; esac
            [ -n "$first" ] && skipped 30
            [ -n "$past" ] && skipped 40 || die
            echo '{"k":"say","u":"L2/u1","at":"L2/u1:60:9","t":5,"text":"lives"}'
            exec sleep 60;;
        esac"#;

    #[test]
    fn a_line_on_which_the_reader_dies_takes_only_itself() {
        let fake = Fake::new("watch-bad-line", BAD_LINE);
        let mut watch = Watch::new(vec![1, 2], Vec::new());
        let mut later = Duration::ZERO;
        let mut events = Vec::new();
        for _ in 0..3 {
            events.extend(look_until(&mut watch, &fake, later, |w, seen| {
                let resting = w.rests_until.is_some_and(|u| u > Instant::now() + later);
                resting || texts(&seen.events).contains(&"lives")
            }));
            later += REST * 2;
        }
        assert_eq!(texts(&events), ["other", "lives"]);
        assert_eq!((watch.missing, watch.falls.len()), (None, 0));
        let gap = events.iter().find(|e| e.kind == Kind::Gap).unwrap();
        assert_eq!(gap.unit, "L1/u1");
    }

    #[test]
    fn a_bad_line_in_the_past_does_not_keep_the_others_from_being_read() {
        let fake = Fake::new("watch-bad-past", BAD_LINE);
        std::fs::write(fake.program().with_file_name("spoilt"), "").unwrap();
        let mut watch = Watch::new(vec![1, 2], Vec::new());
        look_until(&mut watch, &fake, Duration::ZERO, |w, _| w.falls.len() == 1);
        let events = look_until(&mut watch, &fake, REST * 2, |_, seen| {
            texts(&seen.events).contains(&"lives")
        });
        let kinds: Vec<Kind> = events.iter().map(|e| e.kind).collect();
        assert_eq!(kinds[..3], [Kind::Unit, Kind::Call, Kind::Gap]);
        assert_eq!(watch.missing, None);
    }

    #[test]
    fn an_update_of_ork_is_no_fall() {
        let script = r#"echo '{"k":"end","why":"updated"}'"#;
        let fake = Fake::new("watch-update", script);
        let mut watch = Watch::default();
        for _ in 0..FALLS + 1 {
            look_until(&mut watch, &fake, Duration::ZERO, |w, _| w.live.is_some());
            look_until(&mut watch, &fake, Duration::ZERO, |w, _| w.live.is_none());
        }
        assert_eq!((watch.missing, watch.falls.len()), (None, 0));
    }

    #[test]
    fn other_content_in_a_file_makes_everything_new() {
        let script = r#"
            echo '{"k":"say","u":"L1/u1","at":"L1/u1:10:5","text":"old"}'
            echo '{"k":"gap","u":"L1/u1","why":"file changed"}'
            exec sleep 60"#;
        let fake = Fake::new("watch-changed", script);
        let mut watch = Watch::default();
        look_until(&mut watch, &fake, Duration::ZERO, |_, seen| seen.again);
    }

    #[test]
    fn it_says_why_there_is_no_live_view() {
        let end = |why: &str| format!(r#"echo '{{"k":"end","why":"{why}"}}'; exit 1"#);
        assert_eq!(missing("w-missing", &end("missing")), Missing::NotInstalled);
        assert_eq!(
            missing("w-machine", &end("machine")),
            Missing::NotOnThisMachine
        );
        assert_eq!(missing("w-version", &end("version")), Missing::DoesNotFit);
        let other = r#"echo '{"k":"hello","v":2}'; exec sleep 60"#;
        assert_eq!(missing("w-format", other), Missing::DoesNotFit);
        let old = "echo \"ork: error: argument cmd: invalid choice: 'watch'\" >&2; exit 2";
        assert_eq!(missing("w-old", old), Missing::OldOrk);
    }
}
