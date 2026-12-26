//! What ork did in the last days, from its snapshot: how long a stage usually takes, how long a work
//! may still need, and what this day has brought.
use std::collections::BTreeMap;

use super::feed::facts;
use super::model::{Facts, Time};
use crate::format;
use crate::model::{Day, Kind, Span, State};

/// What a day has brought. One name for each sum of money.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Sum {
    /// Works that were merged in this time, and what they cost from their beginning on.
    pub merged: usize,
    pub of_merged: f64,
    /// What all works cost in this time, also those that ended or still run.
    pub of_all: f64,
}

struct Gone {
    ended: Time,
    spans: Vec<Span>,
}

/// What became of a work until the end of a day.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Fate {
    Merged,
    Ended,
    GoesOn,
}

/// One of the last days.
pub struct DayOf {
    pub start: Time,
    pub usd: f64,
    /// What each work has cost on this day, those that ended first at the beginning.
    pub stripes: Vec<(Fate, f64)>,
    /// Half of the works that were merged on it have cost less than this from their beginning on.
    pub half: Option<f64>,
}

impl DayOf {
    /// How many works had this fate, and what they cost on this day.
    pub fn sum(&self, fate: Fate) -> (usize, f64) {
        let same = self.stripes.iter().filter(|s| s.0 == fate);
        (same.clone().count(), same.map(|s| s.1).sum())
    }
}

#[derive(Default)]
pub struct Past {
    merged: Vec<Gone>,
    /// All stays of all works, for the money.
    spans: Vec<Span>,
    /// For each stage how long it took in each merged work, from the shortest to the longest.
    lengths: [Vec<Time>; 5],
    /// The works that are over, with what became of them, and those that still run.
    all: Vec<(Option<Time>, Fate, Vec<Span>)>,
    /// What ork says that each of the last days has cost, today last.
    spend: Vec<f64>,
    /// When it said all this.
    told: Time,
    /// How many works ork lets run at once.
    pub places: usize,
    /// All works that are over, also those that the window shows nowhere until somebody looks for them.
    pub over: BTreeMap<u32, Facts>,
}

/// A work whose brief was written by hand has no real plan stage, only some seconds of it.
const REAL_PLAN: Time = 120.;
/// Fewer works than this say nothing about the next one.
const ENOUGH: usize = 10;

impl Past {
    pub fn new(day: &Day) -> Self {
        let done = day.works.iter().filter(|w| w.state == State::Done);
        let gone = |w: &crate::model::Work| {
            Some(Gone {
                ended: w.ended?,
                spans: w.spans.clone(),
            })
        };
        let merged: Vec<Gone> = done.filter_map(gone).collect();
        let lengths = Kind::STAGES.map(|kind| {
            let length = |g: &Gone| spent(&g.spans, kind, g.ended);
            let least = if kind == Kind::Plan { REAL_PLAN } else { 0. };
            let mut all: Vec<Time> = merged.iter().map(length).filter(|l| *l > least).collect();
            all.sort_by(Time::total_cmp);
            all
        });
        let fate = |w: &crate::model::Work| {
            let fate = match (w.state == State::Done, w.ended) {
                (true, _) => Fate::Merged,
                (false, Some(_)) => Fate::Ended,
                (false, None) => Fate::GoesOn,
            };
            (w.ended, fate, w.spans.clone())
        };
        Self {
            merged,
            spans: day.works.iter().flat_map(|w| w.spans.clone()).collect(),
            lengths,
            all: day.works.iter().map(fate).collect(),
            spend: day.spend.clone(),
            told: day.now,
            places: day.parallel.unwrap_or(0) as usize,
            over: facts(day, |w| w.ended.is_some()).into_iter().collect(),
        }
    }

    /// The usual length of a stage, when this one is longer than nine of ten were.
    pub fn slow(&self, kind: Kind, length: Time) -> Option<Time> {
        let place = Kind::STAGES.iter().position(|k| *k == kind)?;
        let all = &self.lengths[place];
        (all.len() >= ENOUGH && length > part(all, 0.9)).then(|| part(all, 0.5))
    }

    /// How long a stage may still take that has taken so long: the middle of those that took longer.
    pub fn rest(&self, kind: Kind, length: Time) -> Option<Time> {
        let place = Kind::STAGES.iter().position(|k| *k == kind)?;
        let all = &self.lengths[place];
        let longer = &all[all.partition_point(|l| *l <= length)..];
        (longer.len() >= ENOUGH).then(|| part(longer, 0.5) - length)
    }

    /// When a work will be done that has been in this stage for so long: the middle of what those
    /// needed that were at the same point.
    pub fn guess(&self, kind: Kind, length: Time, at: Time) -> Option<(Time, Time)> {
        let left = |g: &Gone| {
            let same = |s: &&Span| s.kind == kind && s.length(g.ended) > length;
            let stay = g.spans.iter().find(same)?;
            Some(g.ended - stay.start - length)
        };
        let before = self.merged.iter().filter(|g| g.ended <= at);
        let mut left: Vec<Time> = before.filter_map(left).collect();
        left.sort_by(Time::total_cmp);
        (left.len() >= ENOUGH).then(|| (at + part(&left, 0.2), at + part(&left, 0.8)))
    }

    /// The last days from today back.
    pub fn days(&self, now: Time) -> Vec<DayOf> {
        let count = self.spend.len();
        let day = |back: usize| {
            let start = format::midnight(now, back as i32);
            let end = match back {
                0 => now,
                _ => format::midnight(now, back as i32 - 1),
            };
            let on_day = |(ended, fate, spans): &(Option<Time>, Fate, Vec<Span>)| {
                let usd = cost(spans, start, end);
                let fate = match ended.is_some_and(|e| e <= end) {
                    true => *fate,
                    false => Fate::GoesOn,
                };
                (usd > 0.005).then_some((ended.unwrap_or(Time::INFINITY), fate, usd))
            };
            let mut works: Vec<(Time, Fate, f64)> = self.all.iter().filter_map(on_day).collect();
            works.sort_by(|a, b| a.0.total_cmp(&b.0));
            let within = |g: &&Gone| start < g.ended && g.ended <= end;
            let merged = self.merged.iter().filter(within);
            let whole = merged.map(|g| cost(&g.spans, Time::NEG_INFINITY, g.ended));
            let mut whole: Vec<f64> = whole.collect();
            whole.sort_by(f64::total_cmp);
            DayOf {
                start,
                usd: self.spend[count - 1 - back],
                stripes: works.into_iter().map(|w| (w.1, w.2)).collect(),
                half: (!whole.is_empty()).then(|| part(&whole, 0.5)),
            }
        };
        (0..count).map(day).collect()
    }

    pub fn sum(&self, from: Time, to: Time) -> Sum {
        let within = self
            .merged
            .iter()
            .filter(|g| from < g.ended && g.ended <= to);
        let whole = |g: &Gone| cost(&g.spans, Time::NEG_INFINITY, g.ended);
        Sum {
            merged: within.clone().count(),
            of_merged: within.map(whole).sum::<f64>() + 0.,
            of_all: cost(&self.spans, from, to) + self.unexplained(from, to),
        }
    }

    /// What ork counts for today beyond the steps of the works. Nobody knows at what time that was, so
    /// it belongs to no moment of the past.
    fn unexplained(&self, from: Time, to: Time) -> f64 {
        let is_today = from == format::midnight(self.told, 0) && to >= self.told;
        let today = self.spend.last().filter(|_| is_today);
        today.map_or(0., |all| (all - cost(&self.spans, from, self.told)).max(0.))
    }
}

/// Seconds in one stage until a time.
pub fn spent(spans: &[Span], kind: Kind, at: Time) -> Time {
    let same = spans.iter().filter(|s| s.kind == kind && s.start <= at);
    same.map(|s| s.until(at).min(at) - s.start).sum()
}

/// What was spent between two times. The money of a step is taken as spent evenly.
pub fn cost(spans: &[Span], from: Time, to: Time) -> f64 {
    let share = |s: &Span| {
        let end = s.until(to);
        let within = end.min(to) - s.start.max(from);
        match end > s.start {
            true => s.usd * (within / (end - s.start)).clamp(0., 1.),
            false if from < end && end <= to => s.usd,
            false => 0.,
        }
    };
    // The sum of nothing is -0.
    spans.iter().map(share).sum::<f64>() + 0.
}

fn part(sorted: &[Time], part: f64) -> Time {
    let place = (sorted.len() as f64 * part) as usize;
    sorted[place.min(sorted.len() - 1)]
}

#[cfg(test)]
mod tests {
    use super::*;

    fn span(kind: Kind, start: Time, end: Time, usd: f64) -> Span {
        Span {
            kind,
            round: 1,
            start,
            end: Some(end),
            usd,
            failed: false,
            why: None,
        }
    }

    /// Works that plan for 1, 2, 3 … minutes and then build for ten.
    fn past(count: usize) -> Past {
        let gone = |i: usize| {
            let plan = 60. * (i + 1) as Time;
            let spans = vec![
                span(Kind::Plan, 0., plan, 1.),
                span(Kind::Build, plan, plan + 600., 2.),
            ];
            Gone {
                ended: plan + 600.,
                spans,
            }
        };
        let merged: Vec<Gone> = (0..count).map(gone).collect();
        let lengths = Kind::STAGES.map(|kind| {
            let length = |g: &Gone| spent(&g.spans, kind, g.ended);
            merged.iter().map(length).filter(|l| *l > 0.).collect()
        });
        Past {
            spans: Vec::new(),
            merged,
            lengths,
            all: Vec::new(),
            spend: Vec::new(),
            told: 0.,
            places: 0,
            over: BTreeMap::new(),
        }
    }

    #[test]
    fn a_day_has_the_part_of_each_work_that_was_spent_on_it() {
        let now = 1_798_200_000.;
        let midnight = format::midnight(now, 0);
        let over_night = span(Kind::Build, midnight - 100., midnight + 100., 8.);
        let mut past = past(0);
        past.spend = vec![4., 6.];
        let ended = midnight + 100.;
        past.all = vec![
            (Some(ended), Fate::Merged, vec![over_night.clone()]),
            (
                Some(midnight - 50.),
                Fate::Ended,
                vec![span(Kind::Plan, midnight - 90., midnight - 50., 2.)],
            ),
        ];
        past.merged = vec![Gone {
            ended,
            spans: vec![over_night],
        }];
        let days = past.days(now);
        assert_eq!((days[0].usd, days[1].usd), (6., 4.));
        assert_eq!(days[0].stripes, [(Fate::Merged, 4.)]);
        assert_eq!(days[0].half, Some(8.));
        assert_eq!(days[1].sum(Fate::GoesOn), (1, 4.));
        assert_eq!(days[1].sum(Fate::Ended), (1, 2.));
    }

    #[test]
    fn today_costs_what_ork_says_in_every_view() {
        let now = format::midnight(1_798_264_979., 0) + 9. * 3600.;
        let today = format::midnight(now, 0);
        let past = Past {
            spans: vec![span(Kind::Build, today + 60., today + 120., 200.)],
            spend: vec![309., 213.],
            told: now,
            ..Past::default()
        };
        assert_eq!(past.sum(today, now + 30.).of_all, 213.);
        assert_eq!(
            past.sum(today, now - 60.).of_all,
            200.,
            "the past knows only the steps"
        );
        assert_eq!(past.sum(today - 86400., today).of_all, 0.);
    }

    #[test]
    fn slow_is_longer_than_nine_of_ten() {
        let past = past(20);
        assert_eq!(past.slow(Kind::Plan, 19. * 60.), None);
        assert_eq!(past.slow(Kind::Plan, 20. * 60.), Some(11. * 60.));
        assert_eq!(past.slow(Kind::Ci, 1e6), None);
    }

    #[test]
    fn a_guess_needs_enough_works_that_were_at_the_same_point() {
        let past = past(20);
        assert_eq!(past.guess(Kind::Plan, 11.5 * 60., 1e6), None);
        let (from, to) = past.guess(Kind::Plan, 0., 1e6).unwrap();
        assert_eq!((from - 1e6, to - 1e6), (15. * 60., 27. * 60.));
    }

    #[test]
    fn money_is_spent_evenly_over_a_step() {
        let spans = [
            span(Kind::Plan, 0., 100., 4.),
            span(Kind::Build, 100., 100., 1.),
        ];
        assert_eq!(cost(&spans, 50., 1000.), 3.);
        assert_eq!(cost(&spans, 0., 25.), 1.);
        assert_eq!(format!("${:.0}", cost(&[], 0., 25.)), "$0");
        assert_eq!(spent(&spans, Kind::Plan, 30.), 30.);
    }
}
