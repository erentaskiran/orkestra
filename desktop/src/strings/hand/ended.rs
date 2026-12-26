//! Works that have ended without a merge: which wait for what he chooses, and what he can choose.
use super::super::look::DAY;
use super::*;

/// The ways out of a work that has ended.
pub fn ways(work: &Work, can: Can) -> Vec<Way> {
    let again = can.again && work.facts.issue.is_some() && work.facts.job.is_some();
    let again = again.then_some(Way::Again);
    let close = (!work.facts.cancelled && !work.facts.again).then_some(Way::Close);
    again.into_iter().chain(close).collect()
}

impl Hand {
    /// It has ended without a merge, by itself or by the user.
    pub fn failed(&self, work: &Work) -> bool {
        work.failed(self.at) || !work.merged(self.at) && self.holds.ended(work.id, self.at)
    }

    /// Works that ended by themselves without a merge, the newest first: those that wait for what he
    /// chooses, and those of this day that he starts again.
    pub fn ended<'a>(&self, model: &'a Model) -> Vec<&'a Work> {
        let end = |w: &Work| self.holds.ended_at(w.id).or(w.facts.ended).unwrap_or(0.);
        let mine = |w: &&Work| {
            let stands = end(w) > self.at - DAY || self.waits_for_choice(w);
            let is_mine = !self.is_decided(w) && self.way(w.id) != Some(Way::Close);
            stands && self.failed(w) && is_mine
        };
        let mut works: Vec<&Work> = model.works.iter().filter(mine).collect();
        works.sort_by(|a, b| end(b).total_cmp(&end(a)));
        works
    }

    /// Those among them that wait for what he chooses.
    pub fn undecided<'a>(&self, model: &'a Model) -> Vec<&'a Work> {
        let mut works = self.ended(model);
        works.retain(|w| self.waits_for_choice(w));
        works
    }

    /// He has not decided what becomes of it.
    pub fn waits_for_choice(&self, work: &Work) -> bool {
        self.way(work.id).is_none() && !self.is_decided(work)
    }

    /// Somebody ended it on purpose, or a later work took up its issue.
    pub fn is_decided(&self, work: &Work) -> bool {
        let by_him = self.holds.ended_at(work.id).is_some();
        work.facts.cancelled || work.facts.again || by_him
    }

    /// He has opened its page.
    pub fn has_seen(&self, work: u32) -> bool {
        self.seen.contains(&work)
    }

    pub fn ready_way(&self, work: u32) -> Option<Way> {
        match self.acts.ready(On::Ended(work))? {
            What::Way(way) => Some(*way),
            _ => None,
        }
    }

    pub fn way(&self, work: u32) -> Option<Way> {
        match self.acts.done(On::Ended(work))?.what {
            What::Way(way) => Some(way),
            _ => None,
        }
    }

    pub(super) fn failed_page<'a>(&self, world: &World<'a>) -> Option<&'a Work> {
        self.page(world).filter(|w| self.failed(w))
    }

    /// The ended work under the hand in the day.
    pub(super) fn failed_in_day<'a>(&self, world: &World<'a>) -> Option<&'a Work> {
        match (self.view, self.pick(world)) {
            (View::Day, Some(Pick::Work(id))) => world.work(id).filter(|w| self.failed(w)),
            _ => None,
        }
    }

    pub(super) fn choose(&mut self, key: Key, world: &World) {
        let (Key::Digit(digit), Some(work)) = (key, self.failed_page(world)) else {
            return;
        };
        let ways = ways(work, world.can);
        match ways.get(digit - 1) {
            Some(way) => {
                if self.acts.prepare(On::Ended(work.id), What::Way(*way)) {
                    self.say(world, "It is prepared. Enter does it.");
                }
            }
            None => {
                let words = match ways.len() {
                    0 => "Nothing has to be decided here.".into(),
                    1 => "There is only one way.".into(),
                    n => format!("There are only {n} ways."),
                };
                self.say(world, words);
            }
        }
    }

    pub(super) fn way_by(&mut self, by: i32, world: &World) {
        let Some(work) = self.failed_page(world) else {
            return;
        };
        let ways = ways(work, world.can);
        if ways.is_empty() {
            return self.say(world, "Nothing has to be decided here.");
        }
        let many = ways.len() as i32;
        let ready = self.ready_way(work.id);
        let next = match ways.iter().position(|way| Some(*way) == ready) {
            Some(place) => (place as i32 + by).rem_euclid(many),
            None if by > 0 => 0,
            None => many - 1,
        };
        let what = What::Way(ways[next as usize]);
        self.acts.prepare(On::Ended(work.id), what);
    }

    /// One key: it costs nothing and can be taken back. In the day the hand goes to the next one.
    pub(super) fn put_away(&mut self, world: &World) {
        let in_day = self.failed_in_day(world);
        let Some(work) = in_day.or(self.failed_page(world)) else {
            return;
        };
        if !ways(work, world.can).contains(&Way::Close) {
            return self.say(world, "It is in no list, so nothing is put away.");
        }
        if in_day.is_some() {
            let all = self.ended(world.model);
            let place = all.iter().position(|w| w.id == work.id).unwrap_or(0);
            let next = all.get(place + 1).or(place.checked_sub(1).map(|p| &all[p]));
            self.chosen = next.map(|w| Pick::Work(w.id));
        }
        let what = format!("putting L{} away", work.id);
        self.do_it(On::Ended(work.id), What::Way(Way::Close), what, world);
    }

    /// The works that he has put away and that ork still knows.
    pub fn put_aside(&self, is_known: impl Fn(u32) -> bool) -> BTreeSet<u32> {
        let aside = |(on, done): (On, &Done)| match (on, &done.what) {
            (On::Ended(work), What::Way(Way::Close)) => {
                (done.step > Step::Held && is_known(work)).then_some(work)
            }
            _ => None,
        };
        self.acts.all_done().filter_map(aside).collect()
    }
}
