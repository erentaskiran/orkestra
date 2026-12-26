//! The rows are the places of ork. A work takes the lowest free one and keeps it to its end. After that
//! its row stays, until the next work needs the place.
use std::collections::BTreeMap;

use super::look::DAY;
use super::model::Time;

/// From when to when a work has a place of ork.
#[derive(Clone, Copy)]
pub struct Stay {
    pub work: u32,
    pub start: Time,
    /// `f64::INFINITY` while it runs.
    pub end: Time,
}

#[derive(Default)]
pub struct Rows {
    /// From top to bottom.
    works: Vec<u32>,
    /// Works by their place. The first one lies nearest to `main`.
    places: BTreeMap<u32, (usize, Stay)>,
    fresh: bool,
}

impl Rows {
    /// After a jump in time the rows are what they were then.
    pub fn forget(&mut self) {
        self.fresh = false;
    }

    pub fn works(&self) -> &[u32] {
        &self.works
    }

    /// Every work with its place.
    pub fn stays(&self) -> impl Iterator<Item = &(usize, Stay)> {
        self.places.values()
    }

    pub fn stay(&self, work: u32) -> Option<&Stay> {
        self.places.get(&work).map(|p| &p.1)
    }

    /// All that had the place of this work, and this one.
    pub fn beside(&self, work: u32) -> impl Iterator<Item = &(usize, Stay)> {
        let place = self.places.get(&work).map(|p| p.0);
        self.stays().filter(move |s| Some(s.0) == place)
    }

    fn place(&self, work: u32) -> usize {
        self.places.get(&work).map_or(0, |p| p.0)
    }

    /// Takes all works in the order of their beginning. `least` is how many places there are, and
    /// `is_free` says whether the row of a work that is over may go to another one.
    pub fn settle(&mut self, all: &[Stay], at: Time, least: usize, is_free: impl Fn(u32) -> bool) {
        for stay in all {
            let place = match self.places.get(&stay.work) {
                Some((place, _)) => *place,
                None => self.lowest(stay),
            };
            self.places.insert(stay.work, (place, *stay));
        }
        let runs = |s: &Stay| s.start <= at && at < s.end;
        let running: Vec<u32> = all.iter().filter(|s| runs(s)).map(|s| s.work).collect();
        if !self.fresh {
            self.fresh = true;
            self.works = self.at(at, least.max(running.len()));
        }
        for work in &running {
            if self.works.contains(work) {
                continue;
            }
            let place = self.place(*work);
            let over = |old: &u32| !running.contains(old) && is_free(*old);
            let mut rows = self.works.iter();
            let own = rows.position(|old| self.place(*old) == place && over(old));
            match own.or_else(|| self.works.iter().rposition(over)) {
                Some(row) => self.works[row] = *work,
                None => {
                    let above = |old: &u32| self.place(*old) > place;
                    let row = self.works.partition_point(above);
                    self.works.insert(row, *work);
                }
            }
        }
    }

    fn lowest(&self, stay: &Stay) -> usize {
        let meets = |other: &Stay| other.start < stay.end && stay.start < other.end;
        let taken = |place: &usize| self.places.values().any(|(p, s)| p == place && meets(s));
        (0..).find(|place| !taken(place)).unwrap_or(0)
    }

    /// The last work of every place, from the highest place to the lowest.
    fn at(&self, at: Time, most: usize) -> Vec<u32> {
        let mut rows: BTreeMap<usize, Stay> = BTreeMap::new();
        for (place, stay) in self.places.values() {
            let last = rows.get(place).is_none_or(|old| old.start < stay.start);
            if stay.start <= at && at < stay.end + DAY && last {
                rows.insert(*place, *stay);
            }
        }
        while rows.len() > most {
            let over = rows.iter().filter(|(_, s)| s.end <= at);
            let first = over.min_by(|a, b| a.1.end.total_cmp(&b.1.end));
            let Some(place) = first.map(|(place, _)| *place) else {
                break;
            };
            rows.remove(&place);
        }
        rows.into_values().rev().map(|s| s.work).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RUNS: Time = Time::INFINITY;

    fn stay(work: u32, start: Time, end: Time) -> Stay {
        Stay { work, start, end }
    }

    #[test]
    fn a_work_keeps_its_place_and_its_row_waits_for_the_next() {
        let mut rows = Rows::default();
        let mut all = vec![stay(1, 1., RUNS), stay(2, 2., RUNS), stay(3, 3., RUNS)];
        rows.settle(&all, 10., 3, |_| true);
        assert_eq!(rows.works(), [3, 2, 1], "the first place is the lowest");
        all[1].end = 20.;
        rows.settle(&all, 21., 3, |_| true);
        assert_eq!(rows.works(), [3, 2, 1], "2 is over");
        all.push(stay(4, 25., RUNS));
        rows.settle(&all, 26., 3, |_| true);
        assert_eq!(rows.works(), [3, 4, 1]);
        assert_eq!(rows.beside(4).count(), 2);
        all.push(stay(5, 30., RUNS));
        rows.settle(&all, 31., 3, |_| true);
        assert_eq!(rows.works(), [5, 3, 4, 1], "no place is free");
    }

    #[test]
    fn a_row_that_is_not_free_yet_is_left_alone() {
        let mut rows = Rows::default();
        let mut all = vec![stay(1, 1., RUNS), stay(2, 2., RUNS)];
        rows.settle(&all, 10., 2, |_| true);
        all[0].end = 20.;
        all.push(stay(3, 20., RUNS));
        rows.settle(&all, 21., 2, |_| false);
        assert_eq!(rows.works(), [2, 3, 1]);
    }

    #[test]
    fn after_a_jump_the_rows_are_those_of_that_time() {
        let mut rows = Rows::default();
        let all = [
            stay(1, 0., 100.),
            stay(2, 10., 7000.),
            stay(3, 200., RUNS),
            stay(4, 6000., RUNS),
        ];
        rows.settle(&all, 7100., 3, |_| true);
        assert_eq!(rows.works(), [4, 2, 3]);
        rows.forget();
        rows.settle(&all, 50., 3, |_| true);
        assert_eq!(rows.works(), [2, 1]);
        rows.forget();
        rows.settle(&all, 20000., 3, |_| true);
        assert_eq!(
            rows.works(),
            [4, 2, 3],
            "2 has its row until another needs it"
        );
        rows.forget();
        rows.settle(&all, 7000. + DAY, 3, |_| true);
        assert_eq!(rows.works(), [4, 3], "2 is long over");
    }
}
