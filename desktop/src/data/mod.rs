//! Made-up work of a small web shop.

mod evening;
mod finished;
mod open;

use crate::model::{Minute, Work};

pub const LIMIT: f64 = 90.;
pub const SLOTS: usize = 6;

pub struct Day {
    pub now: Minute,
    pub works: Vec<Work>,
}

/// 15:24, in the middle of it.
pub fn busy() -> Day {
    let mut works = open::works();
    works.extend(finished::works());
    Day { now: 924., works }
}

/// 17:52 on the same day. Everything is merged.
pub fn quiet() -> Day {
    let mut works = evening::works();
    works.extend(finished::works());
    works.sort_by(|a, b| b.end(0.).total_cmp(&a.end(0.)));
    Day { now: 1072., works }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Group, Kind};

    fn agents_at(day: &Day, at: Minute) -> usize {
        let busy = |w: &&Work| {
            w.spans.iter().any(|s| {
                s.start <= at && at < s.until(day.now) && !matches!(s.kind, Kind::You | Kind::Slot)
            })
        };
        day.works.iter().filter(busy).count()
    }

    #[test]
    fn never_more_at_once_than_there_are_slots() {
        for day in [busy(), quiet()] {
            for at in 680..day.now as i64 {
                let n = agents_at(&day, at as f64 + 0.5);
                assert!(n <= SLOTS, "{n} at once at minute {at}");
            }
        }
    }

    #[test]
    fn nothing_ends_in_the_future_and_the_day_stays_under_its_limit() {
        for day in [busy(), quiet()] {
            assert!(day.works.iter().all(|w| w.end(day.now) <= day.now));
            let cost: f64 = day.works.iter().map(|w| w.cost(day.now)).sum();
            assert!(cost < LIMIT, "{cost}");
        }
    }

    #[test]
    fn the_day_has_what_the_brief_asks_for() {
        let day = busy();
        let n = |g| day.works.iter().filter(|w| w.group() == g).count();
        assert_eq!(Group::ALL.map(n), [2, 4, 2, 9]);
        assert!(quiet().works.iter().all(|w| w.group() == Group::Finished));
    }
}
