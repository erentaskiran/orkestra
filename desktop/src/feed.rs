//! When to ask ork again, and what is known until it answers. Decides only; starts nothing.

use std::time::{Duration, Instant};

use crate::model::{Day, Detail, Time, Work};
use crate::ork::Trouble;

const SEEN: Duration = Duration::from_secs(2);
const HIDDEN: Duration = Duration::from_secs(30);
/// Ended work of past days does not change, and reading it costs ork more.
const PAST: Duration = Duration::from_secs(60);
/// After a failed read of them.
const PAST_AGAIN: Duration = Duration::from_secs(15);
const LONGEST_PAUSE: Duration = Duration::from_secs(30);

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Read {
    Today,
    Days(u32),
    Work(u32),
}

pub enum Answer {
    Day(Box<Day>),
    Detail(Box<Detail>),
}

/// What the window wants to know now.
#[derive(Clone, Copy)]
pub struct Want {
    pub visible: bool,
    pub days: u32,
    pub chosen: Option<u32>,
}

#[derive(Default)]
pub struct Feed {
    pub day: Option<Day>,
    /// The work of today, then what ended on the days before.
    pub works: Vec<Work>,
    pub detail: Option<Detail>,
    pub detail_trouble: Option<Trouble>,
    pub trouble: Option<Trouble>,
    reading: Option<Read>,
    /// Counts the reads that were started, so that an action can tell a newer answer from an older.
    pub started: u64,
    /// The number of the newest read whose answer is shown.
    pub shown: u64,
    at_once: bool,
    failures: u32,
    today_asked: Option<Instant>,
    today_got: Option<Instant>,
    past: Vec<Work>,
    past_days: u32,
    past_asked: Option<Instant>,
    /// Whether `works` holds the past days.
    pub has_past: bool,
    pub past_trouble: Option<Trouble>,
    detail_mark: Option<(u32, Mark)>,
    detail_asked: Option<Instant>,
}

/// Changes when a work has news that the detail would show.
type Mark = (Option<i64>, usize, bool);

fn mark(work: &Work) -> Mark {
    (work.since, work.spans.len(), work.step.is_some())
}

fn due(asked: Option<Instant>, every: Duration, now: Instant) -> bool {
    asked.is_none_or(|at| now.saturating_duration_since(at) >= every)
}

impl Feed {
    /// The next read to start, or None. There is never a second one before `got` took the first.
    pub fn next(&mut self, want: Want, now: Instant) -> Option<Read> {
        if self.reading.is_some() {
            return None;
        }
        let read = self.pick(want, now)?;
        match read {
            Read::Today => {
                self.today_asked = Some(now);
                self.at_once = false;
            }
            Read::Days(days) => {
                self.past_asked = Some(now);
                self.past_days = days;
            }
            Read::Work(_) => self.detail_asked = Some(now),
        }
        self.started += 1;
        self.reading = Some(read);
        Some(read)
    }

    fn pick(&self, want: Want, now: Instant) -> Option<Read> {
        if self.at_once || due(self.today_asked, self.pause(want.visible), now) {
            return Some(Read::Today);
        }
        if self.trouble.is_some() || !want.visible {
            return None;
        }
        if let Some(work) = want.chosen.and_then(|id| self.work(id)) {
            let news = self.detail_mark != Some((work.id, mark(work)));
            let other = self.detail_mark.map(|(id, _)| id) != Some(work.id);
            if news && (other || due(self.detail_asked, SEEN, now)) {
                return Some(Read::Work(work.id));
            }
        }
        let other = want.days != self.past_days;
        let every = if self.past_trouble.is_some() {
            PAST_AGAIN
        } else {
            PAST
        };
        let past = want.days > 1 && (other || due(self.past_asked, every, now));
        past.then_some(Read::Days(want.days))
    }

    /// How long to wait between two reads: longer unseen, and longer after each failure.
    fn pause(&self, visible: bool) -> Duration {
        let usual = if visible { SEEN } else { HIDDEN };
        let after_failure = SEEN * 2u32.pow(self.failures.min(4));
        usual.max(after_failure.min(LONGEST_PAUSE))
    }

    /// Reads as soon as it can. A read that already runs may have started too early to count.
    pub fn hurry(&mut self) {
        self.at_once = true;
        self.failures = 0;
        self.detail_mark = None;
        if self.past_trouble.is_some() {
            self.past_asked = None;
        }
    }

    pub fn got(&mut self, answer: Result<Answer, Trouble>, at: Instant) {
        let Some(read) = self.reading.take() else {
            return;
        };
        match (read, answer) {
            (Read::Today, Ok(Answer::Day(day))) => {
                self.day = Some(*day);
                self.today_got = Some(at);
                self.trouble = None;
                self.failures = 0;
                self.shown = self.started;
            }
            (Read::Today, Err(trouble)) => {
                self.trouble = Some(trouble);
                self.failures += 1;
            }
            (Read::Days(days), answer) if days == self.past_days => {
                // From the end of the read: one that runs into the time limit is not due at once.
                self.past_asked = Some(at);
                match answer {
                    Ok(Answer::Day(day)) => {
                        self.past = day.works;
                        self.has_past = true;
                        self.past_trouble = None;
                    }
                    Err(trouble) => self.past_trouble = Some(trouble),
                    _ => {}
                }
            }
            (Read::Work(id), answer) => {
                self.detail_mark = self.work(id).map(|w| (id, mark(w)));
                match answer {
                    Ok(Answer::Detail(detail)) => {
                        self.detail = Some(*detail);
                        self.detail_trouble = None;
                    }
                    Err(trouble) => self.detail_trouble = Some(trouble),
                    _ => {}
                }
            }
            _ => {}
        }
        self.join();
    }

    fn join(&mut self) {
        let Some(day) = &self.day else { return };
        self.works = day.works.clone();
        if self.past_days > 1 {
            let new = |w: &&Work| w.ended.is_some() && !day.works.iter().any(|d| d.id == w.id);
            self.works.extend(self.past.iter().filter(new).cloned());
        }
    }

    /// Takes the past days away again.
    pub fn forget_past(&mut self) {
        self.past.clear();
        self.past_days = 1;
        self.past_asked = None;
        self.has_past = false;
        self.past_trouble = None;
        self.join();
    }

    /// What the finished work in `works` is: never more days than ork gave.
    pub fn finished_name(&self, days: u32) -> &'static str {
        match (days > 1, self.has_past, &self.past_trouble) {
            (true, true, _) => "Finished, last 7 days",
            (true, false, Some(_)) => "Finished today, rest missing",
            (true, false, None) => "Finished today, reading more…",
            _ => "Finished today",
        }
    }

    pub fn is_reading_past(&self) -> bool {
        matches!(self.reading, Some(Read::Days(_)))
    }

    pub fn work(&self, id: u32) -> Option<&Work> {
        self.works.iter().find(|w| w.id == id)
    }

    /// The time to draw, by the clock of ork. It stands still while ork does not answer, because
    /// nobody knows then whether the work still runs.
    pub fn now(&self, at: Instant) -> Time {
        let (Some(day), Some(got)) = (&self.day, self.today_got) else {
            return 0.;
        };
        match self.trouble {
            Some(_) => day.now,
            None => day.now + at.saturating_duration_since(got).as_secs_f64(),
        }
    }

    /// How old the shown data are.
    pub fn age(&self, at: Instant) -> Duration {
        let got = self.today_got.unwrap_or(at);
        at.saturating_duration_since(got)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire;
    use crate::wire::tests::{DAY, LOOP};

    const SHOWN: Want = Want {
        visible: true,
        days: 1,
        chosen: None,
    };

    fn day() -> Result<Answer, Trouble> {
        Ok(Answer::Day(Box::new(wire::day(DAY).unwrap())))
    }

    fn detail() -> Result<Answer, Trouble> {
        Ok(Answer::Detail(Box::new(wire::detail(LOOP).unwrap())))
    }

    fn after(start: Instant, ms: u64) -> Instant {
        start + Duration::from_millis(ms)
    }

    #[test]
    fn one_read_at_a_time_every_two_seconds() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        assert_eq!(feed.next(SHOWN, t), Some(Read::Today));
        assert_eq!(feed.next(SHOWN, after(t, 60_000)), None);
        feed.hurry();
        assert_eq!(feed.next(SHOWN, after(t, 60_000)), None);
        feed.got(day(), t);
        assert_eq!(feed.next(SHOWN, after(t, 60_000)), Some(Read::Today));
        feed.got(day(), t);
        assert_eq!(feed.next(SHOWN, after(t, 61_900)), None);
        assert_eq!(feed.next(SHOWN, after(t, 62_000)), Some(Read::Today));
    }

    #[test]
    fn a_hidden_window_reads_seldom_and_at_once_when_it_is_seen_again() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let hidden = Want {
            visible: false,
            ..SHOWN
        };
        feed.next(hidden, t);
        feed.got(day(), t);
        assert_eq!(feed.next(hidden, after(t, 29_000)), None);
        assert_eq!(feed.next(SHOWN, after(t, 29_000)), Some(Read::Today));
        feed.got(day(), t);
        assert_eq!(feed.next(hidden, after(t, 59_000)), Some(Read::Today));
    }

    #[test]
    fn failures_keep_the_last_data_stop_its_clock_and_wait_longer() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        feed.next(SHOWN, t);
        feed.got(day(), t);
        let told = feed.day.as_ref().unwrap().now;
        assert_eq!(feed.now(after(t, 9_000)), told + 9.);
        feed.next(SHOWN, after(t, 2_000));
        feed.got(Err(Trouble::Slow(crate::ork::READ_LIMIT)), t);
        assert_eq!(feed.trouble, Some(Trouble::Slow(crate::ork::READ_LIMIT)));
        assert_eq!(feed.works.len(), 10);
        assert_eq!(feed.now(after(t, 99_000)), told);
        assert_eq!(feed.age(after(t, 99_000)), Duration::from_secs(99));
        assert_eq!(feed.next(SHOWN, after(t, 5_900)), None);
        assert_eq!(feed.next(SHOWN, after(t, 6_000)), Some(Read::Today));
        for _ in 0..40 {
            feed.got(Err(Trouble::Missing), t);
            feed.hurry();
            feed.failures = 40;
            feed.next(SHOWN, t);
        }
        assert_eq!(feed.pause(true), LONGEST_PAUSE);
        feed.got(day(), t);
        assert_eq!((feed.pause(true), &feed.trouble), (SEEN, &None));
    }

    #[test]
    fn the_chosen_work_is_read_once_until_it_changes() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let want = Want {
            chosen: Some(380),
            ..SHOWN
        };
        feed.next(want, t);
        feed.got(day(), t);
        assert_eq!(feed.next(want, after(t, 100)), Some(Read::Work(380)));
        feed.got(detail(), t);
        assert_eq!(feed.next(want, after(t, 1_900)), None);
        assert_eq!(feed.next(want, after(t, 2_000)), Some(Read::Today));
        let mut news = wire::day(DAY).unwrap();
        news.works.iter_mut().find(|w| w.id == 380).unwrap().since = Some(1);
        feed.got(Ok(Answer::Day(Box::new(news))), t);
        assert_eq!(feed.next(want, after(t, 2_200)), Some(Read::Work(380)));
    }

    #[test]
    fn a_detail_that_fails_is_not_asked_for_again_and_again() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let want = Want {
            chosen: Some(380),
            ..SHOWN
        };
        feed.next(want, t);
        feed.got(day(), t);
        feed.next(want, after(t, 10));
        feed.got(Err(Trouble::Slow(crate::ork::READ_LIMIT)), t);
        assert_eq!(feed.next(want, after(t, 20)), None);
        assert_eq!(feed.trouble, None);
        assert_eq!(
            feed.detail_trouble,
            Some(Trouble::Slow(crate::ork::READ_LIMIT))
        );
    }

    #[test]
    fn past_days_join_today_without_a_double() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let week = Want { days: 7, ..SHOWN };
        feed.next(week, t);
        feed.got(day(), t);
        assert_eq!(feed.next(week, after(t, 10)), Some(Read::Days(7)));
        let mut past = wire::day(DAY).unwrap();
        let mut old = past.works.last().unwrap().clone();
        old.id = 7;
        past.works.push(old);
        feed.got(Ok(Answer::Day(Box::new(past))), t);
        assert_eq!(feed.works.len(), 11);
        assert_eq!(feed.next(week, after(t, 1_000)), None);
        feed.forget_past();
        assert_eq!(feed.works.len(), 10);
    }

    #[test]
    fn a_failed_read_of_the_past_is_said_and_tried_again() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let week = Want { days: 7, ..SHOWN };
        feed.next(week, t);
        feed.got(day(), t);
        assert_eq!(feed.next(week, t), Some(Read::Days(7)));
        assert_eq!(feed.finished_name(7), "Finished today, reading more…");
        feed.got(Err(Trouble::Slow(crate::ork::READ_LIMIT)), t);
        assert_eq!(
            feed.past_trouble,
            Some(Trouble::Slow(crate::ork::READ_LIMIT))
        );
        assert_eq!(feed.finished_name(7), "Finished today, rest missing");
        assert_eq!(feed.trouble, None);
        assert_eq!(feed.next(week, after(t, 1_000)), None);
        feed.today_asked = Some(after(t, 15_000));
        assert_eq!(feed.next(week, after(t, 15_000)), Some(Read::Days(7)));
        feed.got(day(), t);
        assert_eq!(feed.past_trouble, None);
        assert_eq!(feed.finished_name(7), "Finished, last 7 days");
        assert_eq!(feed.finished_name(1), "Finished today");
    }

    #[test]
    fn a_read_of_the_past_that_runs_into_the_limit_is_not_due_at_once() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let week = Want { days: 7, ..SHOWN };
        feed.next(week, t);
        feed.got(day(), t);
        assert_eq!(feed.next(week, t), Some(Read::Days(7)));
        feed.got(Err(Trouble::Slow(crate::ork::READ_LIMIT)), after(t, 15_000));
        feed.today_asked = Some(after(t, 29_000));
        assert_eq!(feed.next(week, after(t, 29_000)), None);
        feed.today_asked = Some(after(t, 30_000));
        assert_eq!(feed.next(week, after(t, 30_000)), Some(Read::Days(7)));
    }

    #[test]
    fn past_days_that_come_after_the_user_left_them_are_dropped() {
        let (mut feed, t) = (Feed::default(), Instant::now());
        let week = Want { days: 7, ..SHOWN };
        feed.next(week, t);
        feed.got(day(), t);
        feed.next(week, t);
        feed.forget_past();
        feed.got(day(), t);
        assert!(!feed.has_past);
    }
}
